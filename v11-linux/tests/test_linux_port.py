"""Automated verification suite for Super Logger v11-linux (Ubuntu-first managed agent)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

V11_LINUX_DIR = Path(__file__).resolve().parent.parent
if str(V11_LINUX_DIR) not in sys.path:
    sys.path.insert(0, str(V11_LINUX_DIR))

from core.config import ConfigManager
from core.platform_linux import (
    SingleInstanceMutex,
    evaluate_guardrails,
    get_monitor_for_point,
)
from core.security import create_join_token, generate_ed25519_keypair, sign_owner_command
from main import create_app
from services.capture import VisualCaptureService
from services.fleet_agent import NodeCommandDispatcher, canonical_json_bytes
from services.ocr import OCRService
from services.quota import QuotaService
from services.remote_kvm import RemoteKVMService
from services.storage import StorageService
from services.telemetry import TelemetryService
from supervisor import AdminShellRunner, OTAEngine


def _make_frame(bg=(20, 30, 40), box_col=(0, 180, 120), clock="10:00") -> Image.Image:
    im = Image.new("RGB", (1280, 720), color=bg)
    d = ImageDraw.Draw(im)
    d.rectangle([(40, 60), (620, 600)], fill=box_col)
    # Ubuntu top-center panel clock + bottom-right tray clock
    d.rectangle([(520, 0), (760, 28)], fill=(15, 15, 15))
    d.text((610, 8), clock, fill=(255, 255, 255))
    d.rectangle([(1180, 685), (1278, 718)], fill=(15, 15, 15))
    d.text((1192, 695), clock, fill=(255, 255, 255))
    return im


class TestV11LinuxPort(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cfg = ConfigManager(config_path=self.base / "config.json")
        self.cfg.update({"node": {"base_folder": str(self.base / "data"), "node_name": "ubuntu-test"}})

    def tearDown(self):
        self.tmp.cleanup()

    def test_strict_client_only_config_lockdown(self):
        """Linux agent MUST force managed_agent, expose_local_ui=False, 127.0.0.1 & strip private key."""
        priv_b64, pub_b64 = generate_ed25519_keypair()
        self.cfg.update(
            {
                "node": {"role": "owner_hub", "expose_local_ui": True},
                "network": {"listen_host": "0.0.0.0"},
                "auth": {"owner_private_key_b64": priv_b64, "owner_public_key_b64": pub_b64},
            }
        )
        self.assertEqual(self.cfg.get("node.role"), "managed_agent")
        self.assertFalse(self.cfg.get("node.expose_local_ui"))
        self.assertEqual(self.cfg.get("network.listen_host"), "127.0.0.1")
        self.assertEqual(self.cfg.get("auth.owner_private_key_b64"), "")
        self.assertEqual(self.cfg.get("ocr.preferred_engine"), "tesseract")

    def test_api_exposes_only_health_and_supervisor_ipc(self):
        """Zero SPA UI, zero OpenAPI docs, zero hub routes on managed Linux clients."""
        app = create_app(config=self.cfg, start_background_services=False, start_os_listeners=False)
        app.state.ipc_token = "super_secret_ipc_token_1234567890"
        with TestClient(app) as client:
            h = client.get("/api/v11/health")
            self.assertEqual(h.status_code, 200)
            body = h.json()
            self.assertTrue(body["healthy"])
            self.assertEqual(body["os"], "linux")
            self.assertEqual(body["role"], "managed_agent")
            self.assertFalse(body["expose_local_ui"])

            # SPA, OpenAPI docs, login & fleet hub MUST NOT exist
            for forbidden in ("/", "/docs", "/openapi.json", "/api/v11/fleet/nodes", "/api/v11/fleet/enroll", "/api/v11/auth/login"):
                r = client.get(forbidden)
                self.assertEqual(r.status_code, 404, f"Expected 404 on client for {forbidden}, got {r.status_code}")

            # internal/prepare_stop MUST require exact supervisor IPC token
            self.assertEqual(client.post("/api/v11/internal/prepare_stop").status_code, 401)
            ok = client.post(
                "/api/v11/internal/prepare_stop",
                headers={"X-Supervisor-Token": "super_secret_ipc_token_1234567890"},
            )
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.json()["ok"])

    def test_platform_guardrails_mutex_and_clock_masked_dedup(self):
        # Linux password manager exclusion when guardrails enabled
        self.cfg.set("guardrails.privacy_exclusions_enabled", True)
        g = evaluate_guardrails(self.cfg, {"process_name": "keepassxc", "title": "Vault", "hwnd": 0})
        self.assertTrue(g["excluded"])
        self.cfg.set("guardrails.privacy_exclusions_enabled", False)

        # Monitor point mapping
        mons = [
            {"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080},
            {"index": 2, "left": 1920, "top": 0, "width": 1920, "height": 1080},
        ]
        m = get_monitor_for_point(2880, 540, mons)
        self.assertEqual(m["monitor_id"], 2)
        self.assertAlmostEqual(m["x_norm"], 0.5, places=2)

        # SingleInstanceMutex basic acquire/release
        mtx = SingleInstanceMutex("sl11_linux_unit_test")
        self.assertTrue(mtx.acquire())
        mtx.release()

        # Pure-Pillow Ubuntu clock-masked dHash dedup
        storage = StorageService(self.cfg)
        cap = VisualCaptureService(self.cfg, storage)
        t0 = time.time()
        r1 = cap.process_captured_image(_make_frame(clock="10:00"), monitor_id=1, now_ts=t0)
        r2 = cap.process_captured_image(_make_frame(clock="10:01"), monitor_id=1, now_ts=t0 + 5)
        r3 = cap.process_captured_image(_make_frame(box_col=(200, 40, 40), clock="10:02"), monitor_id=1, now_ts=t0 + 10)
        self.assertEqual(r1["status"], "stored")
        self.assertEqual(r2["status"], "deduplicated")
        self.assertEqual(r3["status"], "stored")

    def test_kvm_linux_protected_procs_and_ed25519_verification(self):
        kvm = RemoteKVMService(self.cfg)
        self.assertTrue(kvm.execute_power_action("lock_workstation", dry_run=True)["ok"])
        self.assertTrue(kvm.execute_power_action("monitor_off", dry_run=True)["ok"])
        self.assertFalse(kvm.execute_power_action("tscon_console", dry_run=True)["ok"])
        inp = kvm.inject_input({"type": "hotkey", "keys": ["ctrl", "c"]}, dry_run=True)
        self.assertTrue(inp["ok"])
        self.assertEqual(inp["keys"], ["Control_L", "c"])

        # Ed25519 command verification enforced on Linux dispatcher
        priv_b64, pub_b64 = generate_ed25519_keypair()
        self.cfg.set("auth.owner_public_key_b64", pub_b64)
        node_id = self.cfg.get("node.node_id")
        storage = StorageService(self.cfg)
        dispatcher = NodeCommandDispatcher(
            config=self.cfg,
            storage=storage,
            capture=VisualCaptureService(self.cfg, storage),
            telemetry=TelemetryService(self.cfg, storage),
            ocr=OCRService(self.cfg, storage=storage),
            quota=QuotaService(self.cfg, storage),
            kvm=kvm,
            shell_runner=AdminShellRunner(self.base / "audit.jsonl"),
        )
        import asyncio
        # Unsigned privileged command MUST fail with 403
        res_bad = asyncio.run(dispatcher.dispatch("remote_shell", params={"command": "echo hi"}, envelope=None))
        self.assertFalse(res_bad["ok"])
        self.assertEqual(res_bad["code"], 403)

        # Signed privileged command succeeds
        params = {"command": "echo LINUX_OK", "shell": "bash"}
        env = sign_owner_command(priv_b64, node_id, "remote_shell", body=canonical_json_bytes(params))
        res_ok = asyncio.run(dispatcher.dispatch("remote_shell", params=params, envelope=env))
        self.assertTrue(res_ok["ok"])
        self.assertIn("LINUX_OK", res_ok["stdout"])

        # Verify dispatcher status & suspend contracts match fleet_agent.py
        st = asyncio.run(dispatcher.dispatch("get_status"))
        self.assertTrue(st["ok"])
        self.assertIn("ocr", st)
        self.assertIn("capture", st)
        susp_params = {"op": "suspend", "minutes": 5}
        susp_env = sign_owner_command(priv_b64, node_id, "capture_control", body=canonical_json_bytes(susp_params))
        susp = asyncio.run(dispatcher.dispatch("capture_control", params=susp_params, envelope=susp_env))
        self.assertTrue(susp["ok"])

        # Join token round-trip
        jt = create_join_token("wss://hub.test/api/v11/fleet/agent-ws", "tok_l", pub_b64)
        self.assertTrue(jt.startswith("sl11-join://"))

    def test_git_ota_auto_rollback_and_healthy_upgrade_linux(self):
        repo = self.base / "ota_repo"
        (repo / "v11-linux").mkdir(parents=True)
        req = repo / "v11-linux" / "requirements.txt"
        app = repo / "v11-linux" / "app.txt"
        cfg_file = repo / "v11-linux" / "config.json"
        req.write_text("fastapi\n", encoding="utf-8")
        app.write_text("v1", encoding="utf-8")
        cfg_file.write_text('{"keep": true}', encoding="utf-8")

        def _git(*args):
            subprocess.run(["git"] + list(args), cwd=str(repo), check=True, capture_output=True)

        _git("init")
        _git("config", "user.email", "test@local")
        _git("config", "user.name", "Test")
        _git("add", ".")
        _git("commit", "-m", "v1")
        c1 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True).stdout.strip()

        app.write_text("v2_broken", encoding="utf-8")
        _git("add", ".")
        _git("commit", "-m", "v2_broken")
        c2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True).stdout.strip()

        _git("checkout", "-f", c1)
        ota = OTAEngine(repo_dir=repo, config_path=cfg_file, state_path=self.base / "ota_state.json")

        # Broken target auto-rolls back to c1 & restores config.json
        res_fail = ota.apply_git_target(c2, health_check_fn=lambda: False, health_timeout_sec=0.5, run_pip_on_change=False)
        self.assertFalse(res_fail["success"])
        self.assertTrue(res_fail["rolled_back"])
        self.assertEqual(ota.get_current_commit(), c1)
        self.assertEqual(app.read_text(encoding="utf-8"), "v1")
        self.assertEqual(cfg_file.read_text(encoding="utf-8"), '{"keep": true}')

        # Healthy target commits cleanly
        res_ok = ota.apply_git_target(c2, health_check_fn=lambda: True, health_timeout_sec=1.0, run_pip_on_change=False)
        self.assertTrue(res_ok["success"])
        self.assertEqual(ota.get_current_commit(), c2)
        self.assertEqual(len(ota.get_git_history()), 2)


if __name__ == "__main__":
    unittest.main()
