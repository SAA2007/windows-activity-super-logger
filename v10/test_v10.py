import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient

V10_DIR = Path(__file__).resolve().parent
if str(V10_DIR) not in sys.path:
    sys.path.insert(0, str(V10_DIR))

from core.config import ConfigManager
from core.crypto import EncryptionManager
from core.event_bus import EventBus
from main import create_app
from services.ocr import OCRService
from services.storage import StorageService


class TestSuperLoggerV10(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.base_path = Path(self.tmp_dir.name)
        self.cfg_path = self.base_path / "test_config.json"
        self.data_path = self.base_path / "data"

        self.config = ConfigManager(config_path=self.cfg_path)
        self.config.update(
            {
                "base_folder": str(self.data_path),
                "encryption_enabled": False,
                "auth_enabled": False,
                "enable_ocr": False,
            }
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _create_dummy_image(self, color=(20, 120, 220)) -> Image.Image:
        return Image.new("RGB", (320, 180), color=color)

    def test_encryption_key_persistence_across_restarts(self):
        """Verifies v9's ephemeral key bug is fixed: generated keys are immediately saved to config.json."""
        crypto1 = EncryptionManager(self.config)
        saved_key = self.config.get("encryption_key")
        self.assertTrue(len(saved_key) > 20, "Generated key should be persisted in config")

        self.config.set("encryption_enabled", True)
        secret_msg = "Visual Studio Code - main.py"
        encrypted_text = crypto1.encrypt_string(secret_msg)
        self.assertTrue(encrypted_text.startswith("enc:"))

        # Simulate restart by loading a fresh ConfigManager and EncryptionManager from disk
        reloaded_config = ConfigManager(config_path=self.cfg_path)
        crypto2 = EncryptionManager(reloaded_config)
        self.assertEqual(crypto1.key, crypto2.key)
        self.assertEqual(crypto2.decrypt_string(encrypted_text), secret_msg)

    def test_pbkdf2_password_key_derivation(self):
        """Verifies password-based AES-256 key derivation and salt persistence."""
        self.config.update({"encryption_enabled": True, "encryption_password": "MyStrongPassword123!"})
        crypto1 = EncryptionManager(self.config)
        self.assertTrue(bool(self.config.get("encryption_salt")))

        raw_bytes = b"test binary payload"
        enc = crypto1.encrypt_bytes(raw_bytes)
        self.assertNotEqual(enc, raw_bytes)

        # Reload from disk with same password
        reloaded_cfg = ConfigManager(config_path=self.cfg_path)
        crypto2 = EncryptionManager(reloaded_cfg)
        self.assertEqual(crypto2.decrypt_bytes(enc), raw_bytes)

    def test_corrupt_config_and_db_recovery(self):
        """Verifies corrupt config.json and corrupt logger.db are backed up and recreated without crashing."""
        bad_cfg_path = self.base_path / "corrupt_config.json"
        bad_cfg_path.write_text("{broken json!!!", encoding="utf-8")
        recovered_cfg = ConfigManager(config_path=bad_cfg_path)
        self.assertEqual(recovered_cfg.get("webui_host"), "0.0.0.0")
        recovered_cfg.set("base_folder", str(self.data_path))

        # Write garbage bytes into logger.db and verify StorageService auto-recovers
        self.data_path.mkdir(parents=True, exist_ok=True)
        db_file = self.data_path / "logger.db"
        db_file.write_bytes(b"NOT A VALID SQLITE DATABASE HEADER")

        bus = EventBus()
        storage = StorageService(recovered_cfg, bus)
        self.assertTrue(storage.db_path.exists())
        self.assertEqual(storage.get_logs()["total"], 0)

    def test_remote_status_and_real_tesseract_ocr(self):
        """Verifies remote LAN URLs in /api/status and real Tesseract OCR text extraction."""
        self.config.update({"enable_ocr": True, "ocr_realtime": True})
        app = create_app(config=self.config, start_background_capture=False)
        with TestClient(app) as client:
            status = client.get("/api/status").json()
            self.assertEqual(status["webui_host"], "0.0.0.0")
            self.assertIn("local_url", status)
            self.assertIn("network_urls", status)
            self.assertTrue(status["ocr"]["tesseract_available"], "Tesseract-OCR should be detected")

            # Test real OCR extraction on a synthetic image with text
            ocr_svc: OCRService = app.state.ocr
            img = Image.new("RGB", (400, 120), color=(255, 255, 255))
            draw = ImageDraw.Draw(img)
            draw.text((20, 40), "SUPER LOGGER V10 TEST", fill=(0, 0, 0))
            extracted = ocr_svc._extract_text_sync(img)
            self.assertTrue(len(extracted) > 0)

    def test_storage_and_api_plaintext_and_encrypted_modes(self):
        """Tests full lifecycle: storing plaintext + encrypted captures, search, timeline, summary, MP4 & ZIP export."""
        app = create_app(config=self.config, start_background_capture=False)
        with TestClient(app) as client:
            storage: StorageService = app.state.storage
            now = time.time()

            # 1. Insert plaintext activity
            id1 = storage._save_activity_sync(
                {
                    "timestamp": now - 30,
                    "title": "Project Plan - Google Chrome",
                    "process_name": "chrome.exe",
                    "ocr_text": "invoice payment confirmation 4829",
                    "ocr_processed": 1,
                    "image": self._create_dummy_image((40, 80, 160)),
                }
            )
            self.assertIsNotNone(id1)

            # 2. Switch to AES-256 Encrypted mode and insert second activity
            res_cfg = client.post("/api/config", json={"encryption_enabled": True})
            self.assertEqual(res_cfg.status_code, 200)

            id2 = storage._save_activity_sync(
                {
                    "timestamp": now - 10,
                    "title": "super_logger.py - Visual Studio Code",
                    "process_name": "Code.exe",
                    "ocr_text": "def handle_activity encrypted payload",
                    "ocr_processed": 1,
                    "image": self._create_dummy_image((160, 40, 80)),
                }
            )
            self.assertIsNotNone(id2)

            # 3. Verify /api/logs returns both decrypted seamlessly
            res_logs = client.get("/api/logs")
            self.assertEqual(res_logs.status_code, 200)
            logs_data = res_logs.json()
            self.assertEqual(logs_data["total"], 2)
            self.assertEqual(logs_data["logs"][0]["process_name"], "Code.exe")
            self.assertTrue(logs_data["logs"][0]["is_encrypted"])
            self.assertEqual(logs_data["logs"][1]["process_name"], "chrome.exe")
            self.assertFalse(logs_data["logs"][1]["is_encrypted"])

            # 4. Verify /api/image/{id} serves valid PNG bytes for both plaintext and encrypted images
            for sid in (id1, id2):
                img_res = client.get(f"/api/image/{sid}")
                self.assertEqual(img_res.status_code, 200)
                self.assertTrue(img_res.content.startswith(b"\x89PNG"))

            # 5. Verify /api/search finds both plaintext and encrypted OCR text
            s1 = client.get("/api/search?q=4829").json()
            self.assertEqual(s1["total"], 1)
            self.assertEqual(s1["results"][0]["id"], id1)

            s2 = client.get("/api/search?q=encrypted payload").json()
            self.assertEqual(s2["total"], 1)
            self.assertEqual(s2["results"][0]["id"], id2)

            # 6. Verify /api/timeline and /api/summary
            tl_res = client.get("/api/timeline?hours=24").json()
            self.assertEqual(len(tl_res["timeline"]), 2)

            sum_res = client.get("/api/summary?days=7").json()
            self.assertEqual(sum_res["total_screenshots"], 2)
            self.assertEqual(len(sum_res["top_apps"]), 2)

            # 7. Verify MP4 video export works across mixed plaintext + encrypted screenshots
            vid_res = client.get(f"/api/export/video?start={now - 60}&end={now + 10}&fps=5")
            self.assertEqual(vid_res.status_code, 200)
            self.assertEqual(vid_res.headers["content-type"], "video/mp4")
            self.assertTrue(len(vid_res.content) > 100)

            # 8. Verify ZIP backup export
            today = time.strftime("%Y-%m-%d", time.localtime(now))
            zip_res = client.get(f"/api/export/zip?start_date={today}&end_date={today}&include_db=true")
            self.assertEqual(zip_res.status_code, 200)
            self.assertEqual(zip_res.headers["content-type"], "application/zip")
            self.assertTrue(zip_res.content.startswith(b"PK"))

            # 9. Verify Authentication guard when enabled
            client.post("/api/config", json={"auth_enabled": True, "webui_username": "admin", "webui_password": "secret"})
            unauth_res = client.get("/api/status")
            self.assertEqual(unauth_res.status_code, 401)

            login_res = client.post("/api/auth/login", json={"username": "admin", "password": "secret"})
            self.assertEqual(login_res.status_code, 200)

            authed_res = client.get("/api/status")
            self.assertEqual(authed_res.status_code, 200)


if __name__ == "__main__":
    unittest.main()
