"""Provision Wi-Fi credentials locally and monitor the Sabry ESP32-S3."""

import argparse
import getpass
import time

import serial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", help="ESP32-S3 serial port, for example COM3")
    parser.add_argument("--baud", type=int, default=115200)
    args = parser.parse_args()

    connection = serial.Serial()
    connection.port = args.port
    connection.baudrate = args.baud
    connection.timeout = 0.2
    connection.dtr = False
    connection.rts = False
    connection.open()
    print(f"Listening to Sabry on {args.port}. Wi-Fi credentials are requested only if needed.")
    configured = False
    try:
        while True:
            line = connection.readline()
            if not line:
                continue
            text = line.decode("utf-8", errors="replace").strip()
            print(text, flush=True)
            if text == "SABRY,CONFIG_REQUIRED" and not configured:
                ssid = input("Router 2.4 GHz Wi-Fi SSID: ")
                password = getpass.getpass("Wi-Fi password: ")
                if "\n" in ssid or "\n" in password or "\r" in ssid or "\r" in password:
                    raise ValueError("Wi-Fi credentials cannot contain newline characters.")
                connection.write(f"SSID:{ssid}\n".encode("utf-8"))
                time.sleep(0.1)
                connection.write(f"PASS:{password}\n".encode("utf-8"))
                configured = True
                password = ""
    except KeyboardInterrupt:
        print("\nSerial monitor stopped.")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
