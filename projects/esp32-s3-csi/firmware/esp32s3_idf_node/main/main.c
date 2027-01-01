/*
 * ESP32-S3 Wi-Fi CSI Node (ESP-IDF 6.1 port)
 *
 * Compatible wire protocol with sgpcard/wifi-csi (pc/sgpcard.py):
 *   - Listens on UDP port 5566 (configurable)
 *   - Replies to "SD" discovery probe with "SGH" + ver(1) + nameLen + name + mac[6]
 *   - Streams raw L-LTF CSI (64 subcarriers, I/Q int8) with 26-byte "SG" header
 *   - Supports Station mode (existing 2.4 GHz router) with automatic SoftAP fallback
 *   - Leaves acoustic fields at 0 (generic ESP32-S3-N16R8 has no I2S mic)
 */

#include <string.h>
#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include <errno.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "freertos/event_groups.h"

#include "esp_system.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_timer.h"
#include "nvs_flash.h"
#include "esp_idf_version.h"
#include "driver/temperature_sensor.h"

#include "lwip/sockets.h"
#include "lwip/inet.h"

#define TAG "CSI_NODE"
#define FW_VERSION "ESP32S3-CSI-IDF-v1.0"

#define CSI_MAX         128     /* 64 sub-carriers * (I, Q) from L-LTF */
#define HDR_LEN         26
#define CSI_QUEUE_LEN   64

typedef struct {
    uint32_t t_ms;
    int8_t   rssi;
    int8_t   noise;
    uint8_t  channel;
    uint8_t  flags;
    uint16_t len;
    int8_t   buf[CSI_MAX];
} csi_frame_t;

static QueueHandle_t s_csi_queue = NULL;
static EventGroupHandle_t s_wifi_events = NULL;
#define WIFI_CONNECTED_BIT  BIT0
#define WIFI_FAIL_BIT       BIT1

static volatile bool s_sta_known = false;
static uint8_t s_sta_mac[6] = {0};
static int s_retry_count = 0;
static bool s_ap_fallback = false;
static bool s_router_bssid_valid = false;
static uint8_t s_router_bssid[6] = {0};
static volatile uint32_t s_csi_filtered = 0;
static char s_node_name[32] = {0};
static uint8_t s_base_mac[6] = {0};
static char s_ip_str[16] = "0.0.0.0";

/* Counters (CSI callback writes rx/dropped; main task reads/resets) */
static volatile uint32_t s_csi_rx = 0;
static volatile uint32_t s_csi_dropped = 0;
static volatile uint32_t s_csi_total = 0;
static uint32_t s_seq = 0;
static uint32_t s_frames_sent = 0;
static uint32_t s_pings_rx = 0;
static int8_t s_last_rssi = 0;
static temperature_sensor_handle_t s_temp_sensor = NULL;

/* PC streaming target */
static int s_sock = -1;
static struct sockaddr_in s_pc_addr = {0};
static bool s_has_pc = false;
static int64_t s_pc_last_seen_ms = 0;

static inline uint32_t millis_now(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000ULL);
}

static inline int64_t millis64_now(void)
{
    return esp_timer_get_time() / 1000LL;
}

/* ───────────────────────── CSI callback ───────────────────────── */
static void csi_rx_callback(void *ctx, wifi_csi_info_t *info)
{
    (void)ctx;
    s_csi_total++;
    if (!info || !info->buf || info->len != CSI_MAX) {
        return;
    }

    /* Router CSI only: keep a single transmitter and a single HT20 frame type. */
    if (s_router_bssid_valid && memcmp(info->mac, s_router_bssid, 6) != 0) {
        s_csi_filtered++;
        return;
    }
    if (!s_router_bssid_valid || info->rx_ctrl.sig_mode != 1 ||
        info->rx_ctrl.cwb != 0 || info->rx_ctrl.rx_state != 0 ||
        info->first_word_invalid) {
        s_csi_filtered++;
        return;
    }

    csi_frame_t f;
    f.t_ms = millis_now();
    f.rssi = (int8_t)info->rx_ctrl.rssi;
    f.noise = (int8_t)info->rx_ctrl.noise_floor;
    f.channel = (uint8_t)info->rx_ctrl.channel;
    f.flags = info->first_word_invalid ? 1 : 0;
    f.len = (info->len > CSI_MAX) ? CSI_MAX : info->len;
    memcpy(f.buf, info->buf, f.len);

    s_csi_rx++;
    s_last_rssi = f.rssi;

    if (s_csi_queue && xQueueSend(s_csi_queue, &f, 0) != pdTRUE) {
        s_csi_dropped++;
    }
}

static void csi_start(void)
{
    wifi_csi_config_t cfg = {
        .lltf_en = true,            /* Legacy LTF: 64 sub-carriers (128 bytes I/Q) */
        /* The host protocol is fixed at 64 LLTF subcarriers (128 I/Q bytes).
         * Enabling HT-LTF makes the driver return longer buffers, which the
         * strict callback length check correctly rejects. */
        .htltf_en = false,
        .stbc_htltf2_en = false,
        .ltf_merge_en = false,
        .channel_filter_en = false, /* Keep adjacent sub-carriers independent */
        .manu_scale = false,
        .shift = 0,
        .dump_ack_en = false,
    };

    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_rx_callback, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));
    ESP_LOGI(TAG, "CSI capture enabled (LLTF only, manu_scale=%d shift=%u, channel_filter=off)",
             cfg.manu_scale ? 1 : 0, (unsigned)cfg.shift);
}

/* ───────────────────────── Wi-Fi events ───────────────────────── */
static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    if (base == WIFI_EVENT) {
        switch (id) {
        case WIFI_EVENT_STA_START:
            esp_wifi_connect();
            break;
        case WIFI_EVENT_STA_DISCONNECTED:
            if (!s_ap_fallback && s_retry_count < CONFIG_CSI_STA_MAX_RETRY) {
                s_retry_count++;
                ESP_LOGW(TAG, "STA disconnected, retry %d/%d", s_retry_count, CONFIG_CSI_STA_MAX_RETRY);
                esp_wifi_connect();
            } else if (!s_ap_fallback) {
                xEventGroupSetBits(s_wifi_events, WIFI_FAIL_BIT);
            }
            break;
        case WIFI_EVENT_AP_STACONNECTED: {
            wifi_event_ap_staconnected_t *ev = (wifi_event_ap_staconnected_t *)data;
            memcpy(s_sta_mac, ev->mac, 6);
            s_sta_known = true;
            ESP_LOGI(TAG, "[AP] Client joined " MACSTR, MAC2STR(ev->mac));
            break;
        }
        case WIFI_EVENT_AP_STADISCONNECTED:
            s_sta_known = false;
            ESP_LOGI(TAG, "[AP] Client left");
            break;
        default:
            break;
        }
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *ev = (ip_event_got_ip_t *)data;
        snprintf(s_ip_str, sizeof(s_ip_str), IPSTR, IP2STR(&ev->ip_info.ip));
        s_retry_count = 0;
        ESP_LOGI(TAG, "[STA] Connected, IP: %s", s_ip_str);
        xEventGroupSetBits(s_wifi_events, WIFI_CONNECTED_BIT);
    }
}

static void start_softap(void)
{
    wifi_config_t ap_cfg = {0};
    snprintf((char *)ap_cfg.ap.ssid, sizeof(ap_cfg.ap.ssid), "%s", s_node_name);
    ap_cfg.ap.ssid_len = (uint8_t)strlen(s_node_name);
    /* No APSTA operation: fallback AP chooses its configured channel only. */
    ap_cfg.ap.channel = CONFIG_CSI_AP_CHANNEL;
    ap_cfg.ap.max_connection = 4;
    ap_cfg.ap.authmode = WIFI_AUTH_OPEN;

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &ap_cfg));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_AP, WIFI_BW20));
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));

    snprintf(s_ip_str, sizeof(s_ip_str), "192.168.4.1");
    ESP_LOGI(TAG, "[AP] Started SoftAP \"%s\" on ch%d (IP %s)",
             s_node_name, CONFIG_CSI_AP_CHANNEL, s_ip_str);
}

static void wifi_init(void)
{
    s_wifi_events = xEventGroupCreate();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    esp_netif_create_default_wifi_ap();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler, NULL, NULL));

    ESP_ERROR_CHECK(esp_read_mac(s_base_mac, ESP_MAC_WIFI_STA));
    snprintf(s_node_name, sizeof(s_node_name), "SGP_S3_%02x%02x", s_base_mac[4], s_base_mac[5]);

#if CONFIG_CSI_STATION_MODE
    wifi_config_t sta_cfg = {0};
    snprintf((char *)sta_cfg.sta.ssid, sizeof(sta_cfg.sta.ssid), "%s", CONFIG_CSI_STA_SSID);
    snprintf((char *)sta_cfg.sta.password, sizeof(sta_cfg.sta.password), "%s", CONFIG_CSI_STA_PASSWORD);
    sta_cfg.sta.threshold.authmode = WIFI_AUTH_OPEN;

    ESP_LOGI(TAG, "[STA] Joining \"%s\" (node %s)...", CONFIG_CSI_STA_SSID, s_node_name);
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &sta_cfg));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW20));
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));

    EventBits_t bits = xEventGroupWaitBits(
        s_wifi_events,
        WIFI_CONNECTED_BIT | WIFI_FAIL_BIT,
        pdFALSE,
        pdFALSE,
        portMAX_DELAY
    );

    if (bits & WIFI_CONNECTED_BIT) {
        wifi_ap_record_t ap_info;
        if (esp_wifi_sta_get_ap_info(&ap_info) == ESP_OK) {
            memcpy(s_router_bssid, ap_info.bssid, sizeof(s_router_bssid));
            s_router_bssid_valid = true;
            ESP_LOGI(TAG, "[STA] Connected to AP ch%d, RSSI %d dBm", ap_info.primary, ap_info.rssi);
        }
        return;
    }

    ESP_LOGW(TAG, "[STA] Failed to join \"%s\" — falling back to SoftAP mode", CONFIG_CSI_STA_SSID);
    s_ap_fallback = true;
    esp_wifi_stop();
    start_softap();
#else
    start_softap();
#endif
}

/* ───────────────────────── UDP protocol ───────────────────────── */
static void send_hello(const struct sockaddr_in *dst)
{
    uint8_t b[64];
    int o = 0;
    b[o++] = 'S';
    b[o++] = 'G';
    b[o++] = 'H';
    b[o++] = 1;
    uint8_t name_len = (uint8_t)strlen(s_node_name);
    if (name_len > 32) {
        name_len = 32;
    }
    b[o++] = name_len;
    memcpy(b + o, s_node_name, name_len);
    o += name_len;
    /* Little-endian MAC to match Arduino ESP.getEfuseMac() layout */
    for (int i = 5; i >= 0; i--) {
        b[o++] = s_base_mac[i];
    }
    sendto(s_sock, b, o, 0, (const struct sockaddr *)dst, sizeof(*dst));
}

static void send_frame(const csi_frame_t *f)
{
    uint8_t pkt[HDR_LEN + CSI_MAX];
    pkt[0] = 'S';
    pkt[1] = 'G';
    pkt[2] = 1;
    pkt[3] = f->flags;
    uint32_t seq = s_seq++;
    memcpy(pkt + 4, &seq, 4);
    memcpy(pkt + 8, &f->t_ms, 4);
    pkt[12] = (uint8_t)f->rssi;
    pkt[13] = (uint8_t)f->noise;
    pkt[14] = f->channel;
    pkt[15] = 0;                    /* no I2S microphone on generic dev board */
    memset(pkt + 16, 0, 8);         /* mic_rms, mic_low, mic_mid, mic_high = 0 */
    memcpy(pkt + 24, &f->len, 2);
    memcpy(pkt + HDR_LEN, f->buf, f->len);

    int sent = sendto(s_sock, pkt, HDR_LEN + f->len, 0,
                      (const struct sockaddr *)&s_pc_addr, sizeof(s_pc_addr));
    if (sent > 0) {
        s_frames_sent++;
    }
}

static void udp_task(void *arg)
{
    (void)arg;
    s_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    if (s_sock < 0) {
        ESP_LOGE(TAG, "Failed to create UDP socket: errno %d", errno);
        vTaskDelete(NULL);
        return;
    }

    struct sockaddr_in bind_addr = {
        .sin_family = AF_INET,
        .sin_port = htons(CONFIG_CSI_UDP_PORT),
        .sin_addr.s_addr = htonl(INADDR_ANY),
    };
    if (bind(s_sock, (struct sockaddr *)&bind_addr, sizeof(bind_addr)) < 0) {
        ESP_LOGE(TAG, "Failed to bind UDP port %d: errno %d", CONFIG_CSI_UDP_PORT, errno);
        close(s_sock);
        vTaskDelete(NULL);
        return;
    }

    /* Non-blocking socket so we drain RX pings and TX CSI smoothly */
    int flags = fcntl(s_sock, F_GETFL, 0);
    fcntl(s_sock, F_SETFL, flags | O_NONBLOCK);

    ESP_LOGI(TAG, "UDP server listening on %s:%d (node %s)", s_ip_str, CONFIG_CSI_UDP_PORT, s_node_name);

    uint8_t rxbuf[64];
    csi_frame_t frame;
    int64_t last_stat_ms = millis64_now();

    while (true) {
        /* 1) Drain incoming discovery probes ("SD") and pings ("SC" + txPower) */
        for (int i = 0; i < 32; i++) {
            struct sockaddr_in src;
            socklen_t slen = sizeof(src);
            int n = recvfrom(s_sock, rxbuf, sizeof(rxbuf), 0, (struct sockaddr *)&src, &slen);
            if (n <= 0) {
                break;
            }
            if (n >= 2 && rxbuf[0] == 'S' && rxbuf[1] == 'D') {
                send_hello(&src);
            } else {
                int64_t now = millis64_now();
                bool was_idle = !s_has_pc || (now - s_pc_last_seen_ms > CONFIG_CSI_PC_TIMEOUT_MS);
                s_pc_addr = src;
                s_has_pc = true;
                s_pc_last_seen_ms = now;
                s_pings_rx++;
                if (was_idle) {
                    ESP_LOGI(TAG, "[PC] Streaming CSI to %s:%u",
                             inet_ntoa(src.sin_addr), ntohs(src.sin_port));
                }
#if CONFIG_CSI_APPLY_TX_POWER_FROM_PING
                if (n >= 3 && rxbuf[0] == 'S' && rxbuf[1] == 'C') {
                    int8_t pwr = (int8_t)rxbuf[2];
                    if (pwr >= 8 && pwr <= 84) {
                        esp_wifi_set_max_tx_power(pwr);
                    }
                }
#endif
            }
        }

        /* 2) Drain CSI queue and stream to PC when active */
        int64_t now = millis64_now();
        bool live = s_has_pc && (now - s_pc_last_seen_ms < CONFIG_CSI_PC_TIMEOUT_MS);
        int burst = 0;
        while (xQueueReceive(s_csi_queue, &frame, 0) == pdTRUE) {
            if (live) {
                send_frame(&frame);
            }
            if (++burst >= 48) {
                break;
            }
        }

        /* 3) Periodic serial telemetry */
        if (now - last_stat_ms >= 2000) {
            uint32_t rx_delta = s_csi_rx;
            uint32_t drop_delta = s_csi_dropped;
            uint32_t filtered_total = s_csi_filtered;
            s_csi_rx = 0;
            s_csi_dropped = 0;
            float dt = (float)(now - last_stat_ms) / 1000.0f;
            last_stat_ms = now;
            float die_c = -1.0f;
            if (s_temp_sensor) {
                temperature_sensor_get_celsius(s_temp_sensor, &die_c);
            }

            ESP_LOGI(TAG, "ip=%s mode=%s live=%d csi_rx=%.0f/s callbacks=%lu filtered=%lu drop=%lu pings=%lu rssi=%d die_temp=%.1fC",
                     s_ip_str,
                     s_ap_fallback ? "AP" : (CONFIG_CSI_STATION_MODE ? "STA" : "AP"),
                     live ? 1 : 0,
                     rx_delta / dt,
                     (unsigned long)s_csi_total,
                     (unsigned long)filtered_total,
                     (unsigned long)drop_delta,
                     (unsigned long)s_pings_rx,
                     (int)s_last_rssi,
                     die_c);
        }

        if (burst == 0) {
            vTaskDelay(pdMS_TO_TICKS(1));
        }
    }
}

void app_main(void)
{
    ESP_LOGI(TAG, "Booting %s", FW_VERSION);

    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    s_csi_queue = xQueueCreate(CSI_QUEUE_LEN, sizeof(csi_frame_t));
    if (!s_csi_queue) {
        ESP_LOGE(TAG, "Failed to create CSI queue");
        return;
    }

    wifi_init();
    temperature_sensor_config_t ts_cfg = TEMPERATURE_SENSOR_CONFIG_DEFAULT(10, 80);
    if (temperature_sensor_install(&ts_cfg, &s_temp_sensor) == ESP_OK) {
        temperature_sensor_enable(s_temp_sensor);
    }
    csi_start();

    xTaskCreatePinnedToCore(udp_task, "udp_csi", 6144, NULL, 5, NULL, 1);
}
