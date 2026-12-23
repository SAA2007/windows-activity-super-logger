"""Super Logger v11 (Linux Managed Agent) — Ubuntu-first, Zero-Hub-UI, Atomic-OTA Node.

Security design:
- Strictly `managed_agent` only (no local dashboard, no hub routes, no owner private key).
- Binds loopback `127.0.0.1` ONLY for local supervisor health/OTA WAL-checkpoint IPC.
- Connects outbound via TLS 1.3 WSS to the Owner Hub laptop (`FleetAgentClient`).
- Verifies Ed25519 signatures on all privileged remote commands (`bash`, OTA, power, KVM).
"""

from __future__ import annotations

import argparse
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import FastAPI

V11_LINUX_DIR = Path(__file__).resolve().parent
if str(V11_LINUX_DIR) not in sys.path:
    sys.path.insert(0, str(V11_LINUX_DIR))

from core.config import ConfigManager
from core.event_bus import EventBus
from core.paths import DEFAULT_LOG_DIR, RUNTIME_ROOT, setup_rotating_logger
from core.platform_linux import (
    SingleInstanceMutex,
    detect_session_backend,
    set_below_normal_priority,
)
from core.security import parse_join_token
from services.capture import VisualCaptureService
from services.fleet_agent import FleetAgentClient, NodeCommandDispatcher
from services.ocr import OCRService
from services.quota import QuotaService
from services.remote_kvm import RemoteKVMService
from services.storage import StorageService
from services.telemetry import TelemetryService
from supervisor import AdminShellRunner, OTAEngine
from web.api import router as api_router

logger = setup_rotating_logger("super_logger.v11_linux", DEFAULT_LOG_DIR / "agent.log")


def create_app(
    config: Optional[ConfigManager] = None,
    start_background_services: bool = True,
    start_os_listeners: bool = True,
) -> FastAPI:
    cfg = config or ConfigManager()
    # Hard lock: Linux clients never expose local UI or run as Owner Hub
    cfg.set("node.role", "managed_agent")
    cfg.set("node.expose_local_ui", False)

    bus = EventBus()
    storage = StorageService(cfg, bus=bus)
    quota = QuotaService(cfg, storage, bus=bus)
    ocr = OCRService(cfg, bus=bus, storage=storage)
    telemetry = TelemetryService(cfg, storage, bus=bus)
    capture = VisualCaptureService(cfg, storage, bus=bus, telemetry=telemetry)
    kvm = RemoteKVMService(cfg)
    shell_runner = AdminShellRunner(RUNTIME_ROOT / "logs" / "command_audit.jsonl")
    ota = OTAEngine(
        repo_dir=RUNTIME_ROOT.parent,
        config_path=cfg.config_path,
        state_path=RUNTIME_ROOT / "ota_state.json",
    )
    dispatcher = NodeCommandDispatcher(
        config=cfg,
        storage=storage,
        capture=capture,
        telemetry=telemetry,
        ocr=ocr,
        quota=quota,
        kvm=kvm,
        shell_runner=shell_runner,
        ota_engine=ota,
    )
    agent_client = FleetAgentClient(cfg, dispatcher)

    ipc_token_path = RUNTIME_ROOT / "secrets" / "ipc_token.txt"
    ipc_token = ipc_token_path.read_text(encoding="utf-8").strip() if ipc_token_path.is_file() else ""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        logger.info(
            "Starting Super Logger v11-linux managed_agent (node=%s, backend=%s)...",
            cfg.get("node.node_name"),
            detect_session_backend(),
        )
        await storage.start()
        if start_background_services:
            await quota.start()
            await ocr.start()
            await telemetry.start(start_os_listeners=start_os_listeners)
            await capture.start()
            if cfg.get("network.hub_wss_urls") or cfg.get("network.locator_url"):
                await agent_client.start()
        yield
        logger.info("Stopping Super Logger v11-linux services...")
        await agent_client.stop()
        await capture.stop()
        await telemetry.stop()
        await ocr.stop()
        await quota.stop()
        await storage.stop()

    app = FastAPI(
        title="Super Logger v11 Linux Agent (Loopback IPC Only)",
        version="11.2.0-linux",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.config = cfg
    app.state.bus = bus
    app.state.storage = storage
    app.state.quota = quota
    app.state.ocr = ocr
    app.state.telemetry = telemetry
    app.state.capture = capture
    app.state.kvm = kvm
    app.state.shell_runner = shell_runner
    app.state.ota = ota
    app.state.dispatcher = dispatcher
    app.state.agent_client = agent_client
    app.state.ipc_token = ipc_token

    app.include_router(api_router, prefix="/api/v11")
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Super Logger v11 Linux Managed Agent")
    parser.add_argument("--daemon", action="store_true", help="Run headlessly in background")
    parser.add_argument("--port", type=int, default=0, help="Override loopback IPC port")
    parser.add_argument("--node-name", default="")
    parser.add_argument("--no-capture", action="store_true", help="Headless server mode (no screenshots)")
    parser.add_argument("--join", default="", help="sl11-join:// token from Owner Hub")
    args = parser.parse_args()

    set_below_normal_priority(10)
    cfg = ConfigManager()
    if args.node_name:
        cfg.set("node.node_name", args.node_name)
    if args.join:
        parsed = parse_join_token(args.join)
        net_patch = {}
        if parsed.get("hub_wss_url"):
            net_patch["hub_wss_urls"] = [parsed["hub_wss_url"]]
        if parsed.get("locator_url"):
            net_patch["locator_url"] = parsed["locator_url"]
        if parsed.get("locator_read_token"):
            net_patch["locator_read_token"] = parsed["locator_read_token"]
        cfg.update(
            {
                "node": {"role": "managed_agent", "expose_local_ui": False},
                "network": net_patch,
                "auth": {
                    "enrollment_token": parsed["enrollment_token"],
                    "owner_public_key_b64": parsed["owner_public_key_b64"],
                },
            }
        )

    mutex = SingleInstanceMutex(f"super_logger_v11_linux_{cfg.get('node.node_id')}")
    if not mutex.acquire():
        logger.warning("Another Super Logger v11-linux instance is already running for this node.")
        sys.exit(0)

    port = args.port or int(cfg.get("network.listen_port", 8110))
    app = create_app(config=cfg, start_background_services=(not args.no_capture))

    try:
        # Strictly loopback-only! Clients never expose HTTP/UI to LAN or WAN.
        uvicorn.run(app, host="127.0.0.1", port=port, reload=False, log_level="warning")
    finally:
        mutex.release()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        logger.exception("Fatal startup error in Super Logger v11-linux")
        raise
