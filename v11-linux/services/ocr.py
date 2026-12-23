"""Linux-native OCR pipeline: Tesseract primary + optional RapidOCR fallback.

Produces identical `[word, x, y, w, h]` normalized [0..1] bounding boxes so the
Owner Hub's Live Text drag-to-copy, search spotlighting & redaction UI work unchanged.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import shutil
import time
from typing import Any, List, Optional, Tuple

from PIL import Image

logger = logging.getLogger(__name__)

try:
    import psutil
except Exception:
    psutil = None

try:
    import pytesseract
    from pytesseract import Output as _TessOutput
except Exception:
    pytesseract = None
    _TessOutput = None

try:
    from rapidocr_onnxruntime import RapidOCR as _RapidOCR
except Exception:
    _RapidOCR = None


class OCRService:
    """Async DB-backed OCR worker with Tesseract -> RapidOCR fallback."""

    def __init__(self, config, bus=None, storage=None):
        self.config = config
        self.bus = bus
        self.storage = storage
        self.active_engine: str = "none"
        self.last_error: str = ""
        self.last_latency_ms: float = 0.0
        self.processed_count: int = 0
        self.running: bool = False

        self._rapid = None
        self._tess_ready = False
        self._queue: Optional[asyncio.PriorityQueue] = None
        self._queued_ids: set[int] = set()
        self._worker_task: Optional[asyncio.Task] = None

    def _setup_tesseract(self) -> bool:
        if pytesseract is None:
            return False
        candidates = [
            (self.config.get("ocr.tesseract_cmd") or "").strip(),
            shutil.which("tesseract") or "",
            "/usr/bin/tesseract",
            "/usr/local/bin/tesseract",
        ]
        for c in candidates:
            if c and os.path.exists(c):
                pytesseract.pytesseract.tesseract_cmd = c
                self._tess_ready = True
                return True
        self._tess_ready = False
        return False

    def init_engine(self) -> str:
        preferred = str(self.config.get("ocr.preferred_engine", "tesseract")).lower()
        order = [preferred] + [e for e in ("tesseract", "rapidocr") if e != preferred]
        for eng in order:
            if eng == "tesseract" and pytesseract is not None:
                if self._setup_tesseract():
                    self.active_engine = "tesseract"
                    self.last_error = ""
                    return "tesseract"
            elif eng == "rapidocr" and _RapidOCR is not None:
                try:
                    if self._rapid is None:
                        self._rapid = _RapidOCR()
                    self.active_engine = "rapidocr"
                    self.last_error = ""
                    return "rapidocr"
                except Exception as exc:
                    self.last_error = str(exc)
        self.active_engine = "none"
        return "none"

    def extract_sync(self, img: Image.Image) -> Tuple[str, List[List[Any]], str]:
        if self.active_engine == "none":
            self.init_engine()
        t0 = time.perf_counter()
        try:
            if self.active_engine == "tesseract" and pytesseract is not None and self._tess_ready:
                rgb = img.convert("RGB")
                w, h = max(1, rgb.width), max(1, rgb.height)
                data = pytesseract.image_to_data(rgb, output_type=_TessOutput.DICT)
                words: List[str] = []
                boxes: List[List[Any]] = []
                n = len(data.get("text", []))
                for i in range(n):
                    wt = str(data["text"][i] or "").strip()
                    if not wt:
                        continue
                    try:
                        conf = float(data["conf"][i])
                    except (ValueError, TypeError):
                        conf = 0.0
                    if conf < 20.0:
                        continue
                    words.append(wt)
                    x = int(data["left"][i])
                    y = int(data["top"][i])
                    bw = int(data["width"][i])
                    bh = int(data["height"][i])
                    boxes.append([wt, round(x / w, 4), round(y / h, 4), round(bw / w, 4), round(bh / h, 4)])
                self.last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                self.processed_count += 1
                return " ".join(words).strip(), boxes, "tesseract"

            if self.active_engine == "rapidocr" and self._rapid is not None:
                import numpy as np

                rgb = img.convert("RGB")
                w, h = max(1, rgb.width), max(1, rgb.height)
                result, _ = self._rapid(np.asarray(rgb))
                lines: List[str] = []
                boxes = []
                if result:
                    for item in result:
                        poly, txt, _conf = item
                        lines.append(str(txt))
                        xs = [p[0] for p in poly]
                        ys = [p[1] for p in poly]
                        x0, x1 = min(xs), max(xs)
                        y0, y1 = min(ys), max(ys)
                        boxes.append(
                            [str(txt), round(x0 / w, 4), round(y0 / h, 4), round((x1 - x0) / w, 4), round((y1 - y0) / h, 4)]
                        )
                self.last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                self.processed_count += 1
                return "\n".join(lines).strip(), boxes, "rapidocr"
        except Exception as exc:
            self.last_error = str(exc)
            logger.debug("Linux OCR extract error (%s): %s", self.active_engine, exc)
        return "", [], "none"

    def _should_throttle(self) -> bool:
        if psutil is None:
            return False
        try:
            max_cpu = float(self.config.get("ocr.cpu_throttle_pct", 80.0))
            if psutil.cpu_percent(interval=None) >= max_cpu:
                return True
            if bool(self.config.get("ocr.pause_on_battery", False)):
                batt = psutil.sensors_battery()
                if batt is not None and not batt.power_plugged:
                    return True
        except Exception:
            pass
        return False

    def get_status(self) -> dict:
        counts = self.storage.get_ocr_counts() if self.storage is not None else {}
        return {
            "running": self.running,
            "enabled": bool(self.config.get("ocr.enabled", True)),
            "active_engine": self.active_engine,
            "last_latency_ms": self.last_latency_ms,
            "processed_count": self.processed_count,
            "last_error": self.last_error,
            "counts": counts,
        }

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._queue = asyncio.PriorityQueue()
        if self.config.get("ocr.enabled", True):
            await asyncio.to_thread(self.init_engine)
        if self.bus is not None:
            self.bus.subscribe("frame_stored", self._on_frame_stored)
        self._worker_task = asyncio.create_task(self._worker_loop())
        logger.info("Linux OCRService started (engine=%s).", self.active_engine)

    async def stop(self) -> None:
        self.running = False
        if self.bus is not None:
            self.bus.unsubscribe("frame_stored", self._on_frame_stored)
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None
        logger.info("Linux OCRService stopped.")

    async def _on_frame_stored(self, event: dict) -> None:
        fid = event.get("frame_id")
        if fid:
            await self.enqueue(int(fid), priority=0)

    async def enqueue(self, frame_id: int, priority: int = 1) -> None:
        if self._queue is None or frame_id in self._queued_ids:
            return
        self._queued_ids.add(frame_id)
        await self._queue.put((priority, frame_id))

    async def _worker_loop(self) -> None:
        while self.running:
            try:
                if not self.config.get("ocr.enabled", True):
                    await asyncio.sleep(2.0)
                    continue
                if self._should_throttle():
                    await asyncio.sleep(3.0)
                    continue

                frame_id: Optional[int] = None
                if self._queue is not None and not self._queue.empty():
                    _, frame_id = await self._queue.get()
                    self._queued_ids.discard(frame_id)
                elif self.storage is not None:
                    pending = await asyncio.to_thread(self.storage.get_pending_ocr_frames, 5)
                    if pending:
                        frame_id = int(pending[0]["id"])
                    else:
                        await asyncio.sleep(2.0)
                        continue
                else:
                    await asyncio.sleep(2.0)
                    continue

                if frame_id is None or self.storage is None:
                    continue

                raw_bytes, _mime = await asyncio.to_thread(self.storage.get_frame_image_bytes, frame_id, False)
                if not raw_bytes:
                    await asyncio.to_thread(self.storage.update_ocr_result, frame_id, "", [], "none", 2)
                    continue
                img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")

                text, boxes, eng = await asyncio.to_thread(self.extract_sync, img)
                status = 1 if eng != "none" else 2
                await asyncio.to_thread(self.storage.update_ocr_result, frame_id, text, boxes, eng, status)
                if self.bus is not None:
                    await self.bus.publish(
                        "ocr_completed",
                        {"frame_id": frame_id, "engine": eng, "text_len": len(text), "box_count": len(boxes)},
                    )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("OCR worker error: %s", exc, exc_info=True)
                await asyncio.sleep(1.0)
