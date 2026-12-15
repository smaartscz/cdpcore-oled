#!/usr/bin/env python3
"""Linux evdev IR remote receiver for Orange Pi / Armbian."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

try:
    import evdev
    from evdev import ecodes
except ImportError:  # pragma: no cover - optional / non-Linux fallback
    evdev = None  # type: ignore[assignment]
    ecodes = None  # type: ignore[assignment]

IR_NAME_HINTS = ("sunxi-ir", "gpio_ir", "ir_recv", "lirc", "ir")

DEFAULT_KEYMAP: dict[str, str] = {
    "KEY_PLAYPAUSE": "play_pause",
    "KEY_PLAY": "play",
    "KEY_PLAYCD": "play",
    "KEY_PAUSE": "pause",
    "KEY_PAUSECD": "pause",
    "KEY_STOP": "stop",
    "KEY_STOPCD": "stop",
    "KEY_NEXTSONG": "next",
    "KEY_FASTFORWARD": "seek_fwd",
    "KEY_PREVIOUSSONG": "prev",
    "KEY_REWIND": "seek_back",
    "KEY_VOLUMEUP": "volume_up",
    "KEY_VOLUMEDOWN": "volume_down",
    "KEY_MUTE": "mute",
    "KEY_EJECTCD": "eject",
    "KEY_EJECTCLOSECD": "eject",
    "KEY_POWER": "power",
}

REPEATABLE_ACTIONS = frozenset({"volume_up", "volume_down", "seek_fwd", "seek_back"})


def list_input_devices() -> list[tuple[str, str]]:
    """Return list of (path, name) for all readable /dev/input/event* devices."""
    if evdev is None:
        return []
    devices: list[tuple[str, str]] = []
    for path in sorted(evdev.list_devices()):
        try:
            dev = evdev.InputDevice(path)
            devices.append((path, dev.name))
            dev.close()
        except OSError:
            continue
    return devices


def find_ir_device(configured_path: str = "") -> str | None:
    """Return configured IR device path or auto-detect Orange Pi IR receiver."""
    if evdev is None:
        return None
    if configured_path:
        return configured_path if os.path.exists(configured_path) else None

    for path, name in list_input_devices():
        low = name.lower()
        if any(hint in low for hint in IR_NAME_HINTS):
            return path
    return None


def load_ir_keymap(path: Path) -> dict[str, str]:
    """Load custom IR keymap JSON (merged over DEFAULT_KEYMAP)."""
    merged = dict(DEFAULT_KEYMAP)
    if not path.is_file():
        return merged
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(k, str) and isinstance(v, str) and v:
                    merged[k] = v
    except (OSError, ValueError):
        pass
    return merged


def save_ir_keymap(path: Path, keymap: dict[str, str]) -> None:
    """Persist IR keymap JSON."""
    path.write_text(
        json.dumps(keymap, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


class IrController:
    """Background listener reading IR key events from Linux evdev."""

    def __init__(
        self,
        on_action: Callable[[str], None],
        device_path: str = "",
        keymap: dict[str, str] | None = None,
    ) -> None:
        self.on_action = on_action
        self.configured_path = device_path.strip()
        self.keymap = keymap or dict(DEFAULT_KEYMAP)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_action_time: dict[str, float] = {}
        self._event_lock = threading.Lock()
        self._last_event: dict[str, Any] = {}
        self._last_scancode: str = ""

    def set_keymap(self, keymap: dict[str, str]) -> None:
        with self._event_lock:
            self.keymap = dict(keymap)

    def get_last_event(self) -> dict[str, Any]:
        with self._event_lock:
            return dict(self._last_event)

    def start(self) -> None:
        if evdev is None or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _record_event(self, key_name: str, scancode: str, device_name: str) -> None:
        with self._event_lock:
            self._last_event = {
                "key_name": key_name,
                "scancode": scancode,
                "device": device_name,
                "timestamp": time.time(),
            }

    def _dispatch_code(self, key_name: str, scancode: str, value: int) -> None:
        # value: 1 = press, 2 = hold/repeat, 0 = release
        if value == 0:
            return
        with self._event_lock:
            action = self.keymap.get(key_name) or self.keymap.get(scancode)
        if not action:
            return
        if value == 2 and action not in REPEATABLE_ACTIONS:
            return

        now = time.monotonic()
        min_gap = 0.08 if action in REPEATABLE_ACTIONS else 0.25
        last = self._last_action_time.get(action, 0.0)
        if now - last < min_gap:
            return
        self._last_action_time[action] = now
        self.on_action(action)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            path = find_ir_device(self.configured_path)
            if not path:
                self._stop_event.wait(3.0)
                continue
            dev = None
            try:
                dev = evdev.InputDevice(path)
                for event in dev.read_loop():
                    if self._stop_event.is_set():
                        break
                    if event.type == ecodes.EV_MSC and event.code == ecodes.MSC_SCAN:
                        sc = f"0x{event.value:x}"
                        with self._event_lock:
                            self._last_scancode = sc
                        self._record_event("", sc, dev.name)
                        self._dispatch_code("", sc, 1)
                        continue
                    if event.type != ecodes.EV_KEY:
                        continue
                    key_name = ecodes.KEY.get(event.code)
                    if isinstance(key_name, list):
                        key_name = key_name[0]
                    key_str = key_name if isinstance(key_name, str) else f"CODE_{event.code}"
                    with self._event_lock:
                        sc = self._last_scancode
                    if event.value == 1:
                        self._record_event(key_str, sc, dev.name)
                    self._dispatch_code(key_str, sc, event.value)
            except OSError:
                self._stop_event.wait(2.0)
            finally:
                if dev is not None:
                    try:
                        dev.close()
                    except OSError:
                        pass


def _cli() -> int:
    parser = argparse.ArgumentParser(description="Test Orange Pi evdev IR receiver")
    parser.add_argument("--list", action="store_true", help="List input devices")
    parser.add_argument("--test", action="store_true", help="Print live IR events")
    parser.add_argument("--device", default="", help="Override /dev/input/eventX")
    args = parser.parse_args()

    if evdev is None:
        print("Chyba: knihovna 'evdev' není nainstalovaná (pip install evdev).", file=sys.stderr)
        return 1

    if args.list:
        for path, name in list_input_devices():
            print(f"{path}: {name}")
        return 0

    path = find_ir_device(args.device)
    if not path:
        print("IR zařízení nenalezeno. Zkus --list nebo zadej --device /dev/input/eventX.", file=sys.stderr)
        return 1

    dev = evdev.InputDevice(path)
    print(f"Naslouchám na {path} ({dev.name}) — mačkej tlačítka na ovladači (Ctrl+C pro konec)...")
    try:
        for event in dev.read_loop():
            if event.type == ecodes.EV_MSC and event.code == ecodes.MSC_SCAN:
                print(f"  [SCAN] 0x{event.value:x}")
            elif event.type == ecodes.EV_KEY:
                key_name = ecodes.KEY.get(event.code, f"CODE_{event.code}")
                print(f"  [KEY]  {key_name} (value={event.value})")
    except KeyboardInterrupt:
        return 0
    finally:
        dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
