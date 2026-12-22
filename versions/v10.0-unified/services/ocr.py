import asyncio
import glob
import io
import logging
import os
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from PIL import Image

try:
    import pytesseract
except Exception:
    pytesseract = None

logger = logging.getLogger(__name__)

TESSERACT_INSTALLER_URL = (
    "https://github.com/UB-Mannheim/tesseract/releases/download/v5.4.0.20240606/"
    "tesseract-ocr-w64-setup-5.4.0.20240606.exe"
)


class OCRService:
    """
    Handles real-time OCR ("OCR As You Go"), on-demand batch indexing,
    and automatic downloading/installation of Tesseract-OCR on Windows if missing.
    """

    def __init__(self, config, bus, storage_service=None):
        self.config = config
        self.bus = bus
        self.storage = storage_service
        self.tesseract_available: bool = False
        self.tesseract_path: str = ""
        self.installing_tesseract: bool = False
        self.install_message: str = ""
        self.indexing: bool = False
        self.batch_current: int = 0
        self.batch_total: int = 0
        self._index_task: Optional[asyncio.Task] = None
        self._install_task: Optional[asyncio.Task] = None
        self._setup_tesseract()

    def _setup_tesseract(self) -> bool:
        if pytesseract is None:
            logger.warning("pytesseract package not installed. OCR disabled.")
            self.tesseract_available = False
            return False

        custom_cmd = (self.config.get("tesseract_cmd") or "").strip()
        candidates = [
            custom_cmd,
            shutil.which("tesseract") or "",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Tesseract-OCR\tesseract.exe"),
            os.path.expandvars(r"%USERPROFILE%\miniconda3\Library\bin\tesseract.exe"),
            os.environ.get("TESSERACT_CMD", ""),
        ]

        for candidate in candidates:
            if candidate and os.path.exists(candidate):
                pytesseract.pytesseract.tesseract_cmd = candidate
                self.tesseract_path = candidate
                self.tesseract_available = True
                if custom_cmd != candidate:
                    self.config.set("tesseract_cmd", candidate)
                logger.info(f"Tesseract-OCR ready at: {candidate}")
                return True

        self.tesseract_available = False
        return False

    async def start(self) -> None:
        found = self._setup_tesseract()
        self.bus.subscribe("screenshot_taken", self.handle_screenshot)
        logger.info("OCRService started and subscribed to 'screenshot_taken'.")

        if not found and bool(self.config.get("auto_install_tesseract", True)):
            logger.info("Tesseract-OCR not found; starting automatic background installation...")
            self._install_task = asyncio.create_task(self.install_tesseract())

    async def stop(self) -> None:
        await self.stop_indexing()
        if self._install_task and not self._install_task.done():
            self._install_task.cancel()
        self.bus.unsubscribe("screenshot_taken", self.handle_screenshot)
        logger.info("OCRService stopped.")

    def _find_cached_installer(self) -> Optional[str]:
        """Checks %TEMP% and %TEMP%\\WinGet for an already-downloaded Tesseract setup .exe."""
        temp_dir = tempfile.gettempdir()
        patterns = [
            os.path.join(temp_dir, "tesseract*setup*.exe"),
            os.path.join(temp_dir, "WinGet", "*Tesseract*", "*tesseract*setup*.exe"),
        ]
        for pattern in patterns:
            for match in glob.glob(pattern):
                try:
                    if os.path.isfile(match) and os.path.getsize(match) > 10_000_000:
                        return match
                except OSError:
                    pass
        return None

    def _install_tesseract_sync(self) -> Tuple[bool, str]:
        if self._setup_tesseract():
            return True, f"Tesseract already installed at {self.tesseract_path}"

        user_install_dir = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR")
        os.makedirs(user_install_dir, exist_ok=True)

        # Method 1: User-scope NSIS silent install (no UAC prompt required via __COMPAT_LAYER=RunAsInvoker)
        try:
            installer_exe = self._find_cached_installer()
            if not installer_exe:
                self.install_message = "Downloading official UB-Mannheim Tesseract-OCR installer..."
                logger.info(self.install_message)
                installer_exe = os.path.join(tempfile.gettempdir(), "tesseract-ocr-w64-setup-5.4.0.20240606.exe")
                req = urllib.request.Request(
                    TESSERACT_INSTALLER_URL,
                    headers={"User-Agent": "SuperLogger-v10-AutoInstaller/1.0"},
                )
                with urllib.request.urlopen(req, timeout=180) as resp, open(installer_exe, "wb") as out:
                    shutil.copyfileobj(resp, out)

            self.install_message = f"Installing Tesseract-OCR silently to {user_install_dir}..."
            logger.info(self.install_message)
            env = os.environ.copy()
            env["__COMPAT_LAYER"] = "RunAsInvoker"
            # Note: NSIS requires /D= to be the last parameter and unquoted
            cmd = f'"{installer_exe}" /S /D={user_install_dir}'
            subprocess.run(cmd, shell=True, env=env, timeout=180, check=False)

            if self._setup_tesseract():
                return True, f"Successfully installed Tesseract-OCR to {self.tesseract_path}"
        except Exception as e:
            logger.warning(f"User-scope NSIS Tesseract install attempt failed: {e}")

        return (
            False,
            "Automatic Tesseract installation could not complete. Click 'Auto-Install Tesseract' or set tesseract_cmd in Settings.",
        )

    async def install_tesseract(self) -> Dict[str, Any]:
        if self._setup_tesseract():
            return {
                "installed": True,
                "tesseract_path": self.tesseract_path,
                "message": f"Tesseract-OCR is ready at {self.tesseract_path}",
            }
        if self.installing_tesseract:
            return {
                "installed": False,
                "installing": True,
                "message": self.install_message or "Tesseract installation is already in progress...",
            }

        self.installing_tesseract = True
        self.install_message = "Starting Tesseract-OCR auto-installer..."
        try:
            ok, msg = await asyncio.to_thread(self._install_tesseract_sync)
            self.install_message = msg
            if ok:
                logger.info(msg)
            else:
                logger.warning(msg)
            return {
                "installed": ok,
                "tesseract_path": self.tesseract_path,
                "message": msg,
            }
        finally:
            self.installing_tesseract = False

    def _extract_text_sync(self, img: Image.Image) -> str:
        if not self.tesseract_available or pytesseract is None:
            return ""
        try:
            text = pytesseract.image_to_string(img)
            return text.strip() if text else ""
        except Exception as e:
            logger.error(f"Tesseract OCR extraction error: {e}")
            return ""

    async def handle_screenshot(self, event_data: Dict[str, Any]) -> None:
        img: Optional[Image.Image] = event_data.get("image")
        ocr_text = ""
        ocr_processed = 0

        enable_ocr = bool(self.config.get("enable_ocr", True))
        realtime = bool(self.config.get("ocr_realtime", True))

        if enable_ocr and realtime and self.tesseract_available and img is not None:
            ocr_text = await asyncio.to_thread(self._extract_text_sync, img)
            ocr_processed = 1

        processed_data = {
            "timestamp": event_data.get("timestamp"),
            "iso_time": event_data.get("iso_time"),
            "title": event_data.get("title", "Unknown"),
            "process_name": event_data.get("process_name", "Unknown"),
            "image": img,
            "ocr_text": ocr_text,
            "ocr_processed": ocr_processed,
        }
        await self.bus.publish("activity_processed", processed_data, wait=True)

    async def start_indexing(self) -> Dict[str, Any]:
        self._setup_tesseract()
        if not self.tesseract_available:
            return {"started": False, "message": "Tesseract-OCR not ready yet. Click 'Auto-Install Tesseract' first."}
        if self.indexing:
            return {"started": False, "message": "Batch OCR indexing is already in progress."}
        if self.storage is None:
            return {"started": False, "message": "StorageService not linked."}

        self.indexing = True
        self._index_task = asyncio.create_task(self._batch_index_loop())
        return {"started": True, "message": "Batch OCR indexing started."}

    async def stop_indexing(self) -> Dict[str, Any]:
        self.indexing = False
        if self._index_task:
            self._index_task.cancel()
            try:
                await self._index_task
            except asyncio.CancelledError:
                pass
            self._index_task = None
        return {"stopped": True, "message": "Batch OCR indexing stopped."}

    async def _batch_index_loop(self) -> None:
        logger.info("Starting batch OCR indexing...")
        try:
            unprocessed = await asyncio.to_thread(self.storage.get_unprocessed_screenshots)
            self.batch_total = len(unprocessed)
            self.batch_current = 0

            for item in unprocessed:
                if not self.indexing:
                    break
                sid = item["id"]
                img_bytes = await asyncio.to_thread(self.storage.get_image_bytes_by_id, sid)
                text = ""
                if img_bytes:
                    try:
                        img = Image.open(io.BytesIO(img_bytes))
                        text = await asyncio.to_thread(self._extract_text_sync, img)
                    except Exception as e:
                        logger.error(f"Batch OCR failed for screenshot #{sid}: {e}")
                await asyncio.to_thread(self.storage.update_ocr_result, sid, text)
                self.batch_current += 1
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            logger.info("Batch OCR indexing cancelled.")
        except Exception as e:
            logger.error(f"Batch OCR loop error: {e}", exc_info=True)
        finally:
            self.indexing = False
            logger.info("Batch OCR indexing finished.")

    def get_status(self) -> Dict[str, Any]:
        if not self.tesseract_available and not self.installing_tesseract:
            self._setup_tesseract()

        counts = {"total_screenshots": 0, "total_indexed": 0}
        if self.storage is not None:
            counts = self.storage.get_ocr_counts()

        if self.indexing:
            status_label = "Indexing"
        elif self.installing_tesseract:
            status_label = "Installing Tesseract..."
        elif self.tesseract_available:
            status_label = "Ready"
        else:
            status_label = "Tesseract Missing"

        return {
            "status": status_label,
            "indexing": self.indexing,
            "installing_tesseract": self.installing_tesseract,
            "install_message": self.install_message,
            "tesseract_available": self.tesseract_available,
            "tesseract_path": self.tesseract_path,
            "enable_ocr": bool(self.config.get("enable_ocr", True)),
            "realtime_enabled": bool(self.config.get("ocr_realtime", True)),
            "batch_current": self.batch_current,
            "batch_total": self.batch_total,
            "total_screenshots": counts["total_screenshots"],
            "total_indexed": counts["total_indexed"],
        }
