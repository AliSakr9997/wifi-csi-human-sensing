# Architecture — ESP32-S3 Wi-Fi CSI Human Sensing

## Overview

The system splits sensing into two cleanly separated parts:

```
┌─────────────────────────────────┐       UDP :5566        ┌──────────────────────────────────────┐
│  ESP32-S3-N16R8 Sensor Node     │ ─────────────────────▶ │  PC Command Program (pc/sgpcard.py)  │
│  • 2.4 GHz Wi-Fi (STA or AP)    │  "SG" hdr + 64×(I,Q)   │  • UDP ping generator ("SC"+txPwr)   │
│  • esp_wifi_set_csi (L-LTF)     │ ◀───────────────────── │  • Auto-discovery ("SD" → "SGH")     │
│  • Zero heavy DSP on device     │       UDP :5566        │  • Hampel clean + baseline calib.    │
└─────────────────────────────────┘                        │  • Motion / presence / breathing DSP │
                                                           │  • Activity AI (rules or CSINet)     │
                                                           │  • HTTP :8799 + WebSocket :8800      │
                                                           └──────────────────┬───────────────────┘
                                                                              │ JSON @ ~20 Hz
                                                                              ▼
                                                           ┌──────────────────────────────────────┐
                                                           │  Browser 3D UI (pc/web/index.html)   │
                                                           │  • Three.js room + 3D human anatomy  │
                                                           │  • Presence / motion / vitals panels │
                                                           │  • Scrolling micro-Doppler spectrum  │
                                                           │  • Optional webcam pose fusion       │
                                                           └──────────────────────────────────────┘
```

## Components

### 1. Firmware (`firmware/`)
- **Original (preserved untouched):**
  - `firmware/SGPCard_CSI_Node/SGPCard_CSI_Node.ino` — Arduino sketch for the SGP Card Mini (supports AP mode or `STATION_MODE 1` on a router). Expects ICS-43434 I2S mic (`WS=2, SD=3, SCK=4`), WS2812 RGB (`GPIO 5`), buzzer (`GPIO 1`), and sensor rail (`GPIO 6`).
  - `firmware/SGPCard_CSI_Turbo/SGPCard_CSI_Turbo.ino` — Arduino single-device AP-only high-rate sketch with a 512-frame lock-free ring buffer.
- **ESP-IDF 6.1 Port (added for ESP32-S3-N16R8):**
  - `firmware/esp32s3_idf_node/` — Native ESP-IDF 6.1 project speaking the exact same UDP wire protocol.
  - Configured for **16 MB Flash (QIO 80 MHz)**, **8 MB Octal PSRAM**, and **Native USB Serial/JTAG** console.
  - Defaults to **Station mode** (`CONFIG_CSI_STATION_MODE=y`) to join an existing 2.4 GHz Wi-Fi router, with **automatic SoftAP fallback** (`SGP_S3_xxxx` on channel 6) if router connection fails.
  - Removes dependencies on SGP Card Mini peripherals (I2S mic, buzzer, NeoPixel, sensor rail CE). Acoustic header fields are sent as `0`.

### 2. Wire Protocol (UDP port `5566`)
| Direction | Magic | Format | Purpose |
|---|---|---|---|
| PC → Node | `"SD"` | 2 bytes | Discovery probe (sweeps `/24`, `192.168.4.1`, `127.0.0.1`, broadcast) |
| Node → PC | `"SGH"` | `'S','G','H', ver(1), nameLen(1), name[nameLen], mac[6]` | Discovery reply |
| PC → Node | `"SC"` | `'S','C', txPower(1)` | Ping that elicits CSI capture and registers PC as stream target |
| Node → PC | `"SG"` | 26-byte little-endian header + `int8[csi_len]` | Raw L-LTF CSI frame (up to 64 subcarriers × I/Q = 128 bytes) |
| Node → PC | `"SA"` | `'S','A', count(1), entries...` | Optional Wi-Fi scan frame (sent by `simnode.py`; not sent by ESP32 firmware) |

#### `"SG"` 26-Byte Header Layout
| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 2 | char | Magic `'S'`, `'G'` |
| 2 | 1 | uint8 | Protocol version (`1`) |
| 3 | 1 | uint8 | Flags (`bit 0 = first_word_invalid`) |
| 4 | 4 | uint32 | Sequence number |
| 8 | 4 | uint32 | Device timestamp (`t_ms`) |
| 12 | 1 | int8 | RSSI (dBm) |
| 13 | 1 | int8 | Noise floor (dBm) |
| 14 | 1 | uint8 | Wi-Fi channel |
| 15 | 1 | uint8 | `mic_ok` (`0` on generic ESP32-S3-N16R8) |
| 16–23 | 8 | uint16×4 | `mic_rms`, `mic_low`, `mic_mid`, `mic_high` (`0` on generic board) |
| 24 | 2 | uint16 | `csi_len` (bytes of I/Q payload, typically `128`) |
| 26.. | `csi_len` | int8[] | Interleaved `I, Q` samples (64 legacy L-LTF subcarriers) |

### 3. PC Processing Pipeline (`pc/sgpcard.py`)
1. **Amplitude extraction**: $\sqrt{I^2 + Q^2}$ per subcarrier; zeros first 2 subcarriers if `first_word_invalid`.
2. **Active subcarrier selection**: selects subcarriers with mean energy > 15% of max once window > 40 frames.
3. **Hampel outlier cleaning**: replaces values > `5 × 1.4826 × MAD` from column median with column median.
4. **Ambient baseline self-calibration**: locks per-subcarrier median (`mu`) and MAD-based `sd` after `BASELINE_S = 6.0` s (> 60 frames).
5. **Motion energy**: frame-to-frame absolute difference over recent 24 frames normalized by mean amplitude, z-scored against an adaptive quiet-channel noise model (`raw < mot_mu + 1.5 * sigma`).
6. **Presence score**: mean z-scored deviation from `mu`, passed through a logistic function controlled by `presenceBias`.
7. **Breathing rate**: resamples up to 24 subcarriers to a uniform time grid, runs Hanning-windowed `rfft`, picks strongest peak in `0.1–0.6 Hz` (6–36 BPM).
8. **Activity AI (`pc/ai/engine.py`)**:
   - **Rules mode** (default, no PyTorch needed): classifies `empty`, `still`, `walking`, `fast`, `fall` from smoothed `presence`, `motion`, and a burst-to-still fall heuristic.
   - **Neural mode** (optional): loads `pc/ai/model.pt` (`CSINet` 1D CNN + bidirectional GRU) when `torch` is installed and trained on recorded CSI data.
9. **Position estimation**:
   - **Single node**: **pseudo-range heuristic** from CSI disturbance magnitude + RSSI. **Not true metric `(x, y)` localization.**
   - **2-Meter Mode (`losMode`)**: places the person along the `+x` line between node and PC.
   - **Multi-node (≥ 3 nodes)**: linearized least-squares trilateration from node positions.

### 4. Web & 3D Visualization (`pc/web/index.html`)
- Self-contained offline **Three.js** scene (`three.min.js`, `GLTFLoader.js`, `DRACOLoader.js`).
- Local 3D anatomy models (`models/skeleton.glb`, `models/skin.glb`) derived from BodyParts3D / Z-Anatomy (CC BY-SA 4.0), with procedural fallback models (`xray`, `mannequin`, `marker`).
- Served via Python `http.server` on `http://127.0.0.1:8799/index.html` and live JSON state over WebSocket on `ws://127.0.0.1:8800`.
