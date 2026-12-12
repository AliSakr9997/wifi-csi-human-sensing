# Hardware Board Inventory - Wi-Fi CSI Project

**Owner:** Embedded & CSI Engineer
**Last updated:** 2026-12-12
**Status:** Ahmed Board and Ali Board are the only boards in the current inventory.

## Current boards

| Board | Chip / module | Identity | USB / host | Firmware role | CSI usable? |
|---|---|---|---|---|---|
| **Ali Board** | ESP32-D0WD-V3, WROOM-32 class | MAC `ec:64:c9:7b:0b:a0` | CP2102, COM port can vary | Optional ESP-NOW transmitter on 2.4 GHz Channel 11 | Yes |
| **Ahmed Board** | ESP32-D0WD-V3, WROOM-32 class | MAC `68:fe:71:0c:5e:00` | CP2102, COM4 | Router-connected CSI receiver; ping traffic, UDP, and cloud ingestion | Yes |

## Ali Board

- Silicon: ESP32-D0WD-V3, revision v3.1.
- Flash: 4 MB.
- Crystal: 40 MHz.
- Firmware: `csi_send` for isolated ESP-NOW experiments.
- Transmits CSI sounding frames from a locally administered STA MAC.
- Flashing requires manual BOOT mode on the original Ali hardware.

## Ahmed Board

- This is the current router-linked CSI receiver.
- Chip: ESP32-D0WD-V3, revision v3.1.
- Flash: 4 MB.
- Crystal: 40 MHz.
- Flash voltage: 3.3 V.
- MAC: `68:fe:71:0c:5e:00`.
- Wi-Fi/BT features and dual-core ESP32 radio confirmed by esptool.
- Host serial port used during verification: COM4.
- Module class: WROOM-32 class / NodeMCU-32S-compatible ESP32 layout.
- Firmware: `firmware/esp-csi/examples/get-started/csi_recv_router`.
- Connects to the target 2.4 GHz Wi-Fi network and receives CSI frames from the router.
- Sends CSI to configured UDP and cloud destinations.
- It should be configured per the target router SSID, password, channel, and host IP.
