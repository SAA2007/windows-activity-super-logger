"""Async DB-queued OCR Service for Super Logger v11.

Primary Engine:
  - Native Windows WinRT OCR (`Windows.Media.Ocr`) via a persistent warm PowerShell
    worker process communicating over UTF-8 stdin/stdout JSON lines (zero per-frame
    cold spawn, zero external installer, exact normalized word bounding boxes!).
Fallbacks:
  - RapidOCR (`rapidocr_onnxruntime`) if installed
  - Tesseract (`pytesseract.image_to_data`) TSV with bounding boxes
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

logger = logging.getLogger(__name__)

try:
    import psutil
except Exception:
    psutil = None

try:
    from rapidocr_onnxruntime import RapidOCR as _RapidOCR
except Exception:
    _RapidOCR = None

try:
    import pytesseract
    from pytesseract import Output as _TessOutput
except Exception:
    pytesseract = None
    _TessOutput = None


_WINRT_WORKER_PS = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.DataWriter, Windows.Foundation, ContentType = WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1
})[0]

function Await-WinRt($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) {
    $lang = New-Object Windows.Globalization.Language('en-US')
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
}
if (-not $engine) {
    Write-Output '{"ready":false,"error":"No Windows OCR language pack available"}'
    exit 1
}

Write-Output (@{ ready = $true; lang = $engine.RecognizerLanguage.LanguageTag } | ConvertTo-Json -Compress)

while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ($line -eq 'EXIT') { break }
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    try {
        $bytes = [Convert]::FromBase64String($line)
        $ms = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
        $dw = New-Object Windows.Storage.Streams.DataWriter($ms)
        $dw.WriteBytes($bytes)
        $null = Await-WinRt ($dw.StoreAsync()) ([uint32])
        $ms.Seek(0)
        $dec = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($ms)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $w = [double][Math]::Max(1, $dec.PixelWidth)
        $h = [double][Math]::Max(1, $dec.PixelHeight)
        $bmp = Await-WinRt ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await-WinRt ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        $boxes = New-Object System.Collections.Generic.List[object]
        foreach ($ln in $res.Lines) {
            foreach ($wd in $ln.Words) {
                $r = $wd.BoundingRect
                $boxes.Add(@(
                    $wd.Text,
                    [Math]::Round($r.X / $w, 4),
                    [Math]::Round($r.Y / $h, 4),
                    [Math]::Round($r.Width / $w, 4),
                    [Math]::Round($r.Height / $h, 4)
                ))
            }
        }
        $bmp.Dispose()
        $dw.Dispose()
        $ms.Dispose()
        $textVal = if ($null -ne $res.Text) { $res.Text } else { '' }
        Write-Output (@{ ok = $true; text = $textVal; boxes = $boxes } | ConvertTo-Json -Compress -Depth 4)
    } catch {
        Write-Output (@{ ok = $false; error = $_.Exception.Message; text = ''; boxes = @() } | ConvertTo-Json -Compress)
    }
}
"""


def _image_to_png_bytes(img: Image.Image) -> bytes:
    rgb = img.convert("RGB") if img.mode != "RGB" else img
    buf = io.BytesIO()
    rgb.save(buf, format="PNG")
    return buf.getvalue()


class _WinRTDaemon:
    """Persistent warm PowerShell WinRT OCR worker (zero cold-spawn overhead per frame)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self.ready: bool = False
        self.language: str = ""
        self.last_error: str = ""

    def start(self) -> bool:
        if os.name != "nt":
            self.last_error = "WinRT OCR requires Windows"
            return False
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self.ready:
                return True
            self._stop_locked()
            encoded = base64.b64encode(_WINRT_WORKER_PS.encode("utf-16-le")).decode("ascii")
            try:
                self._proc = subprocess.Popen(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-EncodedCommand",
                        encoded,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                assert self._proc.stdout is not None
                banner = self._proc.stdout.readline().strip()
                if not banner:
                    err = ""
                    if self._proc.stderr:
                        err = self._proc.stderr.read().strip()
                    self.last_error = err or "WinRT worker exited before ready banner"
                    self._stop_locked()
                    return False
                data = json.loads(banner)
                if data.get("ready"):
                    self.ready = True
                    self.language = str(data.get("lang", ""))
                    self.last_error = ""
                    logger.info("WinRT OCR daemon ready (lang=%s).", self.language)
                    return True
                self.last_error = str(data.get("error", "WinRT init failed"))
                self._stop_locked()
                return False
            except Exception as exc:
                self.last_error = str(exc)
                self._stop_locked()
                return False

    def recognize(self, img: Image.Image) -> Tuple[str, List[List[Any]]]:
        png_bytes = _image_to_png_bytes(img)
        b64_line = base64.b64encode(png_bytes).decode("ascii")
        with self._lock:
            if self._proc is None or self._proc.poll() is not None or not self.ready:
                if not self.start():
                    raise RuntimeError(self.last_error or "WinRT OCR daemon unavailable")
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            self._proc.stdin.write(b64_line + "\n")
            self._proc.stdin.flush()
            resp_line = self._proc.stdout.readline().strip()
            if not resp_line:
                self.ready = False
                raise RuntimeError("WinRT OCR worker closed stdout unexpectedly")
            payload = json.loads(resp_line)
            if not payload.get("ok"):
                raise RuntimeError(str(payload.get("error", "WinRT recognize error")))
            raw_boxes = payload.get("boxes") or []
            norm_boxes: List[List[Any]] = []
            for b in raw_boxes:
                if isinstance(b, list) and len(b) >= 5:
                    norm_boxes.append([str(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])])
            return str(payload.get("text") or "").strip(), norm_boxes

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self.ready = False
        if proc is None:
            return
        try:
            if proc.poll() is None:
                if proc.stdin:
                    try:
                        proc.stdin.write("EXIT\n")
                        proc.stdin.flush()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=2.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
        except Exception:
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream:
                try:
                    stream.close()
                except Exception:
                    pass


class OCRService:
    """Decoupled async DB-backed OCR pipeline with WinRT -> RapidOCR -> Tesseract fallback."""

    def __init__(self, config, bus=None, storage=None):
        self.config = config
        self.bus = bus
        self.storage = storage
        self.active_engine: str = "none"
        self.last_error: str = ""
        self.last_latency_ms: float = 0.0
        self.processed_count: int = 0
        self.running: bool = False

        self._winrt = _WinRTDaemon()
        self._rapid = None
        self._tess_ready = False
        self._queue: Optional[asyncio.PriorityQueue] = None
        self._queued_ids: set[int] = set()
        self._worker_task: Optional[asyncio.Task] = None

    def init_engine(self) -> str:
        """Initialize best available OCR backend based on config preference."""
        preferred = str(self.config.get("ocr.preferred_engine", "winrt")).lower()
        order = [preferred] + [e for e in ("winrt", "rapidocr", "tesseract") if e != preferred]

        for eng in order:
            if eng == "winrt" and os.name == "nt":
                if self._winrt.start():
                    self.active_engine = "winrt"
                    self.last_error = ""
                    return "winrt"
            elif eng == "rapidocr" and _RapidOCR is not None:
                try:
                    if self._rapid is None:
                        self._rapid = _RapidOCR()
                    self.active_engine = "rapidocr"
                    self.last_error = ""
                    return "rapidocr"
                except Exception as exc:
                    self.last_error = str(exc)
            elif eng == "tesseract" and pytesseract is not None:
                if self._setup_tesseract():
                    self.active_engine = "tesseract"
                    self.last_error = ""
                    return "tesseract"

        self.active_engine = "none"
        return "none"

    def _setup_tesseract(self) -> bool:
        if pytesseract is None:
            return False
        candidates = [
            (self.config.get("ocr.tesseract_cmd") or "").strip(),
            shutil.which("tesseract") or "",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ]
        for c in candidates:
            if c and os.path.exists(c):
                pytesseract.pytesseract.tesseract_cmd = c
                self._tess_ready = True
                return True
        self._tess_ready = False
        return False

    def extract_sync(self, img: Image.Image) -> Tuple[str, List[List[Any]], str]:
        """Run OCR synchronously on a PIL.Image and return (text, norm_boxes, engine_name)."""
        if self.active_engine == "none":
            self.init_engine()
        t0 = time.perf_counter()
        try:
            if self.active_engine == "winrt":
                text, boxes = self._winrt.recognize(img)
                return text, boxes, "winrt"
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
                            [
                                str(txt),
                                round(x0 / w, 4),
                                round(y0 / h, 4),
                                round((x1 - x0) / w, 4),
                                round((y1 - y0) / h, 4),
                            ]
                        )
                return "\n".join(lines).strip(), boxes, "rapidocr"
            if self.active_engine == "tesseract" and pytesseract is not None and self._tess_ready:
                rgb = img.convert("RGB")
                w, h = max(1, rgb.width), max(1, rgb.height)
                data = pytesseract.image_to_data(rgb, output_type=_TessOutput.DICT)
                words: List[str] = []
                boxes = []
                n = len(data.get("text", []))
                for i in range(n):
                    wt = str(data["text"][i] or "").strip()
                    if not wt:
                        continue
                    words.append(wt)
                    boxes.append(
                        [
                            wt,
                            round(float(data["left"][i]) / w, 4),
                            round(float(data["top"][i]) / h, 4),
                            round(float(data["width"][i]) / w, 4),
                            round(float(data["height"][i]) / h, 4),
                        ]
                    )
                return " ".join(words).strip(), boxes, "tesseract"
            return "", [], "none"
        except Exception as exc:
            self.last_error = str(exc)
            logger.error("OCR extraction failed (%s): %s", self.active_engine, exc)
            return "", [], self.active_engine
        finally:
            self.last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._queue = asyncio.PriorityQueue()
        await asyncio.to_thread(self.init_engine)
        if self.bus is not None:
            self.bus.subscribe("frame_stored", self._on_frame_stored)
        await self.requeue_pending_from_db()
        self._worker_task = asyncio.create_task(self._worker_loop())
        logger.info("OCRService v11 started (engine=%s).", self.active_engine)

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
        await asyncio.to_thread(self._winrt.stop)
        logger.info("OCRService v11 stopped.")

    async def enqueue_frame(self, frame_id: int, timestamp: float) -> None:
        if self._queue is None or frame_id in self._queued_ids:
            return
        self._queued_ids.add(frame_id)
        # Negative timestamp gives newest-first priority
        await self._queue.put((-float(timestamp), int(frame_id)))

    async def requeue_pending_from_db(self, limit: int = 200) -> int:
        if self.storage is None:
            return 0
        pending = await asyncio.to_thread(self.storage.get_pending_ocr_frames, limit)
        for row in pending:
            await self.enqueue_frame(int(row["id"]), float(row["timestamp"]))
        return len(pending)

    async def _on_frame_stored(self, event_data: Dict[str, Any]) -> None:
        if not self.config.get("ocr.enabled", True):
            return
        fid = event_data.get("frame_id")
        ts = event_data.get("timestamp", time.time())
        if fid is not None:
            await self.enqueue_frame(int(fid), float(ts))

    def _should_throttle(self) -> bool:
        if not self.config.get("ocr.enabled", True):
            return True
        if psutil is not None:
            try:
                cpu_limit = float(self.config.get("ocr.cpu_throttle_pct", 80.0))
                if psutil.cpu_percent(interval=None) > cpu_limit:
                    return True
                if self.config.get("ocr.pause_on_battery", False):
                    batt = psutil.sensors_battery()
                    if batt is not None and not batt.power_plugged:
                        return True
            except Exception:
                pass
        return False

    async def _worker_loop(self) -> None:
        assert self._queue is not None
        while self.running:
            try:
                if self._should_throttle():
                    await asyncio.sleep(0.75)
                    continue
                try:
                    _prio, frame_id = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                self._queued_ids.discard(frame_id)

                if self.storage is None:
                    continue
                img_bytes, _ = await asyncio.to_thread(
                    self.storage.get_frame_image_bytes, frame_id, False
                )
                if not img_bytes:
                    await asyncio.to_thread(
                        self.storage.update_ocr_result, frame_id, "", [], self.active_engine, 2
                    )
                    continue
                img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
                text, boxes, eng = await asyncio.to_thread(self.extract_sync, img)
                status = 1 if eng != "none" else -1
                await asyncio.to_thread(
                    self.storage.update_ocr_result, frame_id, text, boxes, eng, status
                )
                self.processed_count += 1
                if self.bus is not None:
                    await self.bus.publish(
                        "ocr_completed",
                        {
                            "frame_id": frame_id,
                            "engine": eng,
                            "word_count": len(boxes),
                            "latency_ms": self.last_latency_ms,
                        },
                    )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("OCR worker error: %s", exc, exc_info=True)
                await asyncio.sleep(0.2)

    def get_status(self) -> Dict[str, Any]:
        counts = self.storage.get_ocr_counts() if self.storage is not None else {}
        return {
            "enabled": bool(self.config.get("ocr.enabled", True)),
            "active_engine": self.active_engine,
            "winrt_ready": self._winrt.ready,
            "winrt_language": self._winrt.language,
            "queue_size": self._queue.qsize() if self._queue is not None else 0,
            "processed_session": self.processed_count,
            "last_latency_ms": self.last_latency_ms,
            "last_error": self.last_error,
            **counts,
        }
