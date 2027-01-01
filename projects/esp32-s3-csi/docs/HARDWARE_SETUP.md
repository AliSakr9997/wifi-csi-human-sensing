# Hardware Setup — ESP32-S3

## Supported target

- ESP32-S3 development board with Wi-Fi CSI support
- 2.4 GHz Wi-Fi network in station mode
- Native USB Serial/JTAG is used by the ESP-IDF target for its console

The ESP-IDF project is in `firmware/esp32s3_idf_node/`. The original Arduino sketches remain in `firmware/SGPCard_CSI_Node/` and `firmware/SGPCard_CSI_Turbo/`.

## Network behavior

1. The PC collector sends discovery and CSI stimulus datagrams to the node on UDP port `5566`.
2. The node captures L-LTF CSI from received Wi-Fi frames.
3. The node streams CSI frames back to the PC using the source address and port of the latest collector datagram.

Keep the PC and node on the same 2.4 GHz subnet. Guest-network isolation, client isolation, or firewall rules can block discovery or CSI replies.

## Configure router credentials

Open the ESP-IDF project in an ESP-IDF shell and run `idf.py menuconfig`. Under **WiFi CSI Node Configuration**, set station mode, the local router SSID, and its password. These values are stored in the generated `sdkconfig`, which is ignored by Git.

Build with:

```powershell
cd firmware/esp32s3_idf_node
idf.py set-target esp32s3
idf.py build
```

## Connect and identify the board

Connect the board using its native USB port when available. On Windows, list present serial ports with:

```powershell
Get-PnpDevice -Class Ports -PresentOnly | Select-Object FriendlyName, InstanceId
[System.IO.Ports.SerialPort]::GetPortNames()
```

The serial log reports the assigned address after a successful station connection. Use that address with `pc/sgpcard.py --node <address>` if automatic discovery does not find the node.

## Generic development-board differences

The generic ESP32-S3 target does not include the SGP Card Mini microphone, RGB LED, buzzer, or sensor-rail control. Acoustic values therefore remain zero on that board.
