#include <Arduino.h>
#include <Preferences.h>
#include <WiFi.h>

#include <esp_wifi.h>
#include <lwip/inet.h>
#include <ping/ping_sock.h>

#include <math.h>
#include <stdint.h>

#include "motion_model.h"

namespace {

constexpr char kHostname[] = "Sabry";
constexpr size_t kSubcarriers = 64;
constexpr size_t kWindowFrames = 20;
constexpr uint32_t kPingIntervalMs = 50;

Preferences preferences;
esp_ping_handle_t pingSession = nullptr;
float amplitudeWindow[kWindowFrames][kSubcarriers] = {};
float rssiWindow[kWindowFrames] = {};
size_t windowPosition = 0;
uint32_t framesSeen = 0;
uint32_t csiSequence = 0;
uint32_t predictionSequence = 0;
String pendingSsid;
bool csiEnabled = false;
uint32_t lastReconnectAttempt = 0;

void printError(const char *operation, esp_err_t error) {
    if (error != ESP_OK) {
        Serial.printf("SABRY,ERROR,%s,%s\n", operation, esp_err_to_name(error));
    }
}

void startPingingGateway() {
    IPAddress gateway = WiFi.gatewayIP();
    ip_addr_t targetAddress = {};
    const String gatewayText = gateway.toString();
    if (!ipaddr_aton(gatewayText.c_str(), &targetAddress)) {
        Serial.printf("SABRY,ERROR,BAD_GATEWAY,%s\n", gatewayText.c_str());
        return;
    }

    esp_ping_config_t config = ESP_PING_DEFAULT_CONFIG();
    config.target_addr = targetAddress;
    config.count = ESP_PING_COUNT_INFINITE;
    config.interval_ms = kPingIntervalMs;
    esp_ping_callbacks_t callbacks = {};

    esp_err_t error = esp_ping_new_session(&config, &callbacks, &pingSession);
    if (error == ESP_OK) {
        error = esp_ping_start(pingSession);
    }
    printError("PING_START", error);
    if (error == ESP_OK) {
        Serial.printf("SABRY,PINGING_GATEWAY,%s,%u_MS\n", gatewayText.c_str(),
                      static_cast<unsigned>(kPingIntervalMs));
    }
}

void finishWindow() {
    float meanByFrame[kWindowFrames] = {};
    float feature0 = 0.0f;
    float feature1 = 0.0f;
    float feature2 = 0.0f;
    float feature3 = 0.0f;

    for (size_t frame = 0; frame < kWindowFrames; ++frame) {
        float frameSum = 0.0f;
        for (size_t subcarrier = 0; subcarrier < kSubcarriers; ++subcarrier) {
            frameSum += amplitudeWindow[frame][subcarrier];
        }
        meanByFrame[frame] = frameSum / static_cast<float>(kSubcarriers);
        feature2 += rssiWindow[frame];
    }

    float mean = 0.0f;
    for (float value : meanByFrame) {
        mean += value;
    }
    mean /= static_cast<float>(kWindowFrames);

    float frameVariance = 0.0f;
    float rssiMean = feature2 / static_cast<float>(kWindowFrames);
    float rssiVariance = 0.0f;
    for (size_t frame = 0; frame < kWindowFrames; ++frame) {
        const float frameDelta = meanByFrame[frame] - mean;
        const float rssiDelta = rssiWindow[frame] - rssiMean;
        frameVariance += frameDelta * frameDelta;
        rssiVariance += rssiDelta * rssiDelta;
        if (frame > 0) {
            feature3 += fabsf(meanByFrame[frame] - meanByFrame[frame - 1]);
        }
    }
    feature0 = sqrtf(frameVariance / static_cast<float>(kWindowFrames));
    feature2 = sqrtf(rssiVariance / static_cast<float>(kWindowFrames));
    feature3 /= static_cast<float>(kWindowFrames - 1);

    for (size_t subcarrier = 0; subcarrier < kSubcarriers; ++subcarrier) {
        float subcarrierMean = 0.0f;
        for (size_t frame = 0; frame < kWindowFrames; ++frame) {
            subcarrierMean += amplitudeWindow[frame][subcarrier];
        }
        subcarrierMean /= static_cast<float>(kWindowFrames);

        float variance = 0.0f;
        for (size_t frame = 0; frame < kWindowFrames; ++frame) {
            const float delta = amplitudeWindow[frame][subcarrier] - subcarrierMean;
            variance += delta * delta;
        }
        feature1 += sqrtf(variance / static_cast<float>(kWindowFrames));
    }
    feature1 /= static_cast<float>(kSubcarriers);

    const float features[4] = {feature0, feature1, feature2, feature3};
    const bool moving = sabry_predict_motion(features) != 0;
    Serial.printf("SABRY_PRED,%lu,%s,%.5f,%.5f,%.5f,%.5f\n",
                  static_cast<unsigned long>(++predictionSequence),
                  moving ? "MOVING" : "NO_MOTION",
                  feature0, feature1, feature2, feature3);
}

void onCsi(void *, wifi_csi_info_t *info) {
    if (info == nullptr || info->buf == nullptr || info->first_word_invalid ||
        info->len < static_cast<int>(kSubcarriers * 2)) {
        return;
    }

    const int8_t *iq = info->buf;
    windowPosition = framesSeen % kWindowFrames;
    const size_t frameIndex = windowPosition;
    for (size_t subcarrier = 0; subcarrier < kSubcarriers; ++subcarrier) {
        const float real = static_cast<float>(iq[subcarrier * 2]);
        const float imag = static_cast<float>(iq[subcarrier * 2 + 1]);
        amplitudeWindow[frameIndex][subcarrier] =
            floorf(sqrtf(real * real + imag * imag));
    }
    const int rssi = info->rx_ctrl.rssi;
    rssiWindow[frameIndex] = static_cast<float>(rssi);
    ++framesSeen;

    char line[512];
    int used = snprintf(line, sizeof(line), "SABRY_CSI,%lu,%lu,%d",
                        static_cast<unsigned long>(++csiSequence),
                        static_cast<unsigned long>(millis()), rssi);
    for (size_t subcarrier = 0; subcarrier < kSubcarriers && used > 0 &&
                                static_cast<size_t>(used) < sizeof(line);
         ++subcarrier) {
        used += snprintf(line + used, sizeof(line) - static_cast<size_t>(used),
                         ",%u",
                         static_cast<unsigned>(amplitudeWindow[frameIndex][subcarrier]));
    }
    if (used > 0 && static_cast<size_t>(used) < sizeof(line) - 1) {
        line[used++] = '\n';
        Serial.write(reinterpret_cast<const uint8_t *>(line),
                     static_cast<size_t>(used));
    }

    if (framesSeen >= kWindowFrames &&
        (framesSeen - kWindowFrames) % 10 == 0) {
        finishWindow();
    }
}

void startCsi() {
    WiFi.setHostname(kHostname);
    WiFi.setSleep(false);

    wifi_csi_config_t config = {};
    config.lltf_en = true;
    config.htltf_en = true;
    config.stbc_htltf2_en = true;
    config.ltf_merge_en = true;
    config.channel_filter_en = false;
    config.manu_scale = false;
    config.shift = 0;

    esp_err_t error = esp_wifi_set_csi_rx_cb(onCsi, nullptr);
    if (error == ESP_OK) {
        error = esp_wifi_set_csi_config(&config);
    }
    if (error == ESP_OK) {
        error = esp_wifi_set_csi(true);
    }
    printError("CSI_START", error);
    if (error == ESP_OK) {
        csiEnabled = true;
        Serial.printf("SABRY,READY,%s,%s,CHANNEL,%u\n", kHostname,
                      WiFi.localIP().toString().c_str(),
                      static_cast<unsigned>(WiFi.channel()));
        startPingingGateway();
    }
}

void connectToWifi(const String &ssid, const String &password) {
    if (ssid.isEmpty()) {
        Serial.println("SABRY,ERROR,SSID_EMPTY");
        return;
    }
    preferences.begin("sabry", false);
    preferences.putString("ssid", ssid);
    preferences.putString("password", password);
    preferences.end();

    WiFi.mode(WIFI_STA);
    WiFi.setHostname(kHostname);
    WiFi.begin(ssid.c_str(), password.c_str());
    Serial.printf("SABRY,CONNECTING,%s\n", ssid.c_str());

    const uint32_t started = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - started < 30000) {
        delay(250);
    }
    if (WiFi.status() != WL_CONNECTED) {
        Serial.println("SABRY,ERROR,WIFI_CONNECTION_TIMEOUT");
        return;
    }
    startCsi();
}

bool readSerialLine(String &line) {
    static String buffer;
    while (Serial.available()) {
        const char ch = static_cast<char>(Serial.read());
        if (ch == '\n') {
            line = buffer;
            buffer = "";
            line.trim();
            return true;
        }
        if (ch != '\r' && buffer.length() < 256) {
            buffer += ch;
        }
    }
    return false;
}

void waitForCredentials() {
    String password;
    String line;
    bool haveSsid = false;
    bool havePassword = false;
    uint32_t lastPrompt = 0;
    Serial.println("SABRY,CONFIG_REQUIRED");

    while (!haveSsid || !havePassword) {
        if (millis() - lastPrompt >= 3000) {
            Serial.println("SABRY,CONFIG_REQUIRED");
            lastPrompt = millis();
        }
        if (readSerialLine(line)) {
            if (line.startsWith("SSID:")) {
                pendingSsid = line.substring(5);
                haveSsid = !pendingSsid.isEmpty();
                Serial.println(haveSsid ? "SABRY,SSID_RECEIVED" : "SABRY,ERROR,SSID_EMPTY");
            } else if (line.startsWith("PASS:")) {
                password = line.substring(5);
                havePassword = true;
                Serial.println("SABRY,PASSWORD_RECEIVED");
            }
        }
        delay(10);
    }
    connectToWifi(pendingSsid, password);
    password = "";
}

}  // namespace

void setup() {
    Serial.begin(115200);
    const uint32_t serialWait = millis();
    while (!Serial && millis() - serialWait < 3000) {
        delay(10);
    }
    Serial.println("\nSABRY,BOOT");

    preferences.begin("sabry", true);
    const String ssid = preferences.getString("ssid", "");
    const String password = preferences.getString("password", "");
    preferences.end();

    if (ssid.isEmpty()) {
        waitForCredentials();
    } else {
        connectToWifi(ssid, password);
    }
}

void loop() {
    if (WiFi.status() != WL_CONNECTED) {
        csiEnabled = false;
        if (millis() - lastReconnectAttempt >= 5000) {
            WiFi.reconnect();
            lastReconnectAttempt = millis();
        }
        delay(1000);
        return;
    }
    if (!csiEnabled) {
        startCsi();
    }
    delay(1000);
}
