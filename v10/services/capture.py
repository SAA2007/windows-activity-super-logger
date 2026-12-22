import asyncio
import logging
import os
import shutil
import time
from datetime import datetime
from typing import Any, Dict, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont, ImageGrab

try:
    import mss
except Exception:
    mss = None

try:
    import win32gui
    import win32process
except Exception:
    win32gui = None
    win32process = None

try:
    import psutil
except Exception:
    psutil = None

logger = logging.getLogger(__name__)


class CaptureService:
    """
    Asynchronous screenshot & active-window capture service.
    Uses mss for fast capture, tracks active window title & process name,
    and handles locked screens / UAC prompts, pause, timed suspension, and low-disk auto-pause.
    """

    def __init__(self, config, bus):
        self.config = config
        self.bus = bus
        self.running: bool = False
        self.paused: bool = False
        self.low_disk_paused: bool = False
        self.display_locked: bool = False
        self.last_error: str = ""
        self.suspend_until: float = 0.0
        self.capture_count: int = 0
        self.last_capture_ts: Optional[float] = None
        self.last_window_title: str = ""
        self.last_process_name: str = ""
        self._task: Optional[asyncio.Task] = None

    def get_active_window_info(self) -> Tuple[str, str]:
        title = "Unknown"
        process_name = "Unknown"

        if win32gui is None:
            return title, process_name

        try:
            hwnd = win32gui.GetForegroundWindow()
            if hwnd:
                raw_title = win32gui.GetWindowText(hwnd)
                if raw_title and raw_title.strip():
                    title = raw_title.strip()

                if win32process is not None and psutil is not None:
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    if pid and pid > 0:
                        try:
                            proc = psutil.Process(pid)
                            process_name = proc.name()
                        except Exception:
                            process_name = "System"
        except Exception as e:
            logger.debug(f"Failed to query foreground window: {e}")

        return title, process_name

    def get_free_space_gb(self) -> float:
        base_folder = self.config.get("base_folder", ".")
        try:
            os.makedirs(base_folder, exist_ok=True)
            usage = shutil.disk_usage(base_folder)
            return round(usage.free / (1024**3), 2)
        except Exception:
            return 100.0

    def _grab_screen_sync(self) -> Optional[Image.Image]:
        img: Optional[Image.Image] = None
        if mss is not None:
            try:
                with mss.mss() as sct:
                    monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                    sct_img = sct.grab(monitor)
                    img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
            except Exception as e:
                logger.debug(f"mss grab failed, falling back to ImageGrab: {e}")

        if img is None:
            try:
                img = ImageGrab.grab(all_screens=True).convert("RGB")
            except Exception as e:
                # Happens when Windows workstation is locked (Win+L), on UAC screen, or headless session
                if not self.display_locked:
                    logger.warning(f"Screen grab unavailable (workstation locked or UAC screen): {e}")
                    self.display_locked = True
                self.last_error = f"Display unavailable/locked: {e}"
                return None

        if self.display_locked:
            logger.info("Display unlocked; screen capture resumed.")
            self.display_locked = False
            self.last_error = ""

        if self.config.get("draw_timestamp", False):
            try:
                draw = ImageDraw.Draw(img)
                try:
                    font = ImageFont.truetype("arial.ttf", 22)
                except Exception:
                    font = ImageFont.load_default()
                ts_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                draw.rectangle([(8, 8), (245, 38)], fill=(0, 0, 0))
                draw.text((14, 12), ts_str, fill=(0, 242, 254), font=font)
            except Exception as e:
                logger.debug(f"Failed to draw timestamp overlay: {e}")

        return img

    async def capture_once(self, wait: bool = False) -> Optional[Dict[str, Any]]:
        now = datetime.now()
        ts = now.timestamp()
        title, process_name = await asyncio.to_thread(self.get_active_window_info)
        img = await asyncio.to_thread(self._grab_screen_sync)
        if img is None:
            return None

        self.capture_count += 1
        self.last_capture_ts = ts
        self.last_window_title = title
        self.last_process_name = process_name

        event_data = {
            "timestamp": ts,
            "iso_time": now.isoformat(),
            "title": title,
            "process_name": process_name,
            "image": img,
        }
        await self.bus.publish("screenshot_taken", event_data, wait=wait)
        return event_data

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.paused = False
        self._task = asyncio.create_task(self._capture_loop())
        logger.info("CaptureService started.")

    async def stop(self) -> None:
        self.running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("CaptureService stopped.")

    def pause(self) -> None:
        self.paused = True
        logger.info("CaptureService paused.")

    def resume(self) -> None:
        self.paused = False
        self.low_disk_paused = False
        self.suspend_until = 0.0
        logger.info("CaptureService resumed.")

    def suspend(self, seconds: int) -> None:
        self.suspend_until = time.time() + max(0, seconds)
        logger.info(f"CaptureService suspended for {seconds} seconds.")

    def get_status(self) -> Dict[str, Any]:
        now = time.time()
        suspended_rem = max(0, int(self.suspend_until - now)) if self.suspend_until > now else 0
        free_gb = self.get_free_space_gb()
        is_active = (
            self.running
            and not self.paused
            and not self.low_disk_paused
            and not self.display_locked
            and suspended_rem == 0
        )
        return {
            "running": self.running,
            "active": is_active,
            "paused": self.paused,
            "low_disk_paused": self.low_disk_paused,
            "display_locked": self.display_locked,
            "last_error": self.last_error,
            "suspended_remaining_sec": suspended_rem,
            "capture_count": self.capture_count,
            "last_capture_ts": self.last_capture_ts,
            "last_window_title": self.last_window_title,
            "last_process_name": self.last_process_name,
            "free_space_gb": free_gb,
            "capture_interval_sec": int(self.config.get("capture_interval_sec", 10)),
        }

    async def _capture_loop(self) -> None:
        while self.running:
            try:
                now = time.time()
                if self.paused or now < self.suspend_until:
                    await asyncio.sleep(1.0)
                    continue

                min_free_gb = float(self.config.get("min_free_space_gb", 5.0))
                if self.get_free_space_gb() < min_free_gb:
                    if not self.low_disk_paused:
                        logger.warning(f"Disk space below {min_free_gb} GB! Auto-pausing capture.")
                        self.low_disk_paused = True
                    await asyncio.sleep(5.0)
                    continue
                else:
                    self.low_disk_paused = False

                await self.capture_once(wait=False)

            except asyncio.CancelledError:
                break
            except Exception as e:
                self.last_error = str(e)
                logger.error(f"Error in capture loop: {e}", exc_info=True)

            interval = max(1, int(self.config.get("capture_interval_sec", 10)))
            await asyncio.sleep(interval)
