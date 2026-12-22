"""Phase 3 verification suite: live outbound WS fleet, Ed25519 enforcement, Admin shell,
federated search, Live KVM delta-skip, protected kill guard, Git OTA rollback & install.ps1 dry-run.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import uvicorn
from fastapi import FastAPI, WebSocket
from PIL import Image, ImageDraw

V11_DIR = Path(__file__).resolve().parent.parent
if str(V11_DIR) not in sys.path:
    sys.path.insert(0, str(V11_DIR))

from core.config import ConfigManager
from core.security import generate_ed25519_keypair, parse_join_token, sign_owner_command
from services.fleet_agent import (
    FleetAgentClient,
    NodeCommandDispatcher,
    canonical_json_bytes,
)
from services.fleet_hub import FleetHubManager
from services.remote_kvm import RemoteKVMService
from services.storage import StorageService
from supervisor import AdminShellRunner, OTAEngine


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_img(color=(20, 80, 160)) -> Image.Image:
    img = Image.new("RGB", (640, 360), color=color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([(50, 50), (300, 220)], fill=(230, 230, 240))
    return img


class TestPhase3SupervisorFleetKVM(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp_dir.name)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_kvm_delta_skip_dry_run_and_protected_kill(self):
        cfg = ConfigManager(self.base / "kvm_cfg.json")
        cfg.set("node.base_folder", str(self.base / "kvm_data"))
        kvm = RemoteKVMService(cfg)

        img1 = _make_img((30, 90, 150))
        f1 = kvm.encode_peek_image(img1, monitor_id=1)
        self.assertFalse(f1["unchanged"])
        self.assertGreater(f1["byte_size"], 50)

        f2 = kvm.encode_peek_image(img1, monitor_id=1)
        self.assertTrue(f2["unchanged"])

        f3 = kvm.encode_peek_image(_make_img((180, 30, 30)), monitor_id=1)
        self.assertFalse(f3["unchanged"])

        inp = kvm.inject_input({"type": "hotkey", "keys": ["ctrl", "c"], "x_norm": 0.5, "y_norm": 0.5}, dry_run=True)
        self.assertTrue(inp["ok"])
        self.assertTrue(inp["dry_run"])
        self.assertEqual(inp["vks"], [0x11, ord("C")])

        kill_self = kvm.kill_process(os.getpid())
        self.assertFalse(kill_self["ok"])
        kill_sys = kvm.kill_process(4)
        self.assertFalse(kill_sys["ok"])

        up = kvm.save_uploaded_file("hello.txt", "aGVsbG8gdjEx")
        self.assertTrue(up["ok"])
        dl = kvm.read_file_for_download(up["path"], allowed_root=Path(cfg.get("node.base_folder")))
        self.assertTrue(dl["ok"])
        self.assertEqual(dl["data_b64"], "aGVsbG8gdjEx")

    def test_git_ota_auto_rollback_and_healthy_update(self):
        repo = self.base / "ota_repo"
        repo.mkdir(parents=True, exist_ok=True)
        cfg_file = repo / "config.json"
        cfg_file.write_text('{"node":"ksa-home"}', encoding="utf-8")

        def _git(*args):
            res = subprocess.run(
                ["git"] + list(args),
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=True,
            )
            return res.stdout.strip()

        _git("init")
        _git("config", "user.email", "test@local")
        _git("config", "user.name", "tester")
        (repo / "app_state.txt").write_text("healthy", encoding="utf-8")
        _git("add", "app_state.txt")
        _git("commit", "-m", "v1 healthy")
        v1 = _git("rev-parse", "HEAD")

        (repo / "app_state.txt").write_text("broken", encoding="utf-8")
        _git("add", "app_state.txt")
        _git("commit", "-m", "v2 broken")
        v2 = _git("rev-parse", "HEAD")

        (repo / "app_state.txt").write_text("healthy", encoding="utf-8")
        _git("add", "app_state.txt")
        _git("commit", "-m", "v3 healthy")
        v3 = _git("rev-parse", "HEAD")

        # Return to v1 baseline
        _git("checkout", "-f", v1)

        ota = OTAEngine(repo_dir=repo, config_path=cfg_file, state_path=repo / "ota_state.json")

        # Update to broken v2 -> MUST auto-rollback to v1!
        r_bad = ota.apply_git_target(
            v2,
            fetch_remote=False,
            health_check_fn=lambda: (repo / "app_state.txt").read_text(encoding="utf-8").strip() == "healthy",
            health_timeout_sec=0.6,
            run_pip_on_change=False,
        )
        self.assertFalse(r_bad["success"])
        self.assertTrue(r_bad["rolled_back"])
        self.assertEqual(r_bad["active_commit"], v1)
        self.assertEqual(ota.get_current_commit(), v1)
        self.assertEqual(cfg_file.read_text(encoding="utf-8"), '{"node":"ksa-home"}')

        # Update to healthy v3 -> MUST succeed!
        r_ok = ota.apply_git_target(
            v3,
            fetch_remote=False,
            health_check_fn=lambda: (repo / "app_state.txt").read_text(encoding="utf-8").strip() == "healthy",
            health_timeout_sec=1.0,
            run_pip_on_change=False,
        )
        self.assertTrue(r_ok["success"])
        self.assertFalse(r_ok["rolled_back"])
        self.assertEqual(ota.get_current_commit(), v3)
        hist = ota.get_git_history(limit=10)
        self.assertEqual(len(hist), 3)

    def test_outbound_ws_fleet_ed25519_shell_and_federated_search(self):
        # Hub setup
        hub_cfg = ConfigManager(self.base / "hub_cfg.json")
        hub_cfg.update(
            {
                "node": {
                    "node_id": "owner-laptop",
                    "node_name": "PK-Laptop",
                    "role": "owner_hub",
                    "base_folder": str(self.base / "hub_data"),
                }
            }
        )
        hub_storage = StorageService(hub_cfg)
        hub_storage.save_frame(
            image=_make_img((10, 60, 120)),
            window_title="Laptop IDE",
            process_name="Code.exe",
            ocr_text="sharedfleet laptop_local_alpha",
            ocr_status=1,
        )
        hub_dispatcher = NodeCommandDispatcher(hub_cfg, hub_storage)
        hub = FleetHubManager(hub_cfg, hub_storage, hub_dispatcher)

        port = _find_free_port()
        ws_url = f"ws://127.0.0.1:{port}/api/v11/fleet/agent-ws"
        bundle = hub.generate_enrollment_bundle(public_hub_wss_url=ws_url)
        parsed = parse_join_token(bundle["join_token"])

        # Managed Agent setup (ONLY enrollment token + owner public key, NO private key!)
        agent_cfg = ConfigManager(self.base / "agent_cfg.json")
        agent_cfg.update(
            {
                "node": {
                    "node_id": "ksa-home-pc",
                    "node_name": "KSA-Home-PC",
                    "role": "managed_agent",
                    "base_folder": str(self.base / "agent_data"),
                    "expose_local_ui": False,
                },
                "network": {"hub_wss_urls": [parsed["hub_wss_url"]]},
                "auth": {
                    "enrollment_token": parsed["enrollment_token"],
                    "owner_public_key_b64": parsed["owner_public_key_b64"],
                },
            }
        )
        agent_storage = StorageService(agent_cfg)
        agent_storage.save_frame(
            image=_make_img((120, 40, 20)),
            window_title="KSA Desktop",
            process_name="chrome.exe",
            ocr_text="sharedfleet ksa_remote_bravo",
            ocr_status=1,
        )
        agent_shell = AdminShellRunner(self.base / "agent_audit.jsonl")
        agent_kvm = RemoteKVMService(agent_cfg)
        agent_dispatcher = NodeCommandDispatcher(
            agent_cfg,
            agent_storage,
            kvm=agent_kvm,
            shell_runner=agent_shell,
        )

        # Managed agent MUST NOT be allowed to act as a Hub
        fake_hub = FleetHubManager(agent_cfg, agent_storage, agent_dispatcher)
        self.assertFalse(fake_hub.is_hub_enabled())

        # Start real FastAPI + Uvicorn server in thread
        app = FastAPI()

        @app.websocket("/api/v11/fleet/agent-ws")
        async def _ws_ep(ws: WebSocket):
            await hub.handle_agent_websocket(ws)

        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        )
        srv_thread = threading.Thread(target=server.run, daemon=True)
        srv_thread.start()
        for _ in range(50):
            if server.started:
                break
            time.sleep(0.05)

        async def _scenario():
            agent_client = FleetAgentClient(agent_cfg, agent_dispatcher)
            await agent_client.start()
            try:
                for _ in range(50):
                    if agent_client.connected and "ksa-home-pc" in hub._agents:
                        break
                    await asyncio.sleep(0.05)
                self.assertTrue(agent_client.connected, "Agent failed outbound WS connect")

                nodes = hub.list_nodes()
                node_ids = {n["node_id"]: n["status"] for n in nodes}
                self.assertEqual(node_ids.get("ksa-home-pc"), "online")

                # Federated search merges local + remote results
                fed = await hub.federated_search("sharedfleet")
                self.assertEqual(fed["total"], 2)
                found_nodes = {r["node_id"] for r in fed["results"]}
                self.assertEqual(found_nodes, {"local", "ksa-home-pc"})

                # Signed remote PowerShell Admin command succeeds + writes command_audit
                sh_res = await hub.call_node(
                    "ksa-home-pc",
                    "remote_shell",
                    {"command": "Write-Output 'KSA_SHELL_OK'", "shell": "powershell", "timeout_sec": 15},
                    timeout=15.0,
                )
                self.assertTrue(sh_res.get("ok"), sh_res)
                self.assertIn("KSA_SHELL_OK", sh_res.get("stdout", ""))
                with agent_storage._get_conn() as conn:
                    audit_cnt = conn.execute("SELECT COUNT(*) FROM command_audit").fetchone()[0]
                self.assertEqual(audit_cnt, 1)

                # Unsigned & forged-signature calls MUST be rejected with 403
                no_sig = await agent_dispatcher.dispatch("remote_shell", {"command": "echo hacked"})
                self.assertEqual(no_sig.get("code"), 403)

                attacker_priv, _attacker_pub = generate_ed25519_keypair()
                params = {"command": "echo forged"}
                forged_env = sign_owner_command(
                    attacker_priv, "ksa-home-pc", "remote_shell", body=canonical_json_bytes(params)
                )
                forged = await agent_dispatcher.dispatch("remote_shell", params, envelope=forged_env)
                self.assertEqual(forged.get("code"), 403)
            finally:
                await agent_client.stop()

        try:
            asyncio.run(_scenario())
        finally:
            server.should_exit = True
            srv_thread.join(timeout=5.0)

    def test_install_ps1_dry_run(self):
        if os.name != "nt":
            self.skipTest("PowerShell installer dry-run requires Windows")
        priv_b64, pub_b64 = generate_ed25519_keypair()
        del priv_b64
        from core.security import create_join_token

        jt = create_join_token("wss://hub.example.com/api/v11/fleet/agent-ws", "tok123", pub_b64)
        res = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(V11_DIR / "scripts" / "install.ps1"),
                "-DryRun",
                "-Unattended",
                "-Role",
                "managed_agent",
                "-JoinToken",
                jt,
                "-UnattendedHomePc",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("DRY_RUN=OK", res.stdout)
        self.assertIn("SuperLoggerV11Svc", res.stdout)
        self.assertIn("SuperLoggerV11Desktop", res.stdout)


if __name__ == "__main__":
    unittest.main()
