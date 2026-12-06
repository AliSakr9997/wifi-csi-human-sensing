"""
Wi-Sense AI — Cloud CSI Processing & Live Web Dashboard (Prototype)
===================================================================
Receives batched Wi-Fi CSI frames over HTTPS/HTTP POST from ESP32 RX nodes,
performs server-side subcarrier amplitude & motion-variance processing,
and serves a mobile-friendly live monitoring web application.
"""

from collections import deque
import math
import time
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
import numpy as np


app = FastAPI(title="Wi-Sense Cloud CSI API", version="0.1.0")


class CSIFrame(BaseModel):
    seq: Optional[int] = 0
    ts_us: Optional[int] = 0
    rssi: Optional[int] = -70
    iq: List[int] = Field(default_factory=list)


class CSIIngestBatch(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    mac: Optional[str] = "unknown"
    router_bssid: Optional[str] = "unknown"
    rssi: Optional[int] = None
    is_simulated: bool = False
    frames: List[CSIFrame] = Field(default_factory=list)


# Per-device rolling in-memory state (no external DB needed for prototype)
DEVICES: Dict[str, Dict[str, Any]] = {}
MAX_WINDOW_FRAMES = 120
MAX_HISTORY_POINTS = 60


def _iq_to_amplitudes(iq: List[int]) -> List[float]:
    amps: List[float] = []
    # Skip index 0..3 header/first-word-invalid bytes if standard ESP32 CSI >= 16 ints,
    # or convert all pairs safely so any length works cleanly.
    n_pairs = len(iq) // 2
    for i in range(n_pairs):
        im = float(iq[2 * i])
        re = float(iq[2 * i + 1])
        amps.append(round(math.sqrt(im * im + re * re), 2))
    return amps


def _classify_motion(motion_score: float) -> Dict[str, str]:
    if motion_score >= 3.2:
        return {"label": "ACTIVE MOTION", "detail": "Walking / Large Limb Movement", "level": "high"}
    if motion_score >= 1.1:
        return {"label": "SUBTLE PRESENCE", "detail": "Stationary / Breathing / Micro-Motion", "level": "medium"}
    return {"label": "EMPTY / STILL", "detail": "No Significant Multipath Perturbation", "level": "low"}


def _get_or_create_device(device_id: str) -> Dict[str, Any]:
    if device_id not in DEVICES:
        DEVICES[device_id] = {
            "device_id": device_id,
            "mac": "unknown",
            "router_bssid": "unknown",
            "rssi": -99,
            "last_seen": 0.0,
            "total_frames": 0,
            "total_batches": 0,
            "is_simulated": False,
            "window": deque(maxlen=MAX_WINDOW_FRAMES),
            "timestamps": deque(maxlen=MAX_WINDOW_FRAMES),
            "history": deque(maxlen=MAX_HISTORY_POINTS),
            "latest_subcarriers": [],
            "motion_score": 0.0,
            "activity": {"label": "WAITING", "detail": "Waiting for frames", "level": "idle"},
        }
    return DEVICES[device_id]


@app.get("/health")
def health():
    return {"status": "ok", "devices_count": len(DEVICES), "timestamp": time.time()}


@app.post("/api/csi/ingest")
def ingest_csi(batch: CSIIngestBatch):
    if not batch.frames:
        raise HTTPException(status_code=400, detail="Batch must contain at least one frame")

    now = time.time()
    dev = _get_or_create_device(batch.device_id)
    dev["mac"] = batch.mac or dev["mac"]
    dev["router_bssid"] = batch.router_bssid or dev["router_bssid"]
    dev["last_seen"] = now
    dev["total_batches"] += 1
    dev["is_simulated"] = batch.is_simulated

    processed = 0
    latest_amps: List[float] = []
    latest_rssi = batch.rssi if batch.rssi is not None else dev["rssi"]

    for frame in batch.frames:
        amps = _iq_to_amplitudes(frame.iq)
        if not amps:
            continue
        dev["window"].append(amps)
        dev["timestamps"].append(now)
        latest_amps = amps
        if frame.rssi is not None:
            latest_rssi = frame.rssi
        processed += 1

    if processed == 0:
        raise HTTPException(status_code=400, detail="No valid IQ pairs in batch")

    dev["rssi"] = latest_rssi
    dev["total_frames"] += processed
    dev["latest_subcarriers"] = latest_amps

    # Server-side signal processing on rolling window
    # Align to minimum subcarrier length in current window
    win_list = list(dev["window"])
    min_len = min(len(x) for x in win_list)
    mat = np.array([x[:min_len] for x in win_list], dtype=np.float32)

    # Ignore DC/null subcarriers (first 2 and last 2 if >= 16 subcarriers)
    active = mat[:, 2:-2] if min_len >= 16 else mat
    if active.shape[0] >= 4:
        # Mean temporal std across active subcarriers (normalized by mean amplitude)
        sub_std = np.std(active, axis=0)
        mean_amp = max(1.0, float(np.mean(active)))
        motion_score = round(float(np.mean(sub_std)) * (15.0 / mean_amp), 2)
    else:
        motion_score = 0.0

    activity = _classify_motion(motion_score)
    dev["motion_score"] = motion_score
    dev["activity"] = activity
    dev["history"].append({"t": round(now, 2), "score": motion_score, "rssi": latest_rssi})

    return {
        "status": "ok",
        "device_id": batch.device_id,
        "frames_processed": processed,
        "total_frames": dev["total_frames"],
        "motion_score": motion_score,
        "activity": activity,
    }


@app.get("/api/live")
def live_status():
    now = time.time()
    devices_out = []
    primary_subcarriers: List[float] = []
    primary_history: List[Dict[str, Any]] = []
    primary_activity = {"label": "OFFLINE", "detail": "No ESP32 connected yet", "level": "idle"}
    primary_score = 0.0
    any_online = False

    for dev_id, d in DEVICES.items():
        age = now - d["last_seen"]
        online = age < 6.0
        if online:
            any_online = True
        ts_list = list(d["timestamps"])
        recent_count = sum(1 for t in ts_list if (now - t) <= 3.0)
        rate = round(recent_count / 3.0, 1) if online else 0.0

        item = {
            "device_id": dev_id,
            "mac": d["mac"],
            "router_bssid": d["router_bssid"],
            "online": online,
            "last_seen_sec": round(age, 1),
            "rssi": d["rssi"],
            "rate_fps": rate,
            "total_frames": d["total_frames"],
            "total_batches": d["total_batches"],
            "subcarriers_count": len(d["latest_subcarriers"]),
            "motion_score": d["motion_score"] if online else 0.0,
            "activity": d["activity"] if online else {"label": "OFFLINE", "detail": "Signal timed out", "level": "idle"},
            "is_simulated": d["is_simulated"],
        }
        devices_out.append(item)

        if not primary_subcarriers or online:
            primary_subcarriers = d["latest_subcarriers"]
            primary_history = list(d["history"])
            primary_activity = item["activity"]
            primary_score = item["motion_score"]

    return {
        "server_time": now,
        "any_online": any_online,
        "primary_activity": primary_activity,
        "primary_motion_score": primary_score,
        "subcarriers": primary_subcarriers,
        "history": primary_history,
        "devices": devices_out,
    }


HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Wi-Sense Cloud — Live CSI Sensing</title>
  <style>
    :root {
      --bg: #0b1120;
      --card: #111827;
      --border: #1f2937;
      --text: #f9fafb;
      --muted: #9ca3af;
      --accent: #38bdf8;
      --ok: #10b981;
      --warn: #f59e0b;
      --high: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 16px;
    }
    .container { max-width: 1080px; margin: 0 auto; }
    header {
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
      gap: 12px; padding-bottom: 16px; border-bottom: 1px solid var(--border); margin-bottom: 20px;
    }
    .brand { display: flex; align-items: center; gap: 10px; }
    .dot { width: 12px; height: 12px; border-radius: 50%; background: var(--muted); }
    .dot.live { background: var(--ok); box-shadow: 0 0 12px var(--ok); }
    h1 { font-size: 1.25rem; margin: 0; }
    .sub { color: var(--muted); font-size: 0.85rem; }
    .btn {
      background: #1d4ed8; color: white; border: none; border-radius: 8px;
      padding: 9px 14px; font-weight: 600; cursor: pointer; font-size: 0.85rem;
    }
    .btn:hover { background: #2563eb; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 14px; margin-bottom: 18px; }
    .card {
      background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px;
    }
    .label { font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }
    .val { font-size: 1.75rem; font-weight: 700; margin-top: 6px; }
    .badge {
      display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;
      margin-top: 6px;
    }
    .lvl-low { background: rgba(16,185,129,0.18); color: #34d399; }
    .lvl-medium { background: rgba(245,158,11,0.18); color: #fbbf24; }
    .lvl-high { background: rgba(239,68,68,0.2); color: #f87171; }
    .lvl-idle { background: rgba(156,163,175,0.15); color: #9ca3af; }
    canvas { width: 100%; height: 210px; display: block; margin-top: 10px; background: #070b14; border-radius: 8px; }
    table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 0.88rem; }
    th, td { text-align: left; padding: 10px 8px; border-bottom: 1px solid var(--border); }
    th { color: var(--muted); font-weight: 600; font-size: 0.78rem; text-transform: uppercase; }
    .charts { display: grid; grid-template-columns: 1fr; gap: 16px; margin-bottom: 18px; }
    @media (min-width: 820px) { .charts { grid-template-columns: 1.3fr 1fr; } }
    code { background: #1e293b; padding: 2px 6px; border-radius: 4px; font-size: 0.82rem; color: #7dd3fc; }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div class="brand">
        <div id="status-dot" class="dot"></div>
        <div>
          <h1>Wi-Sense Cloud CSI Monitor</h1>
          <div class="sub">Cloud API Processing &bull; Router TX &rarr; ESP32 RX Nodes</div>
        </div>
      </div>
      <div style="display:flex; gap:10px; align-items:center;">
        <button class="btn" onclick="sendTestBatch()">Simulate Test Batch</button>
      </div>
    </header>

    <div class="grid">
      <div class="card">
        <div class="label">Detected Room State</div>
        <div id="act-label" class="val" style="font-size:1.35rem;">OFFLINE</div>
        <span id="act-badge" class="badge lvl-idle">Waiting for ESP32</span>
      </div>
      <div class="card">
        <div class="label">Motion Variance Index</div>
        <div id="motion-score" class="val">0.00</div>
        <div class="sub">Thresholds: &ge;1.1 Presence &middot; &ge;3.2 Active</div>
      </div>
      <div class="card">
        <div class="label">Connected RX Nodes</div>
        <div id="nodes-online" class="val">0</div>
        <div id="total-frames" class="sub">0 frames processed</div>
      </div>
    </div>

    <div class="charts">
      <div class="card">
        <div class="label">Live Subcarrier Amplitudes (Latest Frame)</div>
        <canvas id="sub-canvas" width="640" height="210"></canvas>
      </div>
      <div class="card">
        <div class="label">Motion Energy Timeline (Cloud History)</div>
        <canvas id="hist-canvas" width="480" height="210"></canvas>
      </div>
    </div>

    <div class="card">
      <div class="label">Registered ESP32 RX Nodes (Ingest Endpoint: <code>POST /api/csi/ingest</code>)</div>
      <table>
        <thead>
          <tr>
            <th>Device ID</th>
            <th>Status</th>
            <th>RSSI</th>
            <th>Rate</th>
            <th>Motion</th>
            <th>Frames</th>
          </tr>
        </thead>
        <tbody id="dev-tbody">
          <tr><td colspan="6" class="sub">No boards have pushed data to the cloud yet.</td></tr>
        </tbody>
      </table>
    </div>
  </div>

  <script>
    const subCanvas = document.getElementById('sub-canvas');
    const subCtx = subCanvas.getContext('2d');
    const histCanvas = document.getElementById('hist-canvas');
    const histCtx = histCanvas.getContext('2d');

    function drawSubcarriers(amps) {
      const w = subCanvas.width, h = subCanvas.height;
      subCtx.clearRect(0, 0, w, h);
      if (!amps || amps.length === 0) return;
      const bw = w / amps.length;
      const maxAmp = Math.max(45, ...amps);
      for (let i = 0; i < amps.length; i++) {
        const bh = Math.min(h - 10, (amps[i] / maxAmp) * (h - 10));
        subCtx.fillStyle = `hsl(${195 + (i / amps.length) * 45}, 90%, 55%)`;
        subCtx.fillRect(i * bw, h - bh, Math.max(1.5, bw - 1), bh);
      }
    }

    function drawHistory(hist) {
      const w = histCanvas.width, h = histCanvas.height;
      histCtx.clearRect(0, 0, w, h);
      if (!hist || hist.length < 2) return;
      const maxS = Math.max(5.0, ...hist.map(p => p.score));
      histCtx.strokeStyle = '#38bdf8';
      histCtx.lineWidth = 2.5;
      histCtx.beginPath();
      hist.forEach((p, idx) => {
        const x = (idx / (hist.length - 1)) * (w - 20) + 10;
        const y = h - 12 - (p.score / maxS) * (h - 24);
        if (idx === 0) histCtx.moveTo(x, y); else histCtx.lineTo(x, y);
      });
      histCtx.stroke();
    }

    async function sendTestBatch() {
      const frames = [];
      for (let f = 0; f < 15; f++) {
        const iq = [];
        for (let k = 0; k < 64; k++) {
          const base = 18 + Math.sin(k * 0.25) * 8 + (Math.random() - 0.5) * 14;
          iq.push(Math.round(base), Math.round((Math.random() - 0.5) * 10));
        }
        frames.push({ seq: f, ts_us: Date.now() * 1000, rssi: -55, iq });
      }
      await fetch('/api/csi/ingest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          device_id: 'sim-test-node',
          mac: '00:11:22:33:44:55',
          rssi: -55,
          is_simulated: true,
          frames
        })
      });
      poll();
    }

    async function poll() {
      try {
        const res = await fetch('/api/live');
        const data = await res.json();
        document.getElementById('status-dot').className = 'dot' + (data.any_online ? ' live' : '');
        const act = data.primary_activity || { label: 'OFFLINE', detail: '', level: 'idle' };
        document.getElementById('act-label').innerText = act.label;
        const badge = document.getElementById('act-badge');
        badge.innerText = act.detail;
        badge.className = 'badge lvl-' + (act.level || 'idle');
        document.getElementById('motion-score').innerText = (data.primary_motion_score || 0).toFixed(2);

        const onlineCount = data.devices.filter(d => d.online).length;
        const totalFrames = data.devices.reduce((acc, d) => acc + d.total_frames, 0);
        document.getElementById('nodes-online').innerText = onlineCount;
        document.getElementById('total-frames').innerText = `${totalFrames.toLocaleString()} frames processed`;

        drawSubcarriers(data.subcarriers);
        drawHistory(data.history);

        const tbody = document.getElementById('dev-tbody');
        if (data.devices.length === 0) {
          tbody.innerHTML = '<tr><td colspan="6" class="sub">No boards have pushed data to the cloud yet.</td></tr>';
        } else {
          tbody.innerHTML = data.devices.map(d => `
            <tr>
              <td><strong>${d.device_id}</strong> ${d.is_simulated ? '<span class="sub">(SIM)</span>' : ''}</td>
              <td>${d.online ? '<span style="color:#34d399;">ONLINE</span>' : '<span style="color:#9ca3af;">OFFLINE</span>'}</td>
              <td>${d.rssi} dBm</td>
              <td>${d.rate_fps} fps</td>
              <td>${d.motion_score.toFixed(2)}</td>
              <td>${d.total_frames.toLocaleString()}</td>
            </tr>
          `).join('');
        }
      } catch (e) {
        console.error(e);
      }
    }

    poll();
    setInterval(poll, 700);
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index():
    return HTML_PAGE
