"""Phase 2 verification suite: dHash clock-masked dedup, toggleable guardrails, input heatmaps & telemetry."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

V11_DIR = Path(__file__).resolve().parent.parent
if str(V11_DIR) not in sys.path:
    sys.path.insert(0, str(V11_DIR))

from core.config import ConfigManager
from core.event_bus import EventBus
from services.capture import VisualCaptureService
from services.storage import StorageService
from services.telemetry import TelemetryService, sanitize_url


def _make_desktop_frame(bg=(24, 34, 48), bar_color=(0, 120, 212), clock_text="12:00") -> Image.Image:
    img = Image.new("RGB", (1280, 720), color=bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([(40, 40), (620, 620)], fill=bar_color)
    draw.rectangle([(660, 80), (1220, 500)], fill=(235, 235, 240))
    # Bottom-right taskbar clock area (masked by compute_frame_signature)
    draw.rectangle([(1180, 685), (1278, 718)], fill=(15, 15, 20))
    draw.text((1192, 695), clock_text, fill=(255, 255, 255))
    return img


class TestPhase2TelemetryCapture(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp_dir.name)
        self.cfg_path = self.base / "config.json"
        self.config = ConfigManager(config_path=self.cfg_path)
        self.config.update(
            {
                "node": {"base_folder": str(self.base / "data"), "node_id": "test-node-p2"},
                "guardrails": {
                    "privacy_exclusions_enabled": False,
                    "fullscreen_game_throttle_enabled": False,
                },
                "capture": {
                    "dedup_enabled": True,
                    "dedup_threshold_pct": 0.8,
                },
            }
        )
        self.bus = EventBus()
        self.storage = StorageService(self.config, bus=self.bus)
        self.telemetry = TelemetryService(self.config, self.storage, bus=self.bus)
        self.capture = VisualCaptureService(
            self.config, self.storage, bus=self.bus, telemetry=self.telemetry
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_clock_masked_dhash_deduplication(self):
        """Identical screen with only taskbar clock change must deduplicate & extend end_ts."""
        win = {"hwnd": 101, "process_name": "Code.exe", "title": "main.py"}
        img_a = _make_desktop_frame(clock_text="12:00")
        img_b = _make_desktop_frame(clock_text="12:01")
        img_c = _make_desktop_frame(bg=(180, 40, 40), bar_color=(20, 200, 120), clock_text="12:02")

        t0 = time.time() - 30
        r1 = self.capture.process_captured_image(img_a, 1, win, ts=t0)
        self.assertEqual(r1["status"], "stored")

        r2 = self.capture.process_captured_image(img_b, 1, win, ts=t0 + 10)
        self.assertEqual(r2["status"], "deduplicated")
        self.assertEqual(r2["frame_id"], r1["frame_id"])

        r3 = self.capture.process_captured_image(img_c, 1, win, ts=t0 + 20)
        self.assertEqual(r3["status"], "stored")
        self.assertNotEqual(r3["frame_id"], r1["frame_id"])

        logs = self.storage.get_frames(limit=10)
        self.assertEqual(logs["total"], 2)
        first_saved = [x for x in logs["logs"] if x["id"] == r1["frame_id"]][0]
        self.assertEqual(first_saved["repeat_count"], 2)
        self.assertAlmostEqual(first_saved["end_ts"], t0 + 10, delta=0.5)
        self.assertEqual(self.capture.dedup_saved_count, 1)

    def test_toggleable_privacy_guardrails(self):
        """Guardrails must allow everything when OFF (default) and skip cleanly when toggled ON."""
        bw_win = {"hwnd": 202, "process_name": "Bitwarden.exe", "title": "Bitwarden Vault"}
        img = _make_desktop_frame(bg=(40, 40, 120))
        now = time.time()

        # Default OFF -> captures & logs keys
        self.telemetry.tick_session_once(win_override=bw_win, idle_override=0.0, locked_override=False, now_ts=now)
        res_off = self.capture.process_captured_image(img, 1, bw_win, ts=now)
        self.assertEqual(res_off["status"], "stored")
        self.telemetry.record_key_press("a", ts=now + 0.1)
        self.assertEqual(self.telemetry.flush_input_buffers_sync()["key_segments"], 1)

        # Toggle ON with metadata_only + custom regex
        self.config.update(
            {
                "guardrails": {
                    "privacy_exclusions_enabled": True,
                    "exclusion_action": "metadata_only",
                    "custom_exclusion_regexes": [r"SecretBank"],
                }
            }
        )
        t_on = self.telemetry.tick_session_once(win_override=bw_win, idle_override=0.0, locked_override=False, now_ts=now + 5)
        self.assertTrue(t_on["excluded"])
        res_on = self.capture.process_captured_image(img, 1, bw_win, force_save=False, ts=now + 5)
        self.assertEqual(res_on["status"], "skipped_guardrail")

        # Keys suppressed during excluded window
        self.telemetry.record_key_press("z", ts=now + 5.1)
        self.assertEqual(self.telemetry.flush_input_buffers_sync()["key_segments"], 0)

        # Custom regex match
        bank_win = {"hwnd": 203, "process_name": "chrome.exe", "title": "SecretBank Transfer"}
        res_bank = self.capture.process_captured_image(img, 1, bank_win, ts=now + 6)
        self.assertEqual(res_bank["status"], "skipped_guardrail")

        # Toggle back OFF -> resumes capturing
        self.config.set("guardrails.privacy_exclusions_enabled", False)
        img2 = _make_desktop_frame(bg=(10, 140, 80), bar_color=(220, 180, 20))
        res_back = self.capture.process_captured_image(img2, 1, bank_win, ts=now + 10)
        self.assertEqual(res_back["status"], "stored")

    def test_keyboard_mouse_telemetry_heatmaps_and_dvr_overlay(self):
        """Verify key normalization/backspace search, mouse trails, clicks, scrolls, heatmaps & buckets."""
        now = time.time() - 5
        self.telemetry.tick_session_once(
            win_override={"hwnd": 301, "process_name": "Code.exe", "title": "deploy.py"},
            idle_override=0.0,
            locked_override=False,
            now_ts=now,
        )

        # Type "deplox<BS>y ok" + Ctrl modifier
        seq = ["d", "e", "p", "l", "o", "x", "Key.backspace", "y", "Key.space", "o", "k", "Key.ctrl_l"]
        for i, k in enumerate(seq):
            self.telemetry.record_key_press(k, ts=now + 0.05 * i)

        # Mouse movement path, click & scroll
        self.telemetry.record_mouse_move(100, 100, ts=now + 0.1)
        self.telemetry.record_mouse_move(250, 180, ts=now + 0.2)
        self.telemetry.record_mouse_move(400, 220, ts=now + 0.3)
        self.telemetry.record_mouse_click(400, 220, button="left", pressed=True, ts=now + 0.35)
        self.telemetry.record_mouse_scroll(400, 220, 0, -3, ts=now + 0.4)

        flushed = self.telemetry.flush_input_buffers_sync()
        self.assertEqual(flushed["key_segments"], 1)
        self.assertEqual(flushed["move_batches"], 1)
        self.assertEqual(flushed["clicks"], 1)
        self.assertEqual(flushed["scrolls"], 1)

        # Backspace typo collapsed so "deploy" matches keystrokes_fts!
        ks = self.storage.search_keystrokes("deploy")
        self.assertEqual(ks["total"], 1)
        self.assertIn("deploy ok", ks["results"][0]["text_content"])

        kb_map = self.storage.get_keyboard_heatmap()
        self.assertEqual(kb_map["key_counts"].get("Backspace"), 1)
        self.assertEqual(kb_map["key_counts"].get("Ctrl"), 1)
        self.assertEqual(kb_map["key_counts"].get("Space"), 1)

        m_map = self.storage.get_mouse_heatmap()
        self.assertEqual(m_map["total_clicks"], 1)
        self.assertEqual(m_map["total_moves"], 3)
        self.assertEqual(m_map["total_scrolls"], 1)
        self.assertEqual(m_map["buttons"].get("left"), 1)

        overlay = self.storage.get_dvr_input_overlay(now - 1, now + 10)
        self.assertEqual(len(overlay["mouse_trail"]), 3)
        self.assertEqual(len(overlay["clicks"]), 1)
        self.assertEqual(len(overlay["keystrokes"]), 1)

        buckets = self.storage.get_activity_buckets(now - 120, now + 120)
        self.assertGreaterEqual(len(buckets), 1)
        self.assertGreater(sum(b["mouse_distance_px"] for b in buckets), 0.0)

    def test_sessions_afk_url_sanitizer_and_system_vitals(self):
        """Verify session state transitions, AFK handling, URL secret redaction & live system vitals."""
        self.config.set("telemetry.sanitize_urls", True)
        self.assertEqual(
            sanitize_url("https://example.com/auth?token=abc123&page=home"),
            "https://example.com/auth?token=[REDACTED]&page=home",
        )

        t0 = time.time() - 60
        s1 = self.telemetry.tick_session_once(
            win_override={"hwnd": 1, "process_name": "Code.exe", "title": "app.py"},
            idle_override=0.0,
            locked_override=False,
            now_ts=t0,
        )
        self.assertTrue(s1["changed"])
        s2 = self.telemetry.tick_session_once(
            win_override={
                "hwnd": 2,
                "process_name": "chrome.exe",
                "title": "Dashboard",
                "url": "https://site.test/login?token=secret99&tab=1",
            },
            idle_override=0.0,
            locked_override=False,
            now_ts=t0 + 10,
        )
        self.assertTrue(s2["changed"])
        self.assertEqual(s2["url"], "https://site.test/login?token=[REDACTED]&tab=1")

        s3 = self.telemetry.tick_session_once(
            win_override={"hwnd": 2, "process_name": "chrome.exe", "title": "Dashboard"},
            idle_override=300.0,
            locked_override=False,
            now_ts=t0 + 20,
        )
        self.assertTrue(s3["is_afk"])
        self.assertTrue(s3["changed"])

        timeline = self.storage.get_timeline(hours=1)
        self.assertEqual(len(timeline), 3)
        self.assertTrue(timeline[0]["is_afk"])

        metrics = self.telemetry.collect_system_vitals_once()
        self.assertIn("cpu_pct", metrics)
        self.assertGreater(metrics["ram_pct"], 0.0)
        recent = self.storage.get_recent_system_metrics(limit=5)
        self.assertEqual(len(recent), 1)


if __name__ == "__main__":
    unittest.main()
