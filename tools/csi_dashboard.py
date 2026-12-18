import http.server
import socket
import socketserver
import threading
import json
import time
import os
import sys
import glob
import csv
import numpy as np
import pandas as pd
import serial

HTTP_PORT = 8080
UDP_PORT = 9000
SABRY_SERIAL_PORT = os.environ.get("SABRY_SERIAL_PORT", "COM4")
SABRY_SERIAL_BAUD = 115200
SABRY_ROUTER_GATEWAY = os.environ.get("SABRY_ROUTER_GATEWAY", "192.168.2.1")
DATA_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data"))
os.makedirs(DATA_DIR, exist_ok=True)

HDR = ["host_time", "seq", "mac", "rssi", "rate", "sig_mode", "mcs", "cwb",
       "smoothing", "not_sounding", "aggregation", "stbc", "fec_coding", "sgi",
       "noise_floor", "ampdu_cnt", "channel", "secondary_channel", "local_timestamp",
       "ant", "sig_len", "rx_format", "len", "first_word", "n_sub", "data"]

# Global State
state = {
    "latest_subcarriers": [],
    "latest_rssi": -99,
    "latest_seq": 0,
    "last_packet_time": 0,
    "packet_counter": 0,
    "current_rate": 0.0,
    "is_recording": False,
    "record_label": "",
    "record_file": "",
    "record_start_time": 0,
    "record_duration": 60,
    "record_packets": 0,
    "last_analysis": None,
    "record_source_kind": None,
    "source_kind": None,
    "source_label": "Waiting for Sabry",
    "serial_status": "waiting",
    "latest_prediction": "",
    "link_channel": 11,
    "link_ip": ""
}

state_lock = threading.Lock()
record_file_handle = None
record_writer = None


def parse_sabry_csi_line(line):
    fields = line.strip().split(",")
    if len(fields) != 4 + 64 or fields[0] != "SABRY_CSI":
        return None
    try:
        sequence, uptime_ms, rssi = (int(value) for value in fields[1:4])
        amplitudes = [int(value) for value in fields[4:]]
    except ValueError:
        return None
    if sequence < 0 or uptime_ms < 0 or len(amplitudes) != 64:
        return None
    return {
        "sequence": sequence,
        "uptime_ms": uptime_ms,
        "rssi": rssi,
        "amplitudes": amplitudes,
    }


def sabry_serial_worker():
    global record_writer
    while True:
        try:
            device = serial.Serial()
            device.port = SABRY_SERIAL_PORT
            device.baudrate = SABRY_SERIAL_BAUD
            device.timeout = 0.25
            device.write_timeout = 1
            device.dtr = False
            device.rts = False
            device.open()
            try:
                with state_lock:
                    state["serial_status"] = "connected"
                    state["source_label"] = f"Router → Sabry CSI ({SABRY_SERIAL_PORT})"
                print(f"[Sabry] Reading CSI from {SABRY_SERIAL_PORT}...")
                rate_started = time.time()
                rate_packets = 0

                while True:
                    line = device.readline().decode("ascii", errors="ignore").strip()
                    now = time.time()
                    if line.startswith("SABRY,READY,"):
                        parts = line.split(",")
                        with state_lock:
                            if len(parts) >= 6:
                                state["link_ip"] = parts[3]
                                if parts[4] == "CHANNEL":
                                    state["link_channel"] = int(parts[5])
                        continue
                    if line.startswith("SABRY_PRED,"):
                        parts = line.split(",")
                        if len(parts) >= 3:
                            with state_lock:
                                state["latest_prediction"] = parts[2]
                        continue
                    sample = parse_sabry_csi_line(line)
                    if sample is None:
                        continue

                    rate_packets += 1
                    with state_lock:
                        if now - rate_started >= 1.0:
                            state["current_rate"] = round(
                                rate_packets / (now - rate_started), 1
                            )
                            rate_packets = 0
                            rate_started = now
                        state["latest_subcarriers"] = sample["amplitudes"]
                        state["latest_rssi"] = sample["rssi"]
                        state["latest_seq"] = sample["sequence"]
                        state["last_packet_time"] = now
                        state["packet_counter"] += 1
                        state["source_kind"] = "sabry_serial"
                        state["source_label"] = (
                            f"Router → Sabry CSI ({SABRY_SERIAL_PORT})"
                        )

                        if (
                            state["is_recording"]
                            and state["record_source_kind"] == "sabry_serial"
                            and record_writer
                        ):
                            row = [
                                f"{now:.6f}",
                                sample["sequence"],
                                sample["rssi"],
                                state["link_channel"] or "",
                            ] + sample["amplitudes"]
                            record_writer.writerow(row)
                            record_file_handle.flush()
                            state["record_packets"] += 1
            finally:
                device.close()
        except (serial.SerialException, OSError, ValueError) as error:
            with state_lock:
                state["serial_status"] = f"unavailable: {error}"
            time.sleep(2)

def parse_csi_line(line):
    line = line.strip()
    if not line.startswith("CSI_DATA,"):
        return None
    bi = line.find(',"[')
    if bi < 0:
        return None
    meta = line[len("CSI_DATA,"):bi].split(",")
    arr = line[bi + 2:].strip()
    if arr.startswith("[") and arr.endswith("]"):
        arr = arr[1:-1]
    vals = arr.split(",") if arr else []
    if len(meta) < 23:
        return None
    return meta, vals

def heartbeat_worker():
    while True:
        try:
            local_ips = set()
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if not ip.startswith("127."):
                    local_ips.add(ip)
            for ip in local_ips:
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((ip, 0))
                    parts = ip.split(".")
                    bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
                    s.sendto(b"CSI_STUDIO_DISCOVER", (bcast, 9001))
                    s.sendto(b"CSI_STUDIO_DISCOVER", ("255.255.255.255", 9001))
                    s.close()
                except Exception:
                    pass
            # Fallback broadcast using default routing table
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.sendto(b"PING", ("192.168.2.255", UDP_PORT))
            s.sendto(b"CSI_STUDIO_DISCOVER", ("192.168.2.255", 9001))
            s.close()
        except Exception:
            pass
        time.sleep(1.5)

def udp_worker():
    global record_file_handle
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", UDP_PORT))
    sock.settimeout(0.2)
    print(f"[UDP Worker] Listening on 0.0.0.0:{UDP_PORT}...")

    buf = ""
    rate_timer = time.time()
    packet_window = 0

    while True:
        try:
            data, _ = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except Exception:
            time.sleep(0.1)
            continue

        chunk = data.decode("latin-1", "ignore")
        buf += chunk
        now = time.time()

        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            parsed = parse_csi_line(line)
            if not parsed:
                continue

            meta, vals = parsed
            seq = int(meta[0]) if meta[0].isdigit() else 0
            rssi = int(meta[2]) if len(meta) > 2 and (meta[2].isdigit() or meta[2].startswith("-")) else -99

            # Extract subcarrier amplitudes for live UI
            amps = []
            if vals:
                try:
                    clean_vals = [int(x.strip(' "[]')) for x in vals if x.strip(' "[]')]
                    for i in range(0, len(clean_vals) - 1, 2):
                        im, re = clean_vals[i], clean_vals[i+1]
                        amps.append(round((im*im + re*re) ** 0.5, 1))
                except Exception:
                    pass

            packet_window += 1
            if now - rate_timer >= 1.0:
                with state_lock:
                    state["current_rate"] = round(packet_window / (now - rate_timer), 1)
                packet_window = 0
                rate_timer = now

            with state_lock:
                state["latest_subcarriers"] = amps
                state["latest_rssi"] = rssi
                state["latest_seq"] = seq
                state["last_packet_time"] = now
                state["packet_counter"] += 1
                state["source_kind"] = "udp"
                state["source_label"] = "Legacy receiver UDP stream"

                # Recording logic
                if state["is_recording"]:
                    elapsed = now - state["record_start_time"]
                    if state["record_duration"] > 0 and elapsed >= state["record_duration"]:
                        stop_recording_internal()
                    elif state["record_source_kind"] == "udp":
                        if record_file_handle and record_writer:
                            pkt_time = time.time()
                            row = [f"{pkt_time:.6f}"] + meta[:23] + [str(len(vals)), ";".join(vals)]
                            record_writer.writerow(row)
                            record_file_handle.flush()
                            state["record_packets"] += 1

def stop_recording_internal():
    global record_file_handle, record_writer
    if not state["is_recording"]:
        return
    state["is_recording"] = False
    if record_file_handle:
        try:
            record_file_handle.close()
        except Exception:
            pass
        record_file_handle = None
        record_writer = None

    saved_path = state["record_file"]
    threading.Thread(target=run_analysis_file, args=(saved_path,)).start()


def recording_file_path(label, timestamp=None):
    timestamp = timestamp or time.strftime("%Y%m%d_%H%M%S")
    base_name = f"{label}_{timestamp}"
    name = base_name
    suffix = 1
    path = os.path.join(DATA_DIR, f"{name}.csv")
    while os.path.exists(path):
        name = f"{base_name}_{suffix}"
        path = os.path.join(DATA_DIR, f"{name}.csv")
        suffix += 1
    return os.path.basename(path), path


def run_analysis_file(csv_path):
    if not os.path.exists(csv_path):
        return None
    try:
        df = pd.read_csv(csv_path, dtype={"data": str, "mac": str})
        n = len(df)
        if n < 5:
            return {"error": "Too few packets"}

        host = df["host_time"].astype(float)
        dur = max(0.001, host.max() - host.min())
        rate = round(n / dur, 1)

        if "a0" not in df.columns:
            ts = df["local_timestamp"].astype(np.int64)
            dts = ts.diff().dropna()
            monotonic = bool((dts > 0).all())
            dt_median_ms = round(float(dts.median()) / 1000.0, 2)
            dt_jitter_ms = round(float(dts.std()) / 1000.0, 2)

            seq = df["seq"].astype(np.int64)
            d_seq = seq.diff().dropna()
            lost = int((d_seq[d_seq > 1] - 1).sum())
            expected = int(seq.max() - seq.min() + 1)
            delivery = round(100.0 * (1.0 - lost / max(1, expected)), 1) if expected > 0 else 0.0
            rssi = df["rssi"].astype(float)
            res = {
                "file": os.path.basename(csv_path),
                "packets": n,
                "duration": round(dur, 2),
                "rate": rate,
                "delivery_pct": delivery,
                "lost": lost,
                "jitter_ms": dt_jitter_ms,
                "dt_median_ms": dt_median_ms,
                "monotonic": monotonic,
                "rssi_mean": round(float(rssi.mean()), 1),
                "rssi_std": round(float(rssi.std()), 2),
                "source": "Legacy ESP CSI UDP",
            }
            with state_lock:
                state["last_analysis"] = res
            return res

        rssi_mean = round(float(df["rssi"].mean()), 1)
        rssi_std = round(float(df["rssi"].std()), 2)

        res = {
            "file": os.path.basename(csv_path),
            "packets": n,
            "duration": round(dur, 2),
            "rate": rate,
            "delivery_pct": None,
            "jitter_ms": None,
            "rssi_mean": rssi_mean,
            "rssi_std": rssi_std,
            "source": "Sabry router-link CSI",
        }
        with state_lock:
            state["last_analysis"] = res
        return res
    except Exception as e:
        return {"error": str(e)}

class CSIDashboardHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # Silence terminal HTTP logs

    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(HTML_PAGE.encode("utf-8"))
        elif self.path == "/tailwind.js":
            tw_path = os.path.join(os.path.dirname(__file__), "tailwind.js")
            if os.path.exists(tw_path):
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.end_headers()
                with open(tw_path, "rb") as f:
                    self.wfile.write(f.read())
            else:
                self.send_response(404)
                self.end_headers()
        elif self.path == "/api/status":
            with state_lock:
                now = time.time()
                alive = (now - state["last_packet_time"]) < 1.0
                rec_elapsed = round(now - state["record_start_time"], 1) if state["is_recording"] else 0.0
                resp = {
                    "alive": alive,
                    "current_rate": state["current_rate"] if alive else 0.0,
                    "rssi": state["latest_rssi"],
                    "seq": state["latest_seq"],
                    "packet_counter": state["packet_counter"],
                    "subcarriers": state["latest_subcarriers"],
                    "source_label": state["source_label"],
                    "source_kind": state["source_kind"],
                    "serial_status": state["serial_status"],
                    "channel": state["link_channel"],
                    "device_ip": state["link_ip"],
                    "gateway_ip": SABRY_ROUTER_GATEWAY,
                    "prediction": state["latest_prediction"],
                    "is_recording": state["is_recording"],
                    "record_label": state["record_label"],
                    "record_packets": state["record_packets"],
                    "record_elapsed": rec_elapsed,
                    "record_duration": state["record_duration"],
                    "last_analysis": state["last_analysis"]
                }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode("utf-8"))
        elif self.path == "/api/files":
            files = []
            for f in glob.glob(os.path.join(DATA_DIR, "*.csv")):
                sz = os.path.getsize(f)
                mtime = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(f)))
                files.append({"name": os.path.basename(f), "size_kb": round(sz / 1024, 1), "date": mtime})
            files.sort(key=lambda x: x["date"], reverse=True)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(files).encode("utf-8"))
        elif self.path.startswith("/api/analyze?file="):
            fname = self.path.split("=")[-1]
            fpath = os.path.join(DATA_DIR, fname)
            report = run_analysis_file(fpath) or {"error": "Failed"}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(report).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        global record_file_handle, record_writer
        length = int(self.headers.get('content-length', 0))
        body = self.rfile.read(length).decode('utf-8') if length > 0 else "{}"
        try:
            params = json.loads(body)
        except Exception:
            params = {}

        if self.path == "/api/record/start":
            label = params.get("label", "activity").strip().replace(" ", "_")
            duration = int(params.get("duration", 60))

            with state_lock:
                if state["is_recording"]:
                    stop_recording_internal()
                fname, fpath = recording_file_path(label)
                record_file_handle = open(fpath, "w", newline="", encoding="utf-8")
                state["record_source_kind"] = (
                    "sabry_serial"
                    if state["source_kind"] == "sabry_serial"
                    else "udp"
                )
                columns = (
                    ["host_time", "seq", "rssi", "channel"]
                    + [f"a{i}" for i in range(64)]
                    if state["record_source_kind"] == "sabry_serial"
                    else HDR
                )
                record_writer = csv.writer(record_file_handle)
                record_writer.writerow(columns)
                state["is_recording"] = True
                state["record_label"] = label
                state["record_file"] = fpath
                state["record_duration"] = duration
                state["record_start_time"] = time.time()
                state["record_packets"] = 0
                state["last_analysis"] = None

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "started", "file": fname}).encode("utf-8"))

        elif self.path == "/api/record/stop":
            with state_lock:
                stop_recording_internal()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "stopped"}).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

HTML_PAGE = """<!doctype html>
<html lang="en">

<head>
   <meta charset="UTF-8">
   <meta name="viewport" content="width=device-width, initial-scale=1.0">
   <title>Wi-Fi CSI Sensing Studio — AI Human Activity Hub</title>
   <meta name="description" content="Real-time Wi-Fi CSI sensing, human presence and activity detection hub.">
   <script src='/tailwind.js'></script>
   <style>
      :root {
         color-scheme: light only;
      }

      body {
         font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      }

      @keyframes app-marquee {
         0% {
            transform: translateX(0);
         }
         100% {
            transform: translateX(-50%);
         }
      }

      @media (prefers-reduced-motion: reduce) {
         @keyframes app-marquee {
            0%, 100% {
               transform: translateX(0);
            }
         }
      }
   </style>
</head>

<body class="max-w-[1920px] mx-auto text-slate-900 text-base bg-white">
   <!-- ─── NAVBAR ─── -->
   <nav
      class="flex py-2 px-4 md:px-8 bg-white/90 border-b border-slate-300 min-h-[68px] fixed top-0 w-full z-30 transition-all lg:backdrop-blur-md"
      aria-label="Main navigation">
      <div class="max-w-7xl mx-auto flex items-center justify-between flex-wrap gap-4 w-full">

         <!-- Logo -->
         <a href="#live-studio" aria-label="Wi-Fi CSI Sensing Studio – home" aria-current="page"
            class="flex items-center gap-2.5 rounded shrink-0 focus:outline-none focus-visible:ring-2 ring-offset-2 focus-visible:ring-blue-500">
            <div
               class="w-9 h-9 rounded-xl flex items-center justify-center bg-gradient-to-br from-blue-600 via-indigo-600 to-violet-600 shadow-sm shadow-blue-500/20">
               <svg class="w-5 h-5 text-white" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M5 12.55a11 11 0 0 1 14.08 0"></path>
                  <path d="M1.42 9a16 16 0 0 1 21.16 0"></path>
                  <path d="M8.53 16.11a6 6 0 0 1 6.95 0"></path>
                  <circle cx="12" cy="20" r="1.5" fill="currentColor"></circle>
               </svg>
            </div>
            <div>
               <div class="flex items-center gap-2">
                  <span class="font-bold text-base text-slate-900 tracking-tight">CSI Sensing Hub</span>
                  <span class="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 border border-blue-200">Sabry CSI</span>
               </div>
               <span class="text-[11px] text-slate-500 block -mt-0.5">Router &rarr; ESP32-S3</span>
            </div>
         </a>

         <!-- Nav links -->
         <div id="collapseMenu" tabindex="-1"
            class="hidden z-50 outline-none lg:block max-lg:bg-white max-lg:border-l max-lg:border-slate-300 max-lg:w-1/2 max-lg:fixed max-lg:top-0 max-lg:right-0 max-lg:h-full max-lg:shadow-md max-lg:overflow-auto max-sm:w-full">

            <div class="py-4 px-5 flex justify-between items-center border-b border-slate-100 sticky top-0 bg-white z-50 lg:hidden">
               <div class="flex items-center gap-2">
                  <div class="w-7 h-7 rounded-md flex items-center justify-center bg-gradient-to-br from-blue-600 to-violet-600">
                     <svg class="w-4 h-4 text-white" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                        <circle cx="12" cy="20" r="1.5" fill="currentColor"></circle>
                     </svg>
                  </div>
                  <span class="font-bold text-slate-900">CSI Sensing Hub</span>
               </div>
               <button type="button" aria-controls="collapseMenu" id="toggleClose"
                  class="cursor-pointer w-8 h-8 flex items-center justify-center rounded-lg hover:bg-slate-100 focus:outline-none">
                  <svg class="w-4 h-4 text-slate-700" viewBox="0 0 16 16" fill="none">
                     <path d="M3 3l10 10M13 3L3 13" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
                  </svg>
               </button>
            </div>

            <ul class="flex flex-col lg:flex-row lg:items-center gap-7 max-lg:p-5">
               <li>
                  <a href="#live-studio" class="text-sm font-semibold hover:text-blue-700 transition-colors">
                     Live Studio
                  </a>
               </li>
               <li>
                  <a href="#hardware-nodes" class="text-sm font-semibold hover:text-blue-700 transition-colors">
                     Hardware Nodes
                  </a>
               </li>
               <li>
                  <a href="#benchmarks" class="text-sm font-semibold hover:text-blue-700 transition-colors">
                     Data Quality
                  </a>
               </li>
               <li>
                  <a href="#datasets" class="text-sm font-semibold hover:text-blue-700 transition-colors">
                     Recorded Datasets
                  </a>
               </li>
               <li>
                  <a href="#faq" class="text-sm font-semibold hover:text-blue-700 transition-colors">
                     FAQ
                  </a>
               </li>
            </ul>
         </div>

         <!-- Status Badge & Quick Controls -->
         <div class="flex items-center gap-3 shrink-0">
            <div class="hidden sm:flex items-center gap-2 px-3 py-1.5 rounded-full bg-emerald-50 border border-emerald-200 text-xs font-semibold text-emerald-800">
               <span class="relative flex h-2 w-2">
                  <span class="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75"></span>
                  <span class="relative inline-flex rounded-full h-2 w-2 bg-emerald-500"></span>
               </span>
               <span id="nav-rate">0 pkt/s</span>
               <span class="text-emerald-400">&bull;</span>
               <span id="nav-source">Sabry USB: COM4</span>
            </div>

            <a href="#live-studio"
               class="py-2.5 px-4 text-sm flex items-center gap-1.5 rounded-full font-semibold text-white border border-blue-600 bg-blue-600 hover:bg-blue-700 transition-all shadow-sm">
               Open Studio
               <svg xmlns="http://www.w3.org/2000/svg" class="size-3.5 fill-current" viewBox="0 0 466.205 466.205">
                  <path d="m295.311 416.193.158-.158 163.2-162.986a25.4 25.4 0 0 0 3.413-4.267l2.56-4.693 1.067-3.2v-2.347a30.1 30.1 0 0 0 0-10.88v-4.693l-1.92-3.627a25.8 25.8 0 0 0-4.053-5.547L295.47 50.17c-10.87-10.957-28.565-11.028-39.522-.158l-.158.158c-10.538 11.045-10.538 28.421 0 39.467l97.28 97.493c4.124 4.206 4.058 10.96-.149 15.084a10.66 10.66 0 0 1-7.318 3.05H27.95C12.514 205.26.001 217.772 0 233.206c0 15.435 12.51 27.947 27.945 27.95h317.657c5.89.082 10.6 4.924 10.516 10.814a10.67 10.67 0 0 1-3.049 7.318l-97.28 97.067c-10.674 11.073-10.674 28.607 0 39.68 10.87 10.957 28.565 11.028 39.522.157" />
               </svg>
            </a>

            <button type="button" aria-controls="collapseMenu" id="toggleOpen"
               class="cursor-pointer lg:hidden flex items-center justify-center p-2 rounded-lg hover:bg-slate-100">
               <svg class="size-6 fill-slate-900" viewBox="0 0 20 20">
                  <path fill-rule="evenodd" d="M3 5a1 1 0 011-1h12a1 1 0 110 2H4a1 1 0 01-1-1zM3 10a1 1 0 011-1h12a1 1 0 110 2H4a1 1 0 01-1-1zM3 15a1 1 0 011-1h12a1 1 0 110 2H4a1 1 0 01-1-1z" clip-rule="evenodd"></path>
               </svg>
            </button>
         </div>

      </div>
   </nav>

   <main id="main-content">
      <!-- ─── HERO & LIVE STUDIO ─── -->
      <section id="live-studio" class="pb-12 pt-28 md:pb-16 md:pt-36 bg-gradient-to-b from-slate-50 via-white to-slate-50 border-b border-slate-200">
         <div class="px-4 md:px-8 max-w-7xl mx-auto">
            
            <!-- Headline -->
            <div class="max-w-4xl mx-auto text-center mb-10">
               <div class="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-blue-100 text-blue-800 text-xs font-semibold mb-4 border border-blue-200">
                  <span>⚡</span> Sabry Router CSI Receiver
               </div>
               <h1 class="text-4xl font-semibold !leading-tight mb-4 md:text-5xl lg:text-6xl text-slate-900">
                  Camera-free human sensing.<br />
                  <span class="text-blue-600 bg-clip-text text-transparent bg-gradient-to-r from-blue-600 to-violet-600">Powered by Wi-Fi CSI signals.</span>
               </h1>
               <p class="text-slate-600 text-lg leading-relaxed max-w-2xl mx-auto">
                  Watch real-time CSI measured by <strong>Sabry (ESP32-S3)</strong> from Wi-Fi packets exchanged with the <strong>Project_CSI_Router</strong>. The old two-ESP transmitter path is not used for this live view.
               </p>
            </div>

            <!-- LIVE STUDIO DASHBOARD CONTAINER -->
            <div class="bg-white border-2 border-slate-300 rounded-3xl shadow-xl overflow-hidden p-6 md:p-8 space-y-6">

               <!-- Header strip inside Studio -->
               <div class="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4 pb-5 border-b border-slate-200">
                  <div class="flex items-center gap-3">
                     <span class="relative flex h-3 w-3">
                        <span class="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75"></span>
                        <span class="relative inline-flex rounded-full h-3 w-3 bg-emerald-500"></span>
                     </span>
                     <div>
                        <h2 class="text-lg font-bold text-slate-900">Live Router-to-Sabry CSI Waterfall</h2>
                        <p class="text-xs text-slate-500">CSI received by Sabry from the router &middot; 64 amplitude subcarriers &middot; live USB serial</p>
                     </div>
                  </div>
                  <div class="flex items-center gap-3 text-xs font-mono">
                     <div class="px-3 py-1.5 rounded-xl bg-slate-100 border border-slate-200 text-slate-700">
                        <span class="text-slate-400">Rate:</span> <strong id="live-rate-studio" class="text-blue-600 font-bold">0 pkt/s</strong>
                     </div>
                     <div class="px-3 py-1.5 rounded-xl bg-slate-100 border border-slate-200 text-slate-700">
                        <span class="text-slate-400">RSSI:</span> <strong id="live-rssi-studio" class="text-emerald-600 font-bold">-- dBm</strong>
                     </div>
                     <div class="px-3 py-1.5 rounded-xl bg-slate-100 border border-slate-200 text-slate-700">
                        <span class="text-slate-400">Seq:</span> <strong id="live-seq-studio" class="text-violet-600 font-bold">#0</strong>
                     </div>
                  </div>
               </div>

               <!-- Live Subcarrier Canvas -->
               <div class="w-full bg-slate-950 rounded-2xl p-4 border border-slate-800 shadow-inner">
                  <div class="flex items-center justify-between text-xs text-slate-400 mb-2">
                     <span class="font-mono">Subcarrier 0 &rarr; 63 &middot; time flows upward</span>
                     <span id="source-status">Waiting for Sabry on COM4...</span>
                  </div>
                  <div class="w-full h-48 flex items-end">
                     <canvas id="csi-canvas" class="w-full h-full"></canvas>
                  </div>
               </div>
               <div class="flex flex-wrap items-center justify-between gap-3 text-xs">
                  <span class="rounded-xl bg-blue-50 border border-blue-200 px-3 py-2 text-blue-900">
                     Router link: <strong id="router-link">waiting for Sabry CSI</strong>
                  </span>
                  <span class="rounded-xl bg-violet-50 border border-violet-200 px-3 py-2 text-violet-900">
                     Experimental motion prediction: <strong id="live-prediction">waiting</strong>
                  </span>
               </div>

               <!-- Controls & Action Hub (3 Columns) -->
               <div class="grid grid-cols-1 lg:grid-cols-3 gap-6 pt-2">

                  <!-- Col 1: Recording & Labeling Controls -->
                  <div class="bg-slate-50 border border-slate-200 rounded-2xl p-5 space-y-4">
                     <div class="flex items-center justify-between">
                        <h3 class="text-sm font-bold uppercase tracking-wider text-slate-700 flex items-center gap-2">
                           <span>🎬</span> Session Labeling
                        </h3>
                        <span class="text-[11px] text-slate-500 font-mono">Auto CSV save</span>
                     </div>

                     <!-- Label Presets -->
                     <div>
                        <label class="text-xs font-semibold text-slate-600 block mb-1.5">Activity Presets:</label>
                        <div class="grid grid-cols-2 gap-2 text-xs">
                           <button onclick="setLabel('no_motion_empty')" class="px-3 py-2 bg-white hover:bg-blue-50 hover:text-blue-700 hover:border-blue-300 font-medium rounded-xl text-slate-700 border border-slate-200 shadow-xs transition text-left">
                              🏢 No Motion: Empty
                           </button>
                           <button onclick="setLabel('no_motion_present')" class="px-3 py-2 bg-white hover:bg-blue-50 hover:text-blue-700 hover:border-blue-300 font-medium rounded-xl text-slate-700 border border-slate-200 shadow-xs transition text-left">
                              🧍 No Motion: Present
                           </button>
                           <button onclick="setLabel('person_walking')" class="px-3 py-2 bg-white hover:bg-blue-50 hover:text-blue-700 hover:border-blue-300 font-medium rounded-xl text-slate-700 border border-slate-200 shadow-xs transition text-left">
                              🚶 Walking
                           </button>
                        </div>
                     </div>

                     <!-- Custom Label Input -->
                     <div>
                        <label class="text-xs font-semibold text-slate-600 block mb-1">Custom Activity Name:</label>
                        <input id="label-input" type="text" value="no_motion_empty" class="w-full bg-white border border-slate-300 rounded-xl px-3 py-2 text-xs text-slate-900 font-mono focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-blue-500">
                     </div>

                     <!-- Duration Select -->
                     <div>
                        <label class="text-xs font-semibold text-slate-600 block mb-1">Capture Duration:</label>
                        <select id="duration-select" class="w-full bg-white border border-slate-300 rounded-xl px-3 py-2 text-xs text-slate-900 font-medium focus:outline-none focus:ring-2 focus:ring-blue-500">
                           <option value="15">15 Seconds (Fast Test)</option>
                           <option value="30">30 Seconds</option>
                           <option value="60" selected>60 Seconds (Official M3 Standard)</option>
                           <option value="120">120 Seconds (Extended)</option>
                           <option value="0">Continuous (Manual Stop)</option>
                        </select>
                     </div>

                     <!-- Big Start / Stop Button -->
                     <button id="record-btn" onclick="toggleRecord()" class="w-full py-3 px-4 rounded-xl font-bold text-sm bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-700 hover:to-indigo-700 text-white shadow-md shadow-blue-500/20 transition-all flex items-center justify-center gap-2 cursor-pointer disabled:opacity-70 disabled:cursor-wait">
                        <span id="record-icon" class="h-3 w-3 rounded-full bg-white animate-ping"></span>
                        <span id="record-text">Start Recording</span>
                     </button>
                     <p id="record-feedback" class="hidden text-xs text-rose-700" aria-live="polite"></p>

                     <!-- Live Recording Banner -->
                     <div id="recording-status-box" class="hidden bg-rose-50 border border-rose-200 p-3.5 rounded-xl text-xs space-y-1">
                        <div class="flex items-center justify-between text-rose-800 font-bold">
                           <span class="flex items-center gap-1.5">
                              <span class="h-2 w-2 rounded-full bg-rose-600 animate-ping"></span> Recording in progress
                           </span>
                           <span id="rec-timer" class="font-mono text-sm">0.0s / 60s</span>
                        </div>
                        <p class="text-rose-600 text-[11px]">Writing packets to file &middot; Saved: <strong id="rec-packets" class="font-mono">0</strong></p>
                     </div>
                  </div>

                  <!-- Col 2: Latest Session Analysis -->
                  <div class="bg-slate-50 border border-slate-200 rounded-2xl p-5 flex flex-col justify-between">
                     <div>
                        <div class="flex items-center justify-between mb-3">
                           <h3 class="text-sm font-bold uppercase tracking-wider text-slate-700 flex items-center gap-2">
                              <span>📊</span> Data Quality Scorecard
                           </h3>
                           <span class="text-xs text-emerald-600 font-semibold bg-emerald-100 border border-emerald-200 px-2 py-0.5 rounded-full">Automatic Gate</span>
                        </div>
                        <p class="text-xs text-slate-500 mb-4">Live measurements from the current router-to-Sabry signal stream.</p>

                        <div id="analysis-container">
                           <!-- Default card -->
                           <div class="grid grid-cols-2 gap-3 mb-4">
                              <div class="bg-white p-3 rounded-xl border border-slate-200 shadow-xs text-center">
                                 <span class="text-[11px] text-slate-500 block">Link State</span>
                                 <strong id="link-state" class="text-lg font-bold text-amber-600 font-mono">Waiting</strong>
                              </div>
                              <div class="bg-white p-3 rounded-xl border border-slate-200 shadow-xs text-center">
                                 <span class="text-[11px] text-slate-500 block">CSI Sample Rate</span>
                                 <strong id="quality-rate" class="text-lg font-bold text-violet-600 font-mono">0 pkt/s</strong>
                              </div>
                              <div class="bg-white p-3 rounded-xl border border-slate-200 shadow-xs text-center">
                                 <span class="text-[11px] text-slate-500 block">Router RSSI</span>
                                 <strong id="quality-rssi" class="text-lg font-bold text-blue-600 font-mono">-- dBm</strong>
                              </div>
                              <div class="bg-white p-3 rounded-xl border border-slate-200 shadow-xs text-center">
                                 <span class="text-[11px] text-slate-500 block">Motion Model</span>
                                 <strong id="quality-prediction" class="text-lg font-bold text-slate-700 font-mono">waiting</strong>
                              </div>
                           </div>
                           <p class="text-[11px] text-slate-500 text-center">Live values from the current router-to-Sabry CSI stream; no old two-ESP baseline is substituted.</p>
                           <div id="analysis-result" class="mt-4"></div>
                        </div>
                     </div>

                     <div class="pt-4 border-t border-slate-200 text-xs text-slate-500 flex items-center justify-between">
                        <span>Total Lifetime Packets:</span>
                        <strong id="total-packets" class="font-mono text-slate-900">0</strong>
                     </div>
                  </div>

                  <!-- Col 3: Hardware Nodes & Link Health -->
                  <div class="bg-slate-50 border border-slate-200 rounded-2xl p-5 space-y-4">
                     <h3 class="text-sm font-bold uppercase tracking-wider text-slate-700 flex items-center gap-2">
                        <span>🛰️</span> Active Nodes & Mesh
                     </h3>

                     <!-- Ali Board -->
                     <div class="bg-white p-3.5 rounded-xl border border-slate-200 shadow-xs">
                        <div class="flex items-center justify-between mb-1.5">
                           <div class="flex items-center gap-2">
                              <span class="text-base">📡</span>
                              <strong class="text-sm font-semibold text-slate-900">Project_CSI_Router</strong>
                           </div>
                              <span class="text-[10px] font-bold px-2 py-0.5 rounded-full bg-blue-100 text-blue-800">Wi-Fi access point</span>
                        </div>
                           <p class="text-xs text-slate-500">Gateway <code id="router-ip" class="text-slate-700">192.168.2.1</code></p>
                           <p class="text-xs text-slate-500">2.4 GHz &middot; Channel 11 &middot; HT20</p>
                     </div>

                     <!-- Sabry ESP32-S3 -->
                     <div class="bg-white p-3.5 rounded-xl border border-slate-200 shadow-xs">
                        <div class="flex items-center justify-between mb-1.5">
                           <div class="flex items-center gap-2">
                              <span class="text-base">🛰️</span>
                                 <strong class="text-sm font-semibold text-slate-900">Sabry</strong>
                           </div>
                              <span id="sabry-status" class="text-[10px] font-bold px-2 py-0.5 rounded-full bg-amber-100 text-amber-800">Waiting</span>
                        </div>
                           <p class="text-xs text-slate-500">ESP32-S3 &middot; Wi-Fi station / CSI receiver</p>
                           <p class="text-xs text-slate-500">USB serial <span id="serial-port-label">COM4</span> &middot; <span id="sabry-channel">channel pending</span></p>
                     </div>

                     <p class="text-[11px] leading-relaxed text-slate-500">CSI is measured on Sabry from received router Wi-Fi packets. No second ESP transmitter is needed for this link.</p>
                  </div>

               </div>
            </div>

         </div>
      </section>

      <!-- ─── HARDWARE ARCHITECTURE (BENTO) ─── -->
      <section id="hardware-nodes" class="px-4 md:px-8 py-16">
         <div class="max-w-7xl mx-auto">

            <div class="flex flex-col gap-6 mb-12 md:mb-16 lg:flex-row lg:items-end lg:justify-between">
               <div>
                  <span class="text-xs font-semibold uppercase tracking-widest text-blue-600 block mb-2">Hardware Setup</span>
                  <h2 class="text-3xl font-semibold leading-[1.1] max-w-xl md:text-4xl lg:text-5xl">
                     Portable, Camera-Free Sensing Kit
                  </h2>
               </div>
               <p class="text-slate-600 max-w-md leading-relaxed lg:text-right">
                  CSI stays on this computer and Sabry. Sabry streams its current CSI to the website over USB serial; older UDP measurements are labeled as historical below.
               </p>
            </div>

            <!-- Three cards -->
            <div class="grid gap-y-8 md:grid-cols-3 md:divide-x md:divide-slate-300">
               <div class="md:pr-8 lg:pr-12">
                  <p class="text-4xl font-medium tracking-tight text-blue-600">Project_CSI_Router</p>
                  <p class="mt-4 font-semibold text-lg">Wi-Fi Access Point</p>
                  <p class="mt-2 text-sm text-slate-600 leading-relaxed">
                     Provides the 2.4 GHz Channel 11, HT20 Wi-Fi link. Sabry sends periodic local gateway pings to create router-to-device packets for CSI measurement.
                  </p>
               </div>

               <div class="md:px-8 lg:px-12">
                  <p class="text-4xl font-medium tracking-tight text-violet-600">Sabry</p>
                  <p class="mt-4 font-semibold text-lg">ESP32-S3 CSI Receiver</p>
                  <p class="mt-2 text-sm text-slate-600 leading-relaxed">
                     Joins the router as a Wi-Fi station, captures CSI from received packets, and sends 64 subcarrier amplitudes and on-device motion predictions to the local dashboard over USB serial.
                  </p>
               </div>

               <div class="md:pl-8 lg:pl-12">
                  <p class="text-4xl font-medium tracking-tight text-emerald-600">Live Link</p>
                  <p class="mt-4 font-semibold text-lg">Router-to-Sabry CSI</p>
                  <p class="mt-2 text-sm text-slate-600 leading-relaxed">
                     The displayed trace comes from packets received by Sabry from the router. No second ESP transmitter is used in this measurement path.
                  </p>
               </div>
            </div>
         </div>
      </section>

      <!-- ─── DATA QUALITY BENCHMARKS ─── -->
      <section id="benchmarks" class="py-16 bg-[#08080f] text-white">
         <div class="max-w-7xl mx-auto px-4 md:px-8">

            <div class="max-w-3xl mb-12">
               <span class="text-xs font-semibold uppercase tracking-widest text-blue-400 block mb-2">Historical Two-ESP Baseline</span>
               <h2 class="text-3xl font-semibold leading-[1.1] md:text-4xl lg:text-5xl">
                  Measured, Reproducible Signal Quality
               </h2>
               <p class="text-slate-400 mt-4 leading-relaxed">
                  These earlier transport measurements came from the previous two-ESP setup. They are historical context, not measurements of the current router-to-Sabry link.
               </p>
            </div>

            <!-- Bento row 1 -->
            <div class="grid grid-cols-1 lg:grid-cols-4 gap-6 mb-6">
               <div class="bg-white/5 border border-white/10 rounded-2xl p-6 lg:col-span-3">
                  <div class="flex items-start justify-between mb-6">
                     <div>
                        <h3 class="text-base font-semibold text-white">Transport Delivery Comparison</h3>
                        <p class="text-sm text-slate-400">Evolution across project milestones</p>
                     </div>
                     <span class="text-xs font-bold text-emerald-400 border border-emerald-500/30 bg-emerald-500/10 rounded-full px-3 py-1">99.8% Peak</span>
                  </div>

                  <div class="space-y-4">
                     <div>
                        <div class="flex justify-between text-xs text-slate-300 mb-1">
                           <span>Run 1: Serial HT40 @ 100 pkt/s (UART Saturated)</span>
                           <span class="text-rose-400 font-bold">76.9% (1,264 dropped)</span>
                        </div>
                        <div class="w-full h-2 bg-white/10 rounded-full overflow-hidden">
                           <div class="h-full bg-rose-500 rounded-full" style="width: 76.9%"></div>
                        </div>
                     </div>

                     <div>
                        <div class="flex justify-between text-xs text-slate-300 mb-1">
                           <span>Run 2: Serial HT20 @ 60 pkt/s (M2 Baseline)</span>
                           <span class="text-amber-400 font-bold">99.4% (22 dropped)</span>
                        </div>
                        <div class="w-full h-2 bg-white/10 rounded-full overflow-hidden">
                           <div class="h-full bg-amber-400 rounded-full" style="width: 99.4%"></div>
                        </div>
                     </div>

                     <div>
                        <div class="flex justify-between text-xs text-slate-300 mb-1">
                           <span>M3-P1: Wi-Fi UDP HT20 @ 60 pkt/s (Current Champion)</span>
                           <span class="text-emerald-400 font-bold">99.8% (Only 7 dropped out of 3,530)</span>
                        </div>
                        <div class="w-full h-2 bg-white/10 rounded-full overflow-hidden">
                           <div class="h-full bg-emerald-400 rounded-full shadow-lg shadow-emerald-400/30" style="width: 99.8%"></div>
                        </div>
                     </div>
                  </div>
               </div>

               <!-- Stat Card -->
               <div class="bg-white/5 border border-white/10 rounded-2xl p-6 flex flex-col justify-between">
                  <p class="text-sm text-slate-400 font-semibold uppercase tracking-wider">Interval Jitter (&sigma;)</p>
                  <div>
                     <p class="text-5xl font-medium leading-none mb-2 text-white">1.29<span class="text-2xl text-slate-400 font-normal ml-1">ms</span></p>
                     <p class="text-xs text-slate-400 leading-relaxed">Median inter-packet time: 17.0 ms (rock-solid 60 Hz sampling)</p>
                  </div>
                  <div class="pt-3 border-t border-white/10 text-xs text-emerald-400 font-semibold">
                     &check; 0 Gaps &gt; 3&times; dt
                  </div>
               </div>
            </div>

            <!-- Bento row 2 -->
            <div class="grid grid-cols-1 md:grid-cols-3 gap-6">
               <div class="bg-white/5 border border-white/10 rounded-2xl p-6">
                  <span class="text-xs font-semibold text-blue-400 uppercase tracking-widest block mb-2">Payload Structure</span>
                  <p class="text-2xl font-bold text-white mb-2">64 CSI Amplitudes</p>
                  <p class="text-xs text-slate-400 leading-relaxed">Per-packet amplitudes computed from the 64 complex I/Q CSI pairs on the ESP32-S3 before USB serial streaming to this local dashboard. Motion predictions are experimental on this router.</p>
               </div>
               <div class="bg-white/5 border border-white/10 rounded-2xl p-6">
                  <span class="text-xs font-semibold text-violet-400 uppercase tracking-widest block mb-2">First Word Correction</span>
                  <p class="text-2xl font-bold text-white mb-2">first_word_invalid</p>
                  <p class="text-xs text-slate-400 leading-relaxed">Hardware flags first CSI word as invalid on 100% of packets; stripped during preprocessing to avoid constant artifact.</p>
               </div>
               <div class="bg-white/5 border border-white/10 rounded-2xl p-6">
                  <span class="text-xs font-semibold text-emerald-400 uppercase tracking-widest block mb-2">Power Integrity</span>
                  <p class="text-2xl font-bold text-white mb-2">-45.3 dBm</p>
                  <p class="text-xs text-slate-400 leading-relaxed">Average RSSI with &plusmn;1.47 dBm stability and -97 dBm noise floor on Channel 11.</p>
               </div>
            </div>

         </div>
      </section>

      <!-- ─── DATASETS TABLE ─── -->
      <section id="datasets" class="px-4 md:px-8 py-16 bg-white">
         <div class="max-w-6xl mx-auto">
            
            <div class="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4 mb-8">
               <div>
                  <span class="text-xs font-semibold uppercase tracking-widest text-blue-600 block mb-1">Dataset Archive</span>
                  <h2 class="text-3xl font-semibold text-slate-900">Recorded CSI Sessions (<code class="text-lg font-mono">data/</code>)</h2>
               </div>
               <button onclick="refreshFiles()" class="px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-800 text-xs font-semibold rounded-xl border border-slate-300 transition flex items-center gap-1.5 cursor-pointer">
                  <span>🔄</span> Refresh File List
               </button>
            </div>

            <div class="border border-slate-300 rounded-2xl overflow-hidden shadow-xs">
               <div class="overflow-x-auto">
                  <table class="w-full text-left text-xs">
                     <thead class="bg-slate-50 border-b border-slate-200 text-slate-600 font-semibold uppercase tracking-wider">
                        <tr>
                           <th class="py-3 px-4">Filename</th>
                           <th class="py-3 px-4">File Size</th>
                           <th class="py-3 px-4">Date Recorded</th>
                           <th class="py-3 px-4 text-right">Actions</th>
                        </tr>
                     </thead>
                     <tbody id="files-table-body" class="divide-y divide-slate-200 font-mono">
                        <tr>
                           <td colspan="4" class="p-6 text-center text-slate-400 font-sans">Loading saved dataset files...</td>
                        </tr>
                     </tbody>
                  </table>
               </div>
            </div>

         </div>
      </section>

      <!-- ─── FAQ ─── -->
      <section id="faq" class="px-4 md:px-8 py-16 bg-slate-50 border-t border-slate-200">
         <div class="max-w-4xl mx-auto">
            <div class="text-center mb-12">
               <span class="text-xs font-semibold uppercase tracking-widest text-blue-600 block mb-2">Knowledge Base</span>
               <h2 class="text-3xl font-semibold leading-[1.1] md:text-4xl text-slate-900">Frequently Asked Questions</h2>
            </div>

            <div class="space-y-4">

               <div class="faq-item border border-slate-300 rounded-xl" data-open="false">
                  <button class="faq-btn cursor-pointer w-full rounded-xl flex items-center justify-between gap-4 px-6 py-5 text-left font-medium bg-white hover:bg-gray-50 transition-colors focus:outline-none">
                     How does Sabry get CSI from the router?
                     <svg class="faq-chevron size-4 text-slate-400 transition-transform" viewBox="0 0 12 12" fill="none">
                        <path d="M2.5 4.5L6 8l3.5-3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"></path>
                     </svg>
                  </button>
                  <div class="faq-body grid grid-rows-[0fr] transition-[grid-template-rows] duration-300 ease-in-out">
                     <div class="overflow-hidden">
                        <div class="px-6 pb-6 pt-4 border-t border-slate-200 text-slate-600 leading-relaxed text-sm">
                           Sabry joins the router over 2.4 GHz Wi-Fi and measures CSI locally from packets it receives. The USB cable connects Sabry to this dashboard so it can display the live CSI and predictions; there is no separate ESP transmitter in this setup.
                        </div>
                     </div>
                  </div>
               </div>

               <div class="faq-item border border-slate-300 rounded-xl" data-open="false">
                  <button class="faq-btn cursor-pointer w-full rounded-xl flex items-center justify-between gap-4 px-6 py-5 text-left font-medium bg-white hover:bg-gray-50 transition-colors focus:outline-none">
                     Does this dashboard show the old two-ESP link?
                     <svg class="faq-chevron size-4 text-slate-400 transition-transform" viewBox="0 0 12 12" fill="none">
                        <path d="M2.5 4.5L6 8l3.5-3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"></path>
                     </svg>
                  </button>
                  <div class="faq-body grid grid-rows-[0fr] transition-[grid-template-rows] duration-300 ease-in-out">
                     <div class="overflow-hidden">
                        <div class="px-6 pb-6 pt-4 border-t border-slate-200 text-slate-600 leading-relaxed text-sm">
                           No. The live chart reads CSI samples from Sabry over USB serial. The historical two-ESP UDP benchmark below is retained only as a clearly labeled reference.
                        </div>
                     </div>
                  </div>
               </div>

               <div class="faq-item border border-slate-300 rounded-xl" data-open="false">
                  <button class="faq-btn cursor-pointer w-full rounded-xl flex items-center justify-between gap-4 px-6 py-5 text-left font-medium bg-white hover:bg-gray-50 transition-colors focus:outline-none">
                     What does each live waterfall row show?
                     <svg class="faq-chevron size-4 text-slate-400 transition-transform" viewBox="0 0 12 12" fill="none">
                        <path d="M2.5 4.5L6 8l3.5-3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"></path>
                     </svg>
                  </button>
                  <div class="faq-body grid grid-rows-[0fr] transition-[grid-template-rows] duration-300 ease-in-out">
                     <div class="overflow-hidden">
                        <div class="px-6 pb-6 pt-4 border-t border-slate-200 text-slate-600 leading-relaxed text-sm">
                           Each row contains the 64 CSI subcarrier amplitudes measured by Sabry from a packet received over the router link. New packets scroll into the waterfall so you can see how the channel changes over time.
                        </div>
                     </div>
                  </div>
               </div>

               <div class="faq-item border border-slate-300 rounded-xl" data-open="false">
                  <button class="faq-btn cursor-pointer w-full rounded-xl flex items-center justify-between gap-4 px-6 py-5 text-left font-medium bg-white hover:bg-gray-50 transition-colors focus:outline-none">
                     How will AI use this data for activity recognition?
                     <svg class="faq-chevron size-4 text-slate-400 transition-transform" viewBox="0 0 12 12" fill="none">
                        <path d="M2.5 4.5L6 8l3.5-3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"></path>
                     </svg>
                  </button>
                  <div class="faq-body grid grid-rows-[0fr] transition-[grid-template-rows] duration-300 ease-in-out">
                     <div class="overflow-hidden">
                        <div class="px-6 pb-6 pt-4 border-t border-slate-200 text-slate-600 leading-relaxed text-sm">
                           The current Sabry recording contains per-packet CSI amplitudes and RSSI. Its on-device model predicts MOVING or NO_MOTION; that model was trained on public ESP32-S3 data and still needs labeled testing on this router.
                        </div>
                     </div>
                  </div>
               </div>

            </div>
         </div>
      </section>

   </main>

   <!-- ─── FOOTER ─── -->
   <footer class="bg-[#08080f] px-4 md:px-8 py-12 text-slate-400 border-t border-white/10 text-xs">
      <div class="max-w-7xl mx-auto flex flex-col md:flex-row items-center justify-between gap-6">
         <div class="flex items-center gap-3">
            <div class="w-7 h-7 rounded-lg flex items-center justify-center bg-gradient-to-br from-blue-600 to-violet-600">
               <svg class="w-3.5 h-3.5 text-white" viewBox="0 0 20 20" fill="none">
                  <circle cx="10" cy="10" r="3" fill="white" />
               </svg>
            </div>
            <div>
               <strong class="text-white text-sm block">Wi-Fi CSI Human Sensing Hub</strong>
               <span class="text-slate-500">Graduation Project &middot; Sabry ESP32-S3 &middot; Router CSI</span>
            </div>
         </div>

         <div class="flex items-center gap-6">
            <div class="flex items-center gap-2">
               <span class="w-2 h-2 rounded-full bg-emerald-500"></span>
               <span id="footer-source">Sabry USB Serial: COM4</span>
            </div>
            <span>&middot;</span>
            <div class="flex items-center gap-2">
               <span class="w-2 h-2 rounded-full bg-blue-500"></span>
               <span>HTTP Dashboard: Port 8080</span>
            </div>
         </div>

         <p class="text-slate-600">&copy; 2026 Ali & Team. All project rights reserved.</p>
      </div>
   </footer>

   <!-- ─── SCRIPT LOGIC ─── -->
   <script>
      let isRecording = false;
      let recordRequestPending = false;
      const canvas = document.getElementById('csi-canvas');
      const ctx = canvas.getContext('2d');
      const waterfallCanvas = document.createElement('canvas');
      waterfallCanvas.width = 64;
      waterfallCanvas.height = 100;
      const waterfallCtx = waterfallCanvas.getContext('2d');
      let renderedAnalysisSignature = null;

      function resizeCanvas() {
         canvas.width = canvas.parentElement.clientWidth;
         canvas.height = canvas.parentElement.clientHeight;
      }
      window.addEventListener('resize', resizeCanvas);
      resizeCanvas();
      let lastWaterfallSeq = null;

      function setLabel(val) {
         document.getElementById('label-input').value = val;
      }

      async function toggleRecord() {
         if (recordRequestPending) return;
         recordRequestPending = true;
         const button = document.getElementById('record-btn');
         const text = document.getElementById('record-text');
         const feedback = document.getElementById('record-feedback');
         const action = isRecording ? 'stop' : 'start';
         button.disabled = true;
         text.innerText = action === 'start' ? 'Starting recording…' : 'Stopping recording…';
         feedback.classList.add('hidden');

         try {
            const response = await fetch(
               action === 'start' ? '/api/record/start' : '/api/record/stop',
               action === 'start'
                  ? {
                     method: 'POST',
                     headers: {'Content-Type': 'application/json'},
                     body: JSON.stringify({
                        label: document.getElementById('label-input').value,
                        duration: parseInt(document.getElementById('duration-select').value)
                     })
                  }
                  : {method: 'POST'}
            );
            if (!response.ok) throw new Error(`Request failed (${response.status})`);
            const result = await response.json();
            if (result.status !== (action === 'start' ? 'started' : 'stopped')) {
               throw new Error('Unexpected recording response');
            }
         } catch (error) {
            console.error('Recording request failed', error);
            feedback.innerText = `Could not ${action} recording. Check the connection and retry.`;
            feedback.classList.remove('hidden');
         } finally {
            recordRequestPending = false;
            button.disabled = false;
            await pollStatus();
         }
      }

      function renderSubcarriers(amps, seq = null) {
         if (!amps || amps.length === 0) return;
         if (seq !== null && seq === lastWaterfallSeq) return;
         lastWaterfallSeq = seq;
         waterfallCtx.drawImage(waterfallCanvas, 0, 1, 64, 99, 0, 0, 64, 99);
         for (let subcarrier = 0; subcarrier < Math.min(amps.length, 64); subcarrier++) {
            const amplitude = Math.max(0, amps[subcarrier]);
            const intensity = Math.min(1, amplitude / 180);
            const hue = 225 - intensity * 185;
            const lightness = 18 + intensity * 48;
            waterfallCtx.fillStyle = `hsl(${hue}, 95%, ${lightness}%)`;
            waterfallCtx.fillRect(subcarrier, 99, 1, 1);
         }
         ctx.clearRect(0, 0, canvas.width, canvas.height);
         ctx.imageSmoothingEnabled = false;
         ctx.drawImage(waterfallCanvas, 0, 0, canvas.width, canvas.height);
      }

      function renderAnalysis(data) {
         if (!data || data.error) return;
         const signature = JSON.stringify(data);
         if (signature === renderedAnalysisSignature) return;
         renderedAnalysisSignature = signature;
         const html = `
            <div class="grid grid-cols-2 gap-3 mb-3">
               <div class="bg-white p-3 rounded-xl border border-slate-200 shadow-xs text-center">
                  <span class="text-[11px] text-slate-500 block">Source</span>
                  <strong class="text-sm font-bold text-blue-600 font-mono">${data.source || 'CSI capture'}</strong>
               </div>
               <div class="bg-white p-3 rounded-xl border border-slate-200 shadow-xs text-center">
                  <span class="text-[11px] text-slate-500 block">Mean Router RSSI</span>
                  <strong class="text-lg font-bold text-blue-600 font-mono">${data.rssi_mean} dBm</strong>
               </div>
               <div class="bg-white p-3 rounded-xl border border-slate-200 shadow-xs text-center">
                  <span class="text-[11px] text-slate-500 block">Average CSI Rate</span>
                  <strong class="text-lg font-bold text-violet-600 font-mono">${data.rate} pkt/s</strong>
               </div>
               <div class="bg-white p-3 rounded-xl border border-slate-200 shadow-xs text-center">
                  <span class="text-[11px] text-slate-500 block">CSI Frames Saved</span>
                  <strong class="text-lg font-bold text-slate-900 font-mono">${data.packets}</strong>
               </div>
            </div>
            <div class="p-2.5 rounded-xl bg-blue-50 border border-blue-200 text-[11px] text-blue-900 font-mono flex items-center justify-between">
               <span class="truncate max-w-xs font-semibold">${data.file}</span>
               <span class="text-blue-700">Duration: ${data.duration}s</span>
            </div>
         `;
         document.getElementById('analysis-result').innerHTML = html;
      }

      async function analyzeFile(fname) {
         document.getElementById('analysis-container').innerHTML = `
            <div class="py-8 text-center text-xs text-blue-600 font-semibold animate-pulse">
               Analyzing ${fname}... Please wait.
            </div>
         `;
         const res = await fetch(`/api/analyze?file=${encodeURIComponent(fname)}`);
         const data = await res.json();
         renderAnalysis(data);
         window.location.hash = '#live-studio';
      }

      async function refreshFiles() {
         const res = await fetch('/api/files');
         const files = await res.json();
         const tbody = document.getElementById('files-table-body');
         if (files.length === 0) {
            tbody.innerHTML = '<tr><td colspan="4" class="p-6 text-center text-slate-500">No files found.</td></tr>';
            return;
         }
         tbody.innerHTML = files.map(f => `
            <tr class="hover:bg-slate-50 transition">
               <td class="py-3 px-4 text-slate-900 font-semibold truncate max-w-xs">${f.name}</td>
               <td class="py-3 px-4 text-slate-500">${f.size_kb} KB</td>
               <td class="py-3 px-4 text-slate-500">${f.date}</td>
               <td class="py-3 px-4 text-right font-sans">
                  <button onclick="analyzeFile('${f.name}')" class="px-3 py-1 rounded-lg bg-blue-50 text-blue-700 hover:bg-blue-100 border border-blue-200 font-semibold transition cursor-pointer">
                     Inspect Scorecard
                  </button>
               </td>
            </tr>
         `).join('');
      }

      async function pollStatus() {
         try {
            const res = await fetch('/api/status');
            const data = await res.json();

            // Header & Studio metrics
            document.getElementById('nav-rate').innerText = `${data.current_rate} pkt/s`;
            document.getElementById('live-rate-studio').innerText = `${data.current_rate} pkt/s`;
            document.getElementById('live-rssi-studio').innerText = `${data.rssi} dBm`;
            document.getElementById('live-seq-studio').innerText = `#${data.seq}`;
            document.getElementById('total-packets').innerText = data.packet_counter.toLocaleString();
            document.getElementById('nav-source').innerText = data.source_label || 'Sabry USB: COM4';
            document.getElementById('footer-source').innerText = data.source_label || 'Sabry USB Serial: COM4';
            document.getElementById('serial-port-label').innerText = data.serial_status === 'connected' ? 'COM4 connected' : 'COM4';
            document.getElementById('router-ip').innerText = data.gateway_ip || '192.168.2.1';
            document.getElementById('sabry-channel').innerText =
               data.channel ? `Channel ${data.channel}` : 'channel pending';
            document.getElementById('quality-rate').innerText = `${data.current_rate} pkt/s`;
            document.getElementById('quality-rssi').innerText = `${data.rssi} dBm`;
            document.getElementById('quality-prediction').innerText = data.prediction || 'waiting';
            document.getElementById('live-prediction').innerText = data.prediction || 'waiting';
            document.getElementById('link-state').innerText = data.alive ? 'Live' : 'Waiting';
            document.getElementById('link-state').className =
               `text-lg font-bold font-mono ${data.alive ? 'text-emerald-600' : 'text-amber-600'}`;
            document.getElementById('source-status').innerText = data.alive
               ? (data.source_label || 'Live CSI')
               : `Waiting for CSI · ${data.serial_status}`;
            document.getElementById('router-link').innerText =
               data.alive
                  ? `Sabry ${data.device_ip || ''} · Channel ${data.channel || '--'} · ${data.rssi} dBm`
                  : 'waiting for Sabry CSI';
            const sabryStatus = document.getElementById('sabry-status');
            sabryStatus.innerText = data.alive ? 'Live CSI' : data.serial_status;
            sabryStatus.className = `text-[10px] font-bold px-2 py-0.5 rounded-full ${
               data.alive ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'
            }`;

            // Draw subcarrier canvas
            if (data.subcarriers && data.subcarriers.length > 0) {
               renderSubcarriers(data.subcarriers, data.seq);
            }

            // Recording UI status
            isRecording = data.is_recording;
            const btn = document.getElementById('record-btn');
            const text = document.getElementById('record-text');
            const icon = document.getElementById('record-icon');
            const statusBox = document.getElementById('recording-status-box');

            if (recordRequestPending) {
               btn.disabled = true;
            } else if (isRecording) {
               btn.disabled = false;
               btn.className = "w-full py-3 px-4 rounded-xl font-bold text-sm bg-gradient-to-r from-rose-600 to-red-600 hover:from-rose-700 hover:to-red-700 text-white shadow-lg shadow-rose-500/30 transition-all flex items-center justify-center gap-2 cursor-pointer";
               text.innerText = "Stop Recording";
               icon.className = "h-3 w-3 rounded-full bg-white animate-pulse";
               statusBox.classList.remove('hidden');
               document.getElementById('rec-timer').innerText = `${data.record_elapsed}s / ${data.record_duration}s`;
               document.getElementById('rec-packets').innerText = data.record_packets;
            } else {
               btn.disabled = false;
               btn.className = "w-full py-3 px-4 rounded-xl font-bold text-sm bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-700 hover:to-indigo-700 text-white shadow-md shadow-blue-500/20 transition-all flex items-center justify-center gap-2 cursor-pointer";
               text.innerText = "Start Recording";
               icon.className = "h-3 w-3 rounded-full bg-white animate-ping";
               statusBox.classList.add('hidden');
            }

            if (data.last_analysis) {
               renderAnalysis(data.last_analysis);
            }
         } catch (e) {
            console.error(e);
         }
      }

      // Mobile Menu & FAQ handlers
      document.addEventListener('DOMContentLoaded', () => {
         const toggleOpen = document.getElementById("toggleOpen");
         const toggleClose = document.getElementById("toggleClose");
         const menu = document.getElementById("collapseMenu");

         toggleOpen.addEventListener("click", () => menu.classList.remove("hidden"));
         toggleClose.addEventListener("click", () => menu.classList.add("hidden"));

         // FAQ Accordion
         document.querySelectorAll('.faq-item').forEach(function (item) {
            item.querySelector('.faq-btn').addEventListener('click', function () {
               var isOpen = item.dataset.open === 'true';
               if (isOpen) {
                  item.dataset.open = 'false';
                  item.querySelector('.faq-body').style.gridTemplateRows = '0fr';
                  item.querySelector('.faq-chevron').style.transform = 'rotate(0deg)';
               } else {
                  item.dataset.open = 'true';
                  item.querySelector('.faq-body').style.gridTemplateRows = '1fr';
                  item.querySelector('.faq-chevron').style.transform = 'rotate(180deg)';
               }
            });
         });

         refreshFiles();
         setInterval(pollStatus, 200);
      });
   </script>
</body>
</html>
"""

def main():
    udp_t = threading.Thread(target=udp_worker, daemon=True)
    udp_t.start()

    sabry_t = threading.Thread(target=sabry_serial_worker, daemon=True)
    sabry_t.start()

    hb_t = threading.Thread(target=heartbeat_worker, daemon=True)
    hb_t.start()

    server = socketserver.ThreadingTCPServer(("", HTTP_PORT), CSIDashboardHandler)
    server.allow_reuse_address = True
    print(f"\n=======================================================")
    print(f"[*] Wi-Fi CSI Studio Dashboard Running at:")
    print(f"    http://localhost:{HTTP_PORT}")
    print(f"    http://127.0.0.1:{HTTP_PORT}")
    print(f"=======================================================\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down dashboard...")
        server.shutdown()

if __name__ == "__main__":
    main()
