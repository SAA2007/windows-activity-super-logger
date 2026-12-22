"""Event-driven, multi-monitor, taskbar-clock-masked dHash deduplicated capture service."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageGrab

from core.win32_utils import (
    evaluate_guardrails,
    get_foreground_window_info,
    get_monitor_index_for_hwnd,
    get_monitors,
    is_fullscreen_3d_active,
    is_workstation_locked,
)

logger = logging.getLogger(__name__)

try:
    import mss
except Exception:
    mss = None


def compute_frame_signature(img: Image.Image) -> Tuple[int, bytes]:
    """Compute taskbar-clock-masked 64-bit dHash and 64x36 grayscale luma buffer (pure Pillow)."""
    gray = img.convert("L")
    small = gray.resize((64, 36), Image.Resampling.BILINEAR)
    # Mask bottom-right taskbar clock region so ticking minutes don't trigger false captures
    ImageDraw.Draw(small).rectangle([(53, 31), (63, 35)], fill=0)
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
    prev_hash: int,
    prev_luma: bytes,
    new_hash: int,
    new_luma: bytes,
) -> Tuple[int, float]:
    """Return (hamming_distance, pct_changed_pixels)."""
    hamming = (int(prev_hash) ^ int(new_hash)).bit_count()
    n = min(len(new_luma), len(prev_luma))
    if n == 0:
        return hamming, 100.0
    changed = sum(1 for a, b in zip(new_luma, prev_luma) if abs(a - b) > 12)
    pct_changed = (changed * 100.0) / n
    return hamming, round(pct_changed, 3)


class VisualCaptureService:
    """Multi-monitor adaptive capture with perceptual deduplication & toggleable guardrails."""

    def __init__(self, config, storage, bus=None, telemetry=None):
        self.config = config
        self.storage = storage
        self.bus = bus
        self.telemetry = telemetry

        self.running = False
        self.paused = False
        self.display_locked = False
        self.suspend_until: float = 0.0
        self.capture_count: int = 0
        self.dedup_saved_count: int = 0
        self.guardrail_skipped_count: int = 0
        self.last_capture_ts: Optional[float] = None
        self.last_error: str = ""

        self._last_by_monitor: Dict[int, Dict[str, Any]] = {}
        self._static_streak: int = 0
        self._task: Optional[asyncio.Task] = None
        self._wake_event: Optional[asyncio.Event] = None

    def _draw_timestamp_badge(self, img: Image.Image, ts: float) -> Image.Image:
        out = img.copy()
        try:
            draw = ImageDraw.Draw(out)
            try:
                font = ImageFont.truetype("arial.ttf", 20)
            except Exception:
                font = ImageFont.load_default()
            ts_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
            draw.rectangle([(8, 8), (242, 36)], fill=(0, 0, 0))
            draw.text((14, 12), ts_str, fill=(0, 255, 102), font=font)
        except Exception:
            pass
        return out

    def process_captured_image(
        self,
        img: Image.Image,
        monitor_id: int,
        win_info: Dict[str, Any],
        url: str = "",
        session_id: Optional[int] = None,
        capture_group_id: str = "",
        force_save: bool = False,
        ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Apply guardrails, dHash deduplication, and persist new or extended frame."""
        now_ts = float(ts if ts is not None else time.time())
        if not force_save:
            guardrails = evaluate_guardrails(self.config, win_info, url=url)
            if guardrails["excluded"]:
                self.guardrail_skipped_count += 1
                return {"status": "skipped_guardrail", "reason": guardrails["reason"]}

        dhash_int, luma = compute_frame_signature(img)
        dedup_on = bool(self.config.get("capture.dedup_enabled", True))
        threshold_pct = float(self.config.get("capture.dedup_threshold_pct", 0.8))
        prev = self._last_by_monitor.get(int(monitor_id))
        pct_changed = 100.0
        hamming = 64

        if not force_save and dedup_on and prev is not None:
            hamming, pct_changed = compare_frame_signatures(
                prev["dhash"], prev["luma"], dhash_int, luma
            )
            if hamming <= 2 and pct_changed < threshold_pct:
                self.storage.extend_frame_duration(prev["frame_id"], now_ts, add_repeats=1)
                prev["last_ts"] = now_ts
                self.dedup_saved_count += 1
                self._static_streak += 1
                return {
                    "status": "deduplicated",
                    "frame_id": prev["frame_id"],
                    "hamming": hamming,
                    "diff_score": pct_changed,
                }

        self._static_streak = 0
        final_img = (
            self._draw_timestamp_badge(img, now_ts)
            if bool(self.config.get("capture.draw_timestamp", False))
            else img
        )
        fid = self.storage.save_frame(
            image=final_img,
            timestamp=now_ts,
            window_title=str(win_info.get("title") or "Unknown"),
            process_name=str(win_info.get("process_name") or "Unknown"),
            url=url,
            monitor_id=int(monitor_id),
            dhash=f"{dhash_int:016x}",
            diff_score=pct_changed,
            capture_group_id=capture_group_id,
            session_id=session_id,
            ocr_status=0,
        )
        if fid is None:
            return {"status": "error", "error": "Failed saving frame"}

        self._last_by_monitor[int(monitor_id)] = {
            "frame_id": fid,
            "dhash": dhash_int,
            "luma": luma,
            "last_ts": now_ts,
        }
        self.capture_count += 1
        self.last_capture_ts = now_ts
        return {
            "status": "stored",
            "frame_id": fid,
            "monitor_id": int(monitor_id),
            "diff_score": pct_changed,
            "timestamp": now_ts,
        }

    def _grab_monitors_sync(self, active_hwnd: int) -> List[Tuple[int, Image.Image]]:
        mode = str(self.config.get("capture.monitor_mode", "active")).lower()
        selected = self.config.get("capture.selected_monitors", [1]) or [1]
        grabs: List[Tuple[int, Image.Image]] = []

        if mss is not None:
            try:
                with mss.mss() as sct:
                    n_phys = len(sct.monitors) - 1
                    if n_phys <= 0:
                        return []
                    if mode == "stitched":
                        raw = sct.grab(sct.monitors[0])
                        grabs.append((0, Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")))
                    elif mode == "all_separate":
                        targets = [int(i) for i in selected if 1 <= int(i) <= n_phys]
                        if not targets:
                            targets = list(range(1, n_phys + 1))
                        for idx in targets:
                            raw = sct.grab(sct.monitors[idx])
                            grabs.append((idx, Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")))
                    else:
                        mons = [
                            {
                                "index": i,
                                "left": m["left"],
                                "top": m["top"],
                                "width": m["width"],
                                "height": m["height"],
                            }
                            for i, m in enumerate(sct.monitors[1:], start=1)
                        ]
                        idx = get_monitor_index_for_hwnd(active_hwnd, mons)
                        idx = max(1, min(n_phys, idx))
                        raw = sct.grab(sct.monitors[idx])
                        grabs.append((idx, Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")))
                if self.display_locked:
                    self.display_locked = False
                    self.last_error = ""
                return grabs
            except Exception as exc:
                logger.debug("mss grab failed, trying ImageGrab fallback: %s", exc)

        try:
            img = ImageGrab.grab(all_screens=(mode == "stitched")).convert("RGB")
            grabs.append((0 if mode == "stitched" else 1, img))
            self.display_locked = False
            self.last_error = ""
        except Exception as exc:
            self.display_locked = True
            self.last_error = f"Display unavailable/locked: {exc}"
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
                self.process_captured_image,
                img,
                mon_id,
                win_info,
                url,
                sess_id,
                group_id,
                force_save,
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
        await asyncio.sleep(0.35)  # Debounce rapid Alt+Tab bursts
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
        logger.info("VisualCaptureService started.")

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
        logger.info("VisualCaptureService stopped.")

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False
        self.suspend_until = 0.0
        if self._wake_event is not None:
            self._wake_event.set()

    def suspend(self, seconds: int) -> None:
        self.suspend_until = time.time() + max(0, int(seconds))

    async def _capture_loop(self) -> None:
        assert self._wake_event is not None
        while self.running:
            try:
                now = time.time()
                if self.paused or now < self.suspend_until:
                    await asyncio.sleep(1.0)
                    continue
                if is_workstation_locked():
                    self.display_locked = True
                    await asyncio.sleep(2.0)
                    continue
                if self.telemetry is not None and self.telemetry.is_afk:
                    await asyncio.sleep(1.5)
                    continue

                await self.capture_once(force_save=False)

                if bool(self.config.get("guardrails.fullscreen_game_throttle_enabled", False)) and is_fullscreen_3d_active():
                    wait_sec = 120.0
                else:
                    min_s = float(self.config.get("capture.adaptive_min_sec", 3))
                    max_s = float(self.config.get("capture.adaptive_max_sec", 30))
                    wait_sec = min(max_s, min_s * (1.5 ** min(self._static_streak, 10)))

                self._wake_event.clear()
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=wait_sec)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.last_error = str(exc)
                logger.error("Capture loop error: %s", exc, exc_info=True)
                await asyncio.sleep(2.0)

    def get_status(self) -> Dict[str, Any]:
        now = time.time()
        rem = max(0, int(self.suspend_until - now)) if self.suspend_until > now else 0
        return {
            "running": self.running,
            "active": self.running and not self.paused and not self.display_locked and rem == 0,
            "paused": self.paused,
            "display_locked": self.display_locked,
            "suspended_remaining_sec": rem,
            "capture_count": self.capture_count,
            "dedup_saved_count": self.dedup_saved_count,
            "guardrail_skipped_count": self.guardrail_skipped_count,
            "last_capture_ts": self.last_capture_ts,
            "last_error": self.last_error,
            "monitors": get_monitors(),
        }
