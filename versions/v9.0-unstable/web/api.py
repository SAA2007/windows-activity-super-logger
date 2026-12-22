from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
import logging

from core.config import config
from core.event_bus import bus
from services.storage import StorageService

logger = logging.getLogger(__name__)
router = APIRouter()

# Note: We can grab the global storage service from main, but to avoid circular imports, 
# we can initialize a local instance of StorageService just for reading if we want, 
# or import the global one.
# For simplicity, we import the global instance initialized in main.
from main import storage_service

@router.get("/logs")
def get_logs(limit: int = 50, offset: int = 0):
    try:
        logs = storage_service.get_logs(limit, offset)
        return {"logs": logs}
    except Exception as e:
        logger.error(f"Error fetching logs: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")

@router.get("/image/{filename}")
def get_image(filename: str):
    try:
        img_bytes = storage_service.get_image(filename)
        if not img_bytes:
            raise HTTPException(status_code=404, detail="Image not found")
        return Response(content=img_bytes, media_type="image/png")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching image: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")
