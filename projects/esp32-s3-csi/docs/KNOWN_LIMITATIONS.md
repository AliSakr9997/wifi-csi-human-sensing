# Known Limitations & Honest Scope

## Physics & Sensing Limitations (Single ESP32-S3)
- **No true `(x, y)` coordinates with 1 sensor:** A single ESP32-S3 with one antenna cannot determine bearing or exact 2D/3D room coordinates. The displayed distance (`m`) in single-node mode is a **pseudo-range heuristic** derived from CSI disturbance magnitude and RSSI. True trilateration requires **≥ 3 placed nodes**.
- **No full-body pose from Wi-Fi CSI:** The 3D anatomy model (`skeleton.glb` / `skin.glb`) visualizes estimated presence, motion ripples, and breathing pulse. It does **not** reconstruct real limb positions from CSI. (True skeletal pose in the UI only occurs when optional webcam MediaPipe fusion is enabled.)
- **Stationary presence is sensitive to environment & baseline drift:** Detecting a completely still person via breathing alone depends heavily on line-of-sight placement, packet rate, multipath, and interference from other 2.4 GHz devices. It must be physically validated in your room — do not assume reliable stationary detection without testing.
- **Router background traffic:** In Station mode on a shared 2.4 GHz router, other Wi-Fi devices on the same channel may affect packet rate and baseline noise. The firmware does not filter by MAC in STA mode so all router packets arriving at the ESP32-S3 contribute CSI (including your PC's pings).

## Software & Hardware Differences
- **No acoustic sensing on generic ESP32-S3-N16R8:** The original SGP Card Mini includes an ICS-43434 I2S microphone. The ESP-IDF port sends `0` for all acoustic fields, so the Acoustic bars in the UI stay flat.
- **No Wi-Fi scan anchor frames (`"SA"`):** Only `simnode.py` emits synthetic `"SA"` frames for the "WiFi Networks · anchors" panel. Real ESP32 firmware in this repo does not send `"SA"` frames.
- **No `torch` / neural model included:** The optional `pc/ai/model.pt` weights are not in the repository and `torch` is not installed in `pc\.venv`. The app runs in **RULES mode** out of the box.
- **2.4 GHz only:** ESP32-S3 does not support 5 GHz Wi-Fi.
- **Native USB Serial/JTAG:** No COM port was detected during initial setup; flashing and real hardware sensing experiments remain pending physical connection and explicit user approval.
- **No built-in recording/playback in `sgpcard.py`:** `pc/ai/record.py` records CSI windows for neural model training, but the main web UI does not yet have a record/playback button.
