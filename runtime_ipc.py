#!/usr/bin/env python3
"""Shared runtime directory, .env loader, atomic I/O, and local UDP IPC."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any

DEFAULT_OLED_IPC_PORT = 8091


def get_runtime_dir(app_dir: Path | None = None) -> Path:
    """Return RAM-backed /run/cdpcore-oled on Linux, or local .runtime fallback."""
    run_dir = Path("/run/cdpcore-oled")
    if os.name == "posix" and Path("/run").is_dir():
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            if os.access(run_dir, os.W_OK):
                return run_dir
        except OSError:
            pass
    base = app_dir or Path(__file__).resolve().parent
    fallback = base / ".runtime"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def load_env_file(env_path: Path, override: bool = False) -> None:
    """Load key=value pairs from .env into os.environ."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and (override or key not in os.environ):
            os.environ[key] = value


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write bytes via temporary sibling file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def atomic_write_json(path: Path, payload: Any) -> None:
    """Atomically write JSON payload."""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    atomic_write_bytes(path, data)


def read_json_safe(path: Path) -> dict[str, Any]:
    """Read JSON dict from path, returning {} on missing/corrupt file."""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def send_oled_event(
    event: str,
    payload: dict[str, Any] | None = None,
    port: int | None = None,
) -> None:
    """Send a fire-and-forget local UDP notification to cdpcore-oled."""
    target_port = port or int(os.environ.get("OLED_IPC_PORT", str(DEFAULT_OLED_IPC_PORT)))
    msg = {"event": event}
    if payload:
        msg.update(payload)
    try:
        data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(data, ("127.0.0.1", target_port))
    except OSError:
        pass
