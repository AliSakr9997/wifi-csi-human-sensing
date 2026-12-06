import serial, time, subprocess, sys, os
import esptool

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM3"
PROJ = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "firmware",
        "esp-csi",
        "examples",
        "get-started",
        "csi_recv_router",
    )
)

print(f">>> Target port: {PORT}", flush=True)
print(">>> HOLD the BOOT button on the ESP32 board down and KEEP it held.", flush=True)
print(">>> Entering download mode (retry loop, up to ~40s)...", flush=True)

esp = None
for i in range(40):
    try:
        ser = serial.Serial()
        ser.port = PORT
        ser.baudrate = 115200
        ser.timeout = 0.15
        ser.dtr = False
        ser.rts = False
        ser.open()
        time.sleep(0.08)
        ser.rts = True
        time.sleep(0.12)
        ser.rts = False
        time.sleep(0.12)
        rom = esptool.ESP32ROM(port=ser, baud=115200)
        try:
            rom.connect(mode="no-reset", attempts=1, warnings=False)
            esp = rom
            print(f"[{i}] SYNC OK -> download mode", flush=True)
            break
        except Exception as ex:
            try:
                rom._port.close()
            except Exception:
                pass
            print(f"[{i}] no sync ({str(ex)[:45]})", flush=True)
    except Exception as ex:
        print(f"[{i}] port err {ex}", flush=True)
    time.sleep(0.5)

if esp is None:
    print("NEVER ENTERED DOWNLOAD MODE - is BOOT being held down?", flush=True)
    sys.exit(2)

try:
    esp._port.close()
except Exception:
    pass
time.sleep(0.2)

print(">>> Download mode confirmed. Flashing csi_recv_router (you can release BOOT)...", flush=True)
args = [
    sys.executable, "-m", "esptool",
    "--chip", "esp32", "-p", PORT,
    "--before", "no-reset", "--after", "hard-reset",
    "-b", "460800",
    "write-flash", "--flash-mode", "dio", "--flash-freq", "40m", "--flash-size", "2MB",
    "0x1000", os.path.join(PROJ, "build", "bootloader", "bootloader.bin"),
    "0x8000", os.path.join(PROJ, "build", "partition_table", "partition-table.bin"),
    "0x10000", os.path.join(PROJ, "build", "csi_recv_router.bin"),
]
sys.exit(subprocess.run(args).returncode)
