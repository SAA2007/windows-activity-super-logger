import logging
import asyncio
from typing import Any

try:
    import pytesseract
except ImportError:
    pytesseract = None

logger = logging.getLogger(__name__)

class OCRService:
    def __init__(self, config, bus):
        self.config = config
        self.bus = bus
        # Tesseract path could be loaded from config if needed.
        # pytesseract.pytesseract.tesseract_cmd = r'C:\Program Files\Tesseract-OCR\tesseract.exe'

    async def start(self):
        self.bus.subscribe("screenshot_taken", self.handle_screenshot)
        logger.info("OCR Service started and subscribed to 'screenshot_taken'.")

    async def stop(self):
        logger.info("OCR Service stopped.")

    async def handle_screenshot(self, event_data: dict):
        text = ""
        img = event_data.get("image")
        
        if self.config.enable_ocr and pytesseract and img:
            try:
                # Run OCR in a separate thread to avoid blocking the event loop
                text = await asyncio.to_thread(pytesseract.image_to_string, img)
            except Exception as e:
                logger.error(f"OCR failed: {e}")
        
        # We construct a final processed event
        processed_data = {
            "timestamp": event_data.get("timestamp"),
            "title": event_data.get("title"),
            "process_name": event_data.get("process_name"),
            "image": img,
            "ocr_text": text.strip() if text else ""
        }
        
        await self.bus.publish("activity_processed", processed_data)
