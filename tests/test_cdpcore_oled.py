#!/usr/bin/env python3
"""Automated unit & integration tests for cdpcore-oled, ir_control, and web_ui."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.request
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ir_control  # noqa: E402
import web_ui  # noqa: E402


def load_cdpcore_oled_module():
    """Load cdpcore-oled.py (hyphenated filename) with mocked luma hardware."""
    spec = importlib.util.spec_from_file_location("cdpcore_oled", ROOT / "cdpcore-oled.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cdp = load_cdpcore_oled_module()


def make_daemon(tmpdir: Path, testcase: unittest.TestCase | None = None, **env_overrides: str):
    """Instantiate OledDaemon with mocked I2C/SH1106 hardware."""
    env_file = tmpdir / ".env"
    lines = [f"{k}={v}" for k, v in env_overrides.items()]
    if lines:
        env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    mock_bus = MagicMock()
    mock_serial = MagicMock()
    mock_serial._bus = mock_bus
    mock_device = MagicMock()

    env_vars = {"OLED_IPC_PORT": "0", "OLED_NIGHT_SCHEDULE_ENABLED": "0", **env_overrides}
    with (
        patch.object(cdp, "i2c", return_value=mock_serial),
        patch.object(cdp, "sh1106", return_value=mock_device),
        patch.object(cdp, "get_runtime_dir", return_value=tmpdir / ".runtime"),
        patch.dict(os.environ, env_vars, clear=False),
    ):
        daemon = cdp.OledDaemon()
        daemon.app_dir = tmpdir
        daemon.env_path = env_file
        daemon.cover_cache_dir = tmpdir / "cover_cache"
    if testcase is not None and daemon._ipc_sock is not None:
        testcase.addCleanup(daemon._ipc_sock.close)
    return daemon, mock_device, mock_bus


class TestHelpersAndImageProcessing(unittest.TestCase):
    def test_norm_text_strips_diacritics_and_punctuation(self) -> None:
        self.assertEqual(cdp._norm_text("Völkerball"), "volkerball")
        self.assertEqual(cdp._norm_text("[Rammstein]"), "rammstein")
        self.assertEqual(cdp._norm_text("That’s the Spirit!"), "that s the spirit")

    def test_format_mmss(self) -> None:
        self.assertEqual(cdp.format_mmss(0), "00:00")
        self.assertEqual(cdp.format_mmss(130), "02:10")
        self.assertEqual(cdp.format_mmss(-5), "00:00")
        self.assertEqual(cdp.format_mmss(None), "00:00")

    def test_process_cover_bytes_rejects_flat_and_accepts_artwork(self) -> None:
        # Flat black cover (like That's the Spirit) -> None
        flat = Image.new("RGB", (100, 100), (5, 5, 5))
        buf_flat = BytesIO()
        flat.save(buf_flat, format="PNG")
        self.assertIsNone(cdp.process_cover_bytes(buf_flat.getvalue()))

        # High-contrast checkerboard artwork -> valid 36x36 1-bit image
        art = Image.new("L", (100, 100), 0)
        draw = ImageDraw.Draw(art)
        draw.rectangle((10, 10, 89, 89), fill=240)
        draw.rectangle((30, 30, 69, 69), fill=0)
        buf_art = BytesIO()
        art.save(buf_art, format="PNG")
        mono = cdp.process_cover_bytes(buf_art.getvalue())
        self.assertIsNotNone(mono)
        self.assertEqual(mono.size, (36, 36))
        self.assertEqual(mono.mode, "1")


class TestDaemonStateAndDisplay(unittest.TestCase):
    def test_api_timeout_after_20s_and_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, _bus = make_daemon(Path(tmp), self)
            daemon.api_ok = False
            mode1 = daemon.resolve_screen_mode()
            self.assertEqual(mode1, "connecting")

            # Simulate 21 seconds elapsed
            daemon.connecting_since = time.monotonic() - 21.0
            self.assertEqual(daemon.resolve_screen_mode(), "api_timeout")

            # Recovery resets connecting_since
            daemon.api_ok = True
            daemon.status_data = {"state": "playing", "track_number": 1}
            self.assertEqual(daemon.resolve_screen_mode(), "playing")
            self.assertIsNone(daemon.connecting_since)

    def test_ir_power_standby_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, dev, _bus = make_daemon(Path(tmp), self)
            self.assertFalse(daemon.manual_display_off)

            daemon.handle_ir_action("power")
            self.assertTrue(daemon.manual_display_off)
            self.assertTrue(daemon.is_asleep)
            dev.clear.assert_called()
            dev.hide.assert_called()

            daemon.handle_ir_action("power")
            self.assertFalse(daemon.manual_display_off)
            self.assertFalse(daemon.is_asleep)
            dev.show.assert_called()

    def test_playback_night_dim_and_disable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, _bus = make_daemon(Path(tmp), self, OLED_CONTRAST="80", OLED_PLAYBACK_DIM_SEC="15")
            daemon.api_ok = True
            daemon.status_data = {"state": "playing", "track_number": 1}
            now = time.monotonic()
            daemon._last_playback_track = 1
            daemon.last_playback_activity = now - 20.0

            daemon.update_idle_management(now, "playing")
            self.assertEqual(daemon._target_contrast, 44)  # round(80 * 0.55)
            self.assertTrue(daemon.is_dimmed)

            # Disabling night dim via 0 restores full contrast
            daemon.apply_runtime_config({"OLED_PLAYBACK_DIM_SEC": "0"})
            daemon.update_idle_management(now, "playing")
            self.assertEqual(daemon._target_contrast, 80)
            self.assertFalse(daemon.is_dimmed)

    def test_dirty_page_batching_skips_unchanged_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, bus = make_daemon(Path(tmp), self)
            daemon.api_ok = True
            daemon.status_data = {"state": "tray_open"}
            now = time.monotonic()

            daemon.render(now, "tray_open")
            self.assertEqual(bus.i2c_rdwr.call_count, 1)

            # Identical frame should produce zero I2C calls
            daemon.render(now + 0.05, "tray_open")
            self.assertEqual(bus.i2c_rdwr.call_count, 1)

    def test_cover_cache_upload_and_lru_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, _bus = make_daemon(Path(tmp), self)
            daemon.status_data = {
                "disc_id": "TEST_DISC_123",
                "artist": "Test Artist",
                "album": "Test Album",
                "tracks_total": 10,
            }
            img = Image.new("RGB", (60, 60), (200, 200, 200))
            buf = BytesIO()
            img.save(buf, format="PNG")

            fname = daemon.upload_custom_cover(buf.getvalue())
            self.assertEqual(fname, "TEST_DISC_123.png")
            self.assertTrue((daemon.cover_cache_dir / "TEST_DISC_123.png").is_file())

            # Test LRU pruning
            for i in range(cdp.MAX_CACHED_COVERS + 5):
                p = daemon.cover_cache_dir / f"extra_{i}.png"
                p.write_bytes(b"x")
                os.utime(p, (1000 + i, 1000 + i))
            daemon._prune_cover_cache()
            remaining = list(daemon.cover_cache_dir.glob("*.png"))
            self.assertEqual(len(remaining), cdp.MAX_CACHED_COVERS)

    def test_ir_volume_and_skip_overlays(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, _bus = make_daemon(Path(tmp), self)
            daemon.last_volume = 40
            daemon.handle_ir_action("volume_up")
            self.assertEqual(daemon.last_volume, 45)
            self.assertGreater(daemon.volume_overlay_until, time.monotonic())

            daemon.handle_ir_action("next")
            self.assertEqual(daemon.skip_anim_dir, 1)
            self.assertGreater(daemon.skip_anim_until, time.monotonic())

    def test_idle_auto_sleep_and_wake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, dev, _bus = make_daemon(Path(tmp), self, OLED_IDLE_SLEEP_SEC="60")
            daemon.api_ok = True
            daemon.status_data = {"state": "idle"}
            now = time.monotonic()

            daemon.update_idle_management(now, "truly_empty")
            self.assertFalse(daemon.is_asleep)

            daemon.update_idle_management(now + 61.0, "truly_empty")
            self.assertTrue(daemon.is_asleep)
            dev.hide.assert_called()

            # Non-power IR action wakes auto-slept display
            daemon._apply_ir_visual("volume_up", volume=55)
            self.assertFalse(daemon.is_asleep)

            # Setting OLED_IDLE_SLEEP_SEC=0 disables auto-sleep
            daemon.apply_runtime_config({"OLED_IDLE_SLEEP_SEC": "0"})
            daemon.update_idle_management(now + 100.0, "truly_empty")
            daemon.update_idle_management(now + 1000.0, "truly_empty")
            self.assertFalse(daemon.is_asleep)

    def test_time_display_mode_toggle_and_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, bus = make_daemon(Path(tmp), self, OLED_TIME_MODE="elapsed")
            daemon.api_ok = True
            daemon.status_data = {
                "state": "playing",
                "track_number": 1,
                "tracks_total": 10,
                "track_title": "Test Song",
                "artist": "Test Artist",
                "elapsed": 70,
                "duration": 200,
            }
            self.assertEqual(daemon.time_display_mode, "elapsed")
            daemon.handle_ir_action("toggle_time")
            self.assertEqual(daemon.time_display_mode, "remaining")
            daemon.render(time.monotonic(), "playing")
            self.assertEqual(bus.i2c_rdwr.call_count, 1)

            daemon.apply_runtime_config({"OLED_TIME_MODE": "elapsed"})
            self.assertEqual(daemon.time_display_mode, "elapsed")

    def test_disc_welcome_card_triggers_and_resets_on_eject(self) -> None:
        self.assertEqual(cdp.format_track_count_cs(1), "1 skladba")
        self.assertEqual(cdp.format_track_count_cs(3), "3 skladby")
        self.assertEqual(cdp.format_track_count_cs(11), "11 skladeb")

        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, bus = make_daemon(Path(tmp), self)
            daemon.api_ok = True
            daemon.status_data = {
                "state": "playing",
                "disc_id": "DISC_ABC",
                "album": "Mutter",
                "artist": "Rammstein",
                "tracks_total": 11,
                "track_number": 1,
                "track_title": "Mein Herz brennt",
                "elapsed": 5,
                "duration": 280,
            }
            now = time.monotonic()
            daemon.render(now, "playing")
            self.assertGreater(daemon.disc_welcome_until, now)
            self.assertEqual(bus.i2c_rdwr.call_count, 1)

            # Ejecting/empty resets welcome memory so re-inserting triggers it again
            daemon.status_data = {"state": "idle"}
            daemon.render(now + 5.0, "truly_empty")
            self.assertIsNone(daemon._last_welcome_disc)

            # Setting OLED_DISC_WELCOME_SEC=0 disables welcome card
            daemon.apply_runtime_config({"OLED_DISC_WELCOME_SEC": "0"})
            daemon.status_data = {"state": "playing", "disc_id": "DISC_XYZ", "album": "Test", "tracks_total": 5}
            daemon.render(now + 6.0, "playing")
            self.assertEqual(daemon.disc_welcome_until, 0.0)

    def test_night_schedule_window_and_contrast(self) -> None:
        from datetime import datetime

        # Overnight wrap 22:00 -> 07:00
        self.assertTrue(cdp.is_in_night_window(datetime(2026, 1, 1, 23, 30), "22:00", "07:00"))
        self.assertTrue(cdp.is_in_night_window(datetime(2026, 1, 1, 6, 59), "22:00", "07:00"))
        self.assertFalse(cdp.is_in_night_window(datetime(2026, 1, 1, 12, 0), "22:00", "07:00"))
        # Same-day window 13:00 -> 15:00
        self.assertTrue(cdp.is_in_night_window(datetime(2026, 1, 1, 14, 0), "13:00", "15:00"))
        self.assertFalse(cdp.is_in_night_window(datetime(2026, 1, 1, 15, 0), "13:00", "15:00"))

        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, _bus = make_daemon(
                Path(tmp),
                self,
                OLED_CONTRAST="80",
                OLED_NIGHT_SCHEDULE_ENABLED="1",
                OLED_NIGHT_START="22:00",
                OLED_NIGHT_END="07:00",
                OLED_NIGHT_CONTRAST="12",
            )
            daemon.api_ok = True
            daemon.status_data = {"state": "playing", "track_number": 1}
            now = time.monotonic()
            with patch.object(cdp, "is_in_night_window", return_value=True):
                daemon.update_idle_management(now, "playing")
                self.assertEqual(daemon._target_contrast, 12)
            with patch.object(cdp, "is_in_night_window", return_value=False):
                daemon.update_idle_management(now + 6.0, "playing")
                self.assertEqual(daemon._target_contrast, 80)

    def test_drive_disconnected_detection_and_render(self) -> None:
        with patch.object(cdp, "fcntl", object()), patch("os.path.exists", return_value=False):
            self.assertEqual(cdp.check_physical_disc("/dev/sr0"), "disconnected")

        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, bus = make_daemon(Path(tmp), self)
            daemon.api_ok = True
            daemon.status_data = {"state": "idle"}
            daemon.physical_disc = "disconnected"
            mode = daemon.resolve_screen_mode()
            self.assertEqual(mode, "drive_disconnected")
            daemon.render(time.monotonic(), mode)
            self.assertEqual(bus.i2c_rdwr.call_count, 1)

    def test_disc_insertion_animation_on_tray_close_and_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, bus = make_daemon(Path(tmp), self)
            daemon.api_ok = True
            daemon.status_data = {"state": "idle"}
            daemon.physical_disc = "tray_open"
            now = time.monotonic()

            with patch.object(cdp, "check_physical_disc", return_value="empty"):
                daemon.poll_physical_disc(now + 5.0, "idle", False)
            self.assertEqual(daemon.resolve_screen_mode(), "inserting")
            daemon.render(now + 5.1, "inserting")
            self.assertEqual(bus.i2c_rdwr.call_count, 1)

            daemon.disc_inserting_until = 0.0
            daemon.physical_disc = "not_ready"
            self.assertEqual(daemon.resolve_screen_mode(), "loading")

            daemon.physical_disc = "audio"
            self.assertEqual(daemon.resolve_screen_mode(), "loading")

    def test_loading_flag_shows_loading_until_metadata_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, _bus = make_daemon(Path(tmp), self)
            daemon.api_ok = True
            daemon.physical_disc = "audio"

            # Backend reports state="loaded" with loading=True while reading TOC/metadata
            daemon.status_data = {"state": "loaded", "loading": True, "album": None, "artist": None}
            self.assertEqual(daemon.resolve_screen_mode(), "loading")

            # Once loading=False, active loaded screen takes over
            daemon.status_data = {"state": "loaded", "loading": False, "album": "Reverence", "artist": "Parkway Drive"}
            self.assertEqual(daemon.resolve_screen_mode(), "loaded")

            # Playing stays playing even if loading flag lingers
            daemon.status_data = {"state": "playing", "loading": True}
            self.assertEqual(daemon.resolve_screen_mode(), "playing")

            # Idle with loading=True and empty drive still shows loading, unless tray is open
            daemon.physical_disc = "empty"
            daemon.status_data = {"state": "idle", "loading": True}
            self.assertEqual(daemon.resolve_screen_mode(), "loading")
            daemon.physical_disc = "tray_open"
            self.assertEqual(daemon.resolve_screen_mode(), "tray_open")

    def test_adaptive_frame_interval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, _bus = make_daemon(Path(tmp), self)
            now = time.monotonic()
            daemon._has_active_scroll = False
            daemon.disc_welcome_until = 0.0
            self.assertEqual(daemon._target_frame_interval(now, "playing"), 0.200)
            daemon._has_active_scroll = True
            self.assertEqual(daemon._target_frame_interval(now, "playing"), cdp.LOOP_SLEEP_SEC)
            daemon.apply_runtime_config({"OLED_RENDER_MODE": "performance"})
            self.assertEqual(daemon._target_frame_interval(now, "playing"), 0.050)
            self.assertEqual(daemon._target_frame_interval(now, "paused"), 0.050)
            daemon.skip_anim_until = now + 0.5
            self.assertEqual(daemon._target_frame_interval(now, "playing"), 0.050)

    def test_display_test_mode_renders_pattern(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _dev, bus = make_daemon(Path(tmp), self)
            daemon.display_test_until = time.monotonic() + 3.0
            daemon.render(time.monotonic(), "truly_empty")
            self.assertEqual(bus.i2c_rdwr.call_count, 1)

            daemon.display_test_until = 0.0
            daemon.demo_screen_until = time.monotonic() + 4.0
            daemon.render(time.monotonic(), "playing")
            daemon.render(time.monotonic(), "error")
            self.assertGreaterEqual(bus.i2c_rdwr.call_count, 3)


class TestIrControlAndWebUi(unittest.TestCase):
    def test_keymap_persistence_and_debounce(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            km_path = Path(tmp) / "ir_keymap.json"
            ir_control.save_ir_keymap(km_path, {"0x461": "volume_up", "KEY_NEXTSONG": "next"})
            loaded = ir_control.load_ir_keymap(km_path)
            self.assertEqual(loaded, {"0x461": "volume_up", "KEY_NEXTSONG": "next"})

            actions: list[str] = []
            ctrl = ir_control.IrController(on_action=actions.append, keymap=loaded)
            ctrl._dispatch_code("", "0x461", 1)
            ctrl._dispatch_code("", "0x461", 1)  # debounced (<0.08s)
            ctrl._dispatch_code("KEY_NEXTSONG", "", 0)  # release ignored
            ctrl._dispatch_code("KEY_NEXTSONG", "", 1)
            self.assertEqual(actions, ["volume_up", "next"])

    def test_web_ui_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env_path = tmp_path / ".env"
            km_path = tmp_path / "ir_keymap.json"
            srv = web_ui.WebConfigServer(
                port=0,
                env_path=env_path,
                keymap_path=km_path,
                get_last_ir=lambda: {"scancode": "0x461", "timestamp": 123.0},
                on_config_saved=lambda _cfg: None,
                on_keymap_saved=lambda _km: None,
                get_status=lambda: {"api_ok": True, "state": "playing", "cache_count": 2},
                on_clear_cache=lambda: 2,
                on_upload_cover=lambda raw: f"uploaded_{len(raw)}.png",
                on_delete_current_cover=lambda: True,
                get_preview_png=lambda: b"\x89PNG\r\n\x1a\nTEST",
            )
            # Bind ephemeral port by passing port=0 directly to ThreadingHTTPServer
            srv.port = 18099
            srv.start()
            try:
                with urllib.request.urlopen("http://127.0.0.1:18099/api/status", timeout=2) as resp:
                    st = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(st["state"], "playing")
                    self.assertEqual(st["cache_count"], 2)

                with urllib.request.urlopen("http://127.0.0.1:18099/api/diagnostics", timeout=2) as resp:
                    diag = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("services", diag)
                    self.assertIn("i2c", diag)
                    self.assertIn("cd_drive", diag)

                with urllib.request.urlopen(
                    "http://127.0.0.1:18099/api/service/logs?service=cdpcore-oled.service",
                    timeout=2,
                ) as resp:
                    logs_out = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(logs_out["service"], "cdpcore-oled.service")
                    self.assertIn("logs", logs_out)

                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(
                        "http://127.0.0.1:18099/api/service/logs?service=ssh.service",
                        timeout=2,
                    )
                self.assertEqual(ctx.exception.code, 400)

                bad_ctl = urllib.request.Request(
                    "http://127.0.0.1:18099/api/service/control",
                    data=json.dumps({"service": "ssh.service", "action": "stop"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx2:
                    urllib.request.urlopen(bad_ctl, timeout=2)
                self.assertEqual(ctx2.exception.code, 400)

                with urllib.request.urlopen("http://127.0.0.1:18099/api/preview.png?t=1", timeout=2) as resp:
                    self.assertEqual(resp.headers.get("Content-Type"), "image/png")
                    self.assertTrue(resp.read().startswith(b"\x89PNG"))

                req = urllib.request.Request(
                    "http://127.0.0.1:18099/api/ir/keymap",
                    data=json.dumps({"0x461": "volume_up"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=2) as resp:
                    out = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(out["ok"])
                self.assertEqual(ir_control.load_ir_keymap(km_path), {"0x461": "volume_up"})

                with urllib.request.urlopen("http://127.0.0.1:18099/api/backup", timeout=2) as resp:
                    self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
                    backup = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(backup["ir_keymap"], {"0x461": "volume_up"})

                restore_req = urllib.request.Request(
                    "http://127.0.0.1:18099/api/backup",
                    data=json.dumps({
                        "config": {"OLED_CONTRAST": "95"},
                        "ir_keymap": {"KEY_PLAYPAUSE": "play_pause"},
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(restore_req, timeout=2) as resp:
                    restored = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(restored["ok"])
                self.assertEqual(web_ui.read_env_dict(env_path)["OLED_CONTRAST"], "95")
                self.assertEqual(ir_control.load_ir_keymap(km_path), {"KEY_PLAYPAUSE": "play_pause"})

                bad_cover_url = urllib.request.Request(
                    "http://127.0.0.1:18099/api/cache/upload",
                    data=json.dumps({"image_url": "file:///etc/passwd"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx3:
                    urllib.request.urlopen(bad_cover_url, timeout=2)
                self.assertEqual(ctx3.exception.code, 400)

                real_urlopen = urllib.request.urlopen

                def fake_urlopen(req_or_url, *args, **kwargs):
                    target = getattr(req_or_url, "full_url", req_or_url)
                    if str(target).startswith("https://example.com/"):
                        fake_resp = MagicMock()
                        fake_resp.__enter__.return_value = fake_resp
                        fake_resp.read.return_value = b"FAKE_IMG"
                        return fake_resp
                    return real_urlopen(req_or_url, *args, **kwargs)

                with patch.object(web_ui.urllib.request, "urlopen", side_effect=fake_urlopen):
                    good_cover_url = urllib.request.Request(
                        "http://127.0.0.1:18099/api/cache/upload",
                        data=json.dumps({"image_url": "https://example.com/cover.png"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(good_cover_url, timeout=2) as resp:
                        up_out = json.loads(resp.read().decode("utf-8"))
                        self.assertTrue(up_out["ok"])
                        self.assertIn("uploaded_8.png", up_out["message"])

                del_req = urllib.request.Request(
                    "http://127.0.0.1:18099/api/cache/delete_current",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(del_req, timeout=2) as resp:
                    del_out = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(del_out["ok"])

                with urllib.request.urlopen("http://127.0.0.1:18099/api/git/branches", timeout=2) as resp:
                    br_out = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("main", br_out["branches"])

                web_ui.write_env_dict(env_path, {"DISCOGS_TOKEN": "secret_tok"})
                with urllib.request.urlopen("http://127.0.0.1:18099/api/diagnostics/report", timeout=2) as resp:
                    self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
                    report_txt = resp.read().decode("utf-8")
                    self.assertIn("DISCOGS_TOKEN=***", report_txt)
                    self.assertNotIn("secret_tok", report_txt)

                test_disp_req = urllib.request.Request(
                    "http://127.0.0.1:18099/api/display/test",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(test_disp_req, timeout=2) as resp:
                    self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

                bad_disp_req = urllib.request.Request(
                    "http://127.0.0.1:18099/api/display/test",
                    data=json.dumps({"screen": "invalid_screen"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx4:
                    urllib.request.urlopen(bad_disp_req, timeout=2)
                self.assertEqual(ctx4.exception.code, 400)
            finally:
                srv.stop()


if __name__ == "__main__":
    unittest.main()
