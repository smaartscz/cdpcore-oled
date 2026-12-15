#!/usr/bin/env python3
"""Pure-Python Linux evdev (/dev/input/event*) IR receiver for Orange Pi / Armbian."""

from __future__ import annotations

import argparse
import glob
import json
import os
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

try:
    import fcntl
except ImportError:  # pragma: no cover - non-Linux development fallback
    fcntl = None  # type: ignore[assignment]

# Linux input subsystem constants (<linux/input.h>, <linux/input-event-codes.h>)
EV_KEY = 0x01
EV_MSC = 0x04
MSC_SCAN = 0x04

# _IOC(_IOC_READ=2, 'E'=0x45, 0x06, len=256)
EVIOCGNAME_256 = (2 << 30) | (256 << 16) | (ord("E") << 8) | 0x06

IS_64BIT = struct.calcsize("l") == 8
INPUT_EVENT_FMT = "llHHi" if IS_64BIT else "IIHHi"
INPUT_EVENT_SIZE = struct.calcsize(INPUT_EVENT_FMT)

KEY_CODE_NAMES: dict[int, str] = {
    103: "KEY_UP",
    105: "KEY_LEFT",
    106: "KEY_RIGHT",
    108: "KEY_DOWN",
    113: "KEY_MUTE",
    114: "KEY_VOLUMEDOWN",
    115: "KEY_VOLUMEUP",
    116: "KEY_POWER",
    119: "KEY_PAUSE",
    128: "KEY_STOP",
    161: "KEY_EJECTCD",
    162: "KEY_EJECTCLOSECD",
    163: "KEY_NEXTSONG",
    164: "KEY_PLAYPAUSE",
    165: "KEY_PREVIOUSSONG",
    166: "KEY_STOPCD",
    168: "KEY_REWIND",
    200: "KEY_PLAYCD",
    201: "KEY_PAUSECD",
    207: "KEY_PLAY",
    208: "KEY_FASTFORWARD",
    352: "KEY_OK",
}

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


def _read_device_name(path: str) -> str:
    """Query evdev device name via EVIOCGNAME ioctl."""
    if fcntl is None:
        return ""
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        buf = bytearray(256)
        fcntl.ioctl(fd, EVIOCGNAME_256, buf, True)
        return buf.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    except OSError:
        return ""
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def list_input_devices() -> list[tuple[str, str]]:
    """Return list of (path, name) for all readable /dev/input/event* devices."""
    devices: list[tuple[str, str]] = []
    for path in sorted(glob.glob("/dev/input/event*")):
        name = _read_device_name(path)
        if name:
            devices.append((path, name))
    return devices


def enable_all_rc_protocols() -> None:
    """Enable all kernel IR decoders on /sys/class/rc/rc*/protocols (like ir-keytable -p all)."""
    for proto_path in sorted(glob.glob("/sys/class/rc/rc*/protocols")):
        try:
            raw = Path(proto_path).read_text(encoding="utf-8")
            tokens = [t.strip("[]") for t in raw.split() if t.strip("[]")]
            to_enable = [t for t in tokens if t not in ("other", "unknown", "lirc")]
            if to_enable:
                Path(proto_path).write_text(" ".join(f"+{t}" for t in to_enable) + "\n", encoding="utf-8")
        except OSError:
            continue


def find_ir_device(configured_path: str = "") -> str | None:
    """Return configured IR device path or auto-detect Orange Pi IR receiver."""
    if configured_path:
        return configured_path if os.path.exists(configured_path) else None

    for path, name in list_input_devices():
        low = name.lower()
        if any(hint in low for hint in IR_NAME_HINTS):
            return path
    return None


def load_ir_keymap(path: Path) -> dict[str, str]:
    """Load custom IR keymap JSON, or fall back to DEFAULT_KEYMAP if not created yet."""
    if not path.is_file():
        return dict(DEFAULT_KEYMAP)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                k: v
                for k, v in data.items()
                if isinstance(k, str) and isinstance(v, str) and k and v
            }
    except (OSError, ValueError):
        pass
    return dict(DEFAULT_KEYMAP)


def save_ir_keymap(path: Path, keymap: dict[str, str]) -> None:
    """Persist IR keymap JSON."""
    path.write_text(
        json.dumps(keymap, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


class IrController:
    """Background listener reading IR key events from Linux /dev/input/event*."""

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
        if fcntl is None or self._thread is not None:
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
        enable_all_rc_protocols()
        while not self._stop_event.is_set():
            path = find_ir_device(self.configured_path)
            if not path:
                self._stop_event.wait(3.0)
                continue
            dev_name = _read_device_name(path) or path
            try:
                with open(path, "rb", buffering=0) as fh:
                    while not self._stop_event.is_set():
                        raw = fh.read(INPUT_EVENT_SIZE)
                        if not raw or len(raw) < INPUT_EVENT_SIZE:
                            break
                        _sec, _usec, ev_type, ev_code, ev_val = struct.unpack(INPUT_EVENT_FMT, raw)
                        if ev_type == EV_MSC and ev_code == MSC_SCAN:
                            sc = f"0x{ev_val:x}"
                            with self._event_lock:
                                self._last_scancode = sc
                            self._record_event("", sc, dev_name)
                            self._dispatch_code("", sc, 1)
                        elif ev_type == EV_KEY:
                            key_str = KEY_CODE_NAMES.get(ev_code, f"CODE_{ev_code}")
                            with self._event_lock:
                                sc = self._last_scancode
                            if ev_val == 1:
                                self._record_event(key_str, sc, dev_name)
                            self._dispatch_code(key_str, sc, ev_val)
            except OSError:
                self._stop_event.wait(2.0)


def _cli() -> int:
    parser = argparse.ArgumentParser(description="Test Orange Pi evdev IR receiver")
    parser.add_argument("--list", action="store_true", help="List input devices")
    parser.add_argument("--test", action="store_true", help="Print live IR events")
    parser.add_argument("--device", default="", help="Override /dev/input/eventX")
    args = parser.parse_args()

    if args.list:
        for path, name in list_input_devices():
            print(f"{path}: {name}")
        return 0

    path = find_ir_device(args.device)
    if not path:
        print("IR zařízení nenalezeno. Zkus --list nebo zadej --device /dev/input/eventX.", file=sys.stderr)
        return 1

    dev_name = _read_device_name(path) or path
    print(f"Naslouchám na {path} ({dev_name}) — mačkej tlačítka na ovladači (Ctrl+C pro konec)...")
    try:
        with open(path, "rb", buffering=0) as fh:
            while True:
                raw = fh.read(INPUT_EVENT_SIZE)
                if not raw or len(raw) < INPUT_EVENT_SIZE:
                    break
                _sec, _usec, ev_type, ev_code, ev_val = struct.unpack(INPUT_EVENT_FMT, raw)
                if ev_type == EV_MSC and ev_code == MSC_SCAN:
                    print(f"  [SCAN] 0x{ev_val:x}")
                elif ev_type == EV_KEY:
                    key_str = KEY_CODE_NAMES.get(ev_code, f"CODE_{ev_code}")
                    print(f"  [KEY]  {key_str} (value={ev_val})")
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
