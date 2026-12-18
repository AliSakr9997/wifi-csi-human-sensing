# Sabry ESP32-S3 router CSI motion detector

Sabry is an ESP32-S3 station that joins a 2.4 GHz router, captures CSI from
received Wi-Fi packets, and classifies one-second windows as `MOVING` or
`NO_MOTION`. The router does not need firmware or settings changes. It must
allow a Wi-Fi client to join; the ESP32 sends an ICMP ping to the local gateway
every 50 ms to create repeatable downlink packets for CSI capture.

## Dataset and model

Training uses only the public
[ESP32-S3 Wi-Fi CSI presence dataset](https://github.com/AndrewDemsDS/esp32-wifi-csi-presence).
Its receiver is an ESP32-S3 and its laptop hotspot acts as the access point.
The model maps `MOVING` to motion and both `EMPTY` and `STILL` to no motion.
The official unseen sessions and empty-room recordings are held out for
evaluation; `s18_still_behind.csv` is excluded because its README says its
label column is not ground truth.

The small balanced random forest is exported as a C header for on-device
inference. It uses the same four summary features and 20-frame, 50%-overlap
windows as the public data. Model scores on the public recordings do not
establish router-independent accuracy; the test sessions used one person and a
limited number of rooms and access points.

With the checked-in model settings, the held-out public recordings produced
about 95% accuracy, 96% motion recall, and 95% no-motion recall. These
measurements are for the public dataset's laptop-hotspot link, not for arbitrary
routers.

## Train and evaluate

From the repository root in PowerShell:

```powershell
git clone --depth 1 https://github.com/AndrewDemsDS/esp32-wifi-csi-presence.git data/external/esp32-wifi-csi-presence
python tools/train_sabry_motion.py
python tools/test_sabry_motion.py
```

The generated inference header is `firmware/sabry/include/motion_model.h`.
Evaluation metrics go to the ignored `outputs/sabry_motion/evaluation.json`.
Do not put private router credentials into source control.

## Build, flash, provision, and view live CSI

Install PlatformIO Core if it is not already installed, then run:

```powershell
python -m pip install platformio
python -m platformio run -d firmware/sabry
python -m platformio run -d firmware/sabry -t upload --upload-port COM4
python tools/sabry_console.py COM4
```

The console asks for the router SSID and password locally if Sabry has not
been provisioned yet; the firmware stores them in NVS. Choose a 2.4 GHz
network. The hostname is `Sabry`. Serial output reports connection status and
one motion prediction per completed window, plus one amplitude vector per
received CSI packet. Some upload procedures erase NVS, so be prepared to
provision Wi-Fi credentials again after reflashing.

The local website can read Sabry's serial CSI directly:

```powershell
$env:SABRY_SERIAL_PORT = "COM4"
python tools/csi_dashboard.py
```

Open `http://localhost:8080`. Close the serial provisioning console before
starting the dashboard because Windows permits only one process to own the
COM port. The live chart is a time-frequency waterfall of the 64 CSI
amplitudes. Labeled captures from this path are written as `host_time`, packet
sequence, RSSI, channel, and per-subcarrier amplitude columns.

This firmware does not configure the router, use the router's Ethernet
management interface, or transmit personal data off the device. It sends
periodic pings to the local gateway and prints derived CSI motion features and
predictions over USB serial.
