"""Linux multi-monitor, pure-Pillow dHash deduplicated capture service (X11 + Wayland + Headless)."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from core.platform_linux import (
    detect_session_backend,
    evaluate_guardrails,
    get_foreground_window_info,
    get_monitor_index_for_hwnd,
    get_monitors,
    grab_screen_image,
    is_fullscreen_3d_active,
    is_workstation_locked,
)

logger = logging.getLogger(__name__)


def compute_frame_signature(img: Image.Image) -> Tuple[int, bytes]:
    """Compute clock-masked 64-bit dHash and 64x36 grayscale luma buffer (pure Pillow)."""
    gray = img.convert("L")
    small = gray.resize((64, 36), Image.Resampling.BILINEAR)
    # Mask top-center Ubuntu panel clock & bottom-right tray clock
    draw = ImageDraw.Draw(small)
    draw.rectangle([(26, 0), (38, 2)], fill=0)
    draw.rectangle([(53, 31), (63, 35)], fill=0)
    luma_bytes = small.tobytes()

    dh = bytearray(gray.resize((9, 8), Image.Resampling.BILINEAR).tobytes())
    dh[7 * 9 + 7] = 0
    dh[7 * 9 + 8] = 0
    val = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            val = (val << 1) | (1 if dh[base + col + 1] > dh[base + col] else 0)
    return val, luma_bytes


def compare_frame_signatures(
    prev_hash: int, prev_luma: bytes, new_hash: int, new_luma: bytes
) -> Tuple[int, float]:
    hamming = (int(prev_hash) ^ int(new_hash)).bit_count()
    n = min(len(new_luma), len(prev_luma))
    if n == 0:
        return hamming, 100.0
    changed = sum(1 for a, b in zip(new_luma, prev_luma) if abs(a - b) > 12)
    return hamming, round((changed * 100.0) / n, 3)


class VisualCaptureService:
    """Adaptive multi-monitor capture with pure-Pillow perceptual deduplication & guardrails."""

    def __init__(self, config, storage, bus=None, telemetry=None):
        self.config = config
        self.storage = storage
        self.bus = bus
        self.telemetry = telemetry

        self.running = False
        self.paused = False
        self.display_locked = False
        self.suspend_until: float = 0.0
        self.last_error: str = ""
        self.last_capture_ts: float = 0.0
        self.current_interval: float = float(config.get("capture.adaptive_min_sec", 3))

        self._last_sig: Dict[int, Tuple[int, bytes, int, float]] = {}
        self._wake_event: Optional[asyncio.Event] = None
        self._task: Optional[asyncio.Task] = None

    def _burn_timestamp_hud(self, img: Image.Image, win_info: Dict[str, Any]) -> Image.Image:
        out = img.copy()
        draw = ImageDraw.Draw(out)
        ts_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        label = f" {ts_str} | {win_info.get('process_name', 'Unknown')} "
        try:
            font = ImageFont.load_default()
        except Exception:
            font = None
        draw.rectangle([(8, 8), (8 + len(label) * 7, 28)], fill=(0, 0, 0))
        draw.text((12, 12), label, fill=(0, 255, 160), font=font)
        return out

    def process_captured_image(
        self,
        image: Image.Image,
        monitor_id: int = 1,
        win_info: Optional[Dict[str, Any]] = None,
        url: str = "",
        session_id: Optional[int] = None,
        monitor_group_id: str = "",
        force_save: bool = False,
        now_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        now = float(now_ts if now_ts is not None else time.time())
        w_info = win_info or {
            "hwnd": 0,
            "pid": 0,
            "process_name": "Unknown",
            "title": "Unknown",
        }
        guardrail = evaluate_guardrails(self.config, w_info, url=url)
        if guardrail["excluded"] and not force_save:
            return {"status": "skipped_guardrail", "reason": guardrail["reason"], "timestamp": now}

        dhash, luma = compute_frame_signature(image)
        dedup_on = bool(self.config.get("capture.dedup_enabled", True)) and not force_save
        threshold_pct = float(self.config.get("capture.dedup_threshold_pct", 0.8))

        pct_changed = 100.0
        hamming = 64
        prev = self._last_sig.get(int(monitor_id))
        if prev is not None:
            prev_hash, prev_luma, prev_fid, _prev_ts = prev
            hamming, pct_changed = compare_frame_signatures(prev_hash, prev_luma, dhash, luma)
            if dedup_on and hamming <= 4 and pct_changed < threshold_pct:
                self.storage.extend_frame_duration(prev_fid, now, add_repeats=1)
                self._last_sig[int(monitor_id)] = (prev_hash, prev_luma, prev_fid, now)
                max_i = float(self.config.get("capture.adaptive_max_sec", 30))
                self.current_interval = min(max_i, self.current_interval * 1.5)
                return {
                    "status": "deduplicated",
                    "frame_id": prev_fid,
                    "hamming": hamming,
                    "diff_score": pct_changed,
                    "timestamp": now,
                }

        to_store = self._burn_timestamp_hud(image, w_info) if bool(self.config.get("capture.draw_timestamp", False)) else image
        frame_id = self.storage.save_frame(
            image=to_store,
            timestamp=now,
            window_title=str(w_info.get("title") or "Unknown"),
            process_name=str(w_info.get("process_name") or "Unknown"),
            url=str(url or ""),
            monitor_id=int(monitor_id),
            capture_group_id=monitor_group_id,
            diff_score=pct_changed,
            dhash=f"{dhash:016x}",
            session_id=session_id,
        )
        self._last_sig[int(monitor_id)] = (dhash, luma, frame_id, now)
        self.last_capture_ts = now
        self.current_interval = float(self.config.get("capture.adaptive_min_sec", 3))
        return {
            "status": "stored",
            "frame_id": frame_id,
            "monitor_id": int(monitor_id),
            "diff_score": pct_changed,
            "timestamp": now,
        }

    def _grab_monitors_sync(self, active_hwnd: int) -> List[Tuple[int, Image.Image]]:
        if detect_session_backend() == "headless":
            return []
        mode = str(self.config.get("capture.monitor_mode", "active")).lower()
        selected = self.config.get("capture.selected_monitors", [1]) or [1]
        grabs: List[Tuple[int, Image.Image]] = []

        if mode == "stitched":
            im = grab_screen_image(0, mode="stitched")
            if im is not None:
                grabs.append((0, im))
        elif mode == "all_separate":
            mons = get_monitors()
            targets = [int(i) for i in selected if 1 <= int(i) <= max(1, len(mons))] or [1]
            for idx in targets:
                im = grab_screen_image(idx, mode="active")
                if im is not None:
                    grabs.append((idx, im))
        else:
            mons = get_monitors()
            idx = get_monitor_index_for_hwnd(active_hwnd, mons)
            im = grab_screen_image(idx, mode="active")
            if im is not None:
                grabs.append((idx, im))

        if grabs:
            self.display_locked = False
            self.last_error = ""
        else:
            self.display_locked = True
            self.last_error = "Display unavailable (headless/locked/Wayland helper missing)."
        return grabs

    async def capture_once(self, force_save: bool = False) -> Dict[str, Any]:
        win_info = (
            self.telemetry.current_window
            if self.telemetry is not None and self.telemetry.current_window.get("hwnd")
            else await asyncio.to_thread(get_foreground_window_info)
        )
        url = self.telemetry.current_url if self.telemetry is not None else ""
        sess_id = self.telemetry.current_session_id if self.telemetry is not None else None
        grabs = await asyncio.to_thread(self._grab_monitors_sync, int(win_info.get("hwnd") or 0))
        if not grabs:
            return {"status": "no_display", "results": []}

        group_id = uuid.uuid4().hex[:10] if len(grabs) > 1 else ""
        results: List[Dict[str, Any]] = []
        for mon_id, img in grabs:
            res = await asyncio.to_thread(
                self.process_captured_image, img, mon_id, win_info, url, sess_id, group_id, force_save
            )
            results.append(res)
            if res.get("status") == "stored" and self.bus is not None:
                await self.bus.publish(
                    "frame_stored",
                    {
                        "frame_id": res["frame_id"],
                        "timestamp": res["timestamp"],
                        "monitor_id": mon_id,
                        "process_name": win_info.get("process_name", "Unknown"),
                        "title": win_info.get("title", "Unknown"),
                        "url": url,
                    },
                )
        return {"status": "ok", "results": results}

    async def _on_window_changed(self, _event: Dict[str, Any]) -> None:
        if self._wake_event is None or self.paused:
            return
        await asyncio.sleep(0.35)
        self._wake_event.set()

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.paused = False
        self._wake_event = asyncio.Event()
        if self.bus is not None:
            self.bus.subscribe("window_changed", self._on_window_changed)
        self._task = asyncio.create_task(self._capture_loop())
        logger.info("Linux VisualCaptureService started (backend=%s).", detect_session_backend())

    async def stop(self) -> None:
        self.running = False
        if self.bus is not None:
            self.bus.unsubscribe("window_changed", self._on_window_changed)
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Linux VisualCaptureService stopped.")

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False
        self.suspend_until = 0.0
        if self._wake_event is not None:
            self._wake_event.set()

    def suspend(self, seconds: float) -> float:
        self.suspend_until = time.time() + max(0.0, float(seconds))
        return self.suspend_until

    def suspend_for(self, minutes: float) -> float:
        return self.suspend(float(minutes) * 60.0)

    def get_status(self) -> Dict[str, Any]:
        now = time.time()
        return {
            "running": self.running,
            "paused": self.paused,
            "suspended": now < self.suspend_until,
            "suspend_remaining_sec": max(0, int(self.suspend_until - now)),
            "display_locked": self.display_locked,
            "backend": detect_session_backend(),
            "current_interval_sec": round(self.current_interval, 1),
            "last_capture_ts": self.last_capture_ts,
            "last_error": self.last_error,
        }

    async def _capture_loop(self) -> None:
        while self.running:
            try:
                now = time.time()
                if self.paused or now < self.suspend_until or detect_session_backend() == "headless":
                    await asyncio.sleep(2.0)
                    continue
                if await asyncio.to_thread(is_workstation_locked):
                    self.display_locked = True
                    await asyncio.sleep(3.0)
                    continue
                if bool(self.config.get("guardrails.fullscreen_game_throttle_enabled", False)):
                    if await asyncio.to_thread(is_fullscreen_3d_active):
                        await asyncio.sleep(10.0)
                        continue
                await self.capture_once(force_save=False)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.last_error = str(exc)
                logger.error("Capture loop error: %s", exc, exc_info=True)

            wait_sec = max(1.0, float(self.current_interval))
            if self._wake_event is not None:
                self._wake_event.clear()
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=wait_sec)
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(wait_sec)
