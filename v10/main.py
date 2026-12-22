import logging
import os
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# Ensure imports work regardless of the caller's working directory
V10_DIR = Path(__file__).resolve().parent
if str(V10_DIR) not in sys.path:
    sys.path.insert(0, str(V10_DIR))

from core.config import ConfigManager, get_lan_ips
from core.event_bus import EventBus
from services.capture import CaptureService
from services.ocr import OCRService
from services.storage import StorageService
from web.api import router as api_router

LOG_PATH = V10_DIR / "app.log"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
    ],
)
logger = logging.getLogger("super_logger.v10")


def _find_available_port(host: str, preferred_port: int) -> int:
    bind_check = "127.0.0.1" if host == "0.0.0.0" else host
    for port in range(preferred_port, preferred_port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((bind_check, port))
                return port
            except OSError:
                continue
    return preferred_port


def create_app(
    config: Optional[ConfigManager] = None,
    start_background_capture: bool = True,
) -> FastAPI:
    cfg = config or ConfigManager()
    bus = EventBus()
    storage_service = StorageService(cfg, bus)
    ocr_service = OCRService(cfg, bus, storage_service=storage_service)
    capture_service = CaptureService(cfg, bus)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("Starting Super Logger v10 services...")
        await storage_service.start()
        await ocr_service.start()
        if start_background_capture:
            await capture_service.start()
        yield
        logger.info("Stopping Super Logger v10 services...")
        await capture_service.stop()
        await ocr_service.stop()
        await storage_service.stop()

    app = FastAPI(
        title="Windows Activity Monitor (Super Logger v10)",
        version="10.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Attach services to app.state (eliminates circular imports)
    app.state.config = cfg
    app.state.bus = bus
    app.state.storage = storage_service
    app.state.ocr = ocr_service
    app.state.capture = capture_service

    app.include_router(api_router, prefix="/api")

    static_dir = V10_DIR / "web" / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")

    return app


if __name__ == "__main__":
    app = create_app()
    cfg = app.state.config
    host = cfg.get("webui_host", "0.0.0.0")
    pref_port = int(cfg.get("webui_port", 8000))
    port = _find_available_port(host, pref_port)
    if port != pref_port:
        logger.warning(f"Port {pref_port} is busy; using port {port} instead.")
        cfg.set("webui_port", port)

    lan_ips = get_lan_ips()
    print("\n" + "=" * 62)
    print("  SUPER LOGGER v10 — UNIFIED ACTIVITY MONITOR")
    print("=" * 62)
    print(f"  Local Dashboard : http://127.0.0.1:{port}")
    for ip in lan_ips:
        print(f"  Remote / LAN    : http://{ip}:{port}")
    print(f"  Storage Folder  : {cfg.get('base_folder')}")
    print("=" * 62 + "\n")

    uvicorn.run(app, host=host, port=port, reload=False)
