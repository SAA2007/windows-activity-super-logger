import asyncio
import logging
import uvicorn
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from core.config import config
from core.event_bus import bus
from services.capture import CaptureService
from services.ocr import OCRService
from services.storage import StorageService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("app.log")]
)
logger = logging.getLogger(__name__)

# Global service references
capture_service = CaptureService(config, bus)
ocr_service = OCRService(config, bus)
storage_service = StorageService(config, bus)

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting Super Logger V9 Services...")
    await storage_service.start()
    await ocr_service.start()
    await capture_service.start()
    
    yield
    
    logger.info("Shutting down Super Logger V9 Services...")
    await capture_service.stop()
    await ocr_service.stop()
    await storage_service.stop()

app = FastAPI(title="Super Logger V9 API", lifespan=lifespan)

# Mount API routers here (to be created in web/api.py)
from web.api import router as api_router
app.include_router(api_router, prefix="/api")

# Mount Static Files for Web UI
app.mount("/", StaticFiles(directory="web/static", html=True), name="static")

if __name__ == "__main__":
    logger.info("Initializing application...")
    uvicorn.run("main:app", host=config.webui_host, port=config.webui_port, reload=False)
