"""Phase 4 end-to-end verification: FastAPI + WS API, 9-tab SPA assets, Auth/TOTP/Step-Up & all node routes."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

V11_DIR = Path(__file__).resolve().parent.parent
if str(V11_DIR) not in sys.path:
    sys.path.insert(0, str(V11_DIR))

from core.config import ConfigManager
from core.security import compute_totp
from main import create_app


def _make_img(color=(25, 80, 160)) -> Image.Image:
    im = Image.new("RGB", (640, 360), color=color)
    d = ImageDraw.Draw(im)
    d.rectangle([(40, 40), (360, 220)], fill=(235, 235, 240))
    return im


class TestPhase4WebAPIE2E(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp_dir.name)
        self.cfg = ConfigManager(self.base / "config.json")
        self.cfg.update(
            {
                "node": {
                    "node_id": "hub-e2e",
                    "node_name": "PK-Laptop-E2E",
                    "role": "owner_hub",
                    "base_folder": str(self.base / "data"),
                    "expose_local_ui": True,
                },
                "auth": {"auth_enabled": True, "password_hash": ""},
            }
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_spa_assets_and_local_node_full_api_lifecycle(self):
        app = create_app(config=self.cfg, start_background_services=False, start_os_listeners=False)
        with TestClient(app) as client:
            # 1. Static ES6 SPA delivery
            for asset in ("/", "/index.css", "/js/app.js", "/js/api.js", "/js/canvas_viz.js", "/js/ocr_overlay.js"):
                r = client.get(asset)
                self.assertEqual(r.status_code, 200, f"Asset failed: {asset}")

            # 2. Health & Fleet discovery / enrollment
            h = client.get("/api/v11/health").json()
            self.assertTrue(h["healthy"])
            self.assertEqual(h["version"], "11.3.0")

            nodes = client.get("/api/v11/fleet/nodes").json()
            self.assertTrue(nodes["ok"])
            self.assertEqual(nodes["nodes"][0]["node_id"], "local")

            enroll = client.post("/api/v11/fleet/enroll", json={"public_hub_wss_url": "wss://test.trycloudflare.com/api/v11/fleet/agent-ws"}).json()
            self.assertTrue(enroll["join_token"].startswith("sl11-join://"))
            self.assertIn("releases/latest/download/SuperLogger_v11.exe", enroll["one_line_exe_cmd"])
            self.assertIn("--install --join", enroll["one_line_exe_cmd"])
            self.assertIn("-UnattendedHomePc", enroll["unattended_ksa_pc_cmd"])
            self.assertIn("git clone", enroll["unattended_ksa_pc_cmd"])
            self.assertIn("--uninstall --purge", enroll["uninstall_cmd"])
            self.assertIn("v11-linux/scripts/install.sh", enroll["linux_install_cmd"])
            self.assertIn("--system", enroll["linux_system_cmd"])
            self.assertIn("uninstall.sh", enroll["linux_uninstall_cmd"])

            # 3. Seed frame, OCR boxes, keystrokes & mouse events
            storage = app.state.storage
            now = time.time()
            fid = storage.save_frame(
                image=_make_img(),
                timestamp=now - 20,
                window_title="main.py - VSCode",
                process_name="Code.exe",
                url="https://github.com",
                ocr_text="invoice quantum token44",
                ocr_status=1,
            )
            storage.update_ocr_result(
                fid,
                "invoice quantum token44",
                [["invoice", 0.1, 0.1, 0.12, 0.06], ["token44", 0.5, 0.5, 0.14, 0.08]],
                engine="winrt",
            )
            storage.insert_keystroke_segment(now - 15, now - 10, "Code.exe", "main.py", "deploy pipeline ready", {"d": 2, "p": 3})
            storage.insert_mouse_event(now - 12, "click", monitor_id=1, x_norm=0.4, y_norm=0.5, button="left")

            # 4. Verify WebP full & thumb delivery
            full_r = client.get(f"/api/v11/nodes/local/image/{fid}")
            thumb_r = client.get(f"/api/v11/nodes/local/image/{fid}?thumb=1")
            self.assertEqual(full_r.status_code, 200)
            self.assertEqual(thumb_r.status_code, 200)
            self.assertEqual(full_r.headers["content-type"], "image/webp")
            self.assertLess(len(thumb_r.content), len(full_r.content))

            # 5. Search, heatmaps, DVR overlay, OCR boxes & redaction
            self.assertEqual(client.get("/api/v11/nodes/local/search?q=quantum").json()["total"], 1)
            self.assertEqual(client.get("/api/v11/nodes/local/search?q=pipeline&mode=keystrokes").json()["total"], 1)
            self.assertEqual(client.get("/api/v11/fleet/search?q=quantum").json()["total"], 1)
            self.assertEqual(client.get("/api/v11/nodes/local/heatmaps/keyboard").json()["total_keys"], 5)
            self.assertEqual(client.get("/api/v11/nodes/local/heatmaps/mouse").json()["total_clicks"], 1)
            self.assertEqual(len(client.get(f"/api/v11/nodes/local/dvr/overlay?start={now-30}&end={now+5}").json()["clicks"]), 1)
            self.assertEqual(len(client.get(f"/api/v11/nodes/local/frames/{fid}/ocr-boxes").json()["boxes"]), 2)

            red = client.post(
                f"/api/v11/nodes/local/frames/{fid}/redact",
                json={"x_norm": 0.45, "y_norm": 0.45, "w_norm": 0.3, "h_norm": 0.2},
            )
            self.assertTrue(red.json()["ok"])
            self.assertEqual(client.get("/api/v11/nodes/local/search?q=token44").json()["total"], 0)

            # 6. Admin shell, Quick Actions, Git history, Masked Config, Processes, Quota & ZIP
            self.assertIn("tscon_console", client.get("/api/v11/nodes/local/shell/quick_actions").json()["actions"])
            sh = client.post(
                "/api/v11/nodes/local/shell/exec",
                json={"command": "Write-Output 'E2E_PS_OK'", "shell": "powershell"},
            ).json()
            self.assertTrue(sh["ok"])
            self.assertIn("E2E_PS_OK", sh["stdout"])

            gh = client.get("/api/v11/nodes/local/git/history?limit=5").json()
            self.assertTrue(gh["ok"])
            self.assertGreaterEqual(len(gh["history"]), 1)

            cfg_resp = client.get("/api/v11/nodes/local/config").json()
            self.assertEqual(cfg_resp["config"]["auth"]["owner_private_key_b64"], "********")

            self.assertGreater(len(client.get("/api/v11/nodes/local/processes?limit=10").json()["processes"]), 0)
            self.assertTrue(client.post("/api/v11/nodes/local/quota/enforce").json()["ok"])

            today = time.strftime("%Y-%m-%d", time.localtime(now))
            zip_r = client.get(f"/api/v11/nodes/local/export/zip?start_date={today}&end_date={today}&include_db=true")
            self.assertEqual(zip_r.status_code, 200)
            self.assertTrue(zip_r.content.startswith(b"PK"))

            # 7. UI WebSocket ping/pong
            with client.websocket_connect("/api/v11/ws") as ws:
                ws.send_json({"type": "ping"})
                pong = ws.receive_json()
                self.assertEqual(pong["type"], "pong")

            # 8. Owner Master Password + TOTP setup, 401 guard, login & Step-Up elevation
            setup = client.post(
                "/api/v11/auth/setup_password",
                json={"username": "owner", "password": "StrongMaster#11", "enable_totp": True},
            ).json()
            self.assertTrue(setup["ok"])
            totp_sec = setup["totp_secret"]
            self.assertTrue(len(totp_sec) >= 16)

            client.post("/api/v11/auth/logout")
            self.assertEqual(client.get("/api/v11/fleet/nodes").status_code, 401)

            bad = client.post(
                "/api/v11/auth/login",
                json={"username": "owner", "password": "WrongPassword", "totp_code": "000000"},
            )
            self.assertEqual(bad.status_code, 401)

            totp_now = compute_totp(totp_sec)
            good = client.post(
                "/api/v11/auth/login",
                json={"username": "owner", "password": "StrongMaster#11", "totp_code": totp_now},
            )
            self.assertEqual(good.status_code, 200)
            self.assertEqual(client.get("/api/v11/fleet/nodes").status_code, 200)

            step = client.post(
                "/api/v11/auth/step_up",
                json={"password": "StrongMaster#11", "totp_code": totp_now},
            )
            self.assertEqual(step.status_code, 200)
            self.assertTrue(step.json()["step_up_active"])

    def test_bootstrap_join_token_and_bom_and_mjpeg_avi_fallback(self):
        """Verify BOM-safe config load, configure_node_json join token wiring & pure-Python MJPEG AVI export."""
        import json
        from unittest.mock import patch
        from core.bootstrap import configure_node_json
        from core.security import create_join_token, generate_ed25519_keypair
        from services.storage import StorageService

        _, pub_b64 = generate_ed25519_keypair()
        tok = create_join_token("wss://hub.test.local/api/v11/fleet/agent-ws", "tok_xyz", pub_b64)
        node_dir = self.base / "portable_node"
        cfg_path = configure_node_json(
            target_dir=node_dir,
            role="managed_agent",
            node_name="Friend-Laptop",
            join_token=tok,
            enable_capture=True,
            enable_input=False,
        )
        raw_bytes = cfg_path.read_bytes()
        self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"), "config.json must be BOM-free UTF-8")
        # Rewrite with UTF-8 BOM to simulate PowerShell 5.1 Set-Content -Encoding UTF8
        cfg_path.write_bytes(b"\xef\xbb\xbf" + raw_bytes)
        reloaded = ConfigManager(config_path=cfg_path)
        self.assertEqual(reloaded.get("node.node_name"), "Friend-Laptop")
        self.assertEqual(reloaded.get("node.role"), "managed_agent")
        self.assertFalse(reloaded.get("node.expose_local_ui"))
        self.assertFalse(reloaded.get("telemetry.log_keys"))
        self.assertEqual(reloaded.get("network.hub_wss_urls"), ["wss://hub.test.local/api/v11/fleet/agent-ws"])
        self.assertEqual(reloaded.get("auth.enrollment_token"), "tok_xyz")
        self.assertEqual(reloaded.get("auth.owner_public_key_b64"), pub_b64)

        # Verify pure-Python MJPEG AVI fallback when neither ffmpeg nor cv2 is available
        storage = StorageService(self.cfg)
        now = time.time()
        storage.save_frame(image=_make_img(), timestamp=now - 10, window_title="t1", process_name="a.exe")
        storage.save_frame(image=_make_img(), timestamp=now - 5, window_title="t2", process_name="a.exe")
        import builtins
        orig_import = builtins.__import__

        def _block_cv2(name, *args, **kwargs):
            if name in ("cv2", "numpy"):
                raise ImportError(f"blocked {name}")
            return orig_import(name, *args, **kwargs)

        with patch("services.storage.shutil.which", return_value=None), \
             patch("services.storage.Path.is_dir", return_value=False), \
             patch("builtins.__import__", side_effect=_block_cv2):
            vid_path, err = storage.export_video_mp4(start_ts=now - 60, end_ts=now, fps=2, max_width=320)
        self.assertEqual(err, "")
        self.assertIsNotNone(vid_path)
        assert vid_path is not None
        self.assertTrue(vid_path.endswith(".avi"))
        data = Path(vid_path).read_bytes()
        self.assertTrue(data.startswith(b"RIFF") and data[8:12] == b"AVI ")
        Path(vid_path).unlink(missing_ok=True)

        # Verify auto-cleanup of stale OTA backups, corrupt configs & *.exe.old remnants
        from services.quota import QuotaService
        bk_dir = self.base / ".ota_backups"
        bk_dir.mkdir(parents=True, exist_ok=True)
        for i in range(7):
            p = bk_dir / f"config_000{i}.json"
            p.write_text("{}", encoding="utf-8")
            os.utime(p, (time.time() - (100 - i), time.time() - (100 - i)))
        old_exe = self.base / "SuperLogger_v11.exe.old"
        old_exe.write_bytes(b"old")
        old_corrupt = self.base / "config.corrupt.1000.json"
        old_corrupt.write_text("{}", encoding="utf-8")
        os.utime(old_corrupt, (time.time() - 10 * 86400, time.time() - 10 * 86400))

        cstats = QuotaService(self.cfg, storage).cleanup_temp_and_backups(
            keep_ota_backups=3,
            runtime_root=self.base,
        )
        self.assertEqual(cstats["backups_pruned"], 4)
        self.assertEqual(cstats["remnants_removed"], 2)
        self.assertFalse(old_exe.exists())
        self.assertFalse(old_corrupt.exists())


if __name__ == "__main__":
    unittest.main()
