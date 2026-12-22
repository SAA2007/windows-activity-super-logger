"""Phase 1 verification suite: core security, SL11 crypto, FTS5 WebP storage, quota & WinRT OCR."""

from __future__ import annotations

import base64
import io
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

from Crypto.Cipher import AES
from Crypto.Random import get_random_bytes
from Crypto.Util.Padding import pad
from PIL import Image, ImageDraw, ImageFont

V11_DIR = Path(__file__).resolve().parent.parent
if str(V11_DIR) not in sys.path:
    sys.path.insert(0, str(V11_DIR))

from core.config import ConfigManager
from core.crypto import SL10_MAGIC, EncryptionManager
from core.event_bus import EventBus
from core.paths import safe_resolve_under
from core.security import (
    CommandVerifier,
    LoginRateLimiter,
    compute_totp,
    create_join_token,
    generate_ed25519_keypair,
    generate_totp_secret,
    hash_password,
    issue_session_token,
    issue_step_up_token,
    parse_join_token,
    sign_owner_command,
    verify_password,
    verify_token,
    verify_totp,
)
from services.ocr import OCRService
from services.quota import QuotaService
from services.storage import StorageService


def _make_sample_image(width: int = 640, height: int = 360, color=(20, 60, 140), text: str = "") -> Image.Image:
    img = Image.new("RGB", (width, height), color=color)
    draw = ImageDraw.Draw(img)
    # Add visual texture only when not rendering crisp OCR text
    if not text:
        for y in range(0, height, 12):
            draw.line([(0, y), (width, y)], fill=(min(255, color[0] + 40), min(255, color[1] + 20), color[2]))
    else:
        try:
            font = ImageFont.truetype("arial.ttf", 36)
        except Exception:
            font = ImageFont.load_default()
        draw.text((40, 80), text, fill=(0, 0, 0), font=font)
    return img


class TestPhase1Foundation(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp_dir.name)
        self.cfg_path = self.base / "config.json"
        self.data_dir = self.base / "data"
        self.config = ConfigManager(config_path=self.cfg_path)
        self.config.update(
            {
                "node": {"base_folder": str(self.data_dir), "node_id": "node-ksa-01"},
                "encryption": {"enabled": False, "password": "", "salt": ""},
            }
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_paths_traversal_and_config_masking_and_recovery(self):
        """Verify safe_resolve_under blocks escapes, secrets are masked, and corrupt JSON recovers."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        valid = safe_resolve_under(self.data_dir, "frames/2026-12-22/19/shot.webp")
        self.assertIsNotNone(valid)
        self.assertIsNone(safe_resolve_under(self.data_dir, "../../Windows/win.ini"))
        self.assertIsNone(safe_resolve_under(self.data_dir, r"C:\Windows\System32\cmd.exe"))

        self.config.update(
            {
                "auth": {
                    "password_hash": "super_secret_hash",
                    "owner_private_key_b64": "super_secret_priv",
                    "totp_secret": "JBSWY3DPEHPK3PXP",
                }
            }
        )
        masked = self.config.to_dict(mask_secrets=True)
        self.assertEqual(masked["auth"]["password_hash"], "********")
        self.assertEqual(masked["auth"]["owner_private_key_b64"], "********")
        self.assertEqual(masked["auth"]["totp_secret"], "********")
        self.assertTrue(masked["secret_flags"]["has_owner_private_key"])
        self.assertTrue(masked["secret_flags"]["has_totp"])

        # Updating with masked placeholder must NOT overwrite actual secret
        self.config.update({"auth": {"password_hash": "********"}})
        self.assertEqual(self.config.get("auth.password_hash"), "super_secret_hash")

        # Corrupt JSON recovery
        bad_cfg = self.base / "bad.json"
        bad_cfg.write_text("{not valid json", encoding="utf-8")
        recovered = ConfigManager(config_path=bad_cfg)
        self.assertEqual(recovered.get("network.listen_port"), 8110)
        backups = list(self.base.glob("bad.corrupt.*.json"))
        self.assertEqual(len(backups), 1)

    def test_sl11_aes_gcm_rotation_and_sl10_fallback(self):
        """Verify SL11 AES-256-GCM AAD integrity, key rotation, SL10 CBC fallback & blind tokens."""
        self.config.set("encryption.enabled", True)
        crypto = EncryptionManager(self.config)
        kid1 = crypto.active_key_id
        aad = b"frame:12345.000:1"
        payload = b"sensitive screenshot bytes"
        ct1 = crypto.encrypt_bytes(payload, aad=aad)
        self.assertTrue(ct1.startswith(b"SL11"))
        self.assertEqual(crypto.decrypt_bytes(ct1, aad=aad), payload)

        # Wrong AAD must fail GCM authentication
        with self.assertRaises(Exception):
            crypto.decrypt_bytes(ct1, aad=b"frame:99999.000:1")

        # Rotate password -> new active_key_id, old ct1 STILL decrypts via key_ring!
        kid2 = crypto.rotate_password("NewStrongPassphrase#2026")
        self.assertNotEqual(kid1, kid2)
        self.assertEqual(crypto.decrypt_bytes(ct1, aad=aad), payload)

        ct2 = crypto.encrypt_bytes(b"post-rotation bytes", aad=aad)
        self.assertEqual(crypto.decrypt_bytes(ct2, aad=aad), b"post-rotation bytes")

        # Simulate legacy v10 SL10 CBC payload using old key stored in ring
        old_key = crypto._key_ring[kid1]
        iv = get_random_bytes(16)
        legacy_ct = SL10_MAGIC + iv + AES.new(old_key, AES.MODE_CBC, iv).encrypt(pad(b"legacy v10 data", 16))
        self.assertEqual(crypto.decrypt_bytes(legacy_ct), b"legacy v10 data")

        # Blind index determinism
        b1 = crypto.blind_index_tokens("Invoice #4829 Chrome")
        b2 = crypto.blind_index_tokens("invoice 4829")
        self.assertTrue(set(b2.split()).issubset(set(b1.split())))

    def test_asymmetric_ed25519_auth_totp_and_join_tokens(self):
        """Verify Ed25519 command signing, tamper/node/replay/skew rejection, PBKDF2, TOTP & join tokens."""
        priv_b64, pub_b64 = generate_ed25519_keypair()
        verifier = CommandVerifier(pub_b64, max_skew_sec=90)
        body = b'{"cmd":"whoami"}'
        env = sign_owner_command(priv_b64, "node-ksa-01", "remote_shell", body=body)

        ok, msg = verifier.verify(env, "node-ksa-01", body=body)
        self.assertTrue(ok, msg)

        # Replay rejected
        ok_replay, _ = verifier.verify(env, "node-ksa-01", body=body)
        self.assertFalse(ok_replay)

        # Body tamper rejected
        env2 = sign_owner_command(priv_b64, "node-ksa-01", "remote_shell", body=body)
        ok_tamper, _ = verifier.verify(env2, "node-ksa-01", body=b'{"cmd":"evil"}')
        self.assertFalse(ok_tamper)

        # Wrong node rejected
        env3 = sign_owner_command(priv_b64, "node-other-99", "remote_shell", body=body)
        ok_node, _ = verifier.verify(env3, "node-ksa-01", body=body)
        self.assertFalse(ok_node)

        # Expired timestamp rejected
        env4 = sign_owner_command(priv_b64, "node-ksa-01", "remote_shell", body=body, ts=time.time() - 500)
        ok_exp, _ = verifier.verify(env4, "node-ksa-01", body=body)
        self.assertFalse(ok_exp)

        # PBKDF2 password hashing
        pw_hash, pw_salt = hash_password("MasterPass!42")
        self.assertTrue(verify_password("MasterPass!42", pw_hash, pw_salt))
        self.assertFalse(verify_password("WrongPass", pw_hash, pw_salt))

        # RFC 6238 TOTP
        secret = generate_totp_secret()
        now = time.time()
        code = compute_totp(secret, for_time=now)
        self.assertTrue(verify_totp(secret, code, for_time=now))
        self.assertFalse(verify_totp(secret, "000000" if code != "000000" else "999999", for_time=now))

        # Session & Step-Up token scopes
        s_secret = "unit-test-session-secret"
        sess = issue_session_token(s_secret)
        step = issue_step_up_token(s_secret)
        self.assertTrue(verify_token(s_secret, sess, required_scope="session")[0])
        self.assertFalse(verify_token(s_secret, sess, required_scope="step_up")[0])
        self.assertTrue(verify_token(s_secret, step, required_scope="step_up")[0])

        # Rate limiter
        rl = LoginRateLimiter(max_attempts=3, window_sec=60)
        for _ in range(3):
            self.assertTrue(rl.allow("1.2.3.4"))
            rl.record_failure("1.2.3.4")
        self.assertFalse(rl.allow("1.2.3.4"))
        rl.reset("1.2.3.4")
        self.assertTrue(rl.allow("1.2.3.4"))

        # Enrollment join token
        jt = create_join_token("wss://hub.example.com/api/v11/fleet/agent-ws", "tok_abc", pub_b64)
        parsed = parse_join_token(jt)
        self.assertEqual(parsed["hub_wss_url"], "wss://hub.example.com/api/v11/fleet/agent-ws")
        self.assertEqual(parsed["enrollment_token"], "tok_abc")
        self.assertEqual(parsed["owner_public_key_b64"], pub_b64)

    def test_storage_fts5_webp_encrypted_redaction_and_mp4(self):
        """Verify WebP+thumbs, FTS5 plain & encrypted search, safe query parsing, redaction & streaming MP4."""
        storage = StorageService(self.config)
        now = time.time()

        # 1. Plaintext frame with WebP + 320px thumb
        img1 = _make_sample_image(800, 450, (30, 90, 180))
        fid1 = storage.save_frame(
            image=img1,
            timestamp=now - 60,
            window_title=r"C:\Users\main.py - Visual Studio Code",
            process_name="Code.exe",
            url="https://docs.python.org/3/",
            ocr_text="invoice alpha secretword 7788",
            ocr_status=1,
        )
        self.assertIsNotNone(fid1)
        storage.update_ocr_result(
            fid1,
            "invoice alpha secretword 7788",
            [["invoice", 0.1, 0.1, 0.1, 0.05], ["secretword", 0.5, 0.5, 0.2, 0.1]],
            engine="winrt",
        )
        storage.extend_frame_duration(fid1, now - 40, add_repeats=2)

        raw_full, mime_full = storage.get_frame_image_bytes(fid1, thumb=False)
        raw_thumb, mime_thumb = storage.get_frame_image_bytes(fid1, thumb=True)
        self.assertEqual(mime_full, "image/webp")
        self.assertEqual(mime_thumb, "image/webp")
        self.assertLess(len(raw_thumb), len(raw_full))

        # Punctuation-safe FTS5 query
        res_path = storage.search_frames(r"C:\Users\main.py")
        self.assertEqual(res_path["total"], 1)
        self.assertEqual(res_path["results"][0]["id"], fid1)
        self.assertEqual(res_path["results"][0]["repeat_count"], 3)

        # Region redaction removes overlapping OCR box & FTS match
        self.assertTrue(storage.redact_frame_region(fid1, 0.45, 0.45, 0.3, 0.2))
        self.assertEqual(storage.search_frames("secretword")["total"], 0)
        self.assertEqual(storage.search_frames("invoice")["total"], 1)

        # Keystrokes FTS5
        storage.insert_keystroke_segment(
            now - 50, now - 45, "Code.exe", "main.py", "git status deployment check", {"g": 2, "t": 3}
        )
        self.assertEqual(storage.search_keystrokes("deployment")["total"], 1)

        # 2. Switch to SL11 encrypted mode and test blind-index FTS5 search
        self.config.set("encryption.enabled", True)
        storage.crypto.refresh_key()
        fid2 = storage.save_frame(
            image=_make_sample_image(800, 450, (180, 40, 60)),
            timestamp=now - 10,
            window_title="Encrypted Vault Tab",
            process_name="chrome.exe",
            ocr_text="confidential blueprint omega99",
            ocr_status=1,
        )
        self.assertEqual(storage.search_frames("omega99")["total"], 1)
        self.assertEqual(storage.search_frames("omega99")["results"][0]["id"], fid2)
        enc_bytes, enc_mime = storage.get_frame_image_bytes(fid2, thumb=False)
        self.assertEqual(enc_mime, "image/webp")
        self.assertIsNotNone(enc_bytes)

        # 3. Streaming MP4 export across plaintext + encrypted WebP frames
        mp4_path, err = storage.export_video_mp4(now - 120, now + 10, fps=5)
        self.assertIsNotNone(mp4_path, err)
        try:
            self.assertGreater(os.path.getsize(mp4_path), 100)
        finally:
            if mp4_path and os.path.exists(mp4_path):
                os.remove(mp4_path)

        # 4. Non-destructive v10 -> v11 importer
        v10_mock = self.base / "mock_v10_data"
        (v10_mock / "2026-10-28" / "10").mkdir(parents=True, exist_ok=True)
        v10_png = v10_mock / "2026-10-28" / "10" / "10-00-00_000.png"
        _make_sample_image(320, 180, (90, 90, 90)).save(v10_png, format="PNG")
        c = sqlite3.connect(str(v10_mock / "logger.db"))
        c.execute(
            """CREATE TABLE screenshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp REAL, iso_time TEXT,
                filepath TEXT, window_title TEXT, process_name TEXT, ocr_text TEXT,
                ocr_processed INTEGER, is_encrypted INTEGER
            )"""
        )
        c.execute(
            "INSERT INTO screenshots VALUES (1, ?, '', '2026-10-28/10/10-00-00_000.png', 'Legacy App', 'legacy.exe', 'historical token zx77', 1, 0)",
            (now - 7200,),
        )
        c.commit()
        c.close()

        mig = storage.migrate_v10_to_v11(v10_mock)
        self.assertEqual(mig["imported"], 1)
        self.assertEqual(storage.search_frames("zx77")["total"], 1)

    def test_quota_three_stage_preserves_metadata_and_fts(self):
        """Verify Stage 1->2 warm downsampling and Stage 2->3 cold pruning keep FTS5 & sessions."""
        storage = StorageService(self.config)
        quota = QuotaService(self.config, storage)
        now = time.time()

        old_ts = now - (20 * 86400)
        storage.insert_session(old_ts, old_ts + 60, "chrome.exe", "Research Paper")
        fid = storage.save_frame(
            image=_make_sample_image(1280, 720, (50, 120, 180), text="QUOTA TEST"),
            timestamp=old_ts,
            window_title="Research Paper",
            process_name="chrome.exe",
            ocr_text="quantum entanglement benchmark",
            ocr_status=1,
        )

        # Stage 1 -> Stage 2 warm downsample
        stats1 = quota.enforce_quota_now(
            max_storage_bytes=50 * 1024 * 1024,
            min_free_disk_bytes=1024,
            warm_age_days=14,
        )
        self.assertEqual(stats1["downsampled"], 1)
        self.assertEqual(stats1["pruned"], 0)
        row_warm = storage.get_frames(limit=5)["logs"][0]
        self.assertEqual(row_warm["storage_tier"], 2)

        # Stage 2 -> Stage 3 cold prune with tiny max quota
        stats2 = quota.enforce_quota_now(
            max_storage_bytes=100,
            min_free_disk_bytes=1024,
            warm_age_days=14,
        )
        self.assertEqual(stats2["pruned"], 1)
        row_cold = storage.get_frames(limit=5)["logs"][0]
        self.assertEqual(row_cold["storage_tier"], 3)
        self.assertEqual(row_cold["filepath"], "")

        # Metadata, sessions & FTS5 search MUST survive media pruning!
        self.assertEqual(storage.search_frames("entanglement")["total"], 1)
        self.assertEqual(storage.search_frames("entanglement")["results"][0]["id"], fid)
        self.assertGreaterEqual(len(storage.get_timeline(hours=24 * 30)), 1)

    def test_winrt_ocr_real_text_and_bounding_boxes(self):
        """Verify persistent native Windows WinRT OCR extracts text and normalized [0..1] boxes."""
        if os.name != "nt":
            self.skipTest("WinRT OCR requires Windows")
        bus = EventBus()
        ocr = OCRService(self.config, bus=bus)
        try:
            eng = ocr.init_engine()
            self.assertEqual(eng, "winrt", f"Expected WinRT engine, got {eng} ({ocr._winrt.last_error})")
            img = _make_sample_image(640, 240, (255, 255, 255), text="SUPER LOGGER NEXTGEN")
            text, boxes, used_eng = ocr.extract_sync(img)
            self.assertEqual(used_eng, "winrt")
            self.assertIn("SUPER", text.upper())
            self.assertIn("LOGGER", text.upper())
            self.assertIn("NEXTGEN", text.upper())
            self.assertGreaterEqual(len(boxes), 2)
            for word, x, y, w, h in boxes:
                self.assertTrue(0.0 <= x <= 1.0 and 0.0 <= y <= 1.0)
                self.assertTrue(0.0 < w <= 1.0 and 0.0 < h <= 1.0)
        finally:
            ocr._winrt.stop()


if __name__ == "__main__":
    unittest.main()
