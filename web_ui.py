#!/usr/bin/env python3
"""Lightweight WebGUI settings & IR learning server for cdpcore-oled."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from typing import Any, Callable
import urllib.request
from urllib.parse import parse_qs, unquote, urlparse

from PIL import Image, ImageOps

from ir_control import (
    DEFAULT_KEYMAP,
    IR_NAME_HINTS,
    find_ir_device,
    list_input_devices,
    load_ir_keymap,
    save_ir_keymap,
)
from runtime_ipc import (
    atomic_write_json,
    get_runtime_dir,
    load_env_file,
    read_json_safe,
    send_oled_event,
)

UPDATE_CACHE_DIR = Path(os.environ.get("CDPCORE_OLED_CACHE_DIR", "/var/cache/cdpcore-oled"))
RELEASE_REPO = os.environ.get("CDPCORE_OLED_RELEASE_REPO", "smaartscz/cdpcore-oled").strip()

ENV_KEYS = (
    "OLED_I2C_PORT",
    "OLED_I2C_ADDRESS",
    "OLED_I2C_FAST_MODE",
    "OLED_CONTRAST",
    "OLED_PLAYBACK_DIM_SEC",
    "OLED_IDLE_SLEEP_SEC",
    "OLED_DISC_WELCOME_SEC",
    "OLED_TIME_MODE",
    "OLED_RENDER_MODE",
    "OLED_DISPLAY_MODE",
    "OLED_FIRST_BOOT_MESSAGE",
    "OLED_FIRST_BOOT_DURATION_SEC",
    "OLED_NIGHT_SCHEDULE_ENABLED",
    "OLED_NIGHT_START",
    "OLED_NIGHT_END",
    "OLED_NIGHT_CONTRAST",
    "OLED_WEB_PORT",
    "CDPCORE_API_URL",
    "CD_DEVICE",
    "DISCOGS_TOKEN",
    "IR_ENABLED",
    "IR_DEVICE",
)

MANAGED_SERVICES = (
    "cdpcore-oled.service",
    "cdpcore-oled-ir.service",
    "cdpcore-oled-web.service",
)

DEMO_SCREENS = (
    ("pattern", "Testovací vzor (128×64)"),
    ("playing", "Přehrávání"),
    ("vu", "VU metr (retro Hi-Fi)"),
    ("first_boot", "Uvítací věnování (první boot)"),
    ("welcome", "Uvítací karta CD"),
    ("paused", "Pauza"),
    ("skip_next", "Další skladba (Skip)"),
    ("skip_prev", "Předchozí skladba (Back)"),
    ("inserting", "Vkládání disku"),
    ("loading", "Načítám CD"),
    ("tray_open", "Otevřená mechanika"),
    ("truly_empty", "Žádné CD"),
    ("drive_disconnected", "Odpojená mechanika"),
    ("non_audio", "Nepodporovaný disk"),
    ("connecting", "Připojování k API"),
    ("api_timeout", "Chyba spojení"),
    ("error", "Chyba mechaniky"),
    ("shutdown", "Vypínání (CRT animace)"),
)

IR_ACTIONS = (
    ("play_pause", "Play / Pause"),
    ("play", "Play"),
    ("pause", "Pause"),
    ("stop", "Stop"),
    ("next", "Další skladba"),
    ("prev", "Předchozí skladba"),
    ("seek_fwd", "Přetočit vpřed"),
    ("seek_back", "Přetočit vzad"),
    ("eject", "Vysunout CD (Eject)"),
    ("volume_up", "Hlasitost +"),
    ("volume_down", "Hlasitost −"),
    ("mute", "Ztlumit (Mute)"),
    ("repeat_disc", "Opakování CD (vyp / vše / 1×)"),
    ("repeat_track", "Opakování skladby (vyp / vše / 1×)"),
    ("toggle_time", "Přepnout čas (uplynulý / zbývající)"),
    ("toggle_display_mode", "Přepnout režim displeje (Standardní / BIG MODE)"),
    ("power", "Standby displeje (Zap/Vyp)"),
    ("shutdown", "Bezpečně vypnout systém (Poweroff)"),
)

HTML_PAGE = r"""<!doctype html>
<html lang="cs">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>CDPcore OLED – Nastavení</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg-light: #f4f6f9;
      --bg-dark: #111418;
      --card-light: #ffffff;
      --card-dark: #1b2028;
      --text-light: #1a1f25;
      --text-dark: #e6ebf1;
      --muted-light: #59636e;
      --muted-dark: #939ead;
      --border-light: #d0d7de;
      --border-dark: #303845;
      --brand-light: #0969da;
      --brand-dark: #4493f8;
      --brand-text-light: #ffffff;
      --brand-text-dark: #0d1117;
      --ok-bg-light: #dafbe1;
      --ok-bg-dark: #132e1e;
      --err-bg-light: #ffebe9;
      --err-bg-dark: #3b181b;

      --bg: var(--bg-light);
      --card: var(--card-light);
      --text: var(--text-light);
      --muted: var(--muted-light);
      --border: var(--border-light);
      --brand: var(--brand-light);
      --brand-text: var(--brand-text-light);
      --ok-bg: var(--ok-bg-light);
      --err-bg: var(--err-bg-light);
    }

    @media (prefers-color-scheme: dark) {
      :root {
        --bg: var(--bg-dark);
        --card: var(--card-dark);
        --text: var(--text-dark);
        --muted: var(--muted-dark);
        --border: var(--border-dark);
        --brand: var(--brand-dark);
        --brand-text: var(--brand-text-dark);
        --ok-bg: var(--ok-bg-dark);
        --err-bg: var(--err-bg-dark);
      }
    }

    @supports (color: light-dark(white, black)) {
      :root {
        --bg: light-dark(var(--bg-light), var(--bg-dark));
        --card: light-dark(var(--card-light), var(--card-dark));
        --text: light-dark(var(--text-light), var(--text-dark));
        --muted: light-dark(var(--muted-light), var(--muted-dark));
        --border: light-dark(var(--border-light), var(--border-dark));
        --brand: light-dark(var(--brand-light), var(--brand-dark));
        --brand-text: light-dark(var(--brand-text-light), var(--brand-text-dark));
        --ok-bg: light-dark(var(--ok-bg-light), var(--ok-bg-dark));
        --err-bg: light-dark(var(--err-bg-light), var(--err-bg-dark));
        accent-color: var(--brand);
      }
    }

    *, *::before, *::after { box-sizing: border-box; }

    body {
      margin: 0;
      padding: 1.5rem 1rem 3rem;
      font-family: system-ui, -apple-system, sans-serif;
      line-height: 1.5;
      background: var(--bg);
      color: var(--text);
    }

    main {
      max-width: 720px;
      margin-inline: auto;
    }

    h1 {
      font-size: 1.6rem;
      margin: 0 0 0.25rem;
    }

    .subtitle {
      color: var(--muted);
      margin: 0 0 1.5rem;
      font-size: 0.95rem;
    }

    .status-banner {
      padding: 0.75rem 1rem;
      border-radius: 8px;
      border: 1px solid var(--border);
      margin-block-end: 1.25rem;
      font-weight: 500;
    }
    .status-banner[hidden] { display: none; }
    .status-banner.ok { background: var(--ok-bg); }
    .status-banner.err { background: var(--err-bg); }

    form {
      display: flex;
      flex-direction: column;
      gap: 1.25rem;
    }

    fieldset {
      border: 1px solid var(--border);
      border-radius: 10px;
      background: var(--card);
      padding: 1.1rem 1.25rem;
      margin: 0;
    }

    legend {
      font-weight: 700;
      padding-inline: 0.4rem;
      font-size: 1.05rem;
    }

    .field {
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
      margin-block-end: 1rem;
    }
    .field:last-child { margin-block-end: 0; }

    .field-inline {
      display: flex;
      align-items: center;
      gap: 0.6rem;
      margin-block-end: 1rem;
    }

    label { font-weight: 500; }

    .hint {
      color: var(--muted);
      font-size: 0.85rem;
    }

    input[type="text"],
    input[type="url"],
    input[type="password"],
    select {
      font: inherit;
      font-size: max(1rem, 1em);
      padding: 0.55rem 0.75rem;
      min-height: 44px;
      border: 1px solid var(--border);
      border-radius: 6px;
      background: var(--bg);
      color: var(--text);
      width: 100%;
    }

    input[type="range"] {
      width: 100%;
      min-height: 44px;
    }

    input[type="checkbox"] {
      width: 1.25rem;
      height: 1.25rem;
    }

    :is(input, select, button):focus-visible {
      outline: 3px solid var(--brand);
      outline-offset: 2px;
    }

    .row-2 {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 1rem;
    }

    .actions {
      display: flex;
      gap: 0.75rem;
      flex-wrap: wrap;
    }

    button {
      font: inherit;
      font-weight: 600;
      min-height: 44px;
      padding: 0.6rem 1.2rem;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--text);
      cursor: pointer;
    }

    button[type="submit"] {
      background: var(--brand);
      color: var(--brand-text);
      border-color: transparent;
    }

    .ir-live {
      padding: 0.85rem 1rem;
      border-radius: 8px;
      border: 1px dashed var(--border);
      background: var(--bg);
      margin-block-end: 1rem;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 1rem;
      flex-wrap: wrap;
    }

    .ir-code {
      font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
      font-size: 0.95rem;
    }

    .keymap-list {
      display: flex;
      flex-direction: column;
      gap: 0.6rem;
      margin-block-end: 1rem;
    }

    .keymap-row {
      display: grid;
      grid-template-columns: 1fr 1fr auto;
      gap: 0.5rem;
      align-items: center;
    }

    @media (max-width: 560px) {
      .keymap-row { grid-template-columns: 1fr; }
    }

    .tabs {
      display: flex;
      gap: 0.5rem;
      margin-block-end: 1.25rem;
      border-bottom: 1px solid var(--border);
      padding-block-end: 0.65rem;
      flex-wrap: wrap;
    }

    .tab-btn {
      min-height: 40px;
      padding: 0.45rem 1rem;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--text);
    }

    .tab-btn[aria-selected="true"] {
      background: var(--brand);
      color: var(--brand-text);
      border-color: transparent;
    }

    .overview-grid {
      display: grid;
      grid-template-columns: auto 1fr;
      gap: 1.25rem;
      align-items: start;
    }

    @media (max-width: 640px) {
      .overview-grid { grid-template-columns: 1fr; }
    }

    .oled-frame {
      border: 2px solid var(--border);
      border-radius: 8px;
      background: #000;
      max-width: 100%;
      height: auto;
      image-rendering: pixelated;
      display: block;
    }

    .status-stack {
      display: flex;
      flex-direction: column;
      gap: 0.6rem;
    }

    details.cover-upload {
      margin-block-start: 1rem;
      padding-block-start: 0.75rem;
      border-top: 1px solid var(--border);
    }

    details.cover-upload summary {
      cursor: pointer;
      font-weight: 600;
      padding-block: 0.25rem;
    }

    .cover-gallery-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
      gap: 0.65rem;
      margin-block-start: 0.75rem;
    }

    .cover-card {
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.55rem;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 0.35rem;
      text-align: center;
    }

    .cover-card.current {
      border-color: #22c55e;
    }

    .cover-thumb {
      width: 72px;
      height: 72px;
      image-rendering: pixelated;
      background: #000;
      border: 1px solid var(--border);
      border-radius: 4px;
    }

    .cover-artist {
      font-size: 0.82rem;
      font-weight: 600;
      line-height: 1.25;
      max-width: 100%;
      white-space: normal;
      overflow-wrap: anywhere;
    }

    .cover-album {
      font-size: 0.76rem;
      opacity: 0.82;
      line-height: 1.25;
      max-width: 100%;
      white-space: normal;
      overflow-wrap: anywhere;
    }

    .cover-actions {
      display: flex;
      gap: 0.4rem;
      justify-content: center;
      flex-wrap: nowrap;
      margin-block-start: auto;
      padding-block-start: 0.25rem;
    }

    .cover-card button {
      padding: 0.25rem 0.5rem;
      font-size: 0.78rem;
    }

    .diag-section {
      margin-block-start: 0.75rem;
      display: flex;
      flex-direction: column;
      gap: 0.9rem;
    }

    .diag-cards {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 0.55rem;
    }

    .diag-card {
      padding: 0.55rem 0.7rem;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg);
      display: flex;
      flex-direction: column;
      gap: 0.2rem;
    }

    .diag-card.wide {
      grid-column: 1 / -1;
    }

    .diag-label {
      color: var(--muted);
      font-size: 0.78rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.03em;
    }

    .diag-value {
      font-size: 0.92rem;
      font-weight: 500;
      word-break: break-word;
    }

    .pill {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      padding: 0.14rem 0.52rem;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 600;
      border: 1px solid var(--border);
    }

    .pill.ok { background: var(--ok-bg); }
    .pill.err { background: var(--err-bg); }

    .svc-dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--muted);
      display: inline-block;
    }
    .pill.ok .svc-dot { background: #22c55e; }
    .pill.err .svc-dot { background: #ef4444; }

    .svc-list {
      display: flex;
      flex-direction: column;
      gap: 0.45rem;
    }

    .svc-row {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem;
      padding: 0.5rem 0.7rem;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg);
    }

    .svc-info {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      font-weight: 600;
      font-size: 0.9rem;
    }

    .svc-actions {
      display: inline-flex;
      border-radius: 6px;
      overflow: hidden;
      border: 1px solid var(--border);
    }

    .svc-btn {
      padding: 0.25rem 0.58rem;
      font-size: 0.78rem;
      font-weight: 500;
      border: 0;
      border-inline-start: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      cursor: pointer;
    }

    .svc-btn:first-child { border-inline-start: 0; }
    .svc-btn:hover { background: var(--bg); }
    .svc-btn.danger:hover { background: var(--err-bg); }
    .svc-btn.primary { font-weight: 600; color: var(--brand); }

    .log-box {
      margin-block-start: 0.75rem;
      padding: 0.65rem;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: #0d1117;
      color: #e6edf3;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.78rem;
      line-height: 1.4;
      max-height: 260px;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
    }
    .header-row {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
    }

    .player-link {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      padding: 0.4rem 0.75rem;
      border: 1px solid var(--border);
      border-radius: 8px;
      text-decoration: none;
      color: inherit;
      font-size: 0.85rem;
      font-weight: 600;
    }

    .player-link:hover {
      border-color: var(--accent, #2563eb);
    }
  </style>
</head>
<body>
  <main>
    <div class="header-row">
      <h1>CDPcore OLED</h1>
      <a id="player-webui-link" class="player-link" href="#" target="_blank" rel="noopener">Otevřít přehrávač ↗</a>
    </div>
    <p class="subtitle">Ovládání, živý náhled a konfigurace displeje a IR přijímače.</p>

    <div id="status-banner" class="status-banner" role="status" aria-live="polite" hidden></div>
    <div id="drive-error" class="status-banner err" role="alert" hidden></div>

    <nav class="tabs" role="tablist" aria-label="Sekce nastavení">
      <button type="button" class="tab-btn" role="tab" id="tab-overview" aria-selected="true" aria-controls="panel-overview">Přehled</button>
      <button type="button" class="tab-btn" role="tab" id="tab-settings" aria-selected="false" aria-controls="panel-settings">Nastavení</button>
      <button type="button" class="tab-btn" role="tab" id="tab-features" aria-selected="false" aria-controls="panel-features">Funkce</button>
      <button type="button" class="tab-btn" role="tab" id="tab-diagnostics" aria-selected="false" aria-controls="panel-diagnostics">Diagnostika</button>
      <button type="button" class="tab-btn" role="tab" id="tab-ir" aria-selected="false" aria-controls="panel-ir">IR ovladač</button>
      <button type="button" class="tab-btn" role="tab" id="tab-update" aria-selected="false" aria-controls="panel-update">Aktualizace</button>
    </nav>

    <section id="panel-overview" role="tabpanel" aria-labelledby="tab-overview">
      <fieldset>
        <legend>Živý displej &amp; Stav</legend>
        <div class="overview-grid">
          <img id="oled-preview" class="oled-frame" width="384" height="192" src="/api/preview.png" alt="Živý náhled OLED displeje">
          <div class="status-stack">
            <div id="live-status">Načítám stav…</div>
            <div id="cache-status" class="hint">Cache obalů: —</div>
            <div class="actions" style="margin-block-start: 0.4rem;">
              <button type="button" id="clear-cache-btn">Vymazat cache</button>
              <button type="button" id="restart-svc-btn">Restartovat</button>
            </div>
          </div>
        </div>
        <details class="cover-upload">
          <summary>Nahrát vlastní obal pro aktuální CD</summary>
          <div class="field" style="margin-block-start: 0.75rem;">
            <label for="cover-file">Obrázek obalu ze souboru (převede se na 36×36 1-bit)</label>
            <div class="actions">
              <input type="file" id="cover-file" accept="image/*" style="max-width: 320px;">
              <button type="button" id="upload-cover-btn">Nahrát obal</button>
            </div>
          </div>
          <div class="field" style="margin-block-start: 0.65rem;">
            <label for="cover-url">Nebo z URL adresy obrázku</label>
            <div class="actions">
              <input type="url" id="cover-url" placeholder="https://example.com/cover.jpg" autocorrect="off" autocapitalize="none" spellcheck="false" style="max-width: 320px;">
              <button type="button" id="upload-cover-url-btn">Stáhnout z URL</button>
              <button type="button" id="delete-current-cover-btn" class="secondary">Smazat obal tohoto CD</button>
            </div>
          </div>
        </details>
        <details class="cover-upload" id="cover-gallery-details">
          <summary>Galerie uložených obalů (<span id="cover-gallery-count">0</span>)</summary>
          <div class="actions" style="margin-block-start: 0.65rem;">
            <button type="button" id="refresh-gallery-btn" class="secondary">Obnovit galerii</button>
          </div>
          <input type="file" id="replace-cover-input" accept="image/*" hidden>
          <div id="cover-gallery-grid" class="cover-gallery-grid"></div>
        </details>
      </fieldset>
    </section>

    <section id="panel-settings" role="tabpanel" aria-labelledby="tab-settings" hidden>
      <form id="config-form" aria-labelledby="config-heading">
        <h2 id="config-heading" hidden>Systémové nastavení</h2>

        <fieldset>
          <legend>Displej (SH1106 I2C)</legend>
          <div class="row-2">
            <div class="field">
              <label for="OLED_I2C_PORT">I2C sběrnice</label>
              <input type="text" id="OLED_I2C_PORT" name="OLED_I2C_PORT" inputmode="numeric" autocorrect="off" autocapitalize="none" spellcheck="false" required>
              <span class="hint">Orange Pi / Armbian dle <code>i2cdetect</code> (např. 0, 1 nebo 2).</span>
            </div>
            <div class="field">
              <label for="OLED_I2C_ADDRESS">I2C adresa</label>
              <input type="text" id="OLED_I2C_ADDRESS" name="OLED_I2C_ADDRESS" autocorrect="off" autocapitalize="none" spellcheck="false" required>
              <span class="hint">Výchozí <code>0x3C</code> nebo <code>0x3D</code>.</span>
            </div>
          </div>
          <div class="field">
            <label for="OLED_CONTRAST">Jas displeje: <strong id="contrast-val">70</strong> / 255</label>
            <input type="range" id="OLED_CONTRAST" name="OLED_CONTRAST" min="1" max="255" value="70">
          </div>
          <div class="field-inline">
            <input type="checkbox" id="OLED_I2C_FAST_MODE" name="OLED_I2C_FAST_MODE" value="1">
            <label for="OLED_I2C_FAST_MODE">I2C Fast Mode (400 kHz – rychlejší animace, vyžaduje reboot)</label>
          </div>
        </fieldset>

        <fieldset>
          <legend>CDPcore API &amp; mechanika</legend>
          <div class="field">
            <label for="CDPCORE_API_URL">CDPcore Status URL</label>
            <input type="url" id="CDPCORE_API_URL" name="CDPCORE_API_URL" autocorrect="off" autocapitalize="none" spellcheck="false" required>
          </div>
          <div class="row-2">
            <div class="field">
              <label for="CD_DEVICE">CD mechanika</label>
              <input type="text" id="CD_DEVICE" name="CD_DEVICE" autocorrect="off" autocapitalize="none" spellcheck="false" required>
            </div>
            <div class="field">
              <label for="OLED_WEB_PORT">Port WebGUI</label>
              <input type="text" id="OLED_WEB_PORT" name="OLED_WEB_PORT" inputmode="numeric" autocorrect="off" autocapitalize="none" spellcheck="false" required>
            </div>
          </div>
        </fieldset>

        <fieldset>
          <legend>IR přijímač (hardware)</legend>
          <div class="field-inline">
            <input type="checkbox" id="IR_ENABLED" name="IR_ENABLED" value="1">
            <label for="IR_ENABLED">Povolit IR ovládání</label>
          </div>
          <div class="field">
            <label for="IR_DEVICE">Vstupní zařízení (evdev)</label>
            <select id="IR_DEVICE" name="IR_DEVICE">
              <option value="">Automatická detekce (sunxi-ir / gpio_ir)</option>
            </select>
            <span class="hint">Seznam dostupných <code>/dev/input/event*</code> zařízení na Orange Pi.</span>
          </div>
        </fieldset>

        <div class="actions">
          <button type="submit" id="save-config-btn">Uložit nastavení</button>
        </div>
      </form>
    </section>

    <section id="panel-features" role="tabpanel" aria-labelledby="tab-features" hidden>
      <form id="features-form" aria-labelledby="features-heading">
        <h2 id="features-heading" hidden>Volitelné funkce</h2>

        <fieldset>
          <legend>Chování displeje &amp; času</legend>
          <div class="row-2">
            <div class="field">
              <label for="OLED_PLAYBACK_DIM_SEC">Útlum při přehrávání (s)</label>
              <input type="text" id="OLED_PLAYBACK_DIM_SEC" name="OLED_PLAYBACK_DIM_SEC" inputmode="numeric" autocorrect="off" autocapitalize="none" spellcheck="false" required>
              <span class="hint">Jas klesne na ~55 % (<code>0</code> = vypnuto).</span>
            </div>
            <div class="field">
              <label for="OLED_DISC_WELCOME_SEC">Uvítací karta při vložení CD (s)</label>
              <input type="text" id="OLED_DISC_WELCOME_SEC" name="OLED_DISC_WELCOME_SEC" inputmode="decimal" autocorrect="off" autocapitalize="none" spellcheck="false" required>
              <span class="hint">Doba zobrazení alba (<code>0</code> = vypnuto).</span>
            </div>
          </div>
          <div class="row-2">
            <div class="field">
              <label for="OLED_TIME_MODE">Zobrazení času skladby</label>
              <select id="OLED_TIME_MODE" name="OLED_TIME_MODE">
                <option value="elapsed">Uplynulý čas (např. 02:10)</option>
                <option value="remaining">Zbývající čas (např. -03:13)</option>
              </select>
            </div>
            <div class="field">
              <label for="OLED_IDLE_SLEEP_SEC">Auto-sleep při nečinnosti (s)</label>
              <input type="text" id="OLED_IDLE_SLEEP_SEC" name="OLED_IDLE_SLEEP_SEC" inputmode="numeric" autocorrect="off" autocapitalize="none" spellcheck="false" required>
              <span class="hint">Uspí displej v pauze/bez CD (<code>0</code> = vypnuto).</span>
            </div>
          </div>
          <div class="row-2">
            <div class="field">
              <label for="OLED_RENDER_MODE">Režim vykreslování (FPS vs CPU)</label>
              <select id="OLED_RENDER_MODE" name="OLED_RENDER_MODE">
                <option value="quality">Quality (plynulé 30 Hz animace a scroll)</option>
                <option value="performance">Performance (nižší zátěž CPU)</option>
              </select>
            </div>
            <div class="field">
              <label for="OLED_DISPLAY_MODE">Režim zobrazení OLED</label>
              <select id="OLED_DISPLAY_MODE" name="OLED_DISPLAY_MODE">
                <option value="normal">Standardní (všechny detaily)</option>
                <option value="big">BIG MODE (velký text z dálky)</option>
                <option value="vu">VU METR (retro Hi-Fi budíky)</option>
              </select>
            </div>
          </div>
        </fieldset>

        <fieldset>
          <legend>Plánovač nočního režimu</legend>
          <div class="field-inline">
            <input type="checkbox" id="OLED_NIGHT_SCHEDULE_ENABLED" name="OLED_NIGHT_SCHEDULE_ENABLED" value="1">
            <label for="OLED_NIGHT_SCHEDULE_ENABLED">Automaticky snížit jas v nočním okně</label>
          </div>
          <div class="row-2">
            <div class="field">
              <label for="OLED_NIGHT_START">Od (HH:MM)</label>
              <input type="time" id="OLED_NIGHT_START" name="OLED_NIGHT_START" required>
            </div>
            <div class="field">
              <label for="OLED_NIGHT_END">Do (HH:MM)</label>
              <input type="time" id="OLED_NIGHT_END" name="OLED_NIGHT_END" required>
            </div>
          </div>
          <div class="field">
            <label for="OLED_NIGHT_CONTRAST">Noční jas displeje (1–255)</label>
            <input type="number" id="OLED_NIGHT_CONTRAST" name="OLED_NIGHT_CONTRAST" min="1" max="255" required>
          </div>
        </fieldset>

        <fieldset>
          <legend>Uvítací věnování (první boot)</legend>
          <div class="field">
            <label for="OLED_FIRST_BOOT_MESSAGE">Text věnování</label>
            <input type="text" id="OLED_FIRST_BOOT_MESSAGE" name="OLED_FIRST_BOOT_MESSAGE" maxlength="120" placeholder="Např. Pro mámu|Krásný poslech!">
            <span class="hint">Oddělovač <code>|</code> zalomí nový řádek. Prázdné pole = vypnuto.</span>
          </div>
          <div class="field">
            <label for="OLED_FIRST_BOOT_DURATION_SEC">Doba zobrazení (s)</label>
            <input type="number" id="OLED_FIRST_BOOT_DURATION_SEC" name="OLED_FIRST_BOOT_DURATION_SEC" min="2" max="30" step="1" required>
          </div>
          <div class="hint" id="first-boot-status" style="margin-bottom: 10px;">Stav: načítám…</div>
          <div class="actions">
            <button type="button" id="preview-first-boot-btn" class="secondary">Zobrazit náhled na OLED</button>
            <button type="button" id="reset-first-boot-btn" class="secondary">Připravit na další boot</button>
          </div>
        </fieldset>

        <fieldset>
          <legend>Obaly alb (Discogs)</legend>
          <div class="field">
            <label for="DISCOGS_TOKEN">Discogs Token (volitelné)</label>
            <input type="password" id="DISCOGS_TOKEN" name="DISCOGS_TOKEN" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false">
            <span class="hint">Slouží jako záložní zdroj obalů alb (např. <em>Völkerball</em>).</span>
          </div>
        </fieldset>

        <div class="actions">
          <button type="submit" id="save-features-btn">Uložit funkce</button>
        </div>
      </form>

      <fieldset style="margin-block-start: 1rem;">
        <legend>Záloha &amp; obnova konfigurace</legend>
        <div class="field">
          <span class="hint">Uloží nebo obnoví kompletní <code>.env</code> nastavení a <code>ir_keymap.json</code> jako jeden JSON soubor.</span>
          <div class="actions" style="margin-block-start: 0.4rem;">
            <a href="/api/backup" download="cdpcore-oled-backup.json"><button type="button" id="export-backup-btn">Exportovat zálohu (.json)</button></a>
            <input type="file" id="backup-file" accept=".json,application/json" style="max-width: 280px;">
            <button type="button" id="import-backup-btn">Obnovit ze zálohy</button>
          </div>
        </div>
      </fieldset>
    </section>

    <section id="panel-diagnostics" role="tabpanel" aria-labelledby="tab-diagnostics" hidden>
      <fieldset>
        <legend>Systémová diagnostika</legend>
        <div class="actions" style="justify-content: flex-end;">
          <select id="display-test-screen" aria-label="Obrazovka pro test displeje" style="width: auto; max-width: 220px;">
            <option value="pattern">Testovací vzor (128×64)</option>
            <option value="playing">Přehrávání</option>
            <option value="welcome">Uvítací karta CD</option>
            <option value="paused">Pauza</option>
            <option value="skip_next">Další skladba (Skip)</option>
            <option value="skip_prev">Předchozí skladba (Back)</option>
            <option value="inserting">Vkládání disku</option>
            <option value="loading">Načítám CD</option>
            <option value="tray_open">Otevřená mechanika</option>
            <option value="truly_empty">Žádné CD</option>
            <option value="drive_disconnected">Odpojená mechanika</option>
            <option value="non_audio">Nepodporovaný disk</option>
            <option value="connecting">Připojování k API</option>
            <option value="api_timeout">Chyba spojení</option>
            <option value="error">Chyba mechaniky</option>
            <option value="shutdown">Vypínání (CRT animace)</option>
          </select>
          <button type="button" id="display-test-btn" class="secondary">Test displeje</button>
          <a href="/api/diagnostics/report" download="cdpcore-oled-diagnostics.txt"><button type="button" id="download-diag-btn" class="secondary">Stáhnout report</button></a>
          <button type="button" id="poweroff-svc-btn" class="secondary">Vypnout systém</button>
          <button type="button" id="refresh-diag-btn" class="secondary">Obnovit diagnostiku</button>
        </div>
        <div id="diag-content" class="diag-section" aria-live="polite">
          <div class="diag-card"><span class="diag-label">Stav</span><span class="diag-value">Načítám…</span></div>
        </div>
        <div id="svc-log-panel" hidden style="margin-block-start: 0.75rem;">
          <div class="actions" style="justify-content: space-between; align-items: center;">
            <strong id="svc-log-title" style="font-size: 0.9rem;">Logy služby</strong>
            <div class="actions">
              <button type="button" id="refresh-log-btn" class="svc-btn">Obnovit logy</button>
              <button type="button" id="close-log-btn" class="svc-btn">Zavřít</button>
            </div>
          </div>
          <pre id="svc-log-box" class="log-box"></pre>
        </div>
      </fieldset>
    </section>

    <section id="panel-ir" role="tabpanel" aria-labelledby="tab-ir" hidden>
      <form id="keymap-form" aria-labelledby="ir-heading">
        <fieldset>
          <legend id="ir-heading">Mapování tlačítek IR ovladače</legend>
          <div class="ir-live">
            <div>
              <div class="hint">Poslední zachycený signál (stiskni tlačítko na ovladači):</div>
              <div id="ir-last" class="ir-code">Čekám na signál…</div>
            </div>
            <button type="button" id="add-last-ir-btn" disabled>Přidat do mapy</button>
          </div>

          <div id="keymap-list" class="keymap-list"></div>

          <div class="actions">
            <button type="button" id="add-row-btn">+ Přidat řádek ručně</button>
            <button type="submit" id="save-keymap-btn">Uložit mapování IR</button>
          </div>
        </fieldset>
      </form>
    </section>

    <section id="panel-update" role="tabpanel" aria-labelledby="tab-update" hidden>
      <fieldset>
        <legend>Aktualizace z GitHub Releases</legend>
        <p class="hint">Bezpečná aktualizace přes oddělenou službu <code>cdpcore-oled-update.service</code> se zálohou a automatickým rollbackem při chybě.</p>
        <div class="field">
          <div id="release-summary" class="hint" style="margin: 4px 0 10px;">
            Instalovaná verze: <strong id="cur-version">—</strong>
            <span id="cur-git-info"></span><br>
            Poslední release: <strong id="latest-release">—</strong>
            <span id="release-badge"></span>
          </div>
          <div class="actions">
            <button type="button" id="check-release-btn" class="secondary">Zkontrolovat aktualizace</button>
            <button type="button" id="update-release-btn" disabled>Aktualizovat na release</button>
          </div>
        </div>
      </fieldset>
      <fieldset>
        <legend>Pokročilé: Aktualizace z Git větve</legend>
        <p class="hint">Přepne instalaci na vybranou větev z GitHubu (vhodné pro testování PR větví).</p>
        <div class="field">
          <label for="update-branch">Větev pro aktualizaci</label>
          <div class="actions">
            <select id="update-branch" aria-label="Větev pro aktualizaci" style="width: auto; min-width: 220px; max-width: 100%;">
              <option value="main">main</option>
            </select>
            <button type="button" id="update-app-btn" class="secondary">Aktualizovat z větve</button>
          </div>
        </div>
      </fieldset>
      <fieldset id="update-status-box" hidden>
        <legend>Průběh aktualizace</legend>
        <div id="update-status-text" class="hint" style="margin: 4px 0;">—</div>
      </fieldset>
    </section>
  </main>

  <script>
    const banner = document.getElementById('status-banner');
    const tabBtns = document.querySelectorAll('.tab-btn');
    for (const tab of tabBtns) {
      tab.addEventListener('click', () => {
        for (const t of tabBtns) {
          const active = t === tab;
          t.setAttribute('aria-selected', active ? 'true' : 'false');
          document.getElementById(t.getAttribute('aria-controls')).hidden = !active;
        }
        if (tab.id === 'tab-diagnostics') loadDiagnostics();
        if (tab.id === 'tab-update') {
          checkLatestRelease();
          pollUpdateStatus();
        }
      });
    }
    const configForm = document.getElementById('config-form');
    const contrastInput = document.getElementById('OLED_CONTRAST');
    const contrastVal = document.getElementById('contrast-val');
    const irSelect = document.getElementById('IR_DEVICE');
    const irLastEl = document.getElementById('ir-last');
    const addLastIrBtn = document.getElementById('add-last-ir-btn');
    const keymapList = document.getElementById('keymap-list');
    const keymapForm = document.getElementById('keymap-form');

    let irActions = [];
    let lastCapturedCode = '';
    let lastEventTs = 0;

    function showBanner(msg, isError = false) {
      banner.textContent = msg;
      banner.className = 'status-banner ' + (isError ? 'err' : 'ok');
      banner.hidden = false;
    }

    contrastInput.addEventListener('input', () => {
      contrastVal.textContent = contrastInput.value;
    });

    function createKeymapRow(code = '', action = 'play_pause') {
      const row = document.createElement('div');
      row.className = 'keymap-row';

      const codeInput = document.createElement('input');
      codeInput.type = 'text';
      codeInput.placeholder = 'KEY_PLAYPAUSE nebo 0x1a2b';
      codeInput.value = code;
      codeInput.autocorrect = 'off';
      codeInput.autocapitalize = 'none';
      codeInput.spellcheck = false;

      const actionSelect = document.createElement('select');
      for (const [val, label] of irActions) {
        const opt = document.createElement('option');
        opt.value = val;
        opt.textContent = label;
        if (val === action) opt.selected = true;
        actionSelect.appendChild(opt);
      }

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.textContent = 'Smazat';
      delBtn.addEventListener('click', () => row.remove());

      row.append(codeInput, actionSelect, delBtn);
      return row;
    }

    function updatePlayerLink(apiUrl) {
      const link = document.getElementById('player-webui-link');
      if (!link) return;
      let target = `${window.location.protocol}//${window.location.hostname}:8000/`;
      if (apiUrl) {
        try {
          const parsed = new URL(apiUrl);
          if (parsed.hostname && parsed.hostname !== '127.0.0.1' && parsed.hostname !== 'localhost') {
            target = `${parsed.protocol}//${parsed.host}/`;
          } else if (parsed.port) {
            target = `${window.location.protocol}//${window.location.hostname}:${parsed.port}/`;
          }
        } catch (_) {}
      }
      link.href = target;
    }

    updatePlayerLink('');

    async function loadInitial() {
      try {
        const res = await fetch('/api/config');
        const data = await res.json();
        irActions = data.ir_actions || [];

        const cfg = data.config || {};
        for (const [k, v] of Object.entries(cfg)) {
          const el = document.getElementById(k);
          if (!el) continue;
          if (el.type === 'checkbox') {
            el.checked = v === '1' || v === 'true' || v === 'yes';
          } else {
            el.value = v;
          }
        }
        contrastVal.textContent = contrastInput.value;
        updatePlayerLink(cfg.CDPCORE_API_URL || '');
        updateFirstBootStatus(Boolean(data.first_boot_done));

        for (const [path, name] of (data.input_devices || [])) {
          const opt = document.createElement('option');
          opt.value = path;
          opt.textContent = `${path} (${name})`;
          if (cfg.IR_DEVICE === path) opt.selected = true;
          irSelect.appendChild(opt);
        }

        keymapList.replaceChildren();
        for (const [code, action] of Object.entries(data.ir_keymap || {})) {
          keymapList.appendChild(createKeymapRow(code, action));
        }

        try {
          const brRes = await fetch('/api/git/branches');
          const brData = await brRes.json();
          const brSelect = document.getElementById('update-branch');
          if (brSelect && Array.isArray(brData.branches) && brData.branches.length) {
            brSelect.replaceChildren();
            for (const b of brData.branches) {
              const opt = document.createElement('option');
              opt.value = b;
              opt.textContent = b;
              if (b === (brData.current || 'main')) opt.selected = true;
              brSelect.appendChild(opt);
            }
          }
        } catch (_) {}
      } catch (err) {
        showBanner('Nepodařilo se načíst konfiguraci: ' + err.message, true);
      }
    }

    async function submitConfigForm(btn) {
      btn.disabled = true;
      try {
        const payload = {
          OLED_I2C_PORT: document.getElementById('OLED_I2C_PORT').value.trim(),
          OLED_I2C_ADDRESS: document.getElementById('OLED_I2C_ADDRESS').value.trim(),
          OLED_I2C_FAST_MODE: document.getElementById('OLED_I2C_FAST_MODE').checked ? '1' : '0',
          OLED_CONTRAST: document.getElementById('OLED_CONTRAST').value,
          OLED_PLAYBACK_DIM_SEC: document.getElementById('OLED_PLAYBACK_DIM_SEC').value.trim(),
          OLED_IDLE_SLEEP_SEC: document.getElementById('OLED_IDLE_SLEEP_SEC').value.trim(),
          OLED_DISC_WELCOME_SEC: document.getElementById('OLED_DISC_WELCOME_SEC').value.trim(),
          OLED_TIME_MODE: document.getElementById('OLED_TIME_MODE').value,
          OLED_RENDER_MODE: document.getElementById('OLED_RENDER_MODE').value,
          OLED_DISPLAY_MODE: document.getElementById('OLED_DISPLAY_MODE').value,
          OLED_FIRST_BOOT_MESSAGE: document.getElementById('OLED_FIRST_BOOT_MESSAGE').value.trim(),
          OLED_FIRST_BOOT_DURATION_SEC: document.getElementById('OLED_FIRST_BOOT_DURATION_SEC').value.trim(),
          OLED_NIGHT_SCHEDULE_ENABLED: document.getElementById('OLED_NIGHT_SCHEDULE_ENABLED').checked ? '1' : '0',
          OLED_NIGHT_START: document.getElementById('OLED_NIGHT_START').value,
          OLED_NIGHT_END: document.getElementById('OLED_NIGHT_END').value,
          OLED_NIGHT_CONTRAST: document.getElementById('OLED_NIGHT_CONTRAST').value.trim(),
          OLED_WEB_PORT: document.getElementById('OLED_WEB_PORT').value.trim(),
          CDPCORE_API_URL: document.getElementById('CDPCORE_API_URL').value.trim(),
          CD_DEVICE: document.getElementById('CD_DEVICE').value.trim(),
          DISCOGS_TOKEN: document.getElementById('DISCOGS_TOKEN').value.trim(),
          IR_ENABLED: document.getElementById('IR_ENABLED').checked ? '1' : '0',
          IR_DEVICE: irSelect.value,
        };
        const res = await fetch('/api/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba ukládání');
        updatePlayerLink(payload.CDPCORE_API_URL || '');
        showBanner(out.message || 'Nastavení uloženo.');
      } catch (err) {
        showBanner(err.message, true);
      } finally {
        btn.disabled = false;
      }
    }

    configForm.addEventListener('submit', (e) => {
      e.preventDefault();
      submitConfigForm(document.getElementById('save-config-btn'));
    });

    document.getElementById('features-form').addEventListener('submit', (e) => {
      e.preventDefault();
      submitConfigForm(document.getElementById('save-features-btn'));
    });

    document.getElementById('add-row-btn').addEventListener('click', () => {
      keymapList.appendChild(createKeymapRow('', 'play_pause'));
    });

    addLastIrBtn.addEventListener('click', () => {
      if (!lastCapturedCode) return;
      keymapList.prepend(createKeymapRow(lastCapturedCode, 'play_pause'));
    });

    keymapForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const btn = document.getElementById('save-keymap-btn');
      btn.disabled = true;
      try {
        const map = {};
        for (const row of keymapList.querySelectorAll('.keymap-row')) {
          const code = row.querySelector('input').value.trim();
          const action = row.querySelector('select').value;
          if (code && action) map[code] = action;
        }
        const res = await fetch('/api/ir/keymap', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(map),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba ukládání');
        showBanner(out.message || 'IR mapování uloženo.');
      } catch (err) {
        showBanner(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    async function refreshStatus() {
      try {
        const res = await fetch('/api/status');
        const st = await res.json();
        const stateText = st.api_ok ? st.state : 'offline (API nedostupné)';
        const trackText = st.title ? `${st.artist ? st.artist + ' – ' : ''}${st.title}` : '—';
        document.getElementById('live-status').textContent = `Stav: ${stateText} | Skladba: ${trackText}`;
        const kb = ((st.cache_bytes || 0) / 1024).toFixed(1);
        document.getElementById('cache-status').textContent = `Cache obalů: ${st.cache_count || 0} položek (${kb} KB)`;
        const galleryCount = document.getElementById('cover-gallery-count');
        if (galleryCount) galleryCount.textContent = String(st.cache_count || 0);
        const driveErr = document.getElementById('drive-error');
        if (st.physical_disc === 'disconnected') {
          driveErr.textContent = `Mechanika není připojena (${st.cd_device || '/dev/sr0'} nenalezeno).`;
          driveErr.hidden = false;
        } else {
          driveErr.hidden = true;
        }
      } catch (_) {}
    }

    document.getElementById('import-backup-btn').addEventListener('click', () => {
      const fileInput = document.getElementById('backup-file');
      const file = fileInput.files && fileInput.files[0];
      if (!file) { showBanner('Nejprve vyber JSON soubor se zálohou.', true); return; }
      const reader = new FileReader();
      reader.onload = async () => {
        try {
          const payload = JSON.parse(String(reader.result || '{}'));
          const res = await fetch('/api/backup', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          const out = await res.json();
          if (!res.ok) throw new Error(out.error || 'Chyba obnovy zálohy');
          fileInput.value = '';
          await loadInitial();
          showBanner(out.message || 'Záloha obnovena.');
        } catch (err) {
          showBanner('Neplatná záloha: ' + err.message, true);
        }
      };
      reader.readAsText(file);
    });

    const galleryDetails = document.getElementById('cover-gallery-details');
    const galleryGrid = document.getElementById('cover-gallery-grid');
    const replaceCoverInput = document.getElementById('replace-cover-input');
    let replaceTargetFilename = '';

    if (replaceCoverInput) {
      replaceCoverInput.addEventListener('change', () => {
        const file = replaceCoverInput.files && replaceCoverInput.files[0];
        const targetName = replaceTargetFilename;
        if (!file || !targetName) return;
        const reader = new FileReader();
        reader.onload = async () => {
          try {
            const res = await fetch('/api/cache/upload', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ filename: targetName, image_base64: reader.result }),
            });
            const out = await res.json();
            if (!res.ok) throw new Error(out.error || 'Chyba nahrazení obalu');
            showBanner(out.message);
            await loadCoverGallery();
            refreshStatus();
          } catch (err) {
            showBanner(err.message, true);
          } finally {
            replaceCoverInput.value = '';
            replaceTargetFilename = '';
          }
        };
        reader.readAsDataURL(file);
      });
    }

    async function loadCoverGallery() {
      if (!galleryGrid) return;
      galleryGrid.replaceChildren();
      try {
        const res = await fetch('/api/cache/list');
        const data = await res.json();
        const items = Array.isArray(data.items) ? data.items : [];
        const countEl = document.getElementById('cover-gallery-count');
        if (countEl) countEl.textContent = String(items.length);
        if (!items.length) {
          const empty = document.createElement('p');
          empty.className = 'hint';
          empty.textContent = 'Cache obalů je prázdná.';
          galleryGrid.appendChild(empty);
          return;
        }
        const bust = Date.now();
        for (const item of items) {
          const card = document.createElement('div');
          card.className = 'cover-card' + (item.is_current ? ' current' : '');

          const img = document.createElement('img');
          img.className = 'cover-thumb';
          img.width = 72;
          img.height = 72;
          img.loading = 'lazy';
          img.alt = item.label || item.filename;
          img.src = `/api/cache/image/${encodeURIComponent(item.filename)}?t=${bust}`;

          card.title = `${item.filename} (${item.size} B)`;
          card.append(img);

          if (item.artist || item.album) {
            if (item.artist) {
              const artistEl = document.createElement('div');
              artistEl.className = 'cover-artist';
              artistEl.textContent = item.artist;
              card.append(artistEl);
            }
            if (item.album) {
              const albumEl = document.createElement('div');
              albumEl.className = 'cover-album';
              albumEl.textContent = item.is_current ? `${item.album} (aktuální)` : item.album;
              card.append(albumEl);
            }
          } else {
            const fallbackEl = document.createElement('div');
            fallbackEl.className = 'cover-album';
            fallbackEl.textContent = item.is_current ? `${item.label || item.filename} (aktuální)` : (item.label || item.filename);
            card.append(fallbackEl);
          }

          const actions = document.createElement('div');
          actions.className = 'cover-actions';

          const replaceBtn = document.createElement('button');
          replaceBtn.type = 'button';
          replaceBtn.textContent = 'Nahradit';
          replaceBtn.addEventListener('click', () => {
            if (!replaceCoverInput) return;
            replaceTargetFilename = item.filename;
            replaceCoverInput.value = '';
            replaceCoverInput.click();
          });

          const delBtn = document.createElement('button');
          delBtn.type = 'button';
          delBtn.className = 'secondary';
          delBtn.textContent = 'Smazat';
          delBtn.addEventListener('click', async () => {
            const targetLabel = item.label || item.filename;
            if (!confirm(`Opravdu smazat obal "${targetLabel}"?`)) return;
            delBtn.disabled = true;
            try {
              const dr = await fetch('/api/cache/delete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ filename: item.filename }),
              });
              const out = await dr.json();
              if (!dr.ok) throw new Error(out.error || 'Chyba mazání');
              showBanner(out.message);
              await loadCoverGallery();
              refreshStatus();
            } catch (err) {
              showBanner(err.message, true);
              delBtn.disabled = false;
            }
          });

          actions.append(replaceBtn, delBtn);
          card.append(actions);
          galleryGrid.appendChild(card);
        }
      } catch (err) {
        const msg = document.createElement('p');
        msg.className = 'hint';
        msg.textContent = 'Nepodařilo se načíst galerii: ' + err.message;
        galleryGrid.appendChild(msg);
      }
    }

    if (galleryDetails) {
      galleryDetails.addEventListener('toggle', () => {
        if (galleryDetails.open) loadCoverGallery();
      });
    }
    const refreshGalleryBtn = document.getElementById('refresh-gallery-btn');
    if (refreshGalleryBtn) {
      refreshGalleryBtn.addEventListener('click', loadCoverGallery);
    }

    document.getElementById('clear-cache-btn').addEventListener('click', async () => {
      if (!confirm('Opravdu vymazat celou cache obalů?')) return;
      try {
        const res = await fetch('/api/cache/clear', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba');
        showBanner(out.message);
        refreshStatus();
        if (galleryDetails && galleryDetails.open) loadCoverGallery();
      } catch (err) { showBanner(err.message, true); }
    });

    document.getElementById('upload-cover-btn').addEventListener('click', async () => {
      const fileInput = document.getElementById('cover-file');
      const file = fileInput.files && fileInput.files[0];
      if (!file) { showBanner('Nejprve vyber obrázek.', true); return; }
      const reader = new FileReader();
      reader.onload = async () => {
        try {
          const res = await fetch('/api/cache/upload', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ image_base64: reader.result }),
          });
          const out = await res.json();
          if (!res.ok) throw new Error(out.error || 'Chyba nahrávání');
          showBanner(out.message);
          fileInput.value = '';
          refreshStatus();
          if (galleryDetails && galleryDetails.open) loadCoverGallery();
        } catch (err) { showBanner(err.message, true); }
      };
      reader.readAsDataURL(file);
    });

    document.getElementById('upload-cover-url-btn').addEventListener('click', async () => {
      const urlInput = document.getElementById('cover-url');
      const imageUrl = urlInput.value.trim();
      if (!imageUrl) { showBanner('Zadej URL obrázku.', true); return; }
      const btn = document.getElementById('upload-cover-url-btn');
      btn.disabled = true;
      try {
        const res = await fetch('/api/cache/upload', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ image_url: imageUrl }),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba stahování');
        showBanner(out.message);
        urlInput.value = '';
        refreshStatus();
        if (galleryDetails && galleryDetails.open) loadCoverGallery();
      } catch (err) { showBanner(err.message, true); }
      finally { btn.disabled = false; }
    });

    document.getElementById('delete-current-cover-btn').addEventListener('click', async () => {
      if (!confirm('Opravdu smazat obal aktuálního CD?')) return;
      try {
        const res = await fetch('/api/cache/delete_current', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba mazání');
        showBanner(out.message);
        refreshStatus();
        if (galleryDetails && galleryDetails.open) loadCoverGallery();
      } catch (err) { showBanner(err.message, true); }
    });

    document.getElementById('restart-svc-btn').addEventListener('click', async () => {
      try {
        const res = await fetch('/api/service/restart', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba');
        showBanner(out.message);
      } catch (err) { showBanner(err.message, true); }
    });

    function updateFirstBootStatus(done) {
      const el = document.getElementById('first-boot-status');
      if (!el) return;
      el.textContent = done
        ? 'Stav: Již zobrazeno (.not_first_boot existuje)'
        : 'Stav: Připraveno na první boot (.not_first_boot neexistuje)';
    }

    document.getElementById('preview-first-boot-btn').addEventListener('click', async () => {
      try {
        const res = await fetch('/api/display/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ screen: 'first_boot', duration: 5 }),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba');
        showBanner(out.message);
      } catch (err) { showBanner(err.message, true); }
    });

    document.getElementById('reset-first-boot-btn').addEventListener('click', async () => {
      try {
        const res = await fetch('/api/first_boot/reset', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: '{}',
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba');
        updateFirstBootStatus(Boolean(out.first_boot_done));
        showBanner(out.message);
      } catch (err) { showBanner(err.message, true); }
    });

    document.getElementById('poweroff-svc-btn').addEventListener('click', async () => {
      if (!confirm('Opravdu bezpečně vypnout celé Orange Pi?')) return;
      try {
        const res = await fetch('/api/system/poweroff', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba');
        showBanner(out.message);
      } catch (err) { showBanner(err.message, true); }
    });

    let latestReleaseTag = '';
    let updatePollTimer = null;

    const PHASE_LABELS = {
      queued: 'Zařazeno do fronty…',
      snapshot: 'Vytvářím zálohu pro případný rollback…',
      downloading: 'Stahuji balíček release z GitHubu…',
      extracting: 'Rozbaluji archiv…',
      fetching: 'Stahuji změny z GitHubu…',
      installing: 'Instaluji nové soubory…',
      installing_python: 'Aktualizuji Python závislosti…',
      restarting: 'Restartuji služby (OLED, IR)…',
      success: 'Aktualizace úspěšně dokončena.',
      failed: 'Aktualizace selhala — proveden rollback.',
    };

    function setUpdateButtonsDisabled(disabled) {
      const rb = document.getElementById('update-release-btn');
      const bb = document.getElementById('update-app-btn');
      if (rb) rb.disabled = disabled || !latestReleaseTag;
      if (bb) bb.disabled = disabled;
    }

    async function checkLatestRelease() {
      const curEl = document.getElementById('cur-version');
      const gitEl = document.getElementById('cur-git-info');
      const latEl = document.getElementById('latest-release');
      const badgeEl = document.getElementById('release-badge');
      const updBtn = document.getElementById('update-release-btn');
      if (!curEl) return;
      badgeEl.textContent = ' (kontroluji…)';
      try {
        const res = await fetch('/api/system/update/check');
        const info = await res.json();
        curEl.textContent = info.current_version || 'unknown';
        gitEl.textContent = info.current_branch
          ? ` (${info.current_branch}${info.current_commit ? ' @ ' + info.current_commit : ''})`
          : '';
        if (info.error) {
          latestReleaseTag = '';
          latEl.textContent = 'nedostupný';
          badgeEl.textContent = ` (${info.error})`;
          updBtn.disabled = true;
          return;
        }
        latestReleaseTag = info.latest_tag || '';
        latEl.textContent = latestReleaseTag || '—';
        if (info.update_available) {
          badgeEl.textContent = ' — nová verze dostupná';
          updBtn.textContent = `Aktualizovat na ${latestReleaseTag}`;
          updBtn.disabled = false;
        } else {
          badgeEl.textContent = ' — aktuální';
          updBtn.textContent = latestReleaseTag ? `Přeinstalovat ${latestReleaseTag}` : 'Aktualizovat na release';
          updBtn.disabled = !latestReleaseTag;
        }
      } catch (err) {
        badgeEl.textContent = ' (chyba kontroly)';
      }
    }

    function scheduleUpdatePoll() {
      if (updatePollTimer) clearTimeout(updatePollTimer);
      updatePollTimer = setTimeout(pollUpdateStatus, 1200);
    }

    async function pollUpdateStatus(expectRestart = false) {
      const box = document.getElementById('update-status-box');
      const txt = document.getElementById('update-status-text');
      if (!box || !txt) return;
      try {
        const res = await fetch('/api/system/update/status');
        const st = await res.json();
        const phase = st.phase || '';
        if (!phase && !st.running) {
          if (expectRestart) scheduleUpdatePoll();
          return;
        }
        box.hidden = false;
        const label = PHASE_LABELS[phase] || phase || 'Pracuji…';
        let detail = label;
        if (st.target) detail += ` [${st.mode || ''}: ${st.target}]`;
        if (st.error) detail += ` — ${st.error}`;
        if (st.reverted_to && phase === 'failed') detail += ` (obnoveno: ${st.reverted_to})`;
        txt.textContent = detail;

        if (st.running || (phase && phase !== 'success' && phase !== 'failed')) {
          setUpdateButtonsDisabled(true);
          scheduleUpdatePoll();
        } else if (phase === 'success') {
          setUpdateButtonsDisabled(false);
          if (expectRestart || updatePollTimer) {
            showBanner('Aktualizace dokončena, obnovuji stránku…');
            setTimeout(() => location.reload(), 1500);
          }
          updatePollTimer = null;
        } else if (phase === 'failed') {
          setUpdateButtonsDisabled(false);
          showBanner(detail, true);
          updatePollTimer = null;
        }
      } catch (_) {
        box.hidden = false;
        txt.textContent = 'Služba WebGUI se restartuje, čekám na obnovení spojení…';
        setUpdateButtonsDisabled(true);
        if (updatePollTimer) clearTimeout(updatePollTimer);
        updatePollTimer = setTimeout(() => pollUpdateStatus(true), 1200);
      }
    }

    async function triggerUpdate(mode, target) {
      setUpdateButtonsDisabled(true);
      const box = document.getElementById('update-status-box');
      const txt = document.getElementById('update-status-text');
      if (box && txt) {
        box.hidden = false;
        txt.textContent = `Spouštím aktualizaci (${mode}: ${target})…`;
      }
      try {
        const res = await fetch('/api/system/update', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ mode, target }),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba aktualizace');
        showBanner(out.message);
        scheduleUpdatePoll();
      } catch (err) {
        showBanner(err.message, true);
        setUpdateButtonsDisabled(false);
      }
    }

    document.getElementById('check-release-btn').addEventListener('click', checkLatestRelease);
    document.getElementById('update-release-btn').addEventListener('click', () => {
      if (!latestReleaseTag) return;
      triggerUpdate('release', latestReleaseTag);
    });
    document.getElementById('update-app-btn').addEventListener('click', () => {
      const branch = (document.getElementById('update-branch') || {}).value || 'main';
      triggerUpdate('branch', branch);
    });

    document.getElementById('display-test-btn').addEventListener('click', async () => {
      const screen = (document.getElementById('display-test-screen') || {}).value || 'pattern';
      try {
        const res = await fetch('/api/display/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ screen }),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba testu displeje');
        showBanner(out.message);
      } catch (err) { showBanner(err.message, true); }
    });

    function pillHtml(label, ok) {
      const cls = ok === true ? 'ok' : (ok === false ? 'err' : '');
      return `<span class="pill ${cls}"><span class="svc-dot"></span>${label}</span>`;
    }

    let activeLogService = '';

    async function loadServiceLogs(service) {
      activeLogService = service;
      const panel = document.getElementById('svc-log-panel');
      const title = document.getElementById('svc-log-title');
      const box = document.getElementById('svc-log-box');
      title.textContent = `Logy: ${service}`;
      box.textContent = 'Načítám logy…';
      panel.hidden = false;
      try {
        const res = await fetch(`/api/service/logs?service=${encodeURIComponent(service)}&lines=60`);
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba načítání logů');
        box.textContent = out.logs || '(prázdné)';
        box.scrollTop = box.scrollHeight;
      } catch (err) {
        box.textContent = 'Chyba: ' + err.message;
      }
    }

    async function controlService(service, action) {
      try {
        const res = await fetch('/api/service/control', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ service, action }),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || 'Chyba ovládání služby');
        showBanner(out.message);
        if (service === 'cdpcore-oled-web.service') {
          setTimeout(loadDiagnostics, 1500);
        } else {
          loadDiagnostics();
        }
      } catch (err) { showBanner(err.message, true); }
    }

    async function loadDiagnostics() {
      const box = document.getElementById('diag-content');
      box.className = 'diag-section';
      box.innerHTML = '<div class="diag-card"><span class="diag-label">Stav</span><span class="diag-value">Načítám…</span></div>';
      try {
        const res = await fetch('/api/diagnostics');
        const d = await res.json();
        const svcLabels = {
          'cdpcore-oled.service': 'OLED Displej',
          'cdpcore-oled-ir.service': 'IR Ovladač',
          'cdpcore-oled-web.service': 'WebGUI',
        };
        const svcHtml = '<div class="svc-list">' + Object.entries(d.services || {})
          .map(([name, st]) => {
            const label = svcLabels[name] || name;
            const badge = pillHtml(st, st === 'active' ? true : (st === 'unknown' ? null : false));
            return `<div class="svc-row">`
              + `<div class="svc-info"><span>${label}</span>${badge}</div>`
              + `<div class="svc-actions">`
              + `<button type="button" class="svc-btn" data-svc="${name}" data-act="start">Start</button>`
              + `<button type="button" class="svc-btn danger" data-svc="${name}" data-act="stop">Stop</button>`
              + `<button type="button" class="svc-btn" data-svc="${name}" data-act="restart">Restart</button>`
              + `<button type="button" class="svc-btn primary" data-svc="${name}" data-act="logs">Logy</button>`
              + `</div></div>`;
          })
          .join('') + '</div>';
        const drive = d.cd_drive || {};
        const driveHtml = pillHtml(`${drive.device || '/dev/sr0'}: ${drive.present ? 'připojena' : 'nenalezena'}`, !!drive.present);
        const i2c = d.i2c || {};
        const i2cText = i2c.freq_hz ? `i2c-${i2c.port} (${Math.round(i2c.freq_hz / 1000)} kHz)` : `i2c-${i2c.port ?? '?'} (výchozí / 100 kHz)`;
        const devs = (d.input_devices || []).map(([path, name]) => `${name || path} (${path})`).join(', ') || 'žádné';
        const tempText = (d.soc_temp_c !== null && d.soc_temp_c !== undefined) ? `${d.soc_temp_c} °C` : '—';
        box.innerHTML = svcHtml + '<div class="diag-cards">'
          + `<div class="diag-card"><span class="diag-label">Verze</span><span class="diag-value"><code>${d.git_version || '—'}</code></span></div>`
          + `<div class="diag-card"><span class="diag-label">Teplota SoC</span><span class="diag-value">${tempText}</span></div>`
          + `<div class="diag-card"><span class="diag-label">I2C sběrnice</span><span class="diag-value">${i2cText}</span></div>`
          + `<div class="diag-card"><span class="diag-label">CD mechanika</span><span class="diag-value">${driveHtml}</span></div>`
          + `<div class="diag-card wide"><span class="diag-label">IR vstupy</span><span class="diag-value">${devs}</span></div>`
          + '</div>';
        box.querySelectorAll('.svc-btn').forEach(btn => {
          btn.addEventListener('click', () => {
            const svc = btn.dataset.svc;
            const act = btn.dataset.act;
            if (act === 'logs') loadServiceLogs(svc);
            else controlService(svc, act);
          });
        });
      } catch (err) {
        box.innerHTML = `<div class="diag-card"><span class="diag-label">Chyba</span><span class="diag-value">${err.message}</span></div>`;
      }
    }

    document.getElementById('refresh-log-btn').addEventListener('click', () => {
      if (activeLogService) loadServiceLogs(activeLogService);
    });
    document.getElementById('close-log-btn').addEventListener('click', () => {
      document.getElementById('svc-log-panel').hidden = true;
    });

    document.getElementById('refresh-diag-btn').addEventListener('click', loadDiagnostics);

    setInterval(refreshStatus, 2000);
    setInterval(() => {
      const img = document.getElementById('oled-preview');
      if (img) img.src = '/api/preview.png?t=' + Date.now();
    }, 500);

    setInterval(async () => {
      try {
        const res = await fetch('/api/ir/last');
        const ev = await res.json();
        if (ev && ev.timestamp && ev.timestamp !== lastEventTs) {
          lastEventTs = ev.timestamp;
          const code = ev.key_name || ev.scancode || '';
          if (code) {
            lastCapturedCode = code;
            irLastEl.textContent = `${code}${ev.scancode && ev.key_name ? ' (' + ev.scancode + ')' : ''} — ${ev.device || ''}`;
            addLastIrBtn.disabled = false;
          }
        }
      } catch (_) {}
    }, 600);

    loadInitial();
    refreshStatus();
  </script>
</body>
</html>
"""


def _parse_semver(tag: str) -> tuple[int, ...]:
    """Parse version string like 'v3.0.3' into an integer tuple."""
    clean = tag.strip().lstrip("vV")
    nums = [int(p) for p in re.findall(r"\d+", clean)[:4]]
    return tuple(nums) if nums else (0,)


def _read_local_version(app_dir: Path) -> str:
    """Read local VERSION file if present."""
    ver_file = app_dir / "VERSION"
    if ver_file.is_file():
        try:
            text = ver_file.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
    return "unknown"


def _check_latest_release(app_dir: Path) -> dict[str, Any]:
    """Query GitHub Releases API for latest release and compare with local VERSION."""
    current_version = _read_local_version(app_dir)
    current_branch = ""
    current_commit = ""
    git_bin = shutil.which("git")
    if git_bin and (app_dir / ".git").exists():
        try:
            current_branch = subprocess.check_output(
                [git_bin, "-C", str(app_dir), "rev-parse", "--abbrev-ref", "HEAD"],
                text=True,
                timeout=2,
            ).strip()
            current_commit = subprocess.check_output(
                [git_bin, "-C", str(app_dir), "rev-parse", "--short", "HEAD"],
                text=True,
                timeout=2,
            ).strip()
        except (OSError, subprocess.SubprocessError):
            pass

    result: dict[str, Any] = {
        "current_version": current_version,
        "current_branch": current_branch,
        "current_commit": current_commit,
        "latest_tag": "",
        "latest_version": "",
        "release_name": "",
        "release_url": "",
        "published_at": "",
        "update_available": False,
        "error": None,
    }
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{RELEASE_REPO}/releases/latest",
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "cdpcore-oled-updater/1.0",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        latest_tag = str(payload.get("tag_name") or "").strip()
        latest_ver = latest_tag.lstrip("vV")
        result["latest_tag"] = latest_tag
        result["latest_version"] = latest_ver
        result["release_name"] = str(payload.get("name") or latest_tag)
        result["release_url"] = str(payload.get("html_url") or "")
        result["published_at"] = str(payload.get("published_at") or "")
        if latest_ver and current_version != "unknown":
            result["update_available"] = _parse_semver(latest_ver) > _parse_semver(current_version)
        elif latest_ver:
            result["update_available"] = True
    except Exception as exc:
        result["error"] = str(exc)
    return result


def _read_update_status() -> dict[str, Any]:
    """Read updater progress JSON and check whether update service is running."""
    status_path = UPDATE_CACHE_DIR / "update_status.json"
    data = read_json_safe(status_path) if status_path.is_file() else {}
    running = False
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", "--quiet", "cdpcore-oled-update.service"],
            timeout=2,
            check=False,
        )
        running = proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        running = False
    if not isinstance(data, dict):
        data = {}
    data["running"] = running
    return data


def _format_cover_label(artist: str, album: str) -> str:
    """Format human-readable label for a cached album cover."""
    a = artist.strip()
    b = album.strip()
    if a and b and a != b:
        return f"{a} – {b}"
    return b or a


def _update_cover_index(cache_dir: Path, filename: str, artist: str, album: str) -> None:
    """Update cover_cache/index.json with human-readable label for filename."""
    label = _format_cover_label(artist, album)
    if not label:
        return
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        idx_path = cache_dir / "index.json"
        idx = read_json_safe(idx_path) if idx_path.is_file() else {}
        if not isinstance(idx, dict):
            idx = {}
        entry = {"artist": artist.strip(), "album": album.strip(), "label": label}
        if idx.get(filename) != entry:
            idx[filename] = entry
            atomic_write_json(idx_path, idx)
    except OSError:
        pass


def _remove_cover_index(cache_dir: Path, filename: str) -> None:
    """Remove filename entry from cover_cache/index.json if present."""
    try:
        idx_path = cache_dir / "index.json"
        if not idx_path.is_file():
            return
        idx = read_json_safe(idx_path)
        if isinstance(idx, dict) and filename in idx:
            del idx[filename]
            atomic_write_json(idx_path, idx)
    except OSError:
        pass


def _safe_cover_filename(name: str) -> str | None:
    """Validate cached cover filename to prevent path traversal."""
    clean = name.strip()
    if ".." in clean or not re.fullmatch(r"[A-Za-z0-9._-]+\.png", clean):
        return None
    return clean


def _current_cover_filename(runtime_dir: Path) -> str:
    """Compute expected cache filename for the currently playing CD."""
    st = read_json_safe(runtime_dir / "status.json")
    disc_id = str(st.get("disc_id") or "")
    artist = str(st.get("artist") or st.get("album") or "")
    album = str(st.get("album") or "")
    total = st.get("tracks_total") or 0
    if not disc_id and not artist and not album:
        return ""
    if disc_id:
        safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in disc_id)
        return f"{safe}.png"
    digest = hashlib.sha1(f"{artist}|{album}|{total}".encode("utf-8")).hexdigest()[:16]
    return f"meta_{digest}.png"


def read_env_dict(env_path: Path) -> dict[str, str]:
    """Read .env file combined with current process defaults."""
    values: dict[str, str] = {
        "OLED_I2C_PORT": os.environ.get("OLED_I2C_PORT", "1"),
        "OLED_I2C_ADDRESS": os.environ.get("OLED_I2C_ADDRESS", "0x3C"),
        "OLED_I2C_FAST_MODE": os.environ.get("OLED_I2C_FAST_MODE", "0"),
        "OLED_CONTRAST": os.environ.get("OLED_CONTRAST", "70"),
        "OLED_PLAYBACK_DIM_SEC": os.environ.get("OLED_PLAYBACK_DIM_SEC", "15"),
        "OLED_IDLE_SLEEP_SEC": os.environ.get("OLED_IDLE_SLEEP_SEC", "300"),
        "OLED_DISC_WELCOME_SEC": os.environ.get("OLED_DISC_WELCOME_SEC", "4.5"),
        "OLED_TIME_MODE": os.environ.get("OLED_TIME_MODE", "elapsed"),
        "OLED_RENDER_MODE": os.environ.get("OLED_RENDER_MODE", "quality"),
        "OLED_DISPLAY_MODE": os.environ.get("OLED_DISPLAY_MODE", "normal"),
        "OLED_FIRST_BOOT_MESSAGE": os.environ.get("OLED_FIRST_BOOT_MESSAGE", ""),
        "OLED_FIRST_BOOT_DURATION_SEC": os.environ.get("OLED_FIRST_BOOT_DURATION_SEC", "8"),
        "OLED_NIGHT_SCHEDULE_ENABLED": os.environ.get("OLED_NIGHT_SCHEDULE_ENABLED", "0"),
        "OLED_NIGHT_START": os.environ.get("OLED_NIGHT_START", "22:00"),
        "OLED_NIGHT_END": os.environ.get("OLED_NIGHT_END", "07:00"),
        "OLED_NIGHT_CONTRAST": os.environ.get("OLED_NIGHT_CONTRAST", "15"),
        "OLED_WEB_PORT": os.environ.get("OLED_WEB_PORT", "8090"),
        "CDPCORE_API_URL": os.environ.get("CDPCORE_API_URL", "http://127.0.0.1:8000/status"),
        "CD_DEVICE": os.environ.get("CD_DEVICE", "/dev/sr0"),
        "DISCOGS_TOKEN": os.environ.get("DISCOGS_TOKEN", ""),
        "IR_ENABLED": os.environ.get("IR_ENABLED", "1"),
        "IR_DEVICE": os.environ.get("IR_DEVICE", ""),
    }
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key in ENV_KEYS:
                values[key] = val
    return values


def write_env_dict(env_path: Path, values: dict[str, str]) -> None:
    """Persist configuration values to .env."""
    lines = [f"{k}={values[k]}" for k in ENV_KEYS if k in values]
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


BOOT_ENV_CANDIDATES = (
    "/boot/armbianEnv.txt",
    "/boot/dietpiEnv.txt",
    "/boot/orangepiEnv.txt",
)


def _detect_boot_env() -> Path:
    """Return the first existing Armbian/DietPi/OrangePi boot env file."""
    for candidate in BOOT_ENV_CANDIDATES:
        path = Path(candidate)
        if path.is_file():
            return path
    raise RuntimeError(
        "Nenalezen žádný boot env soubor (" + ", ".join(BOOT_ENV_CANDIDATES) + ")."
    )


def _resolve_i2c_dt_path(port: int) -> str:
    """Resolve the Linux device-tree node path for an I2C bus port."""
    of_node = Path(f"/sys/bus/i2c/devices/i2c-{port}/of_node")
    if of_node.exists():
        resolved = str(of_node.resolve())
        dt_base = "/sys/firmware/devicetree/base"
        if resolved.startswith(dt_base):
            return resolved[len(dt_base):]
    alias_file = Path(f"/proc/device-tree/aliases/i2c{port}")
    if alias_file.is_file():
        return alias_file.read_bytes().split(b"\x00", 1)[0].decode("utf-8", errors="ignore")
    return ""


def collect_system_diagnostics(app_dir: Path, env_path: Path) -> dict[str, Any]:
    """Collect service health, version, thermal, I2C, drive, and IR input diagnostics."""
    services: dict[str, str] = {}
    systemctl = shutil.which("systemctl")
    for svc in MANAGED_SERVICES:
        if not systemctl:
            services[svc] = "unknown"
            continue
        try:
            res = subprocess.run(
                [systemctl, "is-active", svc],
                capture_output=True,
                text=True,
                timeout=2,
            )
            services[svc] = res.stdout.strip() or ("active" if res.returncode == 0 else "inactive")
        except (OSError, subprocess.SubprocessError):
            services[svc] = "unknown"

    git_version = "unknown"
    git_bin = shutil.which("git")
    if git_bin and (app_dir / ".git").exists():
        try:
            branch = subprocess.check_output(
                [git_bin, "-C", str(app_dir), "rev-parse", "--abbrev-ref", "HEAD"],
                text=True,
                timeout=2,
            ).strip()
            commit = subprocess.check_output(
                [git_bin, "-C", str(app_dir), "rev-parse", "--short", "HEAD"],
                text=True,
                timeout=2,
            ).strip()
            git_version = f"{branch} @ {commit}"
        except (OSError, subprocess.SubprocessError):
            pass

    soc_temp_c: float | None = None
    temp_file = Path("/sys/class/thermal/thermal_zone0/temp")
    if temp_file.is_file():
        try:
            soc_temp_c = round(int(temp_file.read_text(encoding="utf-8").strip()) / 1000.0, 1)
        except (OSError, ValueError):
            pass

    cfg = read_env_dict(env_path)
    try:
        i2c_port = int(cfg.get("OLED_I2C_PORT", "1"))
    except ValueError:
        i2c_port = 1
    freq_hz: int | None = None
    dt_path = _resolve_i2c_dt_path(i2c_port)
    if dt_path:
        freq_file = Path("/proc/device-tree" + dt_path + "/clock-frequency")
        if freq_file.is_file():
            raw = freq_file.read_bytes()
            if len(raw) == 4:
                freq_hz = int.from_bytes(raw, "big")

    cd_device = cfg.get("CD_DEVICE", "/dev/sr0")
    active_ir = find_ir_device(cfg.get("IR_DEVICE", ""))
    rc_events = {
        f"/dev/input/{p.name}"
        for p in Path("/sys/class/rc").glob("rc*/input*/event*")
    }
    ir_devices = [
        (path, name)
        for path, name in list_input_devices()
        if path == active_ir
        or path in rc_events
        or any(hint in name.lower() for hint in IR_NAME_HINTS)
    ]
    return {
        "services": services,
        "git_version": git_version,
        "soc_temp_c": soc_temp_c,
        "i2c": {"port": i2c_port, "freq_hz": freq_hz},
        "cd_drive": {"device": cd_device, "present": os.path.exists(cd_device)},
        "input_devices": ir_devices,
    }


def apply_i2c_fast_mode(port: int, enabled: bool) -> str:
    """Configure 400 kHz I2C Fast Mode in Armbian/DietPi/OrangePi or RPi boot config."""
    # 1. Raspberry Pi config.txt
    for cfg_path in (Path("/boot/firmware/config.txt"), Path("/boot/config.txt")):
        if cfg_path.is_file():
            text = cfg_path.read_text(encoding="utf-8")
            target = "dtparam=i2c_arm=on,i2c_arm_baudrate=400000" if enabled else "dtparam=i2c_arm=on"
            new_text, n = re.subn(r"^dtparam=i2c_arm=.*$", target, text, flags=re.MULTILINE)
            if n == 0 and enabled:
                new_text = text.rstrip("\n") + f"\n{target}\n"
            if new_text != text:
                cfg_path.write_text(new_text, encoding="utf-8")
                return "I2C Fast Mode v config.txt upraven (projevuje se po rebootu)."
            return ""

    # 2. Orange Pi / Armbian / DietPi (*Env.txt + /boot/overlay-user/*.dtbo)
    boot_env = _detect_boot_env()
    overlay_name = f"i2c{port}-fastmode"
    overlay_dir = Path("/boot/overlay-user")
    dtbo_path = overlay_dir / f"{overlay_name}.dtbo"

    if enabled:
        dtc = shutil.which("dtc")
        if not dtc:
            raise RuntimeError(
                "Chybí 'dtc' (device-tree-compiler). Nainstaluj ho přes: sudo apt install device-tree-compiler"
            )
        dt_path = _resolve_i2c_dt_path(port)
        if dt_path:
            target_line = f'  fragment@0 {{\n    target-path = "{dt_path}";\n'
        else:
            target_line = f"  fragment@0 {{\n    target = <&i2c{port}>;\n"
        dts = (
            "/dts-v1/;\n/plugin/;\n/ {\n"
            f"{target_line}"
            "    __overlay__ {\n      clock-frequency = <400000>;\n    };\n  };\n};\n"
        )
        os.makedirs(overlay_dir, exist_ok=True)
        subprocess.run(
            [dtc, "-@", "-I", "dts", "-O", "dtb", "-o", str(dtbo_path), "-"],
            input=dts,
            text=True,
            check=True,
        )
    else:
        dtbo_path.unlink(missing_ok=True)

    original_text = boot_env.read_text(encoding="utf-8")
    lines = original_text.splitlines()
    found_uo = False
    new_lines: list[str] = []
    for line in lines:
        if line.startswith("user_overlays="):
            found_uo = True
            items = [x for x in line.split("=", 1)[1].split() if x and x != overlay_name]
            if enabled:
                items.append(overlay_name)
            if items:
                new_lines.append("user_overlays=" + " ".join(items))
        else:
            new_lines.append(line)
    if enabled and not found_uo:
        new_lines.append(f"user_overlays={overlay_name}")

    updated = "\n".join(new_lines) + "\n"
    if updated != original_text:
        boot_env.write_text(updated, encoding="utf-8")
        return f"I2C Fast Mode (400 kHz) v {boot_env.name} upraven (projevuje se po rebootu)."
    return ""


class WebConfigServer:
    """Runs the settings WebGUI in a background daemon thread."""

    def __init__(
        self,
        port: int,
        env_path: Path,
        keymap_path: Path,
        get_last_ir: Callable[[], dict[str, Any]],
        on_config_saved: Callable[[dict[str, str]], None],
        on_keymap_saved: Callable[[dict[str, str]], None],
        get_status: Callable[[], dict[str, Any]] | None = None,
        on_clear_cache: Callable[[], int] | None = None,
        on_upload_cover: Callable[[bytes], str] | None = None,
        on_delete_current_cover: Callable[[], bool] | None = None,
        get_preview_png: Callable[[], bytes] | None = None,
        get_diagnostics: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.port = port
        self.env_path = env_path
        self.keymap_path = keymap_path
        self.get_last_ir = get_last_ir
        self.on_config_saved = on_config_saved
        self.on_keymap_saved = on_keymap_saved
        self.get_status = get_status or (lambda: {})
        self.on_clear_cache = on_clear_cache or (lambda: 0)
        self.on_upload_cover = on_upload_cover
        self.on_delete_current_cover = on_delete_current_cover
        self.get_preview_png = get_preview_png
        self.get_diagnostics = get_diagnostics or (lambda: collect_system_diagnostics(env_path.parent, env_path))
        self._server: ThreadingHTTPServer | None = None

    def start(self) -> None:
        if self.port <= 0:
            return
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format: str, *_args: Any) -> None:
                return

            def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(max(0, length))
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("Expected JSON object")
                return data

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/":
                    body = HTML_PAGE.encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path == "/api/config":
                    cfg = read_env_dict(parent.env_path)
                    keymap = load_ir_keymap(parent.keymap_path)
                    self._send_json({
                        "config": cfg,
                        "input_devices": list_input_devices(),
                        "ir_keymap": keymap,
                        "ir_actions": list(IR_ACTIONS),
                        "first_boot_done": (parent.env_path.parent / ".not_first_boot").exists(),
                    })
                    return

                if self.path == "/api/ir/last":
                    self._send_json(parent.get_last_ir())
                    return

                if self.path == "/api/status":
                    self._send_json(parent.get_status())
                    return

                if self.path == "/api/backup":
                    payload = {
                        "version": 1,
                        "config": read_env_dict(parent.env_path),
                        "ir_keymap": load_ir_keymap(parent.keymap_path),
                    }
                    body = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="cdpcore-oled-backup.json"')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path == "/api/diagnostics":
                    self._send_json(parent.get_diagnostics())
                    return

                if self.path == "/api/diagnostics/report":
                    diag = parent.get_diagnostics()
                    cfg = read_env_dict(parent.env_path)
                    if cfg.get("DISCOGS_TOKEN"):
                        cfg["DISCOGS_TOKEN"] = "***"
                    sections = [
                        "=== CDPcore OLED Diagnostics Report ===",
                        json.dumps(diag, indent=2, ensure_ascii=False),
                        "\n=== Config (.env, masked) ===",
                        "\n".join(f"{k}={v}" for k, v in cfg.items()),
                    ]
                    journalctl = shutil.which("journalctl")
                    for svc in MANAGED_SERVICES:
                        sections.append(f"\n=== Journal: {svc} (last 200) ===")
                        if not journalctl:
                            sections.append("journalctl není dostupný.")
                            continue
                        try:
                            res = subprocess.run(
                                [journalctl, "-u", svc, "-n", "200", "--no-pager"],
                                capture_output=True,
                                text=True,
                                timeout=3,
                            )
                            sections.append(res.stdout or res.stderr or "(žádné záznamy)")
                        except (OSError, subprocess.SubprocessError) as exc:
                            sections.append(f"Chyba: {exc}")
                    body = ("\n".join(sections) + "\n").encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="cdpcore-oled-diagnostics.txt"')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path == "/api/system/update/check":
                    self._send_json(_check_latest_release(parent.env_path.parent))
                    return

                if self.path == "/api/system/update/status":
                    self._send_json(_read_update_status())
                    return

                if self.path == "/api/git/branches":
                    app_dir = parent.env_path.parent
                    branches = ["main"]
                    current = "main"
                    git_bin = shutil.which("git")
                    if git_bin and (app_dir / ".git").exists():
                        try:
                            current = subprocess.check_output(
                                [git_bin, "-C", str(app_dir), "rev-parse", "--abbrev-ref", "HEAD"],
                                text=True,
                                timeout=2,
                            ).strip() or "main"
                            raw_br = subprocess.check_output(
                                [git_bin, "-C", str(app_dir), "branch", "-r", "--format=%(refname:short)"],
                                text=True,
                                timeout=2,
                            )
                            seen = {"main"}
                            for line in raw_br.splitlines():
                                name = line.strip()
                                if name.startswith("origin/"):
                                    name = name[len("origin/"):]
                                if name and name != "HEAD" and name not in seen:
                                    seen.add(name)
                                    branches.append(name)
                        except (OSError, subprocess.SubprocessError):
                            pass
                    self._send_json({"current": current, "branches": branches})
                    return

                if self.path.startswith("/api/service/logs"):
                    qs = parse_qs(urlparse(self.path).query)
                    svc = (qs.get("service") or [""])[0]
                    if svc not in MANAGED_SERVICES:
                        self._send_json({"error": "Neplatná služba."}, HTTPStatus.BAD_REQUEST)
                        return
                    try:
                        lines = max(10, min(200, int((qs.get("lines") or ["60"])[0])))
                    except ValueError:
                        lines = 60
                    journalctl = shutil.which("journalctl")
                    if not journalctl:
                        self._send_json({"service": svc, "logs": "journalctl není dostupný."})
                        return
                    try:
                        res = subprocess.run(
                            [journalctl, "-u", svc, "-n", str(lines), "--no-pager"],
                            capture_output=True,
                            text=True,
                            timeout=3,
                        )
                        logs = res.stdout or res.stderr or "(žádné záznamy)"
                    except (OSError, subprocess.SubprocessError) as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json({"service": svc, "logs": logs})
                    return

                if self.path == "/api/cache/list":
                    app_dir = parent.env_path.parent
                    cache_dir = app_dir / "cover_cache"
                    runtime_dir = get_runtime_dir(app_dir)
                    current_name = _current_cover_filename(runtime_dir)
                    live_st = read_json_safe(runtime_dir / "status.json")
                    live_artist = str(live_st.get("artist") or "")
                    live_album = str(live_st.get("album") or "")
                    live_label = _format_cover_label(live_artist, live_album)
                    index = read_json_safe(cache_dir / "index.json") if (cache_dir / "index.json").is_file() else {}
                    if not isinstance(index, dict):
                        index = {}
                    items: list[dict[str, Any]] = []
                    if cache_dir.is_dir():
                        files = sorted(
                            (p for p in cache_dir.glob("*.png") if p.is_file()),
                            key=lambda p: p.stat().st_mtime,
                            reverse=True,
                        )
                        for p in files:
                            st = p.stat()
                            is_cur = bool(current_name and p.name == current_name)
                            entry = index.get(p.name)
                            if isinstance(entry, dict):
                                artist = str(entry.get("artist") or (live_artist if is_cur else "") or "")
                                album = str(entry.get("album") or (live_album if is_cur else "") or "")
                                entry_label = str(entry.get("label") or "")
                            else:
                                artist = live_artist if is_cur else ""
                                album = live_album if is_cur else ""
                                entry_label = ""
                            label = entry_label or (live_label if is_cur else "") or p.stem
                            items.append({
                                "filename": p.name,
                                "artist": artist,
                                "album": album,
                                "label": label,
                                "size": st.st_size,
                                "mtime": int(st.st_mtime),
                                "is_current": is_cur,
                            })
                    self._send_json({"items": items})
                    return

                if self.path.startswith("/api/cache/image/"):
                    raw_name = self.path[len("/api/cache/image/"):].split("?", 1)[0]
                    safe_name = _safe_cover_filename(unquote(raw_name))
                    if not safe_name:
                        self._send_json({"error": "Neplatný název souboru."}, HTTPStatus.BAD_REQUEST)
                        return
                    img_path = parent.env_path.parent / "cover_cache" / safe_name
                    if not img_path.is_file():
                        self._send_json({"error": "Obal nenalezen."}, HTTPStatus.NOT_FOUND)
                        return
                    png = img_path.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return

                if self.path.startswith("/api/preview.png"):
                    if parent.get_preview_png is None:
                        self._send_json({"error": "Preview unavailable"}, HTTPStatus.NOT_FOUND)
                        return
                    png = parent.get_preview_png()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return

                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

            def do_POST(self) -> None:  # noqa: N802
                try:
                    data = self._read_json()
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return

                if self.path == "/api/config":
                    old_cfg = read_env_dict(parent.env_path)
                    cfg = dict(old_cfg)
                    for key in ENV_KEYS:
                        if key in data and data[key] is not None:
                            cfg[key] = str(data[key]).strip()
                    if "OLED_FIRST_BOOT_MESSAGE" in cfg:
                        raw_msg = cfg["OLED_FIRST_BOOT_MESSAGE"].replace("\r", "").replace("\n", "|").strip()
                        cfg["OLED_FIRST_BOOT_MESSAGE"] = raw_msg[:120]
                    if "OLED_FIRST_BOOT_DURATION_SEC" in cfg:
                        try:
                            dur_val = max(2.0, min(30.0, float(cfg["OLED_FIRST_BOOT_DURATION_SEC"])))
                        except ValueError:
                            dur_val = 8.0
                        cfg["OLED_FIRST_BOOT_DURATION_SEC"] = str(int(dur_val)) if dur_val.is_integer() else f"{dur_val:g}"
                    write_env_dict(parent.env_path, cfg)
                    parent.on_config_saved(cfg)

                    extra_msg = ""
                    if cfg.get("OLED_I2C_FAST_MODE") != old_cfg.get("OLED_I2C_FAST_MODE"):
                        try:
                            port = int(cfg.get("OLED_I2C_PORT", "1"))
                            enabled = cfg.get("OLED_I2C_FAST_MODE", "0") in ("1", "true", "yes")
                            extra_msg = apply_i2c_fast_mode(port, enabled)
                        except Exception as exc:
                            self._send_json({"error": f"I2C Fast Mode chyba: {exc}"}, HTTPStatus.BAD_REQUEST)
                            return

                    msg = "Nastavení uloženo do .env."
                    if extra_msg:
                        msg = f"{msg} {extra_msg}"
                    self._send_json({"ok": True, "message": msg})
                    return

                if self.path == "/api/backup":
                    cfg_in = data.get("config")
                    km_in = data.get("ir_keymap")
                    if cfg_in is None and km_in is None:
                        self._send_json({"error": "Záloha neobsahuje 'config' ani 'ir_keymap'."}, HTTPStatus.BAD_REQUEST)
                        return
                    cfg_count = 0
                    km_count = 0
                    if cfg_in is not None:
                        if not isinstance(cfg_in, dict):
                            self._send_json({"error": "Pole 'config' musí být objekt."}, HTTPStatus.BAD_REQUEST)
                            return
                        cfg = read_env_dict(parent.env_path)
                        for key in ENV_KEYS:
                            if key in cfg_in and cfg_in[key] is not None:
                                cfg[key] = str(cfg_in[key]).strip()
                                cfg_count += 1
                        if "OLED_FIRST_BOOT_MESSAGE" in cfg:
                            raw_msg = cfg["OLED_FIRST_BOOT_MESSAGE"].replace("\r", "").replace("\n", "|").strip()
                            cfg["OLED_FIRST_BOOT_MESSAGE"] = raw_msg[:120]
                        if "OLED_FIRST_BOOT_DURATION_SEC" in cfg:
                            try:
                                dur_val = max(2.0, min(30.0, float(cfg["OLED_FIRST_BOOT_DURATION_SEC"])))
                            except ValueError:
                                dur_val = 8.0
                            cfg["OLED_FIRST_BOOT_DURATION_SEC"] = str(int(dur_val)) if dur_val.is_integer() else f"{dur_val:g}"
                        write_env_dict(parent.env_path, cfg)
                        parent.on_config_saved(cfg)
                    if km_in is not None:
                        if not isinstance(km_in, dict):
                            self._send_json({"error": "Pole 'ir_keymap' musí být objekt."}, HTTPStatus.BAD_REQUEST)
                            return
                        clean = {
                            str(k).strip(): str(v).strip()
                            for k, v in km_in.items()
                            if str(k).strip() and str(v).strip()
                        }
                        save_ir_keymap(parent.keymap_path, clean)
                        parent.on_keymap_saved(clean or dict(DEFAULT_KEYMAP))
                        km_count = len(clean)
                    self._send_json({
                        "ok": True,
                        "message": f"Záloha obnovena ({cfg_count} položek nastavení, {km_count} IR tlačítek).",
                    })
                    return

                if self.path == "/api/ir/keymap":
                    clean = {
                        str(k).strip(): str(v).strip()
                        for k, v in data.items()
                        if str(k).strip() and str(v).strip()
                    }
                    save_ir_keymap(parent.keymap_path, clean)
                    parent.on_keymap_saved(clean or dict(DEFAULT_KEYMAP))
                    self._send_json({
                        "ok": True,
                        "message": f"IR mapování uloženo ({len(clean)} tlačítek).",
                    })
                    return

                if self.path == "/api/cache/clear":
                    removed = parent.on_clear_cache()
                    self._send_json({
                        "ok": True,
                        "message": f"Cache obalů vymazána ({removed} souborů).",
                    })
                    return

                if self.path == "/api/cache/upload":
                    target_filename = str(data.get("filename") or "").strip()
                    safe_target = ""
                    if target_filename:
                        safe_target = _safe_cover_filename(target_filename) or ""
                        if not safe_target:
                            self._send_json({"error": "Neplatný název souboru."}, HTTPStatus.BAD_REQUEST)
                            return
                    elif parent.on_upload_cover is None:
                        self._send_json({"error": "Upload není podporován."}, HTTPStatus.BAD_REQUEST)
                        return
                    image_url = str(data.get("image_url") or "").strip()
                    try:
                        if image_url:
                            parsed_u = urlparse(image_url)
                            if parsed_u.scheme not in ("http", "https") or not parsed_u.netloc:
                                raise ValueError("Neplatná URL (povoleno jen http/https).")
                            req = urllib.request.Request(
                                image_url,
                                headers={"User-Agent": "cdpcore-oled/1.0"},
                            )
                            with urllib.request.urlopen(req, timeout=6) as resp:
                                raw_bytes = resp.read(10 * 1024 * 1024)
                        else:
                            b64 = str(data.get("image_base64") or "")
                            if "," in b64:
                                b64 = b64.split(",", 1)[1]
                            raw_bytes = base64.b64decode(b64, validate=True)
                        if safe_target:
                            cache_dir = parent.env_path.parent / "cover_cache"
                            cache_dir.mkdir(parents=True, exist_ok=True)
                            with Image.open(BytesIO(raw_bytes)) as img:
                                gray = ImageOps.fit(
                                    img.convert("L"),
                                    (36, 36),
                                    method=Image.Resampling.LANCZOS,
                                )
                                gray = ImageOps.autocontrast(gray, cutoff=2)
                                bmp = gray.convert("1", dither=Image.Dither.NONE)
                            bmp.save(cache_dir / safe_target, format="PNG")
                            ipc_port = parent.ipc_port if hasattr(parent, "ipc_port") else int(os.environ.get("OLED_IPC_PORT", "8091"))
                            send_oled_event("reload_cover", port=ipc_port)
                            self._send_json({
                                "ok": True,
                                "message": f"Obal '{safe_target}' byl nahrazen.",
                            })
                            return
                        filename = parent.on_upload_cover(raw_bytes)
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json({
                        "ok": True,
                        "message": f"Vlastní obal uložen ({filename}).",
                    })
                    return

                if self.path == "/api/cache/delete":
                    safe_name = _safe_cover_filename(str(data.get("filename") or ""))
                    if not safe_name:
                        self._send_json({"error": "Neplatný název souboru."}, HTTPStatus.BAD_REQUEST)
                        return
                    img_path = parent.env_path.parent / "cover_cache" / safe_name
                    deleted = False
                    if img_path.is_file():
                        img_path.unlink()
                        deleted = True
                    _remove_cover_index(img_path.parent, safe_name)
                    ipc_port = parent.ipc_port if hasattr(parent, "ipc_port") else int(os.environ.get("OLED_IPC_PORT", "8091"))
                    send_oled_event("reload_cover", port=ipc_port)
                    msg = f"Obal '{safe_name}' byl smazán." if deleted else f"Obal '{safe_name}' nebyl nalezen."
                    self._send_json({"ok": True, "deleted": deleted, "message": msg})
                    return

                if self.path == "/api/cache/delete_current":
                    if parent.on_delete_current_cover is None:
                        self._send_json({"error": "Mazání obalu není podporováno."}, HTTPStatus.BAD_REQUEST)
                        return
                    try:
                        deleted = parent.on_delete_current_cover()
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    msg = "Obal aktuálního CD byl smazán." if deleted else "Pro aktuální CD nebyl uložen žádný obal."
                    self._send_json({"ok": True, "message": msg})
                    return

                if self.path == "/api/service/control":
                    svc = str(data.get("service") or "")
                    action = str(data.get("action") or "")
                    if svc not in MANAGED_SERVICES or action not in ("start", "stop", "restart"):
                        self._send_json({"error": "Neplatná služba nebo akce."}, HTTPStatus.BAD_REQUEST)
                        return
                    systemctl = shutil.which("systemctl")
                    if not systemctl:
                        self._send_json({"error": "systemctl není dostupný."}, HTTPStatus.BAD_REQUEST)
                        return
                    if svc == "cdpcore-oled-web.service":
                        def _ctl_web() -> None:
                            threading.Event().wait(0.25)
                            subprocess.Popen([systemctl, action, svc])

                        threading.Thread(target=_ctl_web, daemon=True).start()
                    else:
                        try:
                            subprocess.run([systemctl, action, svc], check=True, capture_output=True, text=True, timeout=5)
                        except (OSError, subprocess.SubprocessError) as exc:
                            self._send_json({"error": f"Akce selhala: {exc}"}, HTTPStatus.BAD_REQUEST)
                            return
                    self._send_json({"ok": True, "message": f"Služba {svc}: akce '{action}' provedena."})
                    return

                if self.path == "/api/service/restart":
                    systemctl = shutil.which("systemctl")
                    if not systemctl:
                        self._send_json(
                            {"error": "systemctl není na tomto systému dostupný (simulační režim)."},
                            HTTPStatus.BAD_REQUEST,
                        )
                        return

                    def _restart() -> None:
                        threading.Event().wait(0.3)
                        subprocess.Popen([
                            systemctl,
                            "restart",
                            "cdpcore-oled.service",
                            "cdpcore-oled-ir.service",
                            "cdpcore-oled-web.service",
                        ])

                    threading.Thread(target=_restart, daemon=True).start()
                    self._send_json({
                        "ok": True,
                        "message": "Služby (OLED, IR, WebGUI) se restartují…",
                    })
                    return

                if self.path == "/api/system/poweroff":
                    systemctl = shutil.which("systemctl")
                    if not systemctl:
                        self._send_json(
                            {"error": "systemctl není na tomto systému dostupný (simulační režim)."},
                            HTTPStatus.BAD_REQUEST,
                        )
                        return
                    ipc_port = parent.ipc_port if hasattr(parent, "ipc_port") else int(os.environ.get("OLED_IPC_PORT", "8091"))
                    send_oled_event("poweroff", port=ipc_port)

                    def _poweroff() -> None:
                        threading.Event().wait(1.8)
                        subprocess.Popen([systemctl, "poweroff"])

                    threading.Thread(target=_poweroff, daemon=True).start()
                    self._send_json({
                        "ok": True,
                        "message": "Orange Pi se bezpečně vypíná…",
                    })
                    return

                if self.path == "/api/first_boot/reset":
                    marker = parent.env_path.parent / ".not_first_boot"
                    try:
                        marker.unlink(missing_ok=True)
                    except OSError as exc:
                        self._send_json({"error": f"Nepodařilo se smazat .not_first_boot: {exc}"}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json({
                        "ok": True,
                        "first_boot_done": False,
                        "message": "Soubor .not_first_boot byl smazán. Věnování se zobrazí při příštím spuštění.",
                    })
                    return

                if self.path == "/api/display/test":
                    screen = str(data.get("screen") or "pattern").strip()
                    valid_screens = {s[0] for s in DEMO_SCREENS}
                    if screen not in valid_screens:
                        self._send_json({"error": "Neplatná obrazovka testu."}, HTTPStatus.BAD_REQUEST)
                        return
                    try:
                        duration = max(2.0, min(15.0, float(data.get("duration", 4.0))))
                    except (TypeError, ValueError):
                        duration = 4.0
                    send_oled_event(
                        "display_test",
                        {"screen": screen, "duration": duration},
                        port=parent.ipc_port if hasattr(parent, "ipc_port") else int(os.environ.get("OLED_IPC_PORT", "8091")),
                    )
                    dur_label = int(duration) if duration.is_integer() else f"{duration:g}"
                    self._send_json({"ok": True, "message": f"Test displeje spuštěn: {screen} ({dur_label} s)."})
                    return

                if self.path == "/api/system/update":
                    app_dir = parent.env_path.parent
                    mode = str(data.get("mode") or "").strip().lower()
                    target = str(data.get("target") or "").strip()
                    if not mode:
                        if data.get("tag"):
                            mode = "release"
                            target = str(data.get("tag")).strip()
                        else:
                            mode = "branch"
                            target = str(data.get("branch") or "main").strip()
                    if mode == "release":
                        if not re.fullmatch(r"[A-Za-z0-9._-]+", target) or not target:
                            self._send_json({"error": "Neplatný tag release."}, HTTPStatus.BAD_REQUEST)
                            return
                    elif mode == "branch":
                        if not re.fullmatch(r"[A-Za-z0-9._/-]+", target) or target.startswith("-") or ".." in target:
                            self._send_json({"error": "Neplatný název větve."}, HTTPStatus.BAD_REQUEST)
                            return
                    else:
                        self._send_json({"error": "Neplatný režim aktualizace."}, HTTPStatus.BAD_REQUEST)
                        return

                    if _read_update_status().get("running"):
                        self._send_json({"error": "Aktualizace již probíhá."}, HTTPStatus.CONFLICT)
                        return

                    try:
                        UPDATE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                        atomic_write_json(
                            UPDATE_CACHE_DIR / "update_request.json",
                            {"mode": mode, "target": target},
                        )
                        atomic_write_json(
                            UPDATE_CACHE_DIR / "update_status.json",
                            {"phase": "queued", "mode": mode, "target": target},
                        )
                    except OSError as exc:
                        self._send_json({"error": f"Nelze zapsat požadavek: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)
                        return

                    unit_path = Path("/etc/systemd/system/cdpcore-oled-update.service")
                    if unit_path.is_file():
                        try:
                            subprocess.run(
                                ["systemctl", "start", "--no-block", "cdpcore-oled-update.service"],
                                check=True,
                                timeout=5,
                            )
                        except (OSError, subprocess.SubprocessError) as exc:
                            self._send_json({"error": f"Nelze spustit updater službu: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)
                            return
                    else:
                        updater_bin = Path("/usr/local/bin/cdpcore-oled-update")
                        if not updater_bin.is_file():
                            updater_bin = app_dir / "cdpcore-oled-update"
                        if not updater_bin.is_file():
                            self._send_json({"error": "Skript cdpcore-oled-update nenalezen."}, HTTPStatus.NOT_FOUND)
                            return
                        subprocess.Popen(["/bin/bash", str(updater_bin)], start_new_session=True)

                    self._send_json({
                        "ok": True,
                        "mode": mode,
                        "target": target,
                        "message": f"Aktualizace ({mode}: {target}) spuštěna…",
                    })
                    return

                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        self._server = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


class WebUiDaemon:
    """Standalone WebGUI service communicating with OLED & IR via runtime_ipc."""

    def __init__(self, app_dir: Path | None = None) -> None:
        self.app_dir = app_dir or Path(__file__).resolve().parent
        self.env_path = self.app_dir / ".env"
        self.keymap_path = self.app_dir / "ir_keymap.json"
        self.cover_cache_dir = self.app_dir / "cover_cache"
        self.runtime_dir = get_runtime_dir(self.app_dir)
        load_env_file(self.env_path)

        self.port = int(os.environ.get("OLED_WEB_PORT", "8090"))
        self.ipc_port = int(os.environ.get("OLED_IPC_PORT", "8091"))
        self._stop_event = threading.Event()
        self.server = WebConfigServer(
            port=self.port,
            env_path=self.env_path,
            keymap_path=self.keymap_path,
            get_last_ir=self.get_last_ir,
            on_config_saved=self.on_config_saved,
            on_keymap_saved=self.on_keymap_saved,
            get_status=self.get_status,
            on_clear_cache=self.clear_cache,
            on_upload_cover=self.upload_cover,
            on_delete_current_cover=self.delete_current_cover,
            get_preview_png=self.get_preview_png,
        )

    def get_last_ir(self) -> dict[str, Any]:
        return read_json_safe(self.runtime_dir / "ir_last.json")

    def on_config_saved(self, _cfg: dict[str, str]) -> None:
        send_oled_event("reload_config", port=self.ipc_port)

    def on_keymap_saved(self, _km: dict[str, str]) -> None:
        send_oled_event("reload_keymap", port=self.ipc_port)

    def get_status(self) -> dict[str, Any]:
        st = read_json_safe(self.runtime_dir / "status.json")
        cache_files = list(self.cover_cache_dir.glob("*.png")) if self.cover_cache_dir.is_dir() else []
        cache_bytes = sum(p.stat().st_size for p in cache_files if p.is_file())
        st.setdefault("api_ok", False)
        st.setdefault("state", "offline")
        st.setdefault("physical_disc", "unknown")
        st.setdefault("cd_device", os.environ.get("CD_DEVICE", "/dev/sr0"))
        st["cache_count"] = len(cache_files)
        st["cache_bytes"] = cache_bytes
        return st

    def clear_cache(self) -> int:
        removed = 0
        if self.cover_cache_dir.is_dir():
            for path in self.cover_cache_dir.glob("*.png"):
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
            try:
                (self.cover_cache_dir / "index.json").unlink(missing_ok=True)
            except OSError:
                pass
        send_oled_event("reload_cover", port=self.ipc_port)
        return removed

    def _current_cover_cache_path(self) -> Path:
        st = read_json_safe(self.runtime_dir / "status.json")
        disc_id = str(st.get("disc_id") or "")
        artist = str(st.get("artist") or st.get("album") or "")
        album = str(st.get("album") or "")
        total = st.get("tracks_total") or 0
        if not disc_id and not artist and not album:
            raise RuntimeError("Momentálně není vložené žádné CD s metadaty.")
        if disc_id:
            safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in disc_id)
            return self.cover_cache_dir / f"{safe}.png"
        digest = hashlib.sha1(f"{artist}|{album}|{total}".encode("utf-8")).hexdigest()[:16]
        return self.cover_cache_dir / f"meta_{digest}.png"

    def delete_current_cover(self) -> bool:
        cache_path = self._current_cover_cache_path()
        if cache_path.is_file():
            cache_path.unlink()
            _remove_cover_index(self.cover_cache_dir, cache_path.name)
            send_oled_event("reload_cover", port=self.ipc_port)
            return True
        return False

    def upload_cover(self, raw_bytes: bytes) -> str:
        cache_path = self._current_cover_cache_path()
        with Image.open(BytesIO(raw_bytes)) as img:
            gray = ImageOps.fit(
                img.convert("L"),
                (36, 36),
                method=Image.Resampling.LANCZOS,
            )
            gray = ImageOps.autocontrast(gray, cutoff=2)
            bmp = gray.convert("1", dither=Image.Dither.NONE)

        self.cover_cache_dir.mkdir(parents=True, exist_ok=True)
        bmp.save(cache_path, format="PNG")
        st = read_json_safe(self.runtime_dir / "status.json")
        _update_cover_index(
            self.cover_cache_dir,
            cache_path.name,
            str(st.get("artist") or ""),
            str(st.get("album") or ""),
        )
        send_oled_event("reload_cover", port=self.ipc_port)
        return cache_path.name

    def get_preview_png(self) -> bytes:
        preview_path = self.runtime_dir / "preview.png"
        if preview_path.is_file():
            try:
                return preview_path.read_bytes()
            except OSError:
                pass
        blank = Image.new("1", (384, 192), 0)
        buf = BytesIO()
        blank.save(buf, format="PNG")
        return buf.getvalue()

    def run(self) -> int:
        signal.signal(signal.SIGTERM, lambda *_: self._stop_event.set())
        signal.signal(signal.SIGINT, lambda *_: self._stop_event.set())
        self.server.start()
        try:
            while not self._stop_event.is_set():
                self._stop_event.wait(1.0)
        finally:
            self.server.stop()
        return 0


if __name__ == "__main__":
    sys.exit(WebUiDaemon().run())
