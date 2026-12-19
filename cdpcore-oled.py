#!/usr/bin/env python3
"""Main OLED daemon for CDPcore SH1106 128x64 I2C display."""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat
try:
    from luma.core.interface.serial import i2c
    from luma.core.render import canvas
    from luma.oled.device import sh1106
except ImportError:  # pragma: no cover - optional Windows/PC simulator fallback
    i2c = None  # type: ignore[assignment]
    canvas = None  # type: ignore[assignment]
    sh1106 = None  # type: ignore[assignment]

try:
    from smbus2 import i2c_msg
except ImportError:  # pragma: no cover - optional fallback
    i2c_msg = None  # type: ignore[assignment]
from runtime_ipc import (
    DEFAULT_OLED_IPC_PORT,
    atomic_write_bytes,
    atomic_write_json,
    get_runtime_dir,
    load_env_file,
    read_json_safe,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - non-Linux development fallback
    fcntl = None  # type: ignore[assignment]

# Display & timing constants
WIDTH = 128
HEIGHT = 64
Y_OFF = 4
LOOP_SLEEP_SEC = 0.033  # ~30 Hz
API_POLL_INTERVAL_SEC = 0.2
API_TIMEOUT_SEC = 1.2
DISC_POLL_INTERVAL_SEC = 1.5

# Contrast & burn-in protection
DEFAULT_CONTRAST_NORMAL = 70
CONTRAST_DIM = 15
DIM_TIMEOUT_SEC = 30.0
PLAYBACK_DIM_TIMEOUT_SEC = 15.0
SLEEP_TIMEOUT_SEC = 300.0
CONNECT_ERROR_TIMEOUT_SEC = 20.0
ORBIT_INTERVAL_SEC = 45.0
ORBIT_STEPS = [(0, 0), (1, 0), (2, 0), (2, 1), (1, 1), (0, 1)]
EMPTY_SAVER_INTERVAL_SEC = 20.0
DISC_WELCOME_SEC = 4.5
DISC_INSERT_ANIM_SEC = 3.0
FIRST_BOOT_MARKER_NAME = ".not_first_boot"
DEFAULT_FIRST_BOOT_DURATION_SEC = 8.0
DEFAULT_MPV_IPC_SOCKET = "/var/cache/cd-player/mpv.sock"
VU_AF_SPEC = (
    "@vu:lavfi=[astats=metadata=1:reset=1:length=0.05:"
    "measure_perchannel=RMS_level+Peak_level:measure_overall=none]"
)

# Linux CD-ROM ioctl constants (<linux/cdrom.h>)
CDROM_DRIVE_STATUS = 0x5326
CDROM_DISC_STATUS = 0x5327
CDS_TRAY_OPEN = 2
CDS_DRIVE_NOT_READY = 3
CDS_DISC_OK = 4
CDS_AUDIO = 100

# Album cover art settings
COVER_BOX_SIZE = 38
COVER_IMG_SIZE = 36
COVER_TIMEOUT_SEC = 4.0
MAX_CACHED_COVERS = 200
VOLUME_OVERLAY_SEC = 3.0
SKIP_ANIM_SEC = 0.6
REPEAT_OVERLAY_SEC = 2.0

# Scrolling text constants
SCROLL_PAUSE_SEC = 1.5
SCROLL_SEPARATOR = "   •   "
TITLE_SCROLL_SPEED = 30.0  # 1 px/frame at 30 Hz
ARTIST_SCROLL_SPEED = 15.0  # 0.5 px/frame at 30 Hz

_SCROLL_CACHE_MAX = 16
_SCROLL_CACHE: dict[tuple[str, int, int], tuple[int, int, int, Image.Image | None]] = {}
_TEXT_BMP_CACHE_MAX = 48
_TEXT_BMP_CACHE: dict[tuple[str, int], tuple[int, int, Image.Image]] = {}

_ROW_MASK_LUT: tuple[tuple[tuple[int, ...], ...], ...] = tuple(
    tuple(
        tuple((1 << r) if (b & (0x80 >> bit)) else 0 for bit in range(8))
        for b in range(256)
    )
    for r in range(8)
)

FONT_DIR = "/usr/share/fonts/truetype/dejavu"

INACTIVE_STATES = frozenset({
    "connecting",
    "api_timeout",
    "error",
    "drive_disconnected",
    "truly_empty",
    "non_audio",
    "tray_open",
    "paused",
    "stopped",
    "loaded",
})

LOADING_STATES = frozenset({"loading", "reading", "scanning", "busy"})
EMPTY_API_STATES = frozenset({"idle", "no_disc", "empty"})
ACTIVE_PLAYER_STATES = frozenset({"playing", "paused", "stopped", "loaded"})


def parse_i2c_address(raw: str) -> int:
    """Parse hex or decimal I2C address string."""
    raw = raw.strip()
    return int(raw, 16) if raw.lower().startswith("0x") else int(raw)


def load_font(filename: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load DejaVu TrueType font with cross-platform fallback."""
    candidates = [os.path.join(FONT_DIR, filename)]
    is_bold = "bold" in filename.lower()
    win_names = ("arialbd.ttf", "segoeuib.ttf") if is_bold else ("arial.ttf", "segoeui.ttf")
    win_fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for name in win_names:
        candidates.append(os.path.join(win_fonts, name))
        candidates.append(name)
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> tuple[int, int]:
    """Return (width, height) of rendered text."""
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def draw_cached_text(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: ImageFont.ImageFont,
) -> tuple[int, int]:
    """Render text once into a 1-bit bitmap cache and blit it on subsequent frames."""
    if not text:
        return 0, 0
    key = (text, id(font))
    cached = _TEXT_BMP_CACHE.get(key)
    if cached is None:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        bw = max(1, bbox[2] + 2)
        bh = max(1, bbox[3] + 2)
        bmp = Image.new("1", (bw, bh), 0)
        ImageDraw.Draw(bmp).text((0, 0), text, font=font, fill=1)
        if len(_TEXT_BMP_CACHE) >= _TEXT_BMP_CACHE_MAX:
            _TEXT_BMP_CACHE.clear()
        cached = (tw, th, bmp)
        _TEXT_BMP_CACHE[key] = cached
    tw, th, bmp = cached
    draw.bitmap((x, y), bmp, fill="white")
    return tw, th


def _parse_hhmm(value: str) -> int | None:
    """Parse 'HH:MM' 24-hour clock string into minutes since midnight."""
    parts = value.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def is_in_night_window(now_dt: datetime, start_hhmm: str, end_hhmm: str) -> bool:
    """Return True if now_dt falls inside [start_hhmm, end_hhmm) (supports midnight wrap)."""
    start_m = _parse_hhmm(start_hhmm)
    end_m = _parse_hhmm(end_hhmm)
    if start_m is None or end_m is None or start_m == end_m:
        return False
    now_m = now_dt.hour * 60 + now_dt.minute
    if start_m < end_m:
        return start_m <= now_m < end_m
    return now_m >= start_m or now_m < end_m


def draw_centered_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    y: int,
    font: ImageFont.ImageFont,
    x_center: int = WIDTH // 2,
    fill: str = "white",
) -> None:
    """Draw text horizontally centered around x_center at top y."""
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    x = x_center - tw // 2 - bbox[0]
    draw.text((x, y), text, font=font, fill=fill)


def format_track_count_cs(count: int) -> str:
    """Format Czech track count label (1 skladba, 2-4 skladby, 5+ skladeb)."""
    if count == 1:
        return "1 skladba"
    if 2 <= count <= 4:
        return f"{count} skladby"
    return f"{count} skladeb"


def format_mmss(seconds: float | int | None) -> str:
    """Format seconds as MM:SS."""
    if seconds is None or seconds < 0:
        return "00:00"
    total = int(seconds)
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def check_physical_disc(cd_device: str) -> str:
    """Query Linux CD-ROM ioctl for tray/disc status.

    Returns one of: 'tray_open', 'not_ready', 'audio', 'non_audio', 'empty',
    'disconnected', 'unknown'.
    """
    if fcntl is None:
        return "unknown"
    if not os.path.exists(cd_device):
        return "disconnected"

    fd = None
    try:
        fd = os.open(cd_device, os.O_RDONLY | os.O_NONBLOCK)
        drive_status = fcntl.ioctl(fd, CDROM_DRIVE_STATUS, 0)
        if drive_status == CDS_TRAY_OPEN:
            return "tray_open"
        if drive_status == CDS_DRIVE_NOT_READY:
            return "not_ready"
        if drive_status == CDS_DISC_OK:
            disc_status = fcntl.ioctl(fd, CDROM_DISC_STATUS, 0)
            if disc_status == CDS_AUDIO:
                return "audio"
            return "non_audio"
        return "empty"
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENODEV, errno.ENXIO):
            return "disconnected"
        return "unknown"
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def draw_spinning_cd(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    radius: int,
    angle: float,
) -> None:
    """Draw an animated rotating CD silhouette."""
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        outline="white",
        fill="black",
    )
    inner_r = max(3, radius // 4)
    draw.ellipse(
        (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
        outline="white",
        fill="black",
    )
    # Two opposite reflection spokes rotating at `angle`
    for offset in (0.0, math.pi):
        a = angle + offset
        x1 = cx + int(round((inner_r + 2) * math.cos(a)))
        y1 = cy + int(round((inner_r + 2) * math.sin(a)))
        x2 = cx + int(round((radius - 2) * math.cos(a)))
        y2 = cy + int(round((radius - 2) * math.sin(a)))
        draw.line((x1, y1, x2, y2), fill="white", width=1)


def draw_state_icon(draw: ImageDraw.ImageDraw, state: str, x: int, y: int) -> int:
    """Draw crisp play/pause/stop icon and return its width."""
    if state == "playing":
        draw.polygon([(x, y + 1), (x, y + 9), (x + 7, y + 5)], fill="white")
        return 8
    if state == "paused":
        draw.rectangle((x, y + 1, x + 2, y + 9), fill="white")
        draw.rectangle((x + 5, y + 1, x + 7, y + 9), fill="white")
        return 8
    # stopped / loaded
    draw.rectangle((x, y + 1, x + 7, y + 8), fill="white")
    return 8


def draw_speaker_icon(draw: ImageDraw.ImageDraw, x: int, y: int, muted: bool) -> int:
    """Draw a 13x11 speaker icon (with X when muted) and return its width."""
    draw.rectangle((x, y + 3, x + 2, y + 7), fill="white")
    draw.polygon([(x + 2, y + 3), (x + 6, y), (x + 6, y + 10), (x + 2, y + 7)], fill="white")
    if muted:
        draw.line((x + 8, y + 2, x + 12, y + 8), fill="white", width=1)
        draw.line((x + 8, y + 8, x + 12, y + 2), fill="white", width=1)
    else:
        draw.line((x + 8, y + 3, x + 8, y + 7), fill="white", width=1)
        draw.line((x + 10, y + 1, x + 10, y + 9), fill="white", width=1)
    return 13


def normalize_repeat_mode(raw: Any) -> str:
    """Normalize backend repeat scope value to off/all/once."""
    val = str(raw or "off").strip().lower()
    return val if val in ("off", "all", "once") else "off"


def format_repeat_indicator(repeat_disc: str, repeat_track: str) -> tuple[str, str, str] | None:
    """Return (scope, count_label, overlay_label) for active repeat state, or None."""
    if repeat_disc == "all":
        return ("disc", "∞", "CELÉ CD (∞)")
    if repeat_disc == "once":
        return ("disc", "1×", "CELÉ CD (1×)")
    if repeat_track == "all":
        return ("track", "∞", "SKLADBA (∞)")
    if repeat_track == "once":
        return ("track", "1×", "SKLADBA (1×)")
    return None


def draw_pixel_heart(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a crisp 9x7 symmetric monochrome pixel-art heart centered at (cx, cy)."""
    pattern = (
        ".##...##.",
        "####.####",
        "#########",
        ".#######.",
        "..#####..",
        "...###...",
        "....#....",
    )
    x0 = cx - 4
    y0 = cy - 3
    for ry, row in enumerate(pattern):
        for rx, ch in enumerate(row):
            if ch == "#":
                draw.point((x0 + rx, y0 + ry), fill="white")


def wrap_oled_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 3,
) -> list[str]:
    """Split text on '|' and word-wrap segments to fit max_width."""
    lines: list[str] = []
    truncated = False
    segments = [seg.strip() for seg in text.split("|")]
    for seg in segments:
        if not seg:
            continue
        words = seg.split()
        cur = ""
        for word in words:
            candidate = f"{cur} {word}".strip() if cur else word
            tw, _ = text_size(draw, candidate, font)
            if tw <= max_width or not cur:
                cur = candidate
            else:
                lines.append(cur)
                cur = word
                if len(lines) >= max_lines:
                    truncated = True
                    cur = ""
                    break
        if truncated:
            break
        if cur:
            lines.append(cur)
            if len(lines) >= max_lines:
                break
    if not lines:
        return []
    result = lines[:max_lines]
    # Ensure individual lines fit within max_width (truncate with ellipsis if needed)
    for idx, line in enumerate(result):
        tw, _ = text_size(draw, line, font)
        if tw > max_width or (idx == len(result) - 1 and truncated):
            trimmed = line
            while trimmed and text_size(draw, f"{trimmed}…", font)[0] > max_width:
                trimmed = trimmed[:-1].rstrip()
            result[idx] = f"{trimmed}…" if trimmed else "…"
    return result


def draw_repeat_icon(draw: ImageDraw.ImageDraw, x: int, y: int) -> int:
    """Draw a crisp 11x9 monochrome repeat-arrows icon and return its width."""
    # Top arrow pointing right
    draw.line((x + 1, y + 1, x + 9, y + 1), fill="white")
    draw.line((x, y + 2, x, y + 4), fill="white")
    draw.polygon([(x + 7, y), (x + 7, y + 2), (x + 9, y + 1)], fill="white")
    # Bottom arrow pointing left
    draw.line((x + 1, y + 7, x + 9, y + 7), fill="white")
    draw.line((x + 10, y + 4, x + 10, y + 6), fill="white")
    draw.polygon([(x + 3, y + 6), (x + 3, y + 8), (x + 1, y + 7)], fill="white")
    return 11


def draw_small_cd_icon(draw: ImageDraw.ImageDraw, x: int, y: int) -> int:
    """Draw a crisp 9x9 CD icon and return its width."""
    draw.ellipse((x, y, x + 8, y + 8), outline="white", fill="black")
    draw.rectangle((x + 3, y + 3, x + 5, y + 5), outline="white", fill="black")
    return 9


def draw_small_note_icon(draw: ImageDraw.ImageDraw, x: int, y: int) -> int:
    """Draw a crisp 9x9 beamed musical note icon and return its width."""
    draw.rectangle((x, y + 6, x + 2, y + 8), fill="white")
    draw.rectangle((x + 6, y + 5, x + 8, y + 7), fill="white")
    draw.line((x + 2, y + 1, x + 2, y + 7), fill="white")
    draw.line((x + 8, y, x + 8, y + 6), fill="white")
    draw.line((x + 2, y + 1, x + 8, y), fill="white")
    draw.line((x + 2, y + 2, x + 8, y + 1), fill="white")
    return 9


def draw_large_repeat_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a crisp 24x16 monochrome repeat-arrows icon centered at (cx, cy)."""
    x0 = cx - 12
    y0 = cy - 7
    draw.line((x0 + 3, y0 + 2, x0 + 19, y0 + 2), fill="white", width=2)
    draw.line((x0 + 2, y0 + 3, x0 + 2, y0 + 7), fill="white", width=2)
    draw.polygon([(x0 + 17, y0 - 1), (x0 + 22, y0 + 2), (x0 + 17, y0 + 5)], fill="white")
    draw.line((x0 + 5, y0 + 12, x0 + 21, y0 + 12), fill="white", width=2)
    draw.line((x0 + 22, y0 + 7, x0 + 22, y0 + 11), fill="white", width=2)
    draw.polygon([(x0 + 7, y0 + 9), (x0 + 2, y0 + 12), (x0 + 7, y0 + 15)], fill="white")


def draw_large_cd_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a crisp 15x15 CD icon centered at (cx, cy)."""
    draw.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), outline="white", fill="black")
    draw.ellipse((cx - 2, cy - 2, cx + 2, cy + 2), outline="white", fill="black")
    draw.line((cx + 3, cy - 3, cx + 5, cy - 5), fill="white")
    draw.line((cx - 3, cy + 3, cx - 5, cy + 5), fill="white")


def draw_large_note_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a crisp 14x14 beamed musical note icon centered at (cx, cy)."""
    x0 = cx - 7
    y0 = cy - 7
    draw.ellipse((x0, y0 + 9, x0 + 4, y0 + 13), fill="white")
    draw.ellipse((x0 + 9, y0 + 7, x0 + 13, y0 + 11), fill="white")
    draw.line((x0 + 4, y0 + 2, x0 + 4, y0 + 11), fill="white", width=2)
    draw.line((x0 + 13, y0, x0 + 13, y0 + 9), fill="white", width=2)
    draw.polygon([(x0 + 4, y0 + 2), (x0 + 13, y0), (x0 + 13, y0 + 3), (x0 + 4, y0 + 5)], fill="white")


def draw_large_muted_speaker(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a large 24x20 crossed-out speaker icon centered at (cx, cy)."""
    x0 = cx - 12
    y0 = cy - 10
    draw.rectangle((x0, y0 + 6, x0 + 5, y0 + 14), fill="white")
    draw.polygon(
        [(x0 + 5, y0 + 6), (x0 + 13, y0), (x0 + 13, y0 + 20), (x0 + 5, y0 + 14)],
        fill="white",
    )
    draw.line((x0 + 16, y0 + 5, x0 + 24, y0 + 15), fill="white", width=2)
    draw.line((x0 + 16, y0 + 15, x0 + 24, y0 + 5), fill="white", width=2)


def draw_skip_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int, direction: int) -> None:
    """Draw a crisp 28x16 skip-next (direction=1) or skip-prev (direction=-1) icon."""
    if direction >= 0:
        draw.polygon([(cx - 13, cy - 7), (cx - 13, cy + 7), (cx - 3, cy)], fill="white")
        draw.polygon([(cx - 2, cy - 7), (cx - 2, cy + 7), (cx + 8, cy)], fill="white")
        draw.rectangle((cx + 10, cy - 7, cx + 13, cy + 7), fill="white")
    else:
        draw.rectangle((cx - 13, cy - 7, cx - 10, cy + 7), fill="white")
        draw.polygon([(cx - 8, cy), (cx + 2, cy - 7), (cx + 2, cy + 7)], fill="white")
        draw.polygon([(cx + 3, cy), (cx + 13, cy - 7), (cx + 13, cy + 7)], fill="white")


def draw_connecting_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int, phase: int) -> None:
    """Draw an animated 3-arc connection/signal icon."""
    draw.ellipse((cx - 2, cy + 4, cx + 2, cy + 8), fill="white")
    for idx, r in enumerate((6, 10, 14), start=1):
        if phase >= idx:
            draw.arc((cx - r, cy + 6 - r, cx + r, cy + 6 + r), start=225, end=315, fill="white", width=1)


def draw_eject_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a crisp 20x14 eject / open-tray icon."""
    draw.polygon([(cx, cy - 7), (cx - 9, cy + 2), (cx + 9, cy + 2)], fill="white")
    draw.rectangle((cx - 9, cy + 5, cx + 9, cy + 8), fill="white")


def draw_empty_cd_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a minimal 16x16 empty CD outline icon."""
    draw.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), outline="white", fill="black")
    draw.ellipse((cx - 2, cy - 2, cx + 2, cy + 2), outline="white", fill="black")


def draw_big_volume_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int, volume: int, muted: bool) -> None:
    """Draw a large BIG MODE speaker icon with 1-3 sound waves or mute X."""
    x0 = cx - 22
    draw.rectangle((x0, cy - 8, x0 + 8, cy + 8), fill="white")
    draw.polygon(
        [(x0 + 8, cy - 8), (x0 + 21, cy - 17), (x0 + 21, cy + 17), (x0 + 8, cy + 8)],
        fill="white",
    )
    if muted:
        draw.line((x0 + 27, cy - 8, x0 + 43, cy + 8), fill="white", width=3)
        draw.line((x0 + 27, cy + 8, x0 + 43, cy - 8), fill="white", width=3)
    else:
        waves = 0 if volume <= 0 else (1 if volume <= 33 else (2 if volume <= 66 else 3))
        arc_cx = x0 + 19
        for idx, r in enumerate((9, 16, 23), start=1):
            if waves >= idx:
                draw.arc((arc_cx - r, cy - r, arc_cx + r, cy + r), start=-48, end=48, fill="white", width=3)


def draw_big_skip_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int, direction: int) -> None:
    """Draw a large BIG MODE skip-next (direction=1) or skip-prev (direction=-1) icon."""
    if direction >= 0:
        draw.polygon([(cx - 22, cy - 13), (cx - 22, cy + 13), (cx - 5, cy)], fill="white")
        draw.polygon([(cx - 4, cy - 13), (cx - 4, cy + 13), (cx + 13, cy)], fill="white")
        draw.rectangle((cx + 16, cy - 13, cx + 21, cy + 13), fill="white")
    else:
        draw.rectangle((cx - 21, cy - 13, cx - 16, cy + 13), fill="white")
        draw.polygon([(cx - 13, cy), (cx + 4, cy - 13), (cx + 4, cy + 13)], fill="white")
        draw.polygon([(cx + 5, cy), (cx + 22, cy - 13), (cx + 22, cy + 13)], fill="white")


def draw_big_eject_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a large BIG MODE eject / open-tray icon."""
    draw.polygon([(cx, cy - 15), (cx - 18, cy + 4), (cx + 18, cy + 4)], fill="white")
    draw.rectangle((cx - 18, cy + 9, cx + 18, cy + 15), fill="white")


def draw_big_no_cd_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a large BIG MODE crossed-out CD icon."""
    draw.ellipse((cx - 18, cy - 18, cx + 18, cy + 18), outline="white", width=2, fill="black")
    draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), outline="white", width=2, fill="black")
    draw.line((cx - 20, cy + 20, cx + 20, cy - 20), fill="black", width=6)
    draw.line((cx - 19, cy + 19, cx + 19, cy - 19), fill="white", width=3)


def draw_warning_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw an 18x15 warning triangle with exclamation mark."""
    draw.polygon([(cx, cy - 7), (cx - 9, cy + 7), (cx + 9, cy + 7)], outline="white", fill="black")
    draw.line((cx, cy - 3, cx, cy + 2), fill="white", width=1)
    draw.point((cx, cy + 4), fill="white")


def draw_disconnected_drive_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Draw a 28x22 crossed-out optical drive icon."""
    # Optical drive front bezel, disc tray slot, LED and eject button
    draw.rounded_rectangle(
        (cx - 13, cy - 9, cx + 13, cy + 9),
        radius=2,
        outline="white",
        fill="black",
    )
    draw.rectangle((cx - 9, cy - 5, cx + 9, cy - 2), outline="white", fill="black")
    draw.rectangle((cx - 9, cy + 3, cx - 7, cy + 5), fill="white")
    draw.rectangle((cx + 5, cy + 3, cx + 10, cy + 5), fill="white")
    # Diagonal slash across the drive
    draw.line((cx - 14, cy + 11, cx + 14, cy - 11), fill="black", width=4)
    draw.line((cx - 14, cy + 11, cx + 14, cy - 11), fill="white", width=2)


def draw_inserting_disc_icon(draw: ImageDraw.ImageDraw, ox: int, y0: int, progress: float) -> None:
    """Draw an animated CD sliding into an optical drive slot."""
    p = max(0.0, min(1.0, progress))
    # Ease-in-out slide from x=36 into the drive bezel at x=16
    eased = p * p * (3.0 - 2.0 * p)
    disc_cx = ox + int(round(35 - 19 * eased))
    disc_cy = y0 + 28
    draw.ellipse((disc_cx - 11, disc_cy - 11, disc_cx + 11, disc_cy + 11), outline="white", fill="black")
    draw.ellipse((disc_cx - 3, disc_cy - 3, disc_cx + 3, disc_cy + 3), outline="white", fill="black")
    # Drive housing drawn on top so the disc visibly disappears inside the slot
    draw.rounded_rectangle((ox + 4, y0 + 13, ox + 25, y0 + 43), radius=2, outline="white", fill="black")
    draw.line((ox + 23, y0 + 16, ox + 23, y0 + 40), fill="white", width=1)
    draw.rectangle((ox + 8, y0 + 36, ox + 11, y0 + 38), fill="white")


def draw_scrolling_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    x: int,
    y: int,
    max_width: int,
    font: ImageFont.ImageFont,
    elapsed_in_text: float,
    speed_px_s: float,
) -> bool:
    """Draw text clipped to max_width, scrolling smoothly if it overflows.

    Returns True when the text overflows and is actively scrolling.
    """
    if not text or max_width <= 0:
        return False

    cache_key = (text, id(font), max_width)
    cached = _SCROLL_CACHE.get(cache_key)
    if cached is None:
        tw, th = text_size(draw, text, font)
        line_h = max(14, th + 4)
        if tw <= max_width:
            loop_w = 0
            strip: Image.Image | None = None
        else:
            full_loop_text = text + SCROLL_SEPARATOR
            loop_w, _ = text_size(draw, full_loop_text, font)
            strip = Image.new("1", (loop_w + max_width, line_h), 0)
            strip_draw = ImageDraw.Draw(strip)
            strip_draw.text((0, 0), full_loop_text, font=font, fill=1)
            strip_draw.text((loop_w, 0), text, font=font, fill=1)
        if len(_SCROLL_CACHE) >= _SCROLL_CACHE_MAX:
            _SCROLL_CACHE.clear()
        cached = (tw, line_h, loop_w, strip)
        _SCROLL_CACHE[cache_key] = cached

    tw, line_h, loop_w, strip = cached
    if tw <= max_width or strip is None:
        draw.text((x, y), text, font=font, fill="white")
        return False

    if elapsed_in_text <= SCROLL_PAUSE_SEC:
        offset = 0
        actively_scrolling = False
    else:
        scroll_time = elapsed_in_text - SCROLL_PAUSE_SEC
        offset = int(scroll_time * speed_px_s) % max(1, loop_w)
        actively_scrolling = True

    draw.bitmap((x, y), strip.crop((offset, 0, offset + max_width, line_h)), fill="white")
    return actively_scrolling


def process_cover_bytes(content: bytes) -> Image.Image | None:
    """Convert raw image bytes to crisp 1-bit 36x36 OLED art, or None if unusable."""
    try:
        with Image.open(BytesIO(content)) as img:
            gray = img.convert("L")
            gray = ImageOps.fit(
                gray,
                (COVER_IMG_SIZE, COVER_IMG_SIZE),
                method=Image.Resampling.LANCZOS,
            )
            # Flat / nearly-black / featureless covers (e.g. That's the Spirit) -> None
            stddev = ImageStat.Stat(gray).stddev[0]
            if stddev < 18.0:
                return None

            # Auto-invert bright white-background covers so OLED stays mostly black
            w, h = gray.size
            corners = [
                gray.getpixel((0, 0)),
                gray.getpixel((w - 1, 0)),
                gray.getpixel((0, h - 1)),
                gray.getpixel((w - 1, h - 1)),
            ]
            if sum(corners) / 4.0 > 195:
                gray = ImageOps.invert(gray)

            gray = ImageOps.autocontrast(gray, cutoff=2)
            # Clean binary threshold (no Floyd-Steinberg salt-and-pepper dot noise)
            mono = gray.convert("1", dither=Image.Dither.NONE)
            get_pixels = getattr(mono, "get_flattened_data", mono.getdata)
            pixels = list(get_pixels())
            if not pixels:
                return None
            lit_ratio = sum(1 for p in pixels if p > 0) / len(pixels)
            if lit_ratio < 0.05 or lit_ratio > 0.95:
                return None
            return mono
    except Exception:
        return None


def fetch_cover_from_url(url: str) -> Image.Image | None:
    """Download image from URL (following redirects) and convert to 1-bit OLED art."""
    try:
        resp = requests.get(
            url,
            allow_redirects=True,
            timeout=COVER_TIMEOUT_SEC,
            headers={"User-Agent": "cdpcore-oled/1.0"},
        )
        resp.raise_for_status()
        return process_cover_bytes(resp.content)
    except Exception:
        return None


def _norm_text(value: str) -> str:
    """Normalize text (strip diacritics/punctuation) for album/artist matching."""
    decomposed = unicodedata.normalize("NFKD", value)
    no_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in no_marks.casefold())
    return " ".join(cleaned.split())


def search_online_cover(artist: str, album: str) -> Image.Image | None:
    """Search iTunes public API for a usable 1-bit album cover matching album name."""
    norm_artist = _norm_text(artist)
    norm_album = _norm_text(album)
    if not norm_album:
        return None
    query = " ".join(part.strip() for part in (artist, album) if part and part.strip())
    try:
        resp = requests.get(
            "https://itunes.apple.com/search",
            params={"term": query, "entity": "album", "limit": 10},
            timeout=COVER_TIMEOUT_SEC,
            headers={"User-Agent": "cdpcore-oled/1.0"},
        )
        resp.raise_for_status()
        results = resp.json().get("results") or []

        scored: list[tuple[int, str]] = []
        for item in results:
            art_url = item.get("artworkUrl100") or item.get("artworkUrl60")
            if not art_url:
                continue
            item_album = _norm_text(str(item.get("collectionName") or ""))
            item_artist = _norm_text(str(item.get("artistName") or ""))

            if norm_album:
                if item_album == norm_album:
                    score = 2
                elif norm_album in item_album or item_album in norm_album:
                    score = 1
                else:
                    continue
            else:
                score = 0

            if norm_artist and (norm_artist in item_artist or item_artist in norm_artist):
                score += 2
            scored.append((score, art_url))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        for _score, art_url in scored:
            bmp = fetch_cover_from_url(art_url)
            if bmp is not None:
                return bmp
    except Exception:
        return None
    return None


def search_discogs_cover(artist: str, album: str, token: str) -> Image.Image | None:
    """Search Discogs API (requires DISCOGS_TOKEN) for a usable 1-bit album cover."""
    norm_album = _norm_text(album)
    if not token or not norm_album:
        return None
    params: dict[str, Any] = {"type": "release", "per_page": 10}
    if artist and artist.strip():
        params["artist"] = artist.strip()
        params["release_title"] = album.strip()
    else:
        params["q"] = album.strip()
    try:
        resp = requests.get(
            "https://api.discogs.com/database/search",
            params=params,
            timeout=COVER_TIMEOUT_SEC,
            headers={
                "User-Agent": "cdpcore-oled/1.0",
                "Authorization": f"Discogs token={token}",
            },
        )
        resp.raise_for_status()
        results = resp.json().get("results") or []
        for item in results:
            title = _norm_text(str(item.get("title") or ""))
            if norm_album not in title:
                continue
            img_url = item.get("cover_image") or item.get("thumb") or ""
            if not img_url or "spacer.gif" in img_url:
                continue
            bmp = fetch_cover_from_url(img_url)
            if bmp is not None:
                return bmp
    except Exception:
        return None
    return None


def resolve_cover_art(
    cover_url: str,
    artist: str,
    album: str,
    discogs_token: str = "",
) -> Image.Image | None:
    """Try backend /cover, then iTunes, then Discogs (if DISCOGS_TOKEN is set)."""
    bmp = fetch_cover_from_url(cover_url)
    if bmp is not None:
        return bmp
    bmp = search_online_cover(artist, album)
    if bmp is not None:
        return bmp
    if discogs_token:
        return search_discogs_cover(artist, album, discogs_token)
    return None


def play_shutdown_animation(device: sh1106, font_15: ImageFont.ImageFont) -> None:
    """Play CRT TV power-off animation starting from fullscreen 'Vypínám...'."""
    fps = 25
    frame_dt = 1.0 / fps
    device.show()
    device.contrast(140)

    cx = WIDTH // 2
    cy = HEIGHT // 2 + Y_OFF // 2
    full_left, full_top, full_right, full_bottom = 8, 9, 120, 55
    label = "Vypínám..."

    def run_phase(duration: float, render_fn: Any) -> None:
        steps = max(1, int(round(duration * fps)))
        for i in range(steps + 1):
            t0 = time.monotonic()
            p = i / steps
            render_fn(p)
            dt = time.monotonic() - t0
            if frame_dt - dt > 0:
                time.sleep(frame_dt - dt)

    # Phase 1 (0.85 s): Fullscreen 'Vypínám...' in rounded frame
    def phase1(_p: float) -> None:
        with canvas(device) as draw:
            draw.rounded_rectangle(
                (full_left, full_top, full_right, full_bottom),
                radius=4,
                outline="white",
                fill="black",
            )
            _, th = text_size(draw, label, font_15)
            draw_centered_text(draw, label, cy - th // 2 - 2, font_15, cx)

    # Phase 2 (0.35 s): Vertical CRT collapse to full-width horizontal line
    def phase2(p: float) -> None:
        half_h = max(0, int(round((full_bottom - full_top) / 2 * (1.0 - p))))
        with canvas(device) as draw:
            if half_h <= 1:
                draw.line((full_left, cy, full_right, cy), fill="white", width=1)
            else:
                draw.rounded_rectangle(
                    (full_left, cy - half_h, full_right, cy + half_h),
                    radius=min(4, half_h),
                    outline="white",
                    fill="black",
                )
                if half_h >= 12:
                    _, th = text_size(draw, label, font_15)
                    draw_centered_text(draw, label, cy - th // 2 - 2, font_15, cx)

    # Phase 3 (0.35 s): Horizontal CRT shrink to center dot (64, cy) and fade out
    def phase3(p: float) -> None:
        device.contrast(int(round(140 - (140 - 30) * p)))
        half_w = max(0, int(round((full_right - full_left) / 2 * (1.0 - p))))
        with canvas(device) as draw:
            if half_w <= 1:
                draw.point((cx, cy), fill="white")
            else:
                draw.line((cx - half_w, cy, cx + half_w, cy), fill="white", width=1)

    run_phase(0.85, phase1)
    run_phase(0.35, phase2)
    run_phase(0.35, phase3)

    device.clear()
    device.hide()


class _DummyOledDevice:
    """In-memory stub OLED device for zero-hardware PC simulation."""

    width = WIDTH
    height = HEIGHT

    def contrast(self, _level: int) -> None:
        pass

    def show(self) -> None:
        pass

    def hide(self) -> None:
        pass

    def clear(self) -> None:
        pass

    def command(self, *_args: Any) -> None:
        pass

    def data(self, _buf: Any) -> None:
        pass


def _dbfs_to_unit(raw: Any) -> float:
    """Map dBFS reading onto an analog VU linear-amplitude curve ([0.0, 1.0]).

    Uses linear voltage/amplitude scaling calibrated so typical CD RMS levels
    (-15 to -8 dBFS) swing expressively across ~34%-77% of the dial and
    -6 dBFS RMS reaches ~96% instead of pinning against the stop.
    """
    if raw is None:
        return 0.0
    text = str(raw).strip().lower()
    if not text or text in ("-inf", "inf", "nan"):
        return 0.0
    try:
        db = float(text)
    except ValueError:
        return 0.0
    if not math.isfinite(db) or db <= -48.0:
        return 0.0
    amp = 10.0 ** (db / 20.0)
    return max(0.0, min(1.0, amp / 0.52))


class MpvVuReader:
    """Reads live stereo RMS/peak levels from mpv IPC using a dynamic lavfi astats filter."""

    def __init__(self, socket_path: str) -> None:
        self.socket_path = socket_path
        self._lock = threading.Lock()
        self._enabled = False
        self._stop = False
        self._levels: tuple[float, float, float, float, float] = (0.0, 0.0, 0.0, 0.0, 0.0)
        self._req_id = 0
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None or not hasattr(socket, "AF_UNIX"):
            return
        self._stop = False
        self._thread = threading.Thread(target=self._loop, name="mpv-vu-reader", daemon=True)
        self._thread.start()

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)
            if not self._enabled:
                self._levels = (0.0, 0.0, 0.0, 0.0, 0.0)

    def get_levels(self) -> tuple[float, float, float, float, float]:
        with self._lock:
            return self._levels

    def close(self) -> None:
        with self._lock:
            self._enabled = False
            self._stop = True
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def _send_cmd(
        self,
        sock: socket.socket,
        buf: list[bytes],
        command: list[Any],
    ) -> dict[str, Any] | None:
        self._req_id += 1
        rid = self._req_id
        payload = (json.dumps({"command": command, "request_id": rid}) + "\n").encode("utf-8")
        sock.sendall(payload)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            joined = buf[0]
            nl = joined.find(b"\n")
            if nl >= 0:
                line = joined[:nl]
                buf[0] = joined[nl + 1:]
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("request_id") == rid:
                    return msg
                continue
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("mpv IPC EOF")
            buf[0] = joined + chunk
        return None

    def _disconnect(self, sock: socket.socket | None, buf: list[bytes], attached: bool) -> None:
        if sock is None:
            return
        if attached:
            try:
                self._send_cmd(sock, buf, ["af", "remove", "@vu"])
            except OSError:
                pass
        try:
            sock.close()
        except OSError:
            pass

    def _loop(self) -> None:
        sock: socket.socket | None = None
        buf: list[bytes] = [b""]
        attached = False
        while True:
            with self._lock:
                enabled = self._enabled
                stop = self._stop
            if stop:
                break
            if not enabled:
                if sock is not None:
                    self._disconnect(sock, buf, attached)
                    sock = None
                    buf[0] = b""
                    attached = False
                time.sleep(0.25)
                continue

            if sock is None:
                if not os.path.exists(self.socket_path):
                    time.sleep(0.5)
                    continue
                try:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.settimeout(0.8)
                    s.connect(self.socket_path)
                    sock = s
                    buf[0] = b""
                    attached = False
                    resp = self._send_cmd(sock, buf, ["af", "add", VU_AF_SPEC])
                    if resp and resp.get("error") == "success":
                        attached = True
                    else:
                        # Retry clean remove+add once in case a stale @vu remained
                        self._send_cmd(sock, buf, ["af", "remove", "@vu"])
                        resp2 = self._send_cmd(sock, buf, ["af", "add", VU_AF_SPEC])
                        if resp2 and resp2.get("error") == "success":
                            attached = True
                except OSError:
                    self._disconnect(sock, buf, False)
                    sock = None
                    buf[0] = b""
                    attached = False
                    time.sleep(0.5)
                    continue

            try:
                resp = self._send_cmd(sock, buf, ["get_property", "af-metadata/vu"])
                data = resp.get("data") if isinstance(resp, dict) else None
                if isinstance(data, dict):
                    rms_l = _dbfs_to_unit(data.get("lavfi.astats.1.RMS_level"))
                    rms_r = _dbfs_to_unit(
                        data.get("lavfi.astats.2.RMS_level", data.get("lavfi.astats.1.RMS_level"))
                    )
                    pk_l = _dbfs_to_unit(data.get("lavfi.astats.1.Peak_level"))
                    pk_r = _dbfs_to_unit(
                        data.get("lavfi.astats.2.Peak_level", data.get("lavfi.astats.1.Peak_level"))
                    )
                    with self._lock:
                        if self._enabled:
                            self._levels = (rms_l, rms_r, pk_l, pk_r, time.monotonic())
            except OSError:
                self._disconnect(sock, buf, False)
                sock = None
                buf[0] = b""
                attached = False
                time.sleep(0.5)
                continue

            time.sleep(0.04)

        self._disconnect(sock, buf, attached)


def draw_analog_vu_dial(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    w: int,
    h: int,
    level: float,
    peak: float,
    label: str,
    font: ImageFont.ImageFont,
) -> None:
    """Draw a retro Hi-Fi analog VU dial with scale ticks, needle, and peak marker."""
    level = max(0.0, min(1.0, level))
    peak = max(0.0, min(1.0, peak))
    draw.rounded_rectangle((x0, y0, x0 + w - 1, y0 + h - 1), radius=3, outline="white", fill="black")

    cx = x0 + w // 2
    pivot_y = y0 + h - 5
    scale_r = h - 11
    start_deg = -52.0
    end_deg = 52.0
    span_deg = end_deg - start_deg

    # Dotted arc and 7 tick marks along the scale
    steps = 20
    prev_pt: tuple[int, int] | None = None
    for i in range(steps + 1):
        ang = math.radians(start_deg + span_deg * (i / steps))
        px = int(round(cx + scale_r * math.sin(ang)))
        py = int(round(pivot_y - scale_r * math.cos(ang)))
        if prev_pt is not None and i % 2 == 0:
            draw.line((prev_pt[0], prev_pt[1], px, py), fill="white")
        prev_pt = (px, py)

    for i in range(7):
        frac = i / 6.0
        ang = math.radians(start_deg + span_deg * frac)
        is_hot = frac >= 0.75
        inner_r = scale_r - (5 if (i % 2 == 0 or is_hot) else 3)
        outer_r = scale_r + (2 if is_hot else 1)
        ix = int(round(cx + inner_r * math.sin(ang)))
        iy = int(round(pivot_y - inner_r * math.cos(ang)))
        ox_t = int(round(cx + outer_r * math.sin(ang)))
        oy_t = int(round(pivot_y - outer_r * math.cos(ang)))
        draw.line((ix, iy, ox_t, oy_t), fill="white", width=2 if is_hot else 1)

    draw_centered_text(draw, label, y0 + h - 18, font, cx)

    if peak > 0.03:
        p_ang = math.radians(start_deg + span_deg * peak)
        pk_x = int(round(cx + (scale_r - 2) * math.sin(p_ang)))
        pk_y = int(round(pivot_y - (scale_r - 2) * math.cos(p_ang)))
        draw.rectangle((pk_x - 1, pk_y - 1, pk_x + 1, pk_y + 1), fill="white")

    n_ang = math.radians(start_deg + span_deg * level)
    needle_r = scale_r - 1
    tip_x = int(round(cx + needle_r * math.sin(n_ang)))
    tip_y = int(round(pivot_y - needle_r * math.cos(n_ang)))
    draw.line((cx, pivot_y, tip_x, tip_y), fill="white", width=1)
    draw.pieslice((cx - 3, pivot_y - 3, cx + 3, pivot_y + 3), start=180, end=360, fill="white")


class OledDaemon:
    """Manages state polling, burn-in protection, and OLED rendering."""

    def __init__(self) -> None:
        self.app_dir = Path(__file__).resolve().parent
        self.env_path = self.app_dir / ".env"
        self.runtime_dir = get_runtime_dir(self.app_dir)
        load_env_file(self.env_path)

        i2c_port = int(os.environ.get("OLED_I2C_PORT", "1"))
        i2c_addr = parse_i2c_address(os.environ.get("OLED_I2C_ADDRESS", "0x3C"))
        self.api_url = os.environ.get("CDPCORE_API_URL", "http://127.0.0.1:8000/status")
        self.cd_device = os.environ.get("CD_DEVICE", "/dev/sr0")
        self.contrast_normal = max(
            1,
            min(255, int(os.environ.get("OLED_CONTRAST", str(DEFAULT_CONTRAST_NORMAL)))),
        )
        self.playback_dim_sec = max(
            0.0,
            float(os.environ.get("OLED_PLAYBACK_DIM_SEC", str(int(PLAYBACK_DIM_TIMEOUT_SEC)))),
        )
        self.idle_sleep_sec = max(
            0.0,
            float(os.environ.get("OLED_IDLE_SLEEP_SEC", str(int(SLEEP_TIMEOUT_SEC)))),
        )
        self.disc_welcome_sec = max(
            0.0,
            float(os.environ.get("OLED_DISC_WELCOME_SEC", str(DISC_WELCOME_SEC))),
        )
        self.first_boot_message = os.environ.get("OLED_FIRST_BOOT_MESSAGE", "").strip()
        try:
            raw_fb_dur = float(
                os.environ.get("OLED_FIRST_BOOT_DURATION_SEC", str(int(DEFAULT_FIRST_BOOT_DURATION_SEC)))
            )
        except ValueError:
            raw_fb_dur = DEFAULT_FIRST_BOOT_DURATION_SEC
        self.first_boot_duration_sec = max(2.0, min(30.0, raw_fb_dur))
        self.first_boot_marker_path = self.app_dir / FIRST_BOOT_MARKER_NAME
        raw_time_mode = os.environ.get("OLED_TIME_MODE", "elapsed").strip().lower()
        self.time_display_mode = "remaining" if raw_time_mode == "remaining" else "elapsed"
        raw_render_mode = os.environ.get("OLED_RENDER_MODE", "quality").strip().lower()
        self.render_mode = "performance" if raw_render_mode == "performance" else "quality"
        raw_display_mode = os.environ.get("OLED_DISPLAY_MODE", "normal").strip().lower()
        self.display_mode = raw_display_mode if raw_display_mode in ("big", "vu") else "normal"
        self.mpv_socket_path = os.environ.get("MPV_IPC_SOCKET", DEFAULT_MPV_IPC_SOCKET).strip() or DEFAULT_MPV_IPC_SOCKET
        self.night_schedule_enabled = os.environ.get("OLED_NIGHT_SCHEDULE_ENABLED", "0") in ("1", "true", "yes")
        self.night_start = os.environ.get("OLED_NIGHT_START", "22:00").strip()
        self.night_end = os.environ.get("OLED_NIGHT_END", "07:00").strip()
        self.night_contrast = max(
            1,
            min(255, int(os.environ.get("OLED_NIGHT_CONTRAST", str(CONTRAST_DIM)))),
        )

        parsed = urlparse(self.api_url)
        self.api_host_port = parsed.netloc or "127.0.0.1:8000"
        self.api_base_url = urlunparse(parsed._replace(path="", query="", fragment=""))
        self.cover_url = os.environ.get("CDPCORE_COVER_URL") or urlunparse(
            parsed._replace(path="/cover", query="", fragment="")
        )
        self.discogs_token = os.environ.get("DISCOGS_TOKEN", "").strip()
        self.ipc_port = int(os.environ.get("OLED_IPC_PORT", str(DEFAULT_OLED_IPC_PORT)))

        self.i2c_addr = i2c_addr
        self.simulate = os.environ.get("OLED_SIMULATE", "0").strip().lower() in ("1", "true", "yes")
        if self.simulate:
            self.serial = None
            self.device = _DummyOledDevice()
        else:
            if i2c is None or sh1106 is None:
                raise RuntimeError("luma.oled is required unless OLED_SIMULATE=1 is set")
            self.serial = i2c(port=i2c_port, address=i2c_addr)
            self.device = sh1106(self.serial, width=WIDTH, height=HEIGHT)
        self.device.contrast(self.contrast_normal)
        self.device.show()

        self.font_10 = load_font("DejaVuSans.ttf", 10)
        self.font_11 = load_font("DejaVuSans.ttf", 11)
        self.font_11_bold = load_font("DejaVuSans-Bold.ttf", 11)
        self.font_13 = load_font("DejaVuSans.ttf", 13)
        self.font_14_bold = load_font("DejaVuSans-Bold.ttf", 14)
        self.font_15 = load_font("DejaVuSans-Bold.ttf", 15)
        self.font_16_bold = load_font("DejaVuSans-Bold.ttf", 16)
        self.font_22 = load_font("DejaVuSans-Bold.ttf", 22)

        self.shutdown_requested = False
        self.session = requests.Session()

        self.last_api_poll = 0.0
        self.api_ok = False
        self._has_connected_once = False
        self._boot_status_text = "Spouštím systém"
        self._last_boot_status_poll = 0.0
        self.connecting_since: float | None = None
        self.status_data: dict[str, Any] = {}
        self._api_polling = False

        self.last_disc_poll = 0.0
        self.physical_disc = "unknown"
        self.disc_inserting_until = 0.0
        self._last_polled_api_state = "idle"
        self._eject_grace_until = 0.0

        self.idle_since: float | None = None
        self.last_idle_signature: tuple[Any, ...] | None = None
        self.is_dimmed = False
        self.is_asleep = False
        self.manual_display_off = False
        self._current_contrast = float(self.contrast_normal)
        self._target_contrast = self.contrast_normal
        self._last_contrast_step = time.monotonic()
        self.last_playback_activity = time.monotonic()
        self._last_playback_track: Any = None
        self._last_pages: list[bytes | None] = [None] * 8
        self._preview_lock = threading.Lock()
        self._last_frame_image: Image.Image | None = None

        self.orbit_start = time.monotonic()
        self.last_scroll_key: tuple[str, str] = ("", "")
        self.scroll_start = time.monotonic()
        self._has_active_scroll = False
        self._night_window_cache_until = 0.0
        self._night_window_cached = False

        self.empty_saver_pos = (24, 24)
        self.last_empty_move = 0.0

        self.cover_cache_dir = self.app_dir / "cover_cache"
        self.cover_lock = threading.Lock()
        self.cover_key: tuple[Any, ...] | None = None
        self.cover_bitmap: Image.Image | None = None
        self.cover_fetching_key: tuple[Any, ...] | None = None

        self.last_volume: int | None = None
        self.last_muted: bool | None = None
        self.volume_overlay_until = 0.0
        self.last_repeat_disc: str | None = None
        self.last_repeat_track: str | None = None
        self.repeat_overlay_until = 0.0
        self.skip_anim_start = 0.0
        self.skip_anim_until = 0.0
        self.skip_anim_dir = 1
        self.display_test_until = 0.0
        self.demo_screen_mode = ""
        self.demo_screen_until = 0.0
        self._last_welcome_disc: tuple[Any, ...] | None = None
        self.disc_welcome_start = 0.0
        self.disc_welcome_until = 0.0
        self.first_boot_greeting_start = 0.0
        self.first_boot_greeting_until = 0.0
        self._first_boot_preview_active = False
        self.vu_reader = MpvVuReader(self.mpv_socket_path)
        if not self.simulate:
            self.vu_reader.start()
        self._vu_level_l = 0.0
        self._vu_level_r = 0.0
        self._vu_peak_l = 0.0
        self._vu_peak_r = 0.0
        self._vu_peak_hold_l = 0.0
        self._vu_peak_hold_r = 0.0
        self._vu_last_step = time.monotonic()
        self._last_preview_write = 0.0
        self._preview_pending = False
        self._last_status_write = 0.0
        self._ipc_sock: socket.socket | None = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", self.ipc_port))
            sock.setblocking(False)
            self._ipc_sock = sock
        except OSError:
            self._ipc_sock = None

    def _poll_ipc_events(self) -> None:
        """Process local UDP notifications from IR and WebGUI services."""
        if self._ipc_sock is None:
            return
        while True:
            try:
                raw, _addr = self._ipc_sock.recvfrom(2048)
            except BlockingIOError:
                break
            except OSError:
                break
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(msg, dict):
                continue
            event = msg.get("event")
            if event == "reload_config":
                load_env_file(self.env_path, override=True)
                self.apply_runtime_config(dict(os.environ))
            elif event == "reload_cover":
                self.clear_cover_cache()
            elif event == "poweroff":
                self.shutdown_requested = True
            elif event == "display_test":
                if self.is_asleep and not self.manual_display_off:
                    self._wake_display()
                screen = str(msg.get("screen") or "pattern").strip()
                try:
                    dur = max(1.0, min(15.0, float(msg.get("duration") or 4.0)))
                except (TypeError, ValueError):
                    dur = 4.0
                now_ts = time.monotonic()
                if screen == "shutdown":
                    self.display_test_until = 0.0
                    self.demo_screen_until = 0.0
                    if not self.simulate and canvas is not None:
                        play_shutdown_animation(self.device, self.font_15)
                    if not self.manual_display_off:
                        self._wake_display()
                elif screen == "pattern":
                    self.demo_screen_until = 0.0
                    self.display_test_until = now_ts + dur
                elif screen == "first_boot":
                    self.display_test_until = 0.0
                    self.demo_screen_until = 0.0
                    self.first_boot_greeting_start = now_ts
                    self.first_boot_greeting_until = now_ts + dur
                    self._first_boot_preview_active = True
                elif screen == "vu":
                    self.display_test_until = 0.0
                    self.demo_screen_mode = "vu"
                    self.demo_screen_until = now_ts + dur
                elif screen == "welcome":
                    self.display_test_until = 0.0
                    self.demo_screen_mode = "playing"
                    self.demo_screen_until = now_ts + dur
                    self.disc_welcome_start = now_ts
                    self.disc_welcome_until = now_ts + dur
                elif screen in ("skip_next", "skip_prev"):
                    self.display_test_until = 0.0
                    self.demo_screen_mode = "playing"
                    self.demo_screen_until = now_ts + dur
                    self.skip_anim_dir = 1 if screen == "skip_next" else -1
                    self.skip_anim_start = now_ts
                    self.skip_anim_until = now_ts + dur
                else:
                    self.display_test_until = 0.0
                    self.demo_screen_mode = screen
                    self.demo_screen_until = now_ts + dur
            elif event == "ir_action":
                action = str(msg.get("action") or "")
                if action:
                    self._apply_ir_visual(
                        action,
                        volume=msg.get("volume"),
                        muted=msg.get("muted"),
                        repeat_disc=msg.get("repeat_disc"),
                        repeat_track=msg.get("repeat_track"),
                    )

    def _apply_ir_visual(
        self,
        action: str,
        volume: Any = None,
        muted: Any = None,
        repeat_disc: Any = None,
        repeat_track: Any = None,
    ) -> None:
        """Apply immediate OLED visual reaction to an IR event."""
        self.last_playback_activity = time.monotonic()
        if action == "power":
            self.manual_display_off = not self.manual_display_off
            if self.manual_display_off:
                self._last_pages = [None] * 8
                self.device.clear()
                self.device.hide()
                self.is_asleep = True
            else:
                self._wake_display()
            return
        if not self.manual_display_off:
            self.idle_since = time.monotonic()
            if self.is_asleep:
                self._wake_display()
            elif self.is_dimmed:
                self._target_contrast = self.contrast_normal
                self.is_dimmed = False
        if action == "toggle_time":
            self.time_display_mode = "remaining" if self.time_display_mode == "elapsed" else "elapsed"
            return
        if action == "toggle_display_mode":
            self.display_mode = "big" if self.display_mode == "normal" else "normal"
            return
        if action in ("next", "prev"):
            now = time.monotonic()
            self.skip_anim_dir = 1 if action == "next" else -1
            self.skip_anim_start = now
            self.skip_anim_until = now + SKIP_ANIM_SEC
        elif action in ("volume_up", "volume_down"):
            if volume is not None:
                self.last_volume = max(0, min(100, int(volume)))
            self.volume_overlay_until = time.monotonic() + VOLUME_OVERLAY_SEC
        elif action == "mute":
            if muted is not None:
                self.last_muted = bool(muted)
            else:
                self.last_muted = not bool(self.last_muted)
            self.volume_overlay_until = time.monotonic() + VOLUME_OVERLAY_SEC
        elif action in ("repeat_disc", "repeat_track"):
            self.last_repeat_disc = normalize_repeat_mode(repeat_disc)
            self.last_repeat_track = normalize_repeat_mode(repeat_track)
            self.repeat_overlay_until = time.monotonic() + REPEAT_OVERLAY_SEC

    def _publish_runtime_state(self, now: float, preview_dirty: bool) -> None:
        """Publish live status JSON and scaled OLED preview PNG to runtime_dir."""
        status_interval = 0.25 if self.simulate else 1.0
        if now - self._last_status_write >= status_interval:
            self._last_status_write = now
            try:
                atomic_write_json(self.runtime_dir / "status.json", self.get_web_status())
            except OSError:
                pass
        if preview_dirty:
            self._preview_pending = True
        preview_interval = 0.08 if self.simulate else (2.5 if self.render_mode == "performance" else 1.0)
        if self._preview_pending and (now - self._last_preview_write >= preview_interval):
            self._last_preview_write = now
            self._preview_pending = False
            try:
                atomic_write_bytes(self.runtime_dir / "preview.png", self.get_preview_png())
            except OSError:
                pass

    def apply_runtime_config(self, cfg: dict[str, str]) -> None:
        """Apply live-updatable settings saved from WebGUI."""
        if "OLED_CONTRAST" in cfg:
            try:
                self.contrast_normal = max(1, min(255, int(cfg["OLED_CONTRAST"])))
                if not self.is_dimmed and not self.is_asleep:
                    self._target_contrast = self.contrast_normal
            except ValueError:
                pass
        if "OLED_PLAYBACK_DIM_SEC" in cfg:
            try:
                self.playback_dim_sec = max(0.0, float(cfg["OLED_PLAYBACK_DIM_SEC"]))
            except ValueError:
                pass
        if "OLED_IDLE_SLEEP_SEC" in cfg:
            try:
                self.idle_sleep_sec = max(0.0, float(cfg["OLED_IDLE_SLEEP_SEC"]))
                if self.idle_sleep_sec == 0.0 and self.is_asleep and not self.manual_display_off:
                    self._wake_display()
            except ValueError:
                pass
        if "OLED_DISC_WELCOME_SEC" in cfg:
            try:
                self.disc_welcome_sec = max(0.0, float(cfg["OLED_DISC_WELCOME_SEC"]))
                if self.disc_welcome_sec == 0.0:
                    self.disc_welcome_until = 0.0
            except ValueError:
                pass
        if "OLED_FIRST_BOOT_MESSAGE" in cfg:
            self.first_boot_message = str(cfg["OLED_FIRST_BOOT_MESSAGE"]).strip()
        if "OLED_FIRST_BOOT_DURATION_SEC" in cfg:
            try:
                self.first_boot_duration_sec = max(2.0, min(30.0, float(cfg["OLED_FIRST_BOOT_DURATION_SEC"])))
            except ValueError:
                pass
        if "OLED_TIME_MODE" in cfg:
            raw_time_mode = str(cfg["OLED_TIME_MODE"]).strip().lower()
            self.time_display_mode = "remaining" if raw_time_mode == "remaining" else "elapsed"
        if "OLED_RENDER_MODE" in cfg:
            raw_render_mode = str(cfg["OLED_RENDER_MODE"]).strip().lower()
            self.render_mode = "performance" if raw_render_mode == "performance" else "quality"
        if "OLED_DISPLAY_MODE" in cfg:
            raw_display_mode = str(cfg["OLED_DISPLAY_MODE"]).strip().lower()
            self.display_mode = raw_display_mode if raw_display_mode in ("big", "vu") else "normal"
        if "OLED_NIGHT_SCHEDULE_ENABLED" in cfg:
            self.night_schedule_enabled = str(cfg["OLED_NIGHT_SCHEDULE_ENABLED"]).strip().lower() in ("1", "true", "yes")
            self._night_window_cache_until = 0.0
        if "OLED_NIGHT_START" in cfg and _parse_hhmm(cfg["OLED_NIGHT_START"]) is not None:
            self.night_start = cfg["OLED_NIGHT_START"].strip()
            self._night_window_cache_until = 0.0
        if "OLED_NIGHT_END" in cfg and _parse_hhmm(cfg["OLED_NIGHT_END"]) is not None:
            self.night_end = cfg["OLED_NIGHT_END"].strip()
            self._night_window_cache_until = 0.0
        if "OLED_NIGHT_CONTRAST" in cfg:
            try:
                self.night_contrast = max(1, min(255, int(cfg["OLED_NIGHT_CONTRAST"])))
            except ValueError:
                pass
        if "DISCOGS_TOKEN" in cfg:
            self.discogs_token = cfg["DISCOGS_TOKEN"].strip()
        if "CD_DEVICE" in cfg and cfg["CD_DEVICE"].strip():
            self.cd_device = cfg["CD_DEVICE"].strip()
        if "CDPCORE_API_URL" in cfg and cfg["CDPCORE_API_URL"].strip():
            self.api_url = cfg["CDPCORE_API_URL"].strip()
            parsed = urlparse(self.api_url)
            self.api_host_port = parsed.netloc or self.api_host_port
            self.api_base_url = urlunparse(parsed._replace(path="", query="", fragment=""))
            self.cover_url = urlunparse(parsed._replace(path="/cover", query="", fragment=""))

    def handle_ir_action(self, action: str) -> None:
        """Handle local IR visual trigger (used directly in tests or via IPC)."""
        if action in ("volume_up", "volume_down"):
            cur = self.last_volume if self.last_volume is not None else 50
            delta = 5 if action == "volume_up" else -5
            self._apply_ir_visual(action, volume=max(0, min(100, cur + delta)))
        else:
            self._apply_ir_visual(action)

    def get_preview_png(self) -> bytes:
        """Render current 128x64 OLED frame scaled 3x as crisp PNG bytes."""
        with self._preview_lock:
            if self.is_asleep or self._last_frame_image is None:
                img = Image.new("1", (WIDTH, HEIGHT), 0)
            else:
                img = self._last_frame_image
        scaled = img.resize((WIDTH * 3, HEIGHT * 3), Image.Resampling.NEAREST)
        buf = BytesIO()
        scaled.save(buf, format="PNG", compress_level=1)
        return buf.getvalue()

    def get_web_status(self) -> dict[str, Any]:
        """Return live daemon & cover cache status for the WebGUI."""
        cache_files = list(self.cover_cache_dir.glob("*.png")) if self.cover_cache_dir.is_dir() else []
        cache_bytes = sum(p.stat().st_size for p in cache_files if p.is_file())
        return {
            "api_ok": self.api_ok,
            "state": str(self.status_data.get("state") or "idle"),
            "title": str(self.status_data.get("title") or self.status_data.get("track_title") or ""),
            "artist": str(self.status_data.get("artist") or ""),
            "album": str(self.status_data.get("album") or ""),
            "disc_id": str(self.status_data.get("disc_id") or ""),
            "volume": self.last_volume,
            "muted": bool(self.last_muted),
            "repeat_disc": self.last_repeat_disc or "off",
            "repeat_track": self.last_repeat_track or "off",
            "display_mode": self.display_mode,
            "contrast": int(round(self._current_contrast)),
            "target_contrast": int(self._target_contrast),
            "is_dimmed": bool(self.is_dimmed),
            "is_asleep": bool(self.is_asleep),
            "physical_disc": self.physical_disc,
            "cd_device": self.cd_device,
            "cache_count": len(cache_files),
            "cache_bytes": cache_bytes,
        }

    def clear_all_cover_cache(self) -> int:
        """Delete all cached cover PNGs from disk and clear memory cache."""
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
        self.clear_cover_cache()
        return removed

    def _record_cover_index(self, filename: str, artist: str, album: str) -> None:
        """Persist human-readable artist/album label for a cached cover PNG."""
        a = artist.strip()
        b = album.strip()
        if a and b and a != b:
            label = f"{a} – {b}"
        else:
            label = b or a
        if not label:
            return
        try:
            self.cover_cache_dir.mkdir(parents=True, exist_ok=True)
            idx_path = self.cover_cache_dir / "index.json"
            idx = read_json_safe(idx_path) if idx_path.is_file() else {}
            if not isinstance(idx, dict):
                idx = {}
            entry = {"artist": a, "album": b, "label": label}
            if idx.get(filename) != entry:
                idx[filename] = entry
                atomic_write_json(idx_path, idx)
        except OSError:
            pass

    def upload_custom_cover(self, raw_bytes: bytes) -> str:
        """Convert uploaded image to 36x36 1-bit PNG and save for current disc."""
        disc_id = str(self.status_data.get("disc_id") or "")
        artist = str(self.status_data.get("artist") or self.status_data.get("album") or "")
        album = str(self.status_data.get("album") or "")
        total = self.status_data.get("tracks_total") or self.status_data.get("total_tracks") or 0
        if not disc_id and not artist and not album:
            raise RuntimeError("Momentálně není vložené žádné CD s metadaty.")

        with Image.open(BytesIO(raw_bytes)) as img:
            gray = ImageOps.fit(
                img.convert("L"),
                (COVER_IMG_SIZE, COVER_IMG_SIZE),
                method=Image.Resampling.LANCZOS,
            )
            gray = ImageOps.autocontrast(gray, cutoff=2)
            bmp = gray.convert("1", dither=Image.Dither.NONE)

        self.cover_cache_dir.mkdir(parents=True, exist_ok=True)
        cache_path = self._cover_cache_path(disc_id, artist, album, total)
        bmp.save(cache_path, format="PNG")
        self._record_cover_index(cache_path.name, artist, album)
        self._prune_cover_cache()

        key = (disc_id, artist, album, total)
        with self.cover_lock:
            self.cover_key = key
            self.cover_bitmap = bmp
            self.cover_fetching_key = None
        return cache_path.name

    def _cover_cache_path(self, disc_id: str, artist: str, album: str, total: Any) -> Path:
        """Build safe cache file path keyed by disc_id (or artist/album hash)."""
        if disc_id:
            safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in disc_id)
            return self.cover_cache_dir / f"{safe}.png"
        digest = hashlib.sha1(f"{artist}|{album}|{total}".encode("utf-8")).hexdigest()[:16]
        return self.cover_cache_dir / f"meta_{digest}.png"

    def _prune_cover_cache(self) -> None:
        """Keep at most MAX_CACHED_COVERS files in cover_cache/ (LRU by mtime)."""
        try:
            files = sorted(
                self.cover_cache_dir.glob("*.png"),
                key=lambda p: p.stat().st_mtime,
            )
            for old in files[: max(0, len(files) - MAX_CACHED_COVERS)]:
                old.unlink(missing_ok=True)
        except OSError:
            pass

    def ensure_cover_for_album(
        self,
        key: tuple[Any, ...],
        disc_id: str,
        artist: str,
        album: str,
        total: Any,
    ) -> Image.Image | None:
        """Return cached 1-bit cover art (memory/disk) or trigger background fetch."""
        if self.simulate and not str(self.status_data.get("cover_url") or "").strip():
            return None
        with self.cover_lock:
            if self.cover_key == key:
                return self.cover_bitmap
            if self.cover_fetching_key == key:
                return None

            cache_path = self._cover_cache_path(disc_id, artist, album, total)
            if cache_path.is_file():
                try:
                    with Image.open(cache_path) as cached_img:
                        bmp = cached_img.convert("1")
                    os.utime(cache_path, None)
                    self._record_cover_index(cache_path.name, artist, album)
                    self.cover_key = key
                    self.cover_bitmap = bmp
                    return bmp
                except Exception:
                    pass

            self.cover_fetching_key = key

        def worker() -> None:
            bmp = resolve_cover_art(self.cover_url, artist, album, self.discogs_token)
            if bmp is not None:
                try:
                    self.cover_cache_dir.mkdir(parents=True, exist_ok=True)
                    bmp.save(cache_path, format="PNG")
                    self._record_cover_index(cache_path.name, artist, album)
                    self._prune_cover_cache()
                except OSError:
                    pass
            with self.cover_lock:
                if self.cover_fetching_key == key:
                    self.cover_key = key
                    self.cover_bitmap = bmp
                    self.cover_fetching_key = None

        threading.Thread(target=worker, daemon=True).start()
        return None

    def clear_cover_cache(self) -> None:
        with self.cover_lock:
            self.cover_key = None
            self.cover_bitmap = None
            self.cover_fetching_key = None

    def request_shutdown(self, _signum: int, _frame: Any) -> None:
        self.shutdown_requested = True

    def _poll_api_once(self) -> None:
        try:
            resp = self.session.get(self.api_url, timeout=API_TIMEOUT_SEC)
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict):
                self.status_data = data
                self.api_ok = True
                self._has_connected_once = True
                raw_vol = data.get("volume")
                if raw_vol is not None:
                    vol = max(0, min(100, int(round(float(raw_vol)))))
                    muted = bool(data.get("muted", False))
                    if self.last_volume is None:
                        self.last_volume = vol
                        self.last_muted = muted
                    elif (
                        (vol != self.last_volume or muted != self.last_muted)
                        and time.monotonic() >= self.volume_overlay_until - (VOLUME_OVERLAY_SEC - 0.5)
                    ):
                        self.last_volume = vol
                        self.last_muted = muted
                        self.volume_overlay_until = time.monotonic() + VOLUME_OVERLAY_SEC
                if "repeat_disc" in data or "repeat_track" in data:
                    r_disc = normalize_repeat_mode(data.get("repeat_disc"))
                    r_track = normalize_repeat_mode(data.get("repeat_track"))
                    if self.last_repeat_disc is None:
                        self.last_repeat_disc = r_disc
                        self.last_repeat_track = r_track
                    elif (r_disc, r_track) != (self.last_repeat_disc, self.last_repeat_track):
                        self.last_repeat_disc = r_disc
                        self.last_repeat_track = r_track
                        if str(data.get("state") or "").lower() in ACTIVE_PLAYER_STATES:
                            now_ts = time.monotonic()
                            self.repeat_overlay_until = now_ts + REPEAT_OVERLAY_SEC
                            self.last_playback_activity = now_ts
            else:
                self.api_ok = False
        except (requests.RequestException, ValueError):
            self.api_ok = False
        finally:
            self._api_polling = False

    def _start_api_poller(self) -> None:
        if getattr(self, "_api_poller_started", False):
            return
        self._api_poller_started = True

        def poller_loop() -> None:
            while not self.shutdown_requested:
                self._poll_api_once()
                time.sleep(API_POLL_INTERVAL_SEC)

        threading.Thread(target=poller_loop, daemon=True).start()

    def poll_api(self, now: float) -> None:
        if self._api_polling or (now - self.last_api_poll < API_POLL_INTERVAL_SEC):
            return
        self.last_api_poll = now
        self._api_polling = True
        self._poll_api_once()

    def poll_physical_disc(self, now: float, state: str, has_error: bool) -> None:
        if has_error or state not in EMPTY_API_STATES:
            self._last_polled_api_state = state
            self._eject_grace_until = 0.0
            return
        just_unloaded = self._last_polled_api_state in (ACTIVE_PLAYER_STATES | LOADING_STATES)
        self._last_polled_api_state = state
        if just_unloaded:
            self._eject_grace_until = now + 4.0
            self.disc_inserting_until = 0.0
            self.physical_disc = "unknown"
        poll_interval = 0.25 if now < self._eject_grace_until else DISC_POLL_INTERVAL_SEC
        if not just_unloaded and (now - self.last_disc_poll < poll_interval):
            return
        self.last_disc_poll = now
        prev = self.physical_disc
        if self.simulate:
            sim_disc = str(self.status_data.get("physical_disc") or "").strip().lower()
            new_status = (
                sim_disc
                if sim_disc in ("audio", "non_audio", "empty", "tray_open", "not_ready", "disconnected")
                else "empty"
            )
        else:
            new_status = check_physical_disc(self.cd_device)
        if new_status in ("tray_open", "empty", "disconnected", "non_audio"):
            self._eject_grace_until = 0.0
        if now >= self._eject_grace_until and (
            (prev == "tray_open" and new_status in ("not_ready", "empty"))
            or (prev in ("empty", "unknown") and new_status == "not_ready")
        ):
            self.disc_inserting_until = now + DISC_INSERT_ANIM_SEC
        self.physical_disc = new_status

    def resolve_screen_mode(self) -> str:
        """Determine active screen mode according to priority rules."""
        if not self.api_ok:
            now = time.monotonic()
            if self.connecting_since is None:
                self.connecting_since = now
            if now - self.connecting_since >= CONNECT_ERROR_TIMEOUT_SEC:
                return "api_timeout"
            return "connecting"
        self.connecting_since = None

        error = self.status_data.get("error")
        error_msg = self.status_data.get("error_message")
        if error == "powering_off":
            return "powering_off"
        if error or error_msg:
            return "error"

        raw_state = str(self.status_data.get("state") or "idle").lower()

        if raw_state in EMPTY_API_STATES:
            if self.physical_disc == "disconnected":
                return "drive_disconnected"
            if self.physical_disc == "non_audio":
                return "non_audio"
            if self.physical_disc == "tray_open":
                return "tray_open"
            if self.physical_disc in ("not_ready", "audio") and time.monotonic() >= self._eject_grace_until:
                return "loading"
            if time.monotonic() < self.disc_inserting_until:
                return "inserting"
            if bool(self.status_data.get("loading", False)):
                return "loading"
            return "truly_empty"

        if raw_state in LOADING_STATES:
            return "loading"
        if raw_state == "open":
            return "tray_open"
        if bool(self.status_data.get("loading", False)) and raw_state not in ("playing", "paused"):
            return "loading"
        if raw_state in ACTIVE_PLAYER_STATES:
            return raw_state
        return "truly_empty"

    def _step_contrast(self, now: float) -> None:
        """Smoothly ramp OLED contrast toward _target_contrast without blocking."""
        dt = max(0.0, min(0.2, now - self._last_contrast_step))
        self._last_contrast_step = now
        if self.is_asleep:
            return
        cur_int = int(round(self._current_contrast))
        if cur_int == self._target_contrast:
            return
        step = 180.0 * dt  # ~0.3 s for full 70 <-> 15 fade
        if self._current_contrast < self._target_contrast:
            self._current_contrast = min(float(self._target_contrast), self._current_contrast + step)
        else:
            self._current_contrast = max(float(self._target_contrast), self._current_contrast - step)
        new_int = int(round(self._current_contrast))
        if new_int != cur_int:
            self.device.contrast(new_int)

    def _active_contrast(self, now: float | None = None) -> int:
        """Return base contrast respecting the optional night schedule window."""
        if not self.night_schedule_enabled:
            return self.contrast_normal
        ts = time.monotonic() if now is None else now
        if ts >= self._night_window_cache_until:
            self._night_window_cache_until = ts + 5.0
            self._night_window_cached = is_in_night_window(datetime.now(), self.night_start, self.night_end)
        if self._night_window_cached:
            return min(self.contrast_normal, self.night_contrast)
        return self.contrast_normal

    def _wake_display(self) -> None:
        self._last_pages = [None] * 8
        self._current_contrast = 0.0
        self.device.contrast(0)
        self.device.show()
        self.is_asleep = False
        self._target_contrast = self._active_contrast()

    def update_idle_management(self, now: float, mode: str) -> None:
        """Handle manual standby, smooth dim, playback night dim, and sleep timeouts."""
        if self.manual_display_off:
            if not self.is_asleep:
                self._last_pages = [None] * 8
                self.device.clear()
                self.device.hide()
                self.is_asleep = True
            return

        base_contrast = self._active_contrast(now)

        if now < self.first_boot_greeting_until:
            if self.is_asleep:
                self._wake_display()
            self._target_contrast = base_contrast
            self.is_dimmed = False
            self.last_playback_activity = now
            self.idle_since = None
            return

        if mode not in INACTIVE_STATES:
            if self.is_asleep:
                self._wake_display()
            track = self.status_data.get("track") or self.status_data.get("track_number")
            if track != self._last_playback_track:
                self._last_playback_track = track
                self.last_playback_activity = now
            if (
                self.playback_dim_sec > 0
                and mode == "playing"
                and now >= self.volume_overlay_until
                and now >= self.skip_anim_until
                and now >= self.repeat_overlay_until
            ):
                if now - self.last_playback_activity >= self.playback_dim_sec:
                    self._target_contrast = min(base_contrast, max(20, int(round(self.contrast_normal * 0.55))))
                    self.is_dimmed = True
                else:
                    self._target_contrast = base_contrast
                    self.is_dimmed = False
            else:
                self._target_contrast = base_contrast
                self.is_dimmed = False
            self.idle_since = None
            self.last_idle_signature = None
            return

        track = self.status_data.get("track") or self.status_data.get("track_number")
        pos = self.status_data.get("position") or self.status_data.get("elapsed")
        err = self.status_data.get("error_message") or self.status_data.get("error")
        sig = (
            mode,
            track,
            pos if mode in ("paused", "stopped", "loaded") else None,
            err if mode == "error" else None,
            self.last_volume,
            self.last_muted,
            self.last_repeat_disc,
            self.last_repeat_track,
        )

        if sig != self.last_idle_signature:
            self.last_idle_signature = sig
            self.idle_since = now
            if self.is_asleep:
                self._wake_display()
            else:
                self._target_contrast = base_contrast
                self.is_dimmed = False
            return

        if self.idle_since is None:
            self.idle_since = now
            return

        idle_elapsed = now - self.idle_since
        if self.idle_sleep_sec > 0 and idle_elapsed >= self.idle_sleep_sec:
            if not self.is_asleep:
                self._last_pages = [None] * 8
                self.device.clear()
                self.device.hide()
                self.is_asleep = True
        elif idle_elapsed >= DIM_TIMEOUT_SEC:
            if not self.is_dimmed:
                self._target_contrast = min(base_contrast, CONTRAST_DIM)
                self.is_dimmed = True
        elif not self.is_dimmed:
            self._target_contrast = base_contrast

    def current_orbit(self, now: float, mode: str) -> tuple[int, int]:
        """Return (ox, oy) pixel orbit offset for burn-in protection."""
        if mode == "truly_empty":
            return 0, 0
        idx = int((now - self.orbit_start) // ORBIT_INTERVAL_SEC) % len(ORBIT_STEPS)
        return ORBIT_STEPS[idx]

    def render(self, now: float, mode: str) -> None:
        """Render the current screen to the OLED, skipping unchanged frames."""
        if self.is_asleep:
            self._publish_runtime_state(now, preview_dirty=False)
            return

        if mode in ("truly_empty", "tray_open", "non_audio"):
            self.clear_cover_cache()

        frame = Image.new("1", (WIDTH, HEIGHT), 0)
        draw = ImageDraw.Draw(frame)
        self._has_active_scroll = False
        self._draw_frame(draw, now, mode)
        with self._preview_lock:
            self._last_frame_image = frame
        dirty = self._flush_dirty_pages(frame.tobytes())
        self._publish_runtime_state(now, preview_dirty=dirty)

    def _flush_dirty_pages(self, raw: bytes) -> bool:
        """Send only changed 8-px pages (128 B each) batched in one I2C ioctl."""
        bus = getattr(self.serial, "_bus", None)
        use_rdwr = i2c_msg is not None and bus is not None and hasattr(bus, "i2c_rdwr")
        row_bytes = WIDTH // 8  # 16 bytes per row in 1-bit Pillow buffer
        msgs: list[Any] = []
        any_dirty = False

        for page in range(8):
            page_raw = raw[page * 128 : (page + 1) * 128]
            if page_raw == self._last_pages[page]:
                continue
            self._last_pages[page] = page_raw
            any_dirty = True
            if self.simulate:
                continue

            page_buf = bytearray(WIDTH)
            for col_byte in range(row_bytes):
                b0, b1, b2, b3, b4, b5, b6, b7 = page_raw[col_byte::row_bytes]
                l0 = _ROW_MASK_LUT[0][b0]
                l1 = _ROW_MASK_LUT[1][b1]
                l2 = _ROW_MASK_LUT[2][b2]
                l3 = _ROW_MASK_LUT[3][b3]
                l4 = _ROW_MASK_LUT[4][b4]
                l5 = _ROW_MASK_LUT[5][b5]
                l6 = _ROW_MASK_LUT[6][b6]
                l7 = _ROW_MASK_LUT[7][b7]
                base = col_byte * 8
                for bit in range(8):
                    page_buf[base + bit] = (
                        l0[bit] | l1[bit] | l2[bit] | l3[bit] | l4[bit] | l5[bit] | l6[bit] | l7[bit]
                    )

            page_bytes = bytes(page_buf)
            if use_rdwr:
                msgs.append(i2c_msg.write(self.i2c_addr, bytes((0x00, 0xB0 + page, 0x02, 0x10))))
                msgs.append(i2c_msg.write(self.i2c_addr, b"\x40" + page_bytes))
            else:
                self.device.command(0xB0 + page, 0x02, 0x10)
                self.device.data(list(page_bytes))

        if use_rdwr and msgs:
            bus.i2c_rdwr(*msgs)
        return any_dirty

    def _step_vu_levels(
        self,
        now: float,
        active_audio: bool,
        demo_active: bool,
    ) -> tuple[float, float, float, float]:
        """Advance smoothed analog VU needle and peak-hold states."""
        want_live = (
            not self.simulate
            and not demo_active
            and active_audio
            and self.display_mode == "vu"
        )
        self.vu_reader.set_enabled(want_live)
        dt = max(0.005, min(0.2, now - self._vu_last_step))
        self._vu_last_step = now

        if active_audio:
            is_muted = bool(self.last_muted) or (self.last_volume == 0)
            if is_muted and not demo_active:
                target_l = 0.0
                target_r = 0.0
            else:
                rms_l, rms_r, pk_l, pk_r, ts = self.vu_reader.get_levels()
                if want_live and (now - ts) < 0.6:
                    # Drive analog VU needle directly from RMS so brickwalled CD peaks don't pin the dial
                    target_l = rms_l
                    target_r = rms_r
                else:
                    # Synthetic lively stereo pattern for simulator or WebUI demo preview
                    beat = 0.5 + 0.5 * math.sin(now * 6.3)
                    target_l = max(0.15, min(0.92, 0.42 + 0.30 * math.sin(now * 3.1) + 0.22 * math.sin(now * 9.7) * beat))
                    target_r = max(0.15, min(0.92, 0.40 + 0.30 * math.sin(now * 3.1 + 1.1) + 0.22 * math.sin(now * 8.9 + 0.6) * beat))
        else:
            target_l = 0.0
            target_r = 0.0

        attack = min(1.0, dt * 18.0)
        decay = min(1.0, dt * 5.5)
        self._vu_level_l += (target_l - self._vu_level_l) * (attack if target_l > self._vu_level_l else decay)
        self._vu_level_r += (target_r - self._vu_level_r) * (attack if target_r > self._vu_level_r else decay)

        if self._vu_level_l >= self._vu_peak_l:
            self._vu_peak_l = self._vu_level_l
            self._vu_peak_hold_l = now + 0.6
        elif now >= self._vu_peak_hold_l:
            self._vu_peak_l = max(self._vu_level_l, self._vu_peak_l - dt * 0.9)

        if self._vu_level_r >= self._vu_peak_r:
            self._vu_peak_r = self._vu_level_r
            self._vu_peak_hold_r = now + 0.6
        elif now >= self._vu_peak_hold_r:
            self._vu_peak_r = max(self._vu_level_r, self._vu_peak_r - dt * 0.9)

        return (self._vu_level_l, self._vu_level_r, self._vu_peak_l, self._vu_peak_r)

    def _get_boot_status_text(self, now: float) -> str:
        """Return a short Czech subtitle describing what startup is waiting for."""
        if (now - self._last_boot_status_poll) < 0.5:
            return self._boot_status_text
        self._last_boot_status_poll = now
        if self.simulate or os.name != "posix":
            self._boot_status_text = "Spouštím přehrávač"
            return self._boot_status_text

        if not os.path.exists(self.cd_device):
            self._boot_status_text = "Čekám na mechaniku"
            return self._boot_status_text

        has_carrier = False
        for iface in ("eth1", "eth0"):
            carrier_path = Path(f"/sys/class/net/{iface}/carrier")
            try:
                if carrier_path.read_text(encoding="utf-8").strip() == "1":
                    has_carrier = True
                    break
            except OSError:
                continue
        if has_carrier:
            has_ipv4 = False
            try:
                out = subprocess.run(
                    ["hostname", "-I"],
                    capture_output=True,
                    text=True,
                    timeout=0.4,
                    check=False,
                )
                for tok in out.stdout.split():
                    if "." in tok and not tok.startswith("127."):
                        has_ipv4 = True
                        break
            except (OSError, subprocess.SubprocessError):
                pass
            if not has_ipv4:
                self._boot_status_text = "Získávám IP adresu"
                return self._boot_status_text

        self._boot_status_text = "Spouštím přehrávač"
        return self._boot_status_text

    def _draw_frame(self, draw: ImageDraw.ImageDraw, now: float, mode: str) -> None:
        ox, oy = self.current_orbit(now, mode)
        y0 = Y_OFF + oy

        if now < self.display_test_until:
            phase = int((self.display_test_until - now) * 2.0) % 3
            if phase == 0:
                draw.rectangle((0, 0, WIDTH - 1, HEIGHT - 1), fill="white")
                draw.rectangle((14, 18, WIDTH - 15, HEIGHT - 19), fill="black")
                draw_centered_text(draw, "OLED TEST", 22, self.font_11_bold, WIDTH // 2)
                draw_centered_text(draw, "128x64 SH1106", 36, self.font_10, WIDTH // 2)
            elif phase == 1:
                for x in range(0, WIDTH, 8):
                    draw.line((x, 0, x, HEIGHT - 1), fill="white")
                for y in range(0, HEIGHT, 8):
                    draw.line((0, y, WIDTH - 1, y), fill="white")
            else:
                draw.rectangle((0, 0, WIDTH - 1, HEIGHT - 1), outline="white", fill="black")
                draw.line((0, 0, WIDTH - 1, HEIGHT - 1), fill="white")
                draw.line((WIDTH - 1, 0, 0, HEIGHT - 1), fill="white")
                draw.rectangle((28, 22, WIDTH - 29, HEIGHT - 23), outline="white", fill="black")
                draw_centered_text(draw, "OK", 26, self.font_11_bold, WIDTH // 2)
            return

        if now < self.first_boot_greeting_until:
            draw.rounded_rectangle((3, 3, WIDTH - 4, HEIGHT - 4), radius=4, outline="white", fill="black")
            cx = WIDTH // 2
            draw.line((18, 11, cx - 9, 11), fill="white")
            draw.line((cx + 9, 11, WIDTH - 19, 11), fill="white")
            draw_pixel_heart(draw, cx, 11)

            raw_msg = self.first_boot_message
            if not raw_msg and self._first_boot_preview_active:
                raw_msg = "Vítejte!|Krásný poslech!"
            max_w = WIDTH - 14
            # Prefer larger bold font if message fits in 1-2 lines without heavy truncation
            raw_segments = [s.strip() for s in raw_msg.split("|") if s.strip()]
            use_large = len(raw_segments) <= 2
            if use_large:
                test_lines = wrap_oled_lines(draw, raw_msg, self.font_14_bold, max_w, max_lines=2)
                # Fall back to smaller font if 14pt couldn't hold the full words cleanly
                joined_orig = " ".join(raw_segments)
                if len(test_lines) == 0 or any(ln.endswith("…") for ln in test_lines) or (
                    sum(len(ln) for ln in test_lines) + max(0, len(test_lines) - 1) < len(joined_orig) - 1
                ):
                    use_large = False
            if use_large:
                msg_font = self.font_14_bold
                lines = wrap_oled_lines(draw, raw_msg, msg_font, max_w, max_lines=2)
                line_h = 16
            else:
                msg_font = self.font_11_bold
                lines = wrap_oled_lines(draw, raw_msg, msg_font, max_w, max_lines=3)
                line_h = 12

            area_top = 18
            area_bot = 53
            total_h = len(lines) * line_h
            start_y = area_top + max(0, (area_bot - area_top - total_h) // 2)
            for idx, line in enumerate(lines):
                draw_centered_text(draw, line, start_y + idx * line_h, msg_font, cx)

            total_dur = max(0.1, self.first_boot_greeting_until - self.first_boot_greeting_start)
            rem_ratio = max(0.0, min(1.0, (self.first_boot_greeting_until - now) / total_dur))
            bar_x0 = 12
            bar_x1 = WIDTH - 13
            bar_y = 56
            draw.line((bar_x0, bar_y, bar_x1, bar_y), fill="black")
            fill_x = bar_x0 + int(round((bar_x1 - bar_x0) * rem_ratio))
            if fill_x > bar_x0:
                draw.rectangle((bar_x0, bar_y - 1, fill_x, bar_y), fill="white")
            return

        is_big = self.display_mode == "big"
        if mode != "vu" and (self.display_mode != "vu" or mode != "playing"):
            self.vu_reader.set_enabled(False)

        if now < self.volume_overlay_until and mode not in ("connecting", "error", "powering_off"):
            vol = self.last_volume if self.last_volume is not None else 0
            muted = bool(self.last_muted)
            if is_big:
                draw_big_volume_icon(draw, WIDTH // 2 + ox, y0 + 28, vol, muted)
                return
            draw.rounded_rectangle(
                (6 + ox, y0 + 2, WIDTH - 7, y0 + 54),
                radius=4,
                outline="white",
                fill="black",
            )
            if muted:
                draw_large_muted_speaker(draw, WIDTH // 2 + ox, y0 + 21)
                draw_centered_text(draw, "ZTLUMENO", y0 + 38, self.font_10, WIDTH // 2 + ox)
            else:
                label = "HLASITOST"
                lw, _ = text_size(draw, label, self.font_11_bold)
                icon_w = 13
                gap = 4
                total_w = icon_w + gap + lw
                start_x = WIDTH // 2 + ox - total_w // 2
                draw_speaker_icon(draw, start_x, y0 + 5, vol == 0)
                draw.text((start_x + icon_w + gap, y0 + 5), label, font=self.font_11_bold, fill="white")
                draw_centered_text(draw, f"{vol} %", y0 + 18, self.font_22, WIDTH // 2 + ox)
                bar_x0 = 14 + ox
                bar_x1 = WIDTH - 15
                bar_y0 = y0 + 44
                bar_y1 = y0 + 49
                draw.rectangle((bar_x0, bar_y0, bar_x1, bar_y1), outline="white", fill="black")
                if vol > 0:
                    fill_x = bar_x0 + int(round((bar_x1 - bar_x0) * (vol / 100.0)))
                    if fill_x > bar_x0:
                        draw.rectangle((bar_x0, bar_y0, fill_x, bar_y1), fill="white")
            return

        if now < self.skip_anim_until and mode not in ("connecting", "error", "powering_off"):
            p = max(0.0, min(1.0, (now - self.skip_anim_start) / SKIP_ANIM_SEC))
            # Ease-out glide across the center
            eased = 1.0 - (1.0 - p) * (1.0 - p)
            slide_px = int(round((-18 + 36 * eased) * self.skip_anim_dir))
            if is_big:
                draw_big_skip_icon(draw, WIDTH // 2 + ox + slide_px, y0 + 28, self.skip_anim_dir)
                return
            skip_label = "DALŠÍ SKLADBA" if self.skip_anim_dir >= 0 else "PŘEDCHOZÍ"
            draw.rounded_rectangle(
                (6 + ox, y0 + 2, WIDTH - 7, y0 + 54),
                radius=4,
                outline="white",
                fill="black",
            )
            draw_skip_icon(draw, WIDTH // 2 + ox + slide_px, y0 + 22, self.skip_anim_dir)
            draw_centered_text(draw, skip_label, y0 + 39, self.font_10, WIDTH // 2 + ox)
            return

        if now < self.repeat_overlay_until and mode in ACTIVE_PLAYER_STATES:
            draw.rounded_rectangle(
                (6 + ox, y0 + 2, WIDTH - 7, y0 + 54),
                radius=4,
                outline="white",
                fill="black",
            )
            cx = WIDTH // 2 + ox
            rep_info = format_repeat_indicator(
                self.last_repeat_disc or "off",
                self.last_repeat_track or "off",
            )
            if rep_info is not None:
                scope, _, rep_label = rep_info
                draw_large_repeat_icon(draw, cx - 10, y0 + 15)
                if scope == "disc":
                    draw_large_cd_icon(draw, cx + 14, y0 + 15)
                else:
                    draw_large_note_icon(draw, cx + 14, y0 + 15)
            else:
                rep_label = "VYPNUTO"
                draw_large_repeat_icon(draw, cx, y0 + 15)
            draw_centered_text(draw, "OPAKOVÁNÍ", y0 + 27, self.font_11_bold, cx)
            draw_centered_text(draw, rep_label, y0 + 40, self.font_10, cx)
            return

        if mode == "connecting":
            if not self._has_connected_once and now >= self.demo_screen_until:
                draw.rounded_rectangle((8, 9, 120, 55), radius=6, outline="white", fill="black")
                full_text = "Nabíhám..."
                dots = "." * (1 + int(now * 2) % 3)
                bbox = draw.textbbox((0, 0), full_text, font=self.font_14_bold)
                tw = bbox[2] - bbox[0]
                cx = (8 + 120) // 2
                tx = cx - tw // 2 - bbox[0]
                draw.text((tx, 17), f"Nabíhám{dots}", font=self.font_14_bold, fill="white")
                draw_centered_text(draw, self._get_boot_status_text(now), 37, self.font_10, cx)
                return
            cx = WIDTH // 2 + ox
            if is_big:
                draw_centered_text(draw, "SPOJOVÁNÍ", y0 + 19, self.font_16_bold, cx)
                return
            phase = int(now * 3) % 4
            draw.rounded_rectangle(
                (6 + ox, y0 + 2, WIDTH - 7, y0 + 54),
                radius=4,
                outline="white",
                fill="black",
            )
            draw_connecting_icon(draw, cx, y0 + 13, phase)
            draw_centered_text(draw, "Připojování...", y0 + 25, self.font_11_bold, cx)
            draw_centered_text(draw, self.api_host_port, y0 + 39, self.font_10, cx)
            return

        if mode == "api_timeout":
            cx = WIDTH // 2 + ox
            if is_big:
                draw_centered_text(draw, "BEZ SPOJENÍ", y0 + 19, self.font_16_bold, cx)
                return
            draw.rounded_rectangle(
                (2 + ox, y0 + 2, WIDTH - 3, y0 + 54),
                radius=4,
                outline="white",
                fill="black",
            )
            draw_warning_icon(draw, 16 + ox, y0 + 11)
            draw.text((28 + ox, y0 + 6), "CHYBA SPOJENÍ", font=self.font_10, fill="white")
            draw.line((6 + ox, y0 + 21, WIDTH - 7, y0 + 21), fill="white")
            draw_centered_text(draw, "Backend nedostupný", y0 + 26, self.font_10, cx)
            draw_centered_text(draw, self.api_host_port, y0 + 39, self.font_10, cx)
            return

        if mode == "error":
            cx = WIDTH // 2 + ox
            raw_err = self.status_data.get("error_message") or self.status_data.get("error") or ""
            if not raw_err and now < self.demo_screen_until:
                raw_err = "Test chyby mechaniky"
            msg = str(raw_err)[:42]
            line1 = msg[:21].strip()
            line2 = msg[21:42].strip()
            if is_big:
                draw_centered_text(draw, "CHYBA", y0 + 8, self.font_16_bold, cx)
                draw_centered_text(draw, line1 or "Mechanika", y0 + 34, self.font_10, cx)
                return
            draw.rounded_rectangle(
                (2 + ox, y0 + 2, WIDTH - 3, y0 + 54),
                radius=4,
                outline="white",
                fill="black",
            )
            draw_warning_icon(draw, 16 + ox, y0 + 11)
            draw.text((28 + ox, y0 + 6), "CHYBA MECHANIKY", font=self.font_10, fill="white")
            draw.line((6 + ox, y0 + 21, WIDTH - 7, y0 + 21), fill="white")
            if line1:
                draw_centered_text(draw, line1, y0 + 26, self.font_10, cx)
            if line2:
                draw_centered_text(draw, line2, y0 + 39, self.font_10, cx)
            return

        if mode in ("drive_disconnected", "non_audio", "tray_open"):
            self._last_welcome_disc = None

        if mode == "drive_disconnected":
            if is_big:
                draw_disconnected_drive_icon(draw, 20 + ox, y0 + 28)
                draw.text((40 + ox, y0 + 19), "ODPOJENO", font=self.font_14_bold, fill="white")
                return
            draw_disconnected_drive_icon(draw, 22 + ox, y0 + 28)
            draw.text((46 + ox, y0 + 14), "Mechanika", font=self.font_11_bold, fill="white")
            draw.text((46 + ox, y0 + 30), "odpojena", font=self.font_11_bold, fill="white")
            return

        if mode == "non_audio":
            cx = WIDTH // 2 + ox
            if is_big:
                draw_centered_text(draw, "NEAUDIO CD", y0 + 10, self.font_14_bold, cx)
                draw_centered_text(draw, "DVD / DATA", y0 + 34, self.font_11, cx)
                return
            draw.rounded_rectangle(
                (6 + ox, y0 + 2, WIDTH - 7, y0 + 54),
                radius=4,
                outline="white",
                fill="black",
            )
            draw_warning_icon(draw, cx, y0 + 13)
            draw_centered_text(draw, "NEPODPOROVÁNO", y0 + 25, self.font_11_bold, cx)
            draw_centered_text(draw, "DVD / Datový disk", y0 + 39, self.font_10, cx)
            return

        if mode == "inserting":
            phase = (now * 0.85) % 1.0
            dots = "." * (int(now * 2) % 4)
            if is_big:
                draw_inserting_disc_icon(draw, ox, y0, phase)
                draw.text((36 + ox, y0 + 19), f"VKLÁDÁM{dots[:2]}", font=self.font_14_bold, fill="white")
                return
            draw_inserting_disc_icon(draw, ox, y0, phase)
            draw.text((48 + ox, y0 + 14), f"Vkládám{dots}", font=self.font_11_bold, fill="white")
            draw.text((48 + ox, y0 + 32), "Načítám disk", font=self.font_10, fill="white")
            return

        if mode == "loading":
            angle = (now * 9.0) % (2.0 * math.pi)
            dots = "." * (int(now * 2) % 4)
            if is_big:
                draw_spinning_cd(draw, 20 + ox, y0 + 28, 15, angle)
                draw.text((42 + ox, y0 + 19), f"NAČÍTÁM{dots[:2]}", font=self.font_14_bold, fill="white")
                return
            draw_spinning_cd(draw, 22 + ox, y0 + 28, 14, angle)
            draw.text((46 + ox, y0 + 14), f"Načítám{dots}", font=self.font_11_bold, fill="white")
            draw.text((46 + ox, y0 + 32), "Čtení disku", font=self.font_10, fill="white")
            return

        if mode == "tray_open":
            cx = WIDTH // 2 + ox
            if is_big:
                draw_big_eject_icon(draw, cx, y0 + 28)
                return
            draw.rounded_rectangle(
                (6 + ox, y0 + 2, WIDTH - 7, y0 + 54),
                radius=4,
                outline="white",
                fill="black",
            )
            draw_eject_icon(draw, cx, y0 + 15)
            draw_centered_text(draw, "OTEVŘENÁ", y0 + 27, self.font_11_bold, cx)
            draw_centered_text(draw, "MECHANIKA", y0 + 40, self.font_10, cx)
            return

        if mode == "truly_empty":
            self._last_welcome_disc = None
            if now - self.last_empty_move >= EMPTY_SAVER_INTERVAL_SEC:
                self.last_empty_move = now
                step = int(now // EMPTY_SAVER_INTERVAL_SEC)
                if is_big:
                    positions = [(64, 28), (48, 26), (80, 30), (56, 32)]
                else:
                    positions = [(8, 8), (22, 14), (10, 28), (24, 34), (12, 20)]
                self.empty_saver_pos = positions[step % len(positions)]
            ex, ey = self.empty_saver_pos
            if is_big:
                draw_big_no_cd_icon(draw, ex, Y_OFF + ey)
                return
            draw_empty_cd_icon(draw, ex + 9, Y_OFF + ey + 9)
            draw.text((ex + 22, Y_OFF + ey + 1), "Žádné CD", font=self.font_15, fill="white")
            return

        # Active player screen (playing, paused, stopped, loaded) or VU demo preview
        demo_active = now < self.demo_screen_until
        track = self.status_data.get("track") or self.status_data.get("track_number") or (1 if demo_active else 0)
        total = self.status_data.get("tracks_total") or self.status_data.get("total_tracks") or (11 if demo_active else 0)
        title = str(self.status_data.get("title") or self.status_data.get("track_title") or ("Doomed" if demo_active else ""))
        artist = str(self.status_data.get("artist") or self.status_data.get("album") or ("Bring Me the Horizon" if demo_active else ""))
        album = str(self.status_data.get("album") or ("That's the Spirit" if demo_active else ""))
        position = float(self.status_data.get("position") or self.status_data.get("elapsed") or (42 if demo_active else 0))
        duration = float(self.status_data.get("duration") or (274 if demo_active else 0))
        c2_errors = int(self.status_data.get("c2_errors") or self.status_data.get("c2_frames") or 0)
        track_label = f"{int(track):02d}/{int(total):02d}" if total else f"{int(track):02d}"

        disc_id = str(self.status_data.get("disc_id") or "")
        if not disc_id and demo_active and self.cover_cache_dir.is_dir():
            cached_pngs = sorted(self.cover_cache_dir.glob("*.png"))
            if cached_pngs:
                disc_id = cached_pngs[0].stem
        welcome_key = (disc_id, album, artist, int(total or 0))
        if mode != "vu" and (disc_id or album) and welcome_key != self._last_welcome_disc:
            self._last_welcome_disc = welcome_key
            if self.disc_welcome_sec > 0:
                self.disc_welcome_start = now
                self.disc_welcome_until = now + self.disc_welcome_sec

        if mode == "paused":
            cx = WIDTH // 2 + ox
            if is_big:
                pulse = int(round(2.5 * math.sin(now * 3.5)))
                draw.rectangle((cx - 12 - pulse, y0 + 4, cx - 4 - pulse, y0 + 26), fill="white")
                draw.rectangle((cx + 4 + pulse, y0 + 4, cx + 12 + pulse, y0 + 26), fill="white")
                draw_centered_text(draw, "PAUZA", y0 + 33, self.font_16_bold, cx)
                return
            pulse = int(round(3.0 * math.sin(now * 3.5)))
            bob = int(round(2.5 * math.cos(now * 3.5)))
            draw.rounded_rectangle(
                (6 + ox, y0 + 2, WIDTH - 7, y0 + 54),
                radius=4,
                outline="white",
                fill="black",
            )
            # Smooth pulsing + bobbing pause icon
            draw.rectangle((cx - 10 - pulse, y0 + 11 + bob, cx - 4 - pulse, y0 + 27 + bob), fill="white")
            draw.rectangle((cx + 4 + pulse, y0 + 11 + bob, cx + 10 + pulse, y0 + 27 + bob), fill="white")
            draw_centered_text(draw, "POZASTAVENO", y0 + 35, self.font_11_bold, cx)
            return

        if mode == "vu" or (
            self.display_mode == "vu"
            and mode in ACTIVE_PLAYER_STATES
            and mode != "paused"
            and now >= self.disc_welcome_until
        ):
            scroll_key = (title, artist)
            if scroll_key != self.last_scroll_key:
                self.last_scroll_key = scroll_key
                self.scroll_start = now
            scroll_elapsed = now - self.scroll_start
            is_muted = bool(self.last_muted) or (self.last_volume == 0)
            if is_muted:
                icon_w = draw_speaker_icon(draw, ox + 1, y0, True)
            else:
                icon_w = draw_state_icon(draw, "playing" if mode == "vu" else mode, ox + 1, y0 + 1)
            header_text = f"{title} — {artist}" if (title and artist and artist != title) else (title or artist or "VU METR")
            hx = ox + icon_w + 4
            title_speed = 20.0 if self.render_mode == "performance" else TITLE_SCROLL_SPEED
            self._has_active_scroll = draw_scrolling_text(
                draw,
                header_text,
                hx,
                y0,
                max(16, WIDTH - hx - 1),
                self.font_10,
                scroll_elapsed,
                title_speed,
            ) or self._has_active_scroll
            draw.line((ox + 1, y0 + 12, WIDTH - 2, y0 + 12), fill="white")
            lvl_l, lvl_r, pk_l, pk_r = self._step_vu_levels(
                now,
                active_audio=(mode in ("playing", "vu")),
                demo_active=(mode == "vu" or demo_active),
            )
            draw_analog_vu_dial(draw, 1 + ox, y0 + 14, 61, 41, lvl_l, pk_l, "L", self.font_10)
            draw_analog_vu_dial(draw, 65 + ox, y0 + 14, 61, 41, lvl_r, pk_r, "R", self.font_10)
            return

        cover_key = (disc_id, artist, album, total)
        cover_bmp = self.ensure_cover_for_album(cover_key, disc_id, artist, album, total)

        scroll_key = (title, artist)
        if scroll_key != self.last_scroll_key:
            self.last_scroll_key = scroll_key
            self.scroll_start = now
        scroll_elapsed = now - self.scroll_start

        rx = ox + COVER_BOX_SIZE + (5 if is_big else 4)
        max_w = max(16, WIDTH - rx - 1)
        cover_y = y0 + (9 if is_big else 2)

        # Left: 38x38 album cover with border, or CD-only fallback
        if cover_bmp is not None:
            draw.rectangle(
                (ox, cover_y, ox + COVER_BOX_SIZE - 1, cover_y + COVER_BOX_SIZE - 1),
                outline="white",
                fill="black",
            )
            draw.bitmap((ox + 1, cover_y + 1), cover_bmp, fill="white")
        else:
            cd_angle = (now * 3.5) % (2.0 * math.pi) if mode == "playing" else 0.4
            draw_spinning_cd(
                draw,
                ox + COVER_BOX_SIZE // 2,
                cover_y + COVER_BOX_SIZE // 2,
                16,
                cd_angle,
            )

        if is_big:
            is_muted = bool(self.last_muted) or (self.last_volume == 0)
            r_disc = normalize_repeat_mode(self.status_data.get("repeat_disc"))
            r_track = normalize_repeat_mode(self.status_data.get("repeat_track"))
            rep_info = format_repeat_indicator(r_disc, r_track)
            if is_muted:
                draw_speaker_icon(draw, ox + 12, y0 + 47, True)
            elif rep_info is not None:
                scope, count_label, _ = rep_info
                rep_w = draw_repeat_icon(draw, ox, y0 + 47)
                scope_x = ox + rep_w + 2
                scope_w = (
                    draw_small_cd_icon(draw, scope_x, y0 + 47)
                    if scope == "disc"
                    else draw_small_note_icon(draw, scope_x, y0 + 47)
                )
                draw_cached_text(draw, scope_x + scope_w + 2, y0 + 46, count_label, self.font_10)

            title_speed = 20.0 if self.render_mode == "performance" else TITLE_SCROLL_SPEED
            artist_speed = 10.0 if self.render_mode == "performance" else ARTIST_SCROLL_SPEED
            if now < self.disc_welcome_until:
                welcome_elapsed = now - self.disc_welcome_start
                fast_scroll = welcome_elapsed + 1.2
                self._has_active_scroll = draw_scrolling_text(
                    draw,
                    album or artist or "Audio CD",
                    rx,
                    y0 + 10,
                    max_w,
                    self.font_15,
                    fast_scroll,
                    title_speed,
                ) or self._has_active_scroll
                if album and artist and artist != album:
                    self._has_active_scroll = draw_scrolling_text(
                        draw,
                        artist,
                        rx,
                        y0 + 32,
                        max_w,
                        self.font_13,
                        fast_scroll,
                        artist_speed,
                    ) or self._has_active_scroll
                return

            self._has_active_scroll = draw_scrolling_text(
                draw,
                title,
                rx,
                y0 + 10,
                max_w,
                self.font_16_bold,
                scroll_elapsed,
                title_speed,
            ) or self._has_active_scroll
            sub_text = f"! C2: {c2_errors}" if c2_errors > 0 else artist
            self._has_active_scroll = draw_scrolling_text(
                draw,
                sub_text,
                rx,
                y0 + 32,
                max_w,
                self.font_13,
                scroll_elapsed,
                artist_speed,
            ) or self._has_active_scroll
            return

        if now < self.disc_welcome_until:
            welcome_elapsed = now - self.disc_welcome_start
            # Start scrolling almost immediately so long album/artist names are readable within 4.5s
            fast_scroll = welcome_elapsed + 1.2
            self._has_active_scroll = draw_scrolling_text(
                draw,
                album or artist or "Audio CD",
                rx,
                y0 + 2,
                max_w,
                self.font_11_bold,
                fast_scroll,
                TITLE_SCROLL_SPEED,
            ) or self._has_active_scroll
            if album and artist and artist != album:
                self._has_active_scroll = draw_scrolling_text(
                    draw,
                    artist,
                    rx,
                    y0 + 17,
                    max_w,
                    self.font_10,
                    fast_scroll,
                    ARTIST_SCROLL_SPEED,
                ) or self._has_active_scroll
            if total:
                draw.text((rx, y0 + 31), format_track_count_cs(int(total)), font=self.font_10, fill="white")
            rem_ratio = max(0.0, min(1.0, (self.disc_welcome_until - now) / max(0.1, self.disc_welcome_sec)))
            bar_x0 = ox + 1
            bar_x1 = WIDTH - 2
            bar_y = y0 + 50
            draw.rectangle((bar_x0, bar_y, bar_x1, bar_y + 2), outline="white", fill="black")
            fill_x = bar_x0 + int(round((bar_x1 - bar_x0) * rem_ratio))
            if fill_x > bar_x0:
                draw.rectangle((bar_x0, bar_y, fill_x, bar_y + 2), fill="white")
            return

        # Right Row 1 (y0 + 1): state icon (or muted speaker) + track/total + elapsed (or PŘIPR.)
        buffering = bool(self.status_data.get("buffering", False))
        is_muted = bool(self.last_muted) or (self.last_volume == 0)
        if is_muted:
            icon_w = draw_speaker_icon(draw, rx, y0 + 1, True)
        else:
            icon_w = draw_state_icon(draw, mode, rx, y0 + 2)
        draw_cached_text(draw, rx + icon_w + 3, y0 + 1, track_label, self.font_10)
        if mode in ("stopped", "loaded"):
            top_right = "PŘIPR."
        elif self.time_display_mode == "remaining" and duration > 0:
            remaining = max(0.0, float(duration) - float(position))
            top_right = f"-{format_mmss(remaining)}"
        else:
            top_right = format_mmss(position)
        rw, _ = text_size(draw, top_right, self.font_10)
        draw_cached_text(draw, WIDTH - rw - 1, y0 + 1, top_right, self.font_10)

        # Right Row 2 (y0 + 13): Track title
        title_speed = 20.0 if self.render_mode == "performance" else TITLE_SCROLL_SPEED
        artist_speed = 10.0 if self.render_mode == "performance" else ARTIST_SCROLL_SPEED
        self._has_active_scroll = draw_scrolling_text(
            draw,
            title,
            rx,
            y0 + 13,
            max_w,
            self.font_11_bold,
            scroll_elapsed,
            title_speed,
        ) or self._has_active_scroll

        # Right Row 3 (y0 + 27): C2 warning or artist/album
        if c2_errors > 0:
            self._has_active_scroll = draw_scrolling_text(
                draw,
                f"! C2: {c2_errors}",
                rx,
                y0 + 27,
                max_w,
                self.font_10,
                scroll_elapsed,
                artist_speed,
            ) or self._has_active_scroll
        else:
            self._has_active_scroll = draw_scrolling_text(
                draw,
                artist,
                rx,
                y0 + 27,
                max_w,
                self.font_10,
                scroll_elapsed,
                artist_speed,
            ) or self._has_active_scroll

        # Right Row 4 (y0 + 38): Repeat indicator & total duration
        r_disc = normalize_repeat_mode(self.status_data.get("repeat_disc"))
        r_track = normalize_repeat_mode(self.status_data.get("repeat_track"))
        rep_info = format_repeat_indicator(r_disc, r_track)
        if rep_info is not None:
            scope, count_label, _ = rep_info
            rep_w = draw_repeat_icon(draw, rx, y0 + 39)
            scope_x = rx + rep_w + 2
            scope_w = (
                draw_small_cd_icon(draw, scope_x, y0 + 39)
                if scope == "disc"
                else draw_small_note_icon(draw, scope_x, y0 + 39)
            )
            draw_cached_text(draw, scope_x + scope_w + 2, y0 + 38, count_label, self.font_10)
        if mode not in ("stopped", "loaded") and duration > 0:
            dur_label = format_mmss(duration)
            dw, _ = text_size(draw, dur_label, self.font_10)
            draw_cached_text(draw, WIDTH - dw - 1, y0 + 38, dur_label, self.font_10)

        # Bottom progress bar (y0 + 50)
        bar_x0 = ox + 1
        bar_x1 = WIDTH - 2
        bar_y = y0 + 50
        draw.line((bar_x0, bar_y - 2, bar_x0, bar_y + 2), fill="white")
        draw.line((bar_x1, bar_y - 2, bar_x1, bar_y + 2), fill="white")
        for dx in range(bar_x0 + 2, bar_x1 - 1, 3):
            draw.point((dx, bar_y), fill="white")
        if buffering:
            span = max(8, (bar_x1 - bar_x0) // 5)
            pos_px = bar_x0 + int((now * 60) % max(1, (bar_x1 - bar_x0 - span)))
            draw.rectangle((pos_px, bar_y - 1, pos_px + span, bar_y + 1), fill="white")
        elif duration > 0:
            ratio = max(0.0, min(1.0, position / duration))
            fill_x = bar_x0 + int(round((bar_x1 - bar_x0) * ratio))
            if fill_x > bar_x0:
                draw.rectangle((bar_x0, bar_y - 1, fill_x, bar_y + 1), fill="white")

    def _target_frame_interval(self, now: float, mode: str) -> float:
        """Choose adaptive loop interval according to Quality/Performance mode."""
        is_perf = self.render_mode == "performance"
        if (
            now < self.skip_anim_until
            or now < self.volume_overlay_until
            or now < self.repeat_overlay_until
            or now < self.display_test_until
            or now < self.first_boot_greeting_until
            or mode == "vu"
            or (self.display_mode == "vu" and mode == "playing")
            or mode in ("inserting", "paused")
            or (not self.is_asleep and int(round(self._current_contrast)) != self._target_contrast)
        ):
            return 0.050 if is_perf else LOOP_SLEEP_SEC
        if (
            self._has_active_scroll
            or mode in ("loading", "connecting")
            or now < self.disc_welcome_until
            or bool(self.status_data.get("buffering", False))
        ):
            return 0.050 if is_perf else LOOP_SLEEP_SEC
        return 0.250 if is_perf else 0.200

    def run(self) -> int:
        signal.signal(signal.SIGTERM, self.request_shutdown)
        signal.signal(signal.SIGINT, self.request_shutdown)
        self._start_api_poller()

        if self.first_boot_message and not self.first_boot_marker_path.exists():
            now_ts = time.monotonic()
            self.first_boot_greeting_start = now_ts
            self.first_boot_greeting_until = now_ts + self.first_boot_duration_sec
            self._first_boot_preview_active = False
            try:
                self.first_boot_marker_path.write_text(
                    datetime.now().isoformat(timespec="seconds") + "\n",
                    encoding="utf-8",
                )
            except OSError:
                pass

        while not self.shutdown_requested:
            now = time.monotonic()
            self._poll_ipc_events()
            raw_state = str(self.status_data.get("state") or "idle").lower()
            has_error = bool(self.status_data.get("error") or self.status_data.get("error_message"))
            self.poll_physical_disc(now, raw_state, has_error)

            mode = self.resolve_screen_mode()
            if mode == "powering_off":
                break

            if now < self.demo_screen_until and self.demo_screen_mode:
                mode = self.demo_screen_mode
            else:
                self.update_idle_management(now, mode)
            self._step_contrast(now)
            self.render(now, mode)

            elapsed = time.monotonic() - now
            sleep_for = self._target_frame_interval(now, mode) - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)

        self.vu_reader.close()
        if self._ipc_sock is not None:
            try:
                self._ipc_sock.close()
            except OSError:
                pass
        if not self.simulate and canvas is not None:
            play_shutdown_animation(self.device, self.font_15)
        return 0


def main() -> int:
    daemon = OledDaemon()
    return daemon.run()


if __name__ == "__main__":
    sys.exit(main())
