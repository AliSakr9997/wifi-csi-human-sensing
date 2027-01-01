# Test Results

> This file preserves observations from earlier local simulator and firmware-build runs. The current repository-cleanup work did not rerun those checks, so treat the values below as historical.

## Simulator pipeline

Earlier runs exercised `simnode.py` → `sgpcard.py` → WebSocket → browser dashboard.

| Check | Historical observation |
|---|---|
| HTTP dashboard and local assets | Returned successfully in the recorded run |
| WebSocket state stream | Delivered live JSON state |
| Simulator node | Reached online and calibrated state |
| Synthetic breathing signal | Detected in the simulator stream |
| Rules classifier | Changed labels across simulated activity |

The simulator uses synthetic data. These results do not measure real-room sensing or ESP32 packet timing.

## Firmware build

An earlier ESP-IDF 6.x build for `esp32s3` completed successfully. Generated binaries, maps, and build directories are excluded from Git; reproduce the build with the commands in `BUILD_AND_RUN.md`.

## Hardware

No repeatable hardware performance claim is made here. Board, firmware configuration, router, placement, and RF conditions affect packet timing and sensing quality. Record test results without publishing private router credentials or device addresses.
