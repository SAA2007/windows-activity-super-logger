import asyncio
import logging
import time
from datetime import datetime
from PIL import ImageGrab

try:
    import win32gui
    import win32process
    import psutil
except ImportError:
    pass

logger = logging.getLogger(__name__)

class CaptureService:
    def __init__(self, config, bus):
        self.config = config
        self.bus = bus
        self.running = False
        self._task = None

    def get_active_window_info(self):
        try:
            hwnd = win32gui.GetForegroundWindow()
            title = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            try:
                process = psutil.Process(pid)
                process_name = process.name()
            except psutil.NoSuchProcess:
                process_name = "Unknown"
            return title, process_name
        except Exception as e:
            logger.debug(f"Failed to get active window info: {e}")
            return "Unknown", "Unknown"

    async def start(self):
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._capture_loop())
        logger.info("Capture Service started.")

    async def stop(self):
        self.running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Capture Service stopped.")

    async def _capture_loop(self):
        while self.running:
            try:
                timestamp = datetime.now()
                title, process_name = self.get_active_window_info()
                
                # Take screenshot
                # All screens
                img = ImageGrab.grab(all_screens=True)
                
                event_data = {
                    "timestamp": timestamp.isoformat(),
                    "title": title,
                    "process_name": process_name,
                    "image": img
                }
                
                await self.bus.publish("screenshot_taken", event_data)
                
            except Exception as e:
                logger.error(f"Error during capture loop: {e}")
            
            await asyncio.sleep(self.config.capture_interval_sec)
