"""Super Logger v11 — Unified Multi-Device Activity Telemetry & Remote Management Suite."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional, Set

import uvicorn
from fastapi import FastAPI, WebSocket
from fastapi.staticfiles import StaticFiles

V11_DIR = Path(__file__).resolve().parent
if str(V11_DIR) not in sys.path:
    sys.path.insert(0, str(V11_DIR))

from core.config import ConfigManager, get_lan_ips
from core.event_bus import EventBus
from core.paths import CODE_ROOT, DEFAULT_LOG_DIR, RUNTIME_ROOT, setup_rotating_logger
from core.security import LoginRateLimiter
from core.win32_utils import SingleInstanceMutex, enable_per_monitor_dpi_v2
from services.capture import VisualCaptureService
from services.fleet_agent import FleetAgentClient, NodeCommandDispatcher
from services.fleet_hub import FleetHubManager
from services.ocr import OCRService
from services.quota import QuotaService
from services.remote_kvm import RemoteKVMService
from services.storage import StorageService
from services.telemetry import TelemetryService
from supervisor import AdminShellRunner, OTAEngine
from web.api import router as api_router

logger = setup_rotating_logger("super_logger.v11", DEFAULT_LOG_DIR / "agent.log")


def create_app(
    config: Optional[ConfigManager] = None,
    start_background_services: bool = True,
    start_os_listeners: bool = True,
) -> FastAPI:
    cfg = config or ConfigManager()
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
    hub = FleetHubManager(cfg, storage, dispatcher)
    agent_client = FleetAgentClient(cfg, dispatcher)
    ui_ws_clients: Set[WebSocket] = set()

    async def _broadcast_ws(event_type: str, payload: Dict[str, Any]) -> None:
        if not ui_ws_clients:
            return
        dead = []
        msg = {"type": event_type, "node_id": "local", "data": payload}
        for ws in list(ui_ws_clients):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            ui_ws_clients.discard(ws)

    async def _on_frame_stored(ev: Dict[str, Any]) -> None:
        await _broadcast_ws("frame.stored", {k: v for k, v in ev.items() if k != "image"})

    async def _on_ocr_done(ev: Dict[str, Any]) -> None:
        await _broadcast_ws("ocr.completed", ev)

    async def _on_telemetry(ev: Dict[str, Any]) -> None:
        await _broadcast_ws("telemetry.tick", ev)

    async def _on_quota(ev: Dict[str, Any]) -> None:
        await _broadcast_ws("quota.cleaned", ev)

    ipc_token_path = RUNTIME_ROOT / "secrets" / "ipc_token.txt"
    ipc_token = ipc_token_path.read_text(encoding="utf-8").strip() if ipc_token_path.is_file() else ""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        logger.info("Starting Super Logger v11 (role=%s, node=%s)...", cfg.get("node.role"), cfg.get("node.node_name"))
        await storage.start()
        bus.subscribe("frame_stored", _on_frame_stored)
        bus.subscribe("ocr_completed", _on_ocr_done)
        bus.subscribe("telemetry_tick", _on_telemetry)
        bus.subscribe("quota_cleaned", _on_quota)

        if start_background_services:
            await quota.start()
            await ocr.start()
            await telemetry.start(start_os_listeners=start_os_listeners)
            await capture.start()
            if cfg.get("node.role") == "managed_agent" and (
                cfg.get("network.hub_wss_urls") or cfg.get("network.locator_url")
            ):
                await agent_client.start()
            if hub.is_hub_enabled() and cfg.get("network.relay_wss_url") and cfg.get("network.relay_admin_token"):
                await hub.relay_client.start()
            if hub.is_hub_enabled() and cfg.get("network.cloudflared_enabled", False):
                await asyncio.to_thread(hub.tunnel.start, int(cfg.get("network.listen_port", 8110)))

        yield

        logger.info("Stopping Super Logger v11 services...")
        await agent_client.stop()
        await hub.relay_client.stop()
        await asyncio.to_thread(hub.tunnel.stop)
        await capture.stop()
        await telemetry.stop()
        await ocr.stop()
        await quota.stop()
        bus.unsubscribe("frame_stored", _on_frame_stored)
        bus.unsubscribe("ocr_completed", _on_ocr_done)
        bus.unsubscribe("telemetry_tick", _on_telemetry)
        bus.unsubscribe("quota_cleaned", _on_quota)
        await storage.stop()

    app = FastAPI(title="Super Logger v11 — Fleet Command Center", version="11.3.0", lifespan=lifespan)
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
    app.state.hub = hub
    app.state.agent_client = agent_client
    app.state.rate_limiter = LoginRateLimiter(max_attempts=5, window_sec=60)
    app.state.ui_ws_clients = ui_ws_clients
    app.state.ipc_token = ipc_token

    app.include_router(api_router, prefix="/api/v11")

    static_dir = CODE_ROOT / "web" / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    if bool(cfg.get("node.expose_local_ui", True)):
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")

    return app


def main() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    # 1-Click Portable UX: double-clicking the compiled EXE with no flags opens the Quick Setup wizard
    if getattr(sys, "frozen", False) and len(sys.argv) == 1:
        from core.bootstrap import run_gui_setup_wizard

        run_gui_setup_wizard()
        return

    parser = argparse.ArgumentParser(description="Super Logger v11")
    parser.add_argument("--mode", choices=["auto", "owner_hub", "managed_agent", "standalone", "relay-hub"], default="auto")
    parser.add_argument("--role", choices=["owner_hub", "managed_agent", "standalone"], default="")
    parser.add_argument("--node-name", default="")
    parser.add_argument("--host", default="")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-capture", action="store_true")
    parser.add_argument("--enable-input", action="store_true")
    parser.add_argument("--daemon", action="store_true", help="Run headlessly as background daemon")
    parser.add_argument("--setup", action="store_true", help="Open Quick Setup & Manager GUI")
    parser.add_argument("--install", action="store_true", help="Self-install to AppData and start headlessly")
    parser.add_argument("--uninstall", action="store_true", help="Stop and remove background task/service")
    parser.add_argument("--purge", action="store_true", help="With --uninstall, also delete local data & config")
    parser.add_argument("--join", default="", help="sl11-join:// enrollment token")
    parser.add_argument("--import-v10", default="")
    args = parser.parse_args()

    if args.setup:
        from core.bootstrap import run_gui_setup_wizard

        run_gui_setup_wizard()
        return

    if args.uninstall:
        from core.bootstrap import uninstall_single_exe

        res = uninstall_single_exe(purge_data=args.purge)
        logger.info("Uninstall complete: %s", res)
        print(res)
        return

    if args.install:
        from core.bootstrap import install_single_exe

        chosen_role = args.role or ("managed_agent" if args.join else "owner_hub")
        res = install_single_exe(
            role=chosen_role,
            node_name=args.node_name,
            join_token=args.join,
            auto_start=True,
            enable_capture=(not args.no_capture),
            enable_input=(args.enable_input or chosen_role == "owner_hub"),
        )
        logger.info("Install result: %s", res)
        print(res)
        if not res.get("ok"):
            sys.exit(1)
        return

    enable_per_monitor_dpi_v2()
    if os.name == "nt":
        try:
            import ctypes

            # BELOW_NORMAL_PRIORITY_CLASS so foreground apps/games always stay responsive
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
        except Exception:
            pass
    cfg = ConfigManager()
    if args.role:
        cfg.set("node.role", args.role)
    elif args.mode != "auto":
        mapped = "owner_hub" if args.mode == "relay-hub" else args.mode
        cfg.set("node.role", mapped)
    if args.node_name:
        cfg.set("node.node_name", args.node_name)
    if args.join:
        from core.security import parse_join_token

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

    if args.import_v10:
        tmp_storage = StorageService(cfg)
        res = tmp_storage.migrate_v10_to_v11(args.import_v10)
        logger.info("v10 -> v11 import complete: %s", res)

    mutex = SingleInstanceMutex(rf"Global\SuperLoggerV11_{cfg.get('node.node_id')}")
    if not mutex.acquire():
        logger.warning("Another Super Logger v11 instance is already running for this node.")
        sys.exit(0)

    host = args.host or str(cfg.get("network.listen_host", "127.0.0.1"))
    port = args.port or int(cfg.get("network.listen_port", 8110))
    start_bg = not args.no_capture and args.mode != "relay-hub"

    app = create_app(config=cfg, start_background_services=start_bg)
    lan_ips = get_lan_ips()
    print("\n" + "=" * 66)
    print("  SUPER LOGGER v11 — FLEET TELEMETRY & REMOTE COMMAND CENTER")
    print("=" * 66)
    print(f"  Role            : {cfg.get('node.role')}  |  Node: {cfg.get('node.node_name')}")
    print(f"  Local Dashboard : http://127.0.0.1:{port}")
    for ip in lan_ips:
        print(f"  LAN Fast-Path   : http://{ip}:{port}")
    print(f"  Storage Folder  : {cfg.get('node.base_folder')}")
    print("=" * 66 + "\n")

    is_headless = getattr(sys, "frozen", False) or not getattr(sys.stdout, "isatty", lambda: False)()
    logger.info("Launching HTTP server on %s:%s (headless=%s, start_bg=%s)", host, port, is_headless, start_bg)
    try:
        uvicorn_kwargs: Dict[str, Any] = {"host": host, "port": port, "reload": False}
        if is_headless:
            uvicorn_kwargs["log_config"] = None
        uvicorn.run(app, **uvicorn_kwargs)
    finally:
        mutex.release()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        logger.exception("Fatal startup error in Super Logger v11")
        raise
