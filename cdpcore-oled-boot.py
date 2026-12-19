#!/usr/bin/env python3
"""Boot splash screen for CDPcore SH1106 128x64 I2C OLED display."""

import os
import sys
import time
from pathlib import Path

from PIL import ImageFont
from luma.core.interface.serial import i2c
from luma.core.render import canvas
from luma.oled.device import sh1106

FONT_DIR = "/usr/share/fonts/truetype/dejavu"
FPS = 25
FRAME_INTERVAL = 1.0 / FPS

FADE_IN_SEC = 0.6
HOLD_SEC = 0.8
FADE_OUT_SEC = 0.4
MAX_CONTRAST = 140
DEFAULT_CONTRAST = 70


def load_env_file(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ if not already set."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def parse_i2c_address(raw: str) -> int:
    """Parse hex or decimal I2C address string."""
    raw = raw.strip()
    return int(raw, 16) if raw.lower().startswith("0x") else int(raw)


def load_font(filename: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load DejaVu TrueType font with fallback to default bitmap font."""
    path = os.path.join(FONT_DIR, filename)
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def draw_splash(device: sh1106, font: ImageFont.ImageFont, text: str) -> None:
    """Render rounded frame (8, 9, 120, 55) with centered text."""
    with canvas(device) as draw:
        draw.rounded_rectangle((8, 9, 120, 55), radius=6, outline="white", fill="black")
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        cx = (8 + 120) // 2
        cy = (9 + 55) // 2
        tx = cx - tw // 2 - bbox[0]
        ty = cy - th // 2 - bbox[1]
        draw.text((tx, ty), text, font=font, fill="white")


def animate_contrast(device: sh1106, start: int, end: int, duration: float) -> None:
    """Smoothly interpolate display contrast at 25 FPS."""
    steps = max(1, int(round(duration * FPS)))
    for i in range(steps + 1):
        t0 = time.monotonic()
        ratio = i / steps
        level = int(round(start + (end - start) * ratio))
        device.contrast(max(0, min(255, level)))
        elapsed = time.monotonic() - t0
        remaining = FRAME_INTERVAL - elapsed
        if remaining > 0:
            time.sleep(remaining)


def main() -> int:
    load_env_file(Path(__file__).resolve().parent / ".env")

    i2c_port = int(os.environ.get("OLED_I2C_PORT", "1"))
    i2c_addr = parse_i2c_address(os.environ.get("OLED_I2C_ADDRESS", "0x3C"))
    default_contrast = max(
        1,
        min(255, int(os.environ.get("OLED_CONTRAST", str(DEFAULT_CONTRAST)))),
    )

    serial = i2c(port=i2c_port, address=i2c_addr)
    device = sh1106(serial, width=128, height=64)
    font_welcome = load_font("DejaVuSans-Bold.ttf", 22)
    font_booting = load_font("DejaVuSans-Bold.ttf", 16)

    device.contrast(0)
    device.show()
    draw_splash(device, font_welcome, "Vítejte")

    animate_contrast(device, 0, MAX_CONTRAST, FADE_IN_SEC)
    time.sleep(HOLD_SEC)
    animate_contrast(device, MAX_CONTRAST, 0, FADE_OUT_SEC)

    draw_splash(device, font_booting, "Nabíhám...")
    animate_contrast(device, 0, default_contrast, 0.3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
