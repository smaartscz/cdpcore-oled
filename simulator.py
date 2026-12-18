#!/usr/bin/env python3
"""Zero-hardware PC Simulator for cdpcore-oled.

Runs a mock CDPcore HTTP API + control dashboard on http://127.0.0.1:8000,
alongside the real cdpcore-oled.py (OLED_SIMULATE=1) and web_ui.py (port 8090).
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
import urllib.error
import urllib.request
from urllib.parse import urlparse, urlunparse

from runtime_ipc import get_runtime_dir, read_json_safe

API_PORT = 8000
WEB_PORT = 8090
IPC_PORT = 8091

ALBUMS: dict[str, dict[str, Any]] = {
    "bmth": {
        "disc_id": "sim-bmth-tts-2015",
        "artist": "Bring Me the Horizon",
        "album": "That's the Spirit",
        "tracks": [
            ("Doomed", 274),
            ("Happy Song", 239),
            ("Throne", 191),
            ("True Friends", 232),
            ("Follow You", 231),
        ],
    },
    "kryl": {
        "disc_id": "sim-kryl-bzb-1969",
        "artist": "Karel Kryl",
        "album": "Bratříčku, zavírej vrátka",
        "tracks": [
            ("Bratříčku, zavírej vrátka", 142),
            ("Král a klaun", 238),
            ("Salome", 185),
            ("Veličenstvo kat", 295),
            ("Neznámý vojín s dlouhým názvem skladby", 264),
        ],
    },
}

DASHBOARD_HTML = r"""<!doctype html>
<html lang="cs">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>CDPcore OLED — PC Simulátor</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #111317;
      --card: #1a1e25;
      --border: #2c3340;
      --text: #e8ecf2;
      --muted: #98a2b3;
      --accent: #38bdf8;
      --danger: #f87171;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 20px;
      font-family: system-ui, -apple-system, Segoe UI, sans-serif;
      background: var(--bg);
      color: var(--text);
    }
    .wrap { max-width: 960px; margin: 0 auto; display: grid; gap: 16px; }
    header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }
    h1 { margin: 0; font-size: 20px; }
    a.link {
      color: var(--accent);
      text-decoration: none;
      border: 1px solid var(--border);
      padding: 6px 12px;
      border-radius: 6px;
      background: var(--card);
      font-size: 13px;
    }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
    }
    .card h2 { margin: 0 0 10px; font-size: 13px; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); }
    .oled-stage {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 10px;
      padding: 18px;
      background: #000;
      border-radius: 8px;
      border: 2px solid #2b313c;
    }
    #oled-live {
      width: 384px;
      height: 192px;
      max-width: 100%;
      image-rendering: pixelated;
      background: #000;
      transition: opacity 0.2s linear;
    }
    .meta { font-size: 13px; color: var(--muted); text-align: center; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; }
    .btns { display: flex; flex-wrap: wrap; gap: 8px; }
    button {
      background: #252c38;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 12px;
      font-size: 13px;
      cursor: pointer;
    }
    button:hover { border-color: var(--accent); }
    button.active { background: #14364a; border-color: var(--accent); color: #bfe9ff; }
    button.danger { border-color: #5c2b2b; color: #fecaca; }
    .row { display: flex; align-items: center; gap: 10px; margin-top: 10px; font-size: 13px; }
    input[type="range"] { flex: 1; }
    .val { min-width: 44px; text-align: right; color: var(--muted); }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>CDPcore OLED — PC Simulátor (bez HW)</h1>
      <a class="link" href="http://127.0.0.1:8090" target="_blank" rel="noopener">Otevřít OLED WebUI (:8090) →</a>
    </header>

    <div class="card">
      <div class="oled-stage">
        <img id="oled-live" width="384" height="192" alt="Živý náhled OLED displeje">
        <div class="meta" id="sim-meta">Načítám stav simulátoru…</div>
        <div class="meta" id="oled-meta"></div>
      </div>
    </div>

    <div class="grid">
      <div class="card">
        <h2>Přehrávání</h2>
        <div class="btns">
          <button onclick="apiPost('/play')">▶ Play</button>
          <button onclick="apiPost('/pause')">⏸ Pause</button>
          <button onclick="apiPost('/stop')">⏹ Stop</button>
          <button onclick="apiPost('/prev')">⏮ Prev</button>
          <button onclick="apiPost('/next')">⏭ Next</button>
          <button onclick="apiPost('/eject')">⏏ Eject</button>
        </div>
        <div class="row">
          <span>Pozice</span>
          <input id="seek-slider" type="range" min="0" max="274" value="0">
          <span class="val" id="seek-val">0:00</span>
        </div>
        <div class="row">
          <span>Hlasitost</span>
          <input id="vol-slider" type="range" min="0" max="100" value="45">
          <span class="val" id="vol-val">45%</span>
          <button onclick="apiPost('/mute')">Mute</button>
        </div>
      </div>

      <div class="card">
        <h2>Repeat (cdpcore)</h2>
        <div class="btns">
          <button onclick="setRepeat('off', 'off')">Off</button>
          <button onclick="setRepeat('all', 'off')">CD ∞</button>
          <button onclick="setRepeat('once', 'off')">CD 1×</button>
          <button onclick="setRepeat('off', 'all')">Track ∞</button>
          <button onclick="setRepeat('off', 'once')">Track 1×</button>
        </div>
        <h2 style="margin-top:16px;">Alba (presety)</h2>
        <div class="btns">
          <button onclick="setSim({preset:'bmth', state:'playing', physical_disc:'audio', cover_enabled:true, error:null})">BMTH — That's the Spirit</button>
          <button onclick="setSim({preset:'kryl', state:'playing', physical_disc:'audio', cover_enabled:true, error:null})">Karel Kryl (diakritika)</button>
        </div>
      </div>

      <div class="card">
        <h2>Mechanika a chyby</h2>
        <div class="btns">
          <button onclick="setSim({state:'playing', physical_disc:'audio', loading:false, error:null, offline:false, cover_enabled:true, c2_frames:0})">Audio CD</button>
          <button id="nocover-btn" onclick="toggleCover()">Bez obalu (CD fallback)</button>
          <button onclick="setSim({state:'idle', physical_disc:'empty', loading:false, error:null, offline:false, c2_frames:0})">Prázdná</button>
          <button onclick="setSim({state:'open', physical_disc:'tray_open', loading:false, error:null, offline:false, c2_frames:0})">Otevřená</button>
          <button onclick="setSim({state:'loading', physical_disc:'not_ready', loading:true, error:null, offline:false})">Načítám</button>
          <button onclick="setSim({state:'idle', physical_disc:'non_audio', loading:false, error:null, offline:false, c2_frames:0})">Datové DVD</button>
          <button onclick="setSim({state:'idle', physical_disc:'disconnected', loading:false, error:null, offline:false, c2_frames:0})">Odpojená mechanika</button>
          <button id="c2-btn" onclick="toggleC2()">C2 chyby (12)</button>
          <button id="err-btn" class="danger" onclick="toggleError()">Chyba mechaniky</button>
          <button id="offline-btn" class="danger" onclick="toggleOffline()">API offline</button>
        </div>
      </div>

      <div class="card">
        <h2>Virtuální IR ovladač (UDP :8091)</h2>
        <div class="btns">
          <button onclick="sendIr('toggle_display_mode')">BIG / Normal</button>
          <button onclick="sendIr('toggle_time')">Čas + / −</button>
          <button onclick="sendIr('power')">Standby</button>
          <button onclick="sendIr('prev')">Skip −</button>
          <button onclick="sendIr('next')">Skip +</button>
          <button onclick="sendIr('volume_down')">Vol −</button>
          <button onclick="sendIr('volume_up')">Vol +</button>
          <button onclick="sendIr('mute')">Mute</button>
          <button onclick="sendIr('repeat_disc')">Repeat CD</button>
          <button onclick="sendIr('repeat_track')">Repeat Track</button>
        </div>
      </div>
    </div>
  </div>

  <script>
    const img = document.getElementById('oled-live');
    const meta = document.getElementById('sim-meta');
    const oledMeta = document.getElementById('oled-meta');
    const seekSlider = document.getElementById('seek-slider');
    const seekVal = document.getElementById('seek-val');
    const volSlider = document.getElementById('vol-slider');
    const volVal = document.getElementById('vol-val');
    const c2Btn = document.getElementById('c2-btn');
    const nocoverBtn = document.getElementById('nocover-btn');
    const errBtn = document.getElementById('err-btn');
    const offlineBtn = document.getElementById('offline-btn');
    let draggingSeek = false;
    let draggingVol = false;
    let curState = { c2_frames: 0, cover_enabled: true, error: null, offline: false };

    function fmt(sec) {
      sec = Math.max(0, Math.floor(sec || 0));
      const m = Math.floor(sec / 60);
      const s = sec % 60;
      return `${m}:${String(s).padStart(2, '0')}`;
    }

    async function apiPost(path, body = {}) {
      await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      refreshMeta();
    }

    function setRepeat(disc, track) {
      apiPost('/repeat', { repeat_disc: disc, repeat_track: track });
    }

    function setSim(patch) {
      apiPost('/sim/state', patch);
    }

    function sendIr(action) {
      apiPost('/sim/ir', { action });
    }

    function toggleC2() {
      setSim({ c2_frames: curState.c2_frames > 0 ? 0 : 12, error: null, offline: false });
    }

    function toggleError() {
      if (curState.error) {
        setSim({ error: null, error_message: null, offline: false });
      } else {
        setSim({ error: 'read_error', error_message: 'Nelze přečíst sektor', offline: false });
      }
    }

    function toggleOffline() {
      setSim({ offline: !curState.offline });
    }

    function toggleCover() {
      setSim({ cover_enabled: !curState.cover_enabled, offline: false });
    }

    seekSlider.addEventListener('pointerdown', () => { draggingSeek = true; });
    seekSlider.addEventListener('change', () => {
      draggingSeek = false;
      setSim({ elapsed: Number(seekSlider.value) });
    });
    volSlider.addEventListener('pointerdown', () => { draggingVol = true; });
    volSlider.addEventListener('change', () => {
      draggingVol = false;
      apiPost('/volume', { volume: Number(volSlider.value) });
    });

    function refreshPreview() {
      const next = new Image();
      next.onload = () => { img.src = next.src; };
      next.src = `http://127.0.0.1:8090/api/preview.png?t=${Date.now()}`;
    }

    async function refreshMeta() {
      try {
        const res = await fetch('/sim/info');
        const s = await res.json();
        curState = s;
        if (c2Btn) {
          c2Btn.classList.toggle('active', (s.c2_frames || 0) > 0);
          c2Btn.textContent = (s.c2_frames || 0) > 0 ? `C2 chyby: ${s.c2_frames} (vypnout)` : 'C2 chyby (12)';
        }
        if (errBtn) {
          errBtn.classList.toggle('active', Boolean(s.error));
          errBtn.textContent = s.error ? 'Chyba mechaniky (zrušit)' : 'Chyba mechaniky';
        }
        if (offlineBtn) {
          offlineBtn.classList.toggle('active', Boolean(s.offline));
          offlineBtn.textContent = s.offline ? 'API offline (obnovit)' : 'API offline';
        }
        if (nocoverBtn) {
          nocoverBtn.classList.toggle('active', s.cover_enabled === false);
          nocoverBtn.textContent = s.cover_enabled === false ? 'Bez obalu (zobrazit obal)' : 'Bez obalu (CD fallback)';
        }
        const prefix = s.remote_target ? `[Vzdálený: ${s.remote_target}] · ` : '';
        meta.textContent = `${prefix}Stav: ${s.offline ? 'OFFLINE' : s.state} · Skladba: ${s.track_number}/${s.tracks_total} ${s.track_title} · Repeat: CD=${s.repeat_disc}, TRK=${s.repeat_track} · Hlasitost: ${s.volume}%${s.muted ? ' (mute)' : ''}${s.c2_frames ? ' · C2=' + s.c2_frames : ''}${s.error ? ' · ERR=' + s.error : ''}`;
        if (!draggingSeek) {
          seekSlider.max = Math.max(1, s.duration || 1);
          seekSlider.value = Math.min(s.elapsed || 0, seekSlider.max);
          seekVal.textContent = fmt(s.elapsed || 0);
        }
        if (!draggingVol) {
          volSlider.value = s.volume;
          volVal.textContent = `${s.volume}%`;
        }
      } catch (_) {
        meta.textContent = 'Simulátor nedostupný.';
      }
      try {
        const ores = await fetch('/sim/oled-status');
        const oled = await ores.json();
        if (oled.is_asleep) {
          img.style.opacity = '0';
          if (oledMeta) oledMeta.textContent = 'OLED: VYPNUTO (Standby / Sleep)';
        } else {
          const c = typeof oled.contrast === 'number' ? oled.contrast : 70;
          const opacity = Math.max(0.18, Math.min(1.0, 0.18 + (c / 255) * 0.82));
          img.style.opacity = String(opacity);
          if (oledMeta) {
            const modeLabel = oled.display_mode === 'big' ? 'BIG MODE' : 'Standard';
            oledMeta.textContent = `OLED: ${modeLabel} · Jas: ${c}/255${oled.is_dimmed ? ' (útlum)' : ''}`;
          }
        }
      } catch (_) {}
    }

    setInterval(refreshPreview, 120);
    setInterval(refreshMeta, 300);
    refreshPreview();
    refreshMeta();
  </script>
</body>
</html>
"""


class SimulatorState:
    """Thread-safe mock state matching cdpcore /status schema."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.preset = "bmth"
        self.state = "playing"
        self.track_idx = 0
        self.elapsed = 12
        self.volume = 45
        self.muted = False
        self.repeat_disc = "off"
        self.repeat_track = "off"
        self.physical_disc = "audio"
        self.loading = False
        self.buffering = False
        self.c2_frames = 0
        self.error: str | None = None
        self.error_message: str | None = None
        self.offline = False
        self.cover_enabled = True

    def _current_album(self) -> dict[str, Any]:
        return ALBUMS[self.preset]

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            alb = self._current_album()
            tracks = alb["tracks"]
            idx = max(0, min(len(tracks) - 1, self.track_idx))
            title, duration = tracks[idx]
            return {
                "state": self.state,
                "track_number": idx + 1,
                "track_title": title,
                "elapsed": self.elapsed,
                "duration": duration,
                "album": alb["album"],
                "artist": alb["artist"],
                "cover_url": f"http://127.0.0.1:{API_PORT}/cover" if self.cover_enabled else "",
                "disc_id": alb["disc_id"],
                "tracks_total": len(tracks),
                "loading": self.loading,
                "buffering": self.buffering,
                "alsa_device": "sim:0,0",
                "audio_state": "usb_single",
                "error": self.error,
                "error_message": self.error_message,
                "read_errors": 0,
                "c2_frames": self.c2_frames,
                "c2_available": True,
                "read_mode": "continuous",
                "volume": self.volume,
                "muted": self.muted,
                "repeat_disc": self.repeat_disc,
                "repeat_track": self.repeat_track,
                "physical_disc": self.physical_disc,
                "offline": self.offline,
                "cover_enabled": self.cover_enabled,
            }

    def tick(self) -> None:
        with self.lock:
            if self.offline or self.state != "playing" or self.error:
                return
            tracks = self._current_album()["tracks"]
            _, duration = tracks[self.track_idx]
            self.elapsed += 1
            if self.elapsed < duration:
                return
            self.elapsed = 0
            if self.repeat_track == "all":
                return
            if self.repeat_track == "once":
                self.repeat_track = "off"
                return
            if self.track_idx + 1 < len(tracks):
                self.track_idx += 1
                return
            if self.repeat_disc == "all":
                self.track_idx = 0
            elif self.repeat_disc == "once":
                self.repeat_disc = "off"
                self.track_idx = 0
            else:
                self.state = "stopped"
                self.track_idx = 0

    def next_track(self) -> None:
        with self.lock:
            tracks = self._current_album()["tracks"]
            self.track_idx = (self.track_idx + 1) % len(tracks)
            self.elapsed = 0

    def prev_track(self) -> None:
        with self.lock:
            tracks = self._current_album()["tracks"]
            self.track_idx = (self.track_idx - 1) % len(tracks)
            self.elapsed = 0

    def apply_patch(self, data: dict[str, Any]) -> None:
        with self.lock:
            if "preset" in data and data["preset"] in ALBUMS:
                self.preset = str(data["preset"])
                self.track_idx = 0
                self.elapsed = 0
                self.c2_frames = 0
            for key in ("state", "physical_disc"):
                if key in data and isinstance(data[key], str):
                    setattr(self, key, data[key])
            for key in ("loading", "buffering", "offline", "cover_enabled", "muted"):
                if key in data:
                    setattr(self, key, bool(data[key]))
            if "c2_frames" in data:
                self.c2_frames = max(0, int(data["c2_frames"]))
            if "elapsed" in data:
                _, duration = self._current_album()["tracks"][self.track_idx]
                self.elapsed = max(0, min(duration, int(data["elapsed"])))
            if "error" in data:
                self.error = str(data["error"]) if data["error"] else None
                if self.error is None:
                    self.error_message = None
            if "error_message" in data:
                self.error_message = str(data["error_message"]) if data["error_message"] else None


def _get_configured_api_base(repo_dir: Path) -> str:
    """Return configured CDPCORE_API_URL base (scheme://netloc) from .env."""
    raw_url = f"http://127.0.0.1:{API_PORT}/status"
    env_file = repo_dir / ".env"
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if s.startswith("CDPCORE_API_URL="):
                    val = s.partition("=")[2].strip().strip('"').strip("'")
                    if val:
                        raw_url = val
                        break
        except OSError:
            pass
    parsed = urlparse(raw_url)
    if not parsed.scheme or not parsed.netloc:
        return f"http://127.0.0.1:{API_PORT}"
    return urlunparse((parsed.scheme, parsed.netloc, "", "", "", ""))


def _is_local_mock_api(api_base: str) -> bool:
    parsed = urlparse(api_base)
    return parsed.hostname in ("127.0.0.1", "localhost") and (parsed.port or 80) == API_PORT


def send_ipc_ir(action: str, sim: SimulatorState) -> None:
    """Send UDP IPC ir_action event to cdpcore-oled.py and forward API calls when remote."""
    payload: dict[str, Any] = {"event": "ir_action", "action": action}
    repo_dir = Path(__file__).resolve().parent
    api_base = _get_configured_api_base(repo_dir)
    backend_actions = {
        "next", "prev", "volume_up", "volume_down", "mute",
        "repeat_disc", "repeat_track", "play_pause", "play", "pause", "stop", "eject",
    }

    if not _is_local_mock_api(api_base) and action in backend_actions:
        status: dict[str, Any] = {}
        try:
            with urllib.request.urlopen(f"{api_base}/status", timeout=2.0) as resp:
                status = json.loads(resp.read().decode("utf-8"))
        except Exception:
            status = read_json_safe(get_runtime_dir(repo_dir) / "status.json")

        endpoint = action
        body: dict[str, Any] | None = None
        if action == "play_pause":
            endpoint = "pause" if str(status.get("state") or "").lower() == "playing" else "play"
        elif action in ("volume_up", "volume_down"):
            cur = status.get("volume")
            cur_vol = int(round(float(cur))) if cur is not None else 50
            new_vol = max(0, min(100, cur_vol + (5 if action == "volume_up" else -5)))
            endpoint = "volume"
            body = {"volume": new_vol}
            payload["volume"] = new_vol
        elif action == "mute":
            payload["muted"] = not bool(status.get("muted", False))
        elif action in ("repeat_disc", "repeat_track"):
            cycle = ("off", "all", "once")
            if action == "repeat_disc":
                cur = str(status.get("repeat_disc") or "off").lower()
                next_disc = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else "all"
                next_track = "off"
            else:
                cur = str(status.get("repeat_track") or "off").lower()
                next_disc = "off"
                next_track = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else "all"
            endpoint = "repeat"
            body = {"repeat_disc": next_disc, "repeat_track": next_track}
            payload["repeat_disc"] = next_disc
            payload["repeat_track"] = next_track

        req = urllib.request.Request(
            f"{api_base}/{endpoint}",
            data=json.dumps(body).encode("utf-8") if body is not None else b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=2.0) as _r:
                _r.read()
        except Exception:
            pass
    else:
        with sim.lock:
            if action in ("volume_up", "volume_down"):
                delta = 5 if action == "volume_up" else -5
                sim.volume = max(0, min(100, sim.volume + delta))
                payload["volume"] = sim.volume
            elif action == "mute":
                sim.muted = not sim.muted
                payload["muted"] = sim.muted
            elif action == "next":
                tracks = sim._current_album()["tracks"]
                sim.track_idx = (sim.track_idx + 1) % len(tracks)
                sim.elapsed = 0
            elif action == "prev":
                tracks = sim._current_album()["tracks"]
                sim.track_idx = (sim.track_idx - 1) % len(tracks)
                sim.elapsed = 0
            elif action in ("repeat_disc", "repeat_track"):
                cycle = ("off", "all", "once")
                if action == "repeat_disc":
                    cur = sim.repeat_disc if sim.repeat_disc in cycle else "off"
                    sim.repeat_disc = cycle[(cycle.index(cur) + 1) % len(cycle)]
                    sim.repeat_track = "off"
                else:
                    cur = sim.repeat_track if sim.repeat_track in cycle else "off"
                    sim.repeat_track = cycle[(cycle.index(cur) + 1) % len(cycle)]
                    sim.repeat_disc = "off"
                payload["repeat_disc"] = sim.repeat_disc
                payload["repeat_track"] = sim.repeat_track

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(json.dumps(payload).encode("utf-8"), ("127.0.0.1", IPC_PORT))
    finally:
        sock.close()


def _proxy_remote_json(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Forward GET/POST JSON request to remote cdpcore backend."""
    data_bytes = json.dumps(payload).encode("utf-8") if method == "POST" else None
    headers = {"Content-Type": "application/json"} if method == "POST" else {}
    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {"ok": True})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"error": raw or str(exc)}
    except Exception as exc:
        return 502, {"error": str(exc)}


def make_handler(sim: SimulatorState) -> type[BaseHTTPRequestHandler]:
    class SimHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            pass

        def _send_json(self, obj: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/":
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/status":
                snap = sim.snapshot()
                if snap["offline"]:
                    self._send_json({"error": "simulated offline"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self._send_json(snap)
                return
            if path == "/sim/info":
                api_base = _get_configured_api_base(Path(__file__).resolve().parent)
                if not _is_local_mock_api(api_base):
                    code, remote = _proxy_remote_json(f"{api_base}/status", method="GET")
                    if code == 200 and isinstance(remote, dict):
                        remote["remote_target"] = api_base
                        remote["offline"] = False
                        self._send_json(remote)
                    else:
                        self._send_json({
                            "offline": True,
                            "remote_target": api_base,
                            "state": "offline",
                            "volume": 0,
                            "muted": False,
                            "repeat_disc": "off",
                            "repeat_track": "off",
                            "track_number": 0,
                            "tracks_total": 0,
                            "track_title": "",
                        })
                    return
                self._send_json(sim.snapshot())
                return
            if path == "/sim/oled-status":
                repo_dir = Path(__file__).resolve().parent
                self._send_json(read_json_safe(get_runtime_dir(repo_dir) / "status.json"))
                return
            if path == "/repeat":
                snap = sim.snapshot()
                self._send_json({"repeat_disc": snap["repeat_disc"], "repeat_track": snap["repeat_track"]})
                return
            if path == "/cover":
                self.send_response(HTTPStatus.NOT_FOUND)
                self.end_headers()
                return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            data = self._read_json()
            proxy_paths = ("/play", "/pause", "/stop", "/next", "/prev", "/eject", "/volume", "/mute", "/repeat")
            if path in proxy_paths:
                api_base = _get_configured_api_base(Path(__file__).resolve().parent)
                if not _is_local_mock_api(api_base):
                    code, remote = _proxy_remote_json(f"{api_base}{path}", method="POST", payload=data)
                    self._send_json(remote, HTTPStatus(code))
                    return
            if path == "/play":
                with sim.lock:
                    sim.state = "playing"
                    sim.physical_disc = "audio"
                    sim.error = None
                self._send_json(sim.snapshot())
                return
            if path == "/pause":
                with sim.lock:
                    sim.state = "paused"
                self._send_json(sim.snapshot())
                return
            if path == "/stop":
                with sim.lock:
                    sim.state = "stopped"
                    sim.elapsed = 0
                self._send_json(sim.snapshot())
                return
            if path == "/next":
                sim.next_track()
                self._send_json(sim.snapshot())
                return
            if path == "/prev":
                sim.prev_track()
                self._send_json(sim.snapshot())
                return
            if path == "/eject":
                with sim.lock:
                    sim.state = "open"
                    sim.physical_disc = "tray_open"
                    sim.repeat_disc = "off"
                    sim.repeat_track = "off"
                    sim.elapsed = 0
                self._send_json(sim.snapshot())
                return
            if path == "/volume":
                with sim.lock:
                    vol = int(data.get("volume", sim.volume))
                    sim.volume = max(0, min(100, vol))
                self._send_json(sim.snapshot())
                return
            if path == "/mute":
                with sim.lock:
                    sim.muted = not sim.muted
                self._send_json(sim.snapshot())
                return
            if path == "/repeat":
                r_disc = str(data.get("repeat_disc", "off")).lower()
                r_track = str(data.get("repeat_track", "off")).lower()
                if r_disc not in ("off", "all", "once") or r_track not in ("off", "all", "once"):
                    self._send_json({"error": "Invalid repeat value"}, HTTPStatus.UNPROCESSABLE_ENTITY)
                    return
                if r_disc != "off" and r_track != "off":
                    self._send_json({"error": "Mutual exclusion violated"}, HTTPStatus.UNPROCESSABLE_ENTITY)
                    return
                with sim.lock:
                    sim.repeat_disc = r_disc
                    sim.repeat_track = r_track
                self._send_json(sim.snapshot())
                return
            if path == "/sim/state":
                sim.apply_patch(data)
                if "cover_enabled" in data or "preset" in data:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    try:
                        sock.sendto(json.dumps({"event": "reload_cover"}).encode("utf-8"), ("127.0.0.1", IPC_PORT))
                    finally:
                        sock.close()
                self._send_json(sim.snapshot())
                return
            if path == "/sim/ir":
                action = str(data.get("action") or "").strip()
                if not action:
                    self._send_json({"error": "Missing action"}, HTTPStatus.BAD_REQUEST)
                    return
                send_ipc_ir(action, sim)
                self._send_json({"ok": True, "action": action})
                return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return SimHandler


def main() -> int:
    repo_dir = Path(__file__).resolve().parent
    sim = SimulatorState()
    stop_event = threading.Event()

    def ticker() -> None:
        while not stop_event.wait(1.0):
            sim.tick()

    threading.Thread(target=ticker, daemon=True).start()
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer(("127.0.0.1", API_PORT), make_handler(sim))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    child_env = dict(os.environ)
    child_env.update({
        "OLED_SIMULATE": "1",
        "CDPCORE_API_URL": f"http://127.0.0.1:{API_PORT}/status",
        "OLED_WEB_PORT": str(WEB_PORT),
        "OLED_IPC_PORT": str(IPC_PORT),
        "OLED_IDLE_SLEEP_SEC": "0",
    })

    procs = [
        subprocess.Popen([sys.executable, str(repo_dir / "cdpcore-oled.py")], env=child_env, cwd=str(repo_dir)),
        subprocess.Popen([sys.executable, str(repo_dir / "web_ui.py")], env=child_env, cwd=str(repo_dir)),
    ]

    def handle_exit(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, handle_exit)
    signal.signal(signal.SIGTERM, handle_exit)

    print(f"Simulátor běží:")
    print(f"  Ovládací panel + OLED náhled: http://127.0.0.1:{API_PORT}")
    print(f"  OLED WebUI nastavení:         http://127.0.0.1:{WEB_PORT}")
    print("Ukončíte přes Ctrl+C.")

    try:
        while not stop_event.is_set():
            if any(p.poll() is not None for p in procs):
                break
            time.sleep(0.3)
    finally:
        stop_event.set()
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
