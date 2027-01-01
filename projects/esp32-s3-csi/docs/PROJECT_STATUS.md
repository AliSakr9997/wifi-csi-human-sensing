# Project Status

This repository contains a PC-side Wi-Fi CSI sensing application, a simulator, two Arduino sketches, and a native ESP-IDF ESP32-S3 implementation.

## Repository contents

- `pc/sgpcard.py` receives CSI over UDP, processes the stream, and serves the dashboard.
- `pc/simnode.py` provides synthetic CSI data for development without hardware.
- `pc/web/` contains the offline-capable Three.js dashboard and local model assets.
- `firmware/` contains Arduino and ESP-IDF firmware sources.
- `docs/` contains setup, architecture, limitation, and validation notes.

## Runtime behavior

The PC analysis pipeline uses a 40 Hz resampling grid. This does not guarantee that the ESP radio or UDP packets arrive at perfectly uniform 25 ms intervals; raw timing is reported separately.

Rules-based activity classification is available without a trained model. Neural inference requires local optional dependencies and model weights, which are not included.

## Validation notes

`TEST_RESULTS.md` records earlier simulator and firmware-build observations. Those observations are historical and are not a release guarantee for every device, router, or software environment. No router credentials, local IP addresses, or generated build products belong in this repository.
