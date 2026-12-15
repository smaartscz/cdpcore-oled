#!/usr/bin/env python3
"""Render a live 5-second OLED demo of the disc welcome card using a cached cover."""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
SPEC = importlib.util.spec_from_file_location("cdpcore_oled", APP_DIR / "cdpcore-oled.py")
assert SPEC and SPEC.loader
cdp = importlib.util.module_from_spec(SPEC)
sys.modules["cdpcore_oled"] = cdp
SPEC.loader.exec_module(cdp)


def main() -> int:
    daemon = cdp.OledDaemon(app_dir=APP_DIR)
    cached_covers = sorted(daemon.cover_cache_dir.glob("*.png"))
    disc_id = cached_covers[0].stem if cached_covers else "DEMO_DISC"

    daemon.api_ok = True
    daemon.status_data = {
        "state": "playing",
        "disc_id": disc_id,
        "album": "That's the Spirit",
        "artist": "Bring Me the Horizon",
        "tracks_total": 11,
        "track_number": 1,
        "track_title": "Doomed",
        "elapsed": 12,
        "duration": 274,
    }

    start = time.monotonic()
    while True:
        now = time.monotonic()
        if now - start >= 5.5:
            break
        daemon.render(now, "playing")
        time.sleep(0.033)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
