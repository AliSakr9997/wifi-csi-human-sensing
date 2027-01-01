# Build and Run

## PC application and simulator

Use Python 3.10 or newer. From the repository root:

```powershell
cd pc
py -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
```

Start the simulator in one terminal:

```powershell
cd pc
.venv/Scripts/python.exe simnode.py
```

Start the collector and dashboard in a second terminal:

```powershell
cd pc
.venv/Scripts/python.exe sgpcard.py --node 127.0.0.1
```

Open `http://127.0.0.1:8799/index.html`. The WebSocket endpoint is `ws://127.0.0.1:8800`.
The simulator does not answer discovery probes, so pass `--node 127.0.0.1` when using it.

On macOS or Linux, create the virtual environment with `python3 -m venv .venv` and use `.venv/bin/python` in place of the Windows executable path.

Optional neural classifier dependencies are listed in `pc/requirements-ai.txt`. Rules mode works without those packages or a trained model.

## ESP-IDF firmware

Use an ESP-IDF 6.x PowerShell or shell environment. Configure the router locally with `idf.py menuconfig`; the generated `sdkconfig` is intentionally ignored by Git.

```powershell
cd firmware/esp32s3_idf_node
idf.py set-target esp32s3
idf.py menuconfig
idf.py build
```

Build output is written under `firmware/esp32s3_idf_node/build/` and is ignored by Git.

## Real hardware

Join the PC and ESP32-S3 to the same non-isolated 2.4 GHz network. Start the PC collector with automatic discovery:

```powershell
cd pc
.venv/Scripts/python.exe sgpcard.py
```

If discovery is unavailable, use the current device IP explicitly:

```powershell
.venv/Scripts/python.exe sgpcard.py --node 192.168.1.20
```

Replace the example address with the ESP32-S3 address shown by your router or serial monitor. Do not commit router credentials, device IPs, or local `sdkconfig` files.

## Room calibration

With the room empty and the devices in their fixed positions, select **Recalibrate** and leave the area still for at least 10 seconds. A locked baseline indicates calibration completed; verify the room was empty during capture.
