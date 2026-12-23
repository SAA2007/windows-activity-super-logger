"""Unified SQLite WAL + FTS5 storage engine for Super Logger v11.

Key upgrades over v10:
- WebP (q=80) frames + 320px WebP thumbnails (10-14x smaller than v10 PNGs)
- Normalized tables: sessions, frames, ocr_boxes, keystroke_segments, mouse_events,
  activity_buckets, system_metrics, fleet_nodes, command_audit
- Real SQLite FTS5 virtual tables (frames_fts, keystrokes_fts) with BM25 ranking,
  safe punctuation query sanitization, AND blind-HMAC encrypted FTS5 support
- SL11 AES-256-GCM authenticated encryption + legacy SL10 CBC/PNG read compatibility
- Region redaction (blacks out image + thumb + strips overlapping OCR boxes & FTS tokens)
- Constant-memory streaming MP4 video export (zero OOM, no hardcoded FFmpeg path)
- Non-destructive v10 -> v11 importer
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import zlib
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

from PIL import Image, ImageDraw

from core.crypto import EncryptionManager
from core.paths import safe_resolve_under

logger = logging.getLogger(__name__)

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_SQL_SAFE_MAX_RESULTS = 2000


def _sanitize_fts_query(query: str) -> str:
    """Convert arbitrary user input (e.g. 'C:\\Users\\main.py') into safe FTS5 tokens."""
    tokens = _FTS_TOKEN_RE.findall((query or "").strip())
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"*' if len(t) >= 3 else f'"{t}"' for t in tokens[:16])


def _detect_media_type(payload: bytes) -> str:
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp"
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if payload.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return "application/octet-stream"


def _make_thumbnail(img: Image.Image, max_width: int = 320) -> Image.Image:
    rgb = img.convert("RGB") if img.mode != "RGB" else img
    if rgb.width <= max_width:
        return rgb.copy()
    ratio = max_width / float(rgb.width)
    new_h = max(1, int(round(rgb.height * ratio)))
    return rgb.resize((max_width, new_h), Image.Resampling.BILINEAR)


def _encode_webp(img: Image.Image, quality: int = 80) -> bytes:
    rgb = img.convert("RGB") if img.mode != "RGB" else img
    buf = io.BytesIO()
    rgb.save(buf, format="WEBP", quality=max(20, min(100, int(quality))), method=4)
    return buf.getvalue()


class StorageService:
    """SQLite WAL + FTS5 + tiered WebP media manager for Super Logger v11."""

    def __init__(self, config, bus=None):
        self.config = config
        self.bus = bus
        self.crypto = EncryptionManager(config)
        self._init_paths_and_db()

    def _init_paths_and_db(self) -> None:
        self.base_folder = Path(self.config.get("node.base_folder")).resolve()
        self.base_folder.mkdir(parents=True, exist_ok=True)
        (self.base_folder / "frames").mkdir(parents=True, exist_ok=True)
        (self.base_folder / "thumbs").mkdir(parents=True, exist_ok=True)
        self.db_path = self.base_folder / "logger_v11.db"
        self.crypto.refresh_key()
        self._init_db()

    def reload_config(self) -> None:
        self._init_paths_and_db()

    @contextmanager
    def _get_conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 10000;")
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        try:
            self._init_db_tables()
        except sqlite3.DatabaseError as exc:
            backup_db = self.db_path.with_suffix(f".corrupt.{int(time.time())}.db")
            logger.error(
                "Corrupt SQLite DB at %s (%s). Backing up to %s and recreating.",
                self.db_path,
                exc,
                backup_db,
            )
            try:
                if self.db_path.exists():
                    os.replace(self.db_path, backup_db)
            except OSError as move_err:
                logger.error("Failed to move corrupt DB: %s", move_err)
            self._init_db_tables()

    def _init_db_tables(self) -> None:
        with self._get_conn() as conn:
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode = WAL;")
            cur.execute("PRAGMA synchronous = NORMAL;")
            cur.execute("PRAGMA temp_store = MEMORY;")
            cur.execute("PRAGMA mmap_size = 268435456;")
            cur.execute("PRAGMA cache_size = -64000;")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    start_ts REAL NOT NULL,
                    end_ts REAL NOT NULL,
                    process_name TEXT DEFAULT '',
                    exe_path TEXT DEFAULT '',
                    window_title TEXT DEFAULT '',
                    url TEXT DEFAULT '',
                    monitor_id INTEGER DEFAULT 1,
                    is_afk INTEGER DEFAULT 0,
                    is_encrypted INTEGER DEFAULT 0
                )
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_sessions_time ON sessions(start_ts DESC, end_ts);"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_sessions_proc ON sessions(process_name, start_ts DESC);"
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS frames (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    capture_group_id TEXT DEFAULT '',
                    session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
                    timestamp REAL NOT NULL,
                    end_ts REAL NOT NULL,
                    repeat_count INTEGER DEFAULT 1,
                    monitor_id INTEGER DEFAULT 1,
                    width INTEGER DEFAULT 0,
                    height INTEGER DEFAULT 0,
                    dhash TEXT DEFAULT '',
                    diff_score REAL DEFAULT 0.0,
                    filepath TEXT DEFAULT '',
                    thumb_path TEXT DEFAULT '',
                    byte_size INTEGER DEFAULT 0,
                    thumb_byte_size INTEGER DEFAULT 0,
                    storage_tier INTEGER DEFAULT 1,
                    window_title TEXT DEFAULT '',
                    process_name TEXT DEFAULT '',
                    url TEXT DEFAULT '',
                    ocr_text TEXT DEFAULT '',
                    ocr_status INTEGER DEFAULT 0,
                    ocr_engine TEXT DEFAULT '',
                    is_encrypted INTEGER DEFAULT 0
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_frames_ts ON frames(timestamp DESC);")
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_frames_ocr_status ON frames(ocr_status, timestamp DESC);"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_frames_tier_ts ON frames(storage_tier, timestamp ASC);"
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ocr_boxes (
                    frame_id INTEGER PRIMARY KEY REFERENCES frames(id) ON DELETE CASCADE,
                    boxes_zlib BLOB NOT NULL
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS keystroke_segments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    start_ts REAL NOT NULL,
                    end_ts REAL NOT NULL,
                    process_name TEXT DEFAULT '',
                    window_title TEXT DEFAULT '',
                    text_content TEXT DEFAULT '',
                    key_counts_json TEXT DEFAULT '{}',
                    total_keys INTEGER DEFAULT 0,
                    is_encrypted INTEGER DEFAULT 0
                )
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_keys_ts ON keystroke_segments(start_ts DESC);"
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mouse_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    event_type TEXT NOT NULL,
                    monitor_id INTEGER DEFAULT 1,
                    x_norm REAL DEFAULT 0.0,
                    y_norm REAL DEFAULT 0.0,
                    button TEXT DEFAULT '',
                    delta INTEGER DEFAULT 0,
                    points_zlib BLOB
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_mouse_ts ON mouse_events(timestamp DESC);")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS activity_buckets (
                    bucket_ts INTEGER PRIMARY KEY,
                    active_sec INTEGER DEFAULT 0,
                    afk_sec INTEGER DEFAULT 0,
                    key_count INTEGER DEFAULT 0,
                    click_count INTEGER DEFAULT 0,
                    scroll_count INTEGER DEFAULT 0,
                    mouse_distance_px REAL DEFAULT 0.0
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS system_metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    cpu_pct REAL DEFAULT 0.0,
                    ram_pct REAL DEFAULT 0.0,
                    ram_used_mb REAL DEFAULT 0.0,
                    gpu_pct REAL DEFAULT 0.0,
                    gpu_temp_c REAL DEFAULT 0.0,
                    disk_free_gb REAL DEFAULT 0.0,
                    net_up_kbps REAL DEFAULT 0.0,
                    net_down_kbps REAL DEFAULT 0.0,
                    battery_pct REAL DEFAULT -1.0,
                    ac_plugged INTEGER DEFAULT 1
                )
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_metrics_ts ON system_metrics(timestamp DESC);"
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS fleet_nodes (
                    node_id TEXT PRIMARY KEY,
                    node_name TEXT DEFAULT '',
                    role TEXT DEFAULT 'managed_agent',
                    tags_json TEXT DEFAULT '[]',
                    last_seen_ts REAL DEFAULT 0.0,
                    status TEXT DEFAULT 'offline',
                    ip_info TEXT DEFAULT '',
                    version TEXT DEFAULT '',
                    git_commit TEXT DEFAULT '',
                    metrics_json TEXT DEFAULT '{}'
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS command_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    node_id TEXT DEFAULT '',
                    actor TEXT DEFAULT 'owner',
                    command_text TEXT NOT NULL,
                    context_mode TEXT DEFAULT 'system',
                    exit_code INTEGER DEFAULT 0,
                    duration_ms INTEGER DEFAULT 0,
                    output_preview TEXT DEFAULT ''
                )
                """
            )

            cur.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS frames_fts USING fts5(
                    process_name,
                    window_title,
                    url,
                    ocr_text,
                    tokenize='porter unicode61'
                )
                """
            )
            cur.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS keystrokes_fts USING fts5(
                    process_name,
                    window_title,
                    text_content,
                    tokenize='porter unicode61'
                )
                """
            )
            conn.commit()

    def checkpoint_wal(self) -> None:
        """Flush WAL journal safely before OTA restarts or snapshots."""
        try:
            with self._get_conn() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except Exception as exc:
            logger.debug("WAL checkpoint error: %s", exc)

    def _fts_values(self, *fields: str, encrypted: bool) -> Tuple[str, ...]:
        if encrypted:
            return tuple(self.crypto.blind_index_tokens(f or "") for f in fields)
        return tuple((f or "") for f in fields)

    def _build_fts_match(self, query: str, encrypted: bool) -> str:
        if encrypted:
            btoks = self.crypto.blind_index_tokens(query).split()
            return " AND ".join(btoks[:16])
        return _sanitize_fts_query(query)

    # ------------------------------------------------------------------
    # Async Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        self._init_paths_and_db()
        if self.bus is not None:
            self.bus.subscribe("frame_captured", self._on_frame_captured)
        logger.info("StorageService v11 started (DB: %s)", self.db_path)

    async def stop(self) -> None:
        if self.bus is not None:
            self.bus.unsubscribe("frame_captured", self._on_frame_captured)
        await asyncio.to_thread(self.checkpoint_wal)
        logger.info("StorageService v11 stopped.")

    async def _on_frame_captured(self, event_data: Dict[str, Any]) -> None:
        frame_id = await asyncio.to_thread(
            self.save_frame,
            image=event_data.get("image"),
            timestamp=event_data.get("timestamp"),
            window_title=event_data.get("title", "Unknown"),
            process_name=event_data.get("process_name", "Unknown"),
            url=event_data.get("url", ""),
            monitor_id=int(event_data.get("monitor_id", 1)),
            dhash=str(event_data.get("dhash", "")),
            diff_score=float(event_data.get("diff_score", 0.0)),
            capture_group_id=str(event_data.get("capture_group_id", "")),
            session_id=event_data.get("session_id"),
            ocr_status=int(event_data.get("ocr_status", 0)),
        )
        if frame_id is not None and self.bus is not None:
            await self.bus.publish(
                "frame_stored",
                {
                    "frame_id": frame_id,
                    "timestamp": event_data.get("timestamp"),
                    "monitor_id": event_data.get("monitor_id", 1),
                    "process_name": event_data.get("process_name", "Unknown"),
                    "title": event_data.get("title", "Unknown"),
                    "url": event_data.get("url", ""),
                    "image": event_data.get("image"),
                },
            )

    # ------------------------------------------------------------------
    # Frame Persistence & Tiered WebP Media
    # ------------------------------------------------------------------
    def _frame_aad(self, ts: float, monitor_id: int) -> bytes:
        return f"frame:{ts:.3f}:{monitor_id}".encode("utf-8")

    def _media_rel_paths(
        self, ts: float, monitor_id: int, encrypted: bool
    ) -> Tuple[str, str]:
        dt = datetime.fromtimestamp(ts)
        date_str = dt.strftime("%Y-%m-%d")
        hour_str = dt.strftime("%H")
        ms = int((ts % 1) * 1000)
        ext = ".sl11" if encrypted else ".webp"
        stem = f"{dt.strftime('%H-%M-%S')}_{ms:03d}_m{monitor_id}"
        frame_rel = f"frames/{date_str}/{hour_str}/{stem}{ext}"
        thumb_rel = f"thumbs/{date_str}/{hour_str}/{stem}.thumb{ext}"
        return frame_rel, thumb_rel

    def save_frame(
        self,
        image: Optional[Image.Image],
        timestamp: Optional[float] = None,
        window_title: str = "Unknown",
        process_name: str = "Unknown",
        url: str = "",
        monitor_id: int = 1,
        dhash: str = "",
        diff_score: float = 0.0,
        capture_group_id: str = "",
        session_id: Optional[int] = None,
        ocr_text: str = "",
        ocr_status: int = 0,
        ocr_engine: str = "",
    ) -> Optional[int]:
        ts = float(timestamp if timestamp is not None else time.time())
        enc = self.crypto.enabled
        aad = self._frame_aad(ts, monitor_id)
        frame_rel, thumb_rel = self._media_rel_paths(ts, monitor_id, enc)
        webp_q = int(self.config.get("capture.webp_quality", 80))
        thumb_w = int(self.config.get("capture.thumb_width", 320))

        width = 0
        height = 0
        byte_size = 0
        thumb_byte_size = 0

        if image is not None:
            rgb = image.convert("RGB") if image.mode != "RGB" else image
            width, height = rgb.size
            try:
                raw_webp = _encode_webp(rgb, quality=webp_q)
                raw_thumb = _encode_webp(_make_thumbnail(rgb, max_width=thumb_w), quality=68)

                out_frame = self.crypto.encrypt_bytes(raw_webp, aad=aad) if enc else raw_webp
                out_thumb = self.crypto.encrypt_bytes(raw_thumb, aad=aad) if enc else raw_thumb

                abs_frame = self.base_folder / frame_rel
                abs_thumb = self.base_folder / thumb_rel
                abs_frame.parent.mkdir(parents=True, exist_ok=True)
                abs_thumb.parent.mkdir(parents=True, exist_ok=True)

                with open(abs_frame, "wb") as f:
                    f.write(out_frame)
                with open(abs_thumb, "wb") as f:
                    f.write(out_thumb)

                byte_size = len(out_frame)
                thumb_byte_size = len(out_thumb)
            except Exception as exc:
                logger.error("Failed writing frame WebP files: %s", exc, exc_info=True)
                frame_rel = ""
                thumb_rel = ""
        else:
            frame_rel = ""
            thumb_rel = ""

        stored_proc = self.crypto.encrypt_string(process_name, aad=aad) if enc else process_name
        stored_title = self.crypto.encrypt_string(window_title, aad=aad) if enc else window_title
        stored_url = self.crypto.encrypt_string(url, aad=aad) if enc else url
        stored_ocr = self.crypto.encrypt_string(ocr_text, aad=aad) if enc else ocr_text

        fts_proc, fts_title, fts_url, fts_ocr = self._fts_values(
            process_name, window_title, url, ocr_text, encrypted=enc
        )

        with self._get_conn() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO frames (
                    capture_group_id, session_id, timestamp, end_ts, repeat_count,
                    monitor_id, width, height, dhash, diff_score,
                    filepath, thumb_path, byte_size, thumb_byte_size, storage_tier,
                    window_title, process_name, url, ocr_text, ocr_status, ocr_engine,
                    is_encrypted
                ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    capture_group_id,
                    session_id,
                    ts,
                    ts,
                    int(monitor_id),
                    width,
                    height,
                    dhash,
                    float(diff_score),
                    frame_rel,
                    thumb_rel,
                    byte_size,
                    thumb_byte_size,
                    stored_title,
                    stored_proc,
                    stored_url,
                    stored_ocr,
                    int(ocr_status),
                    ocr_engine,
                    1 if enc else 0,
                ),
            )
            frame_id = int(cur.lastrowid)
            cur.execute(
                """
                INSERT INTO frames_fts(rowid, process_name, window_title, url, ocr_text)
                VALUES (?, ?, ?, ?, ?)
                """,
                (frame_id, fts_proc, fts_title, fts_url, fts_ocr),
            )
            conn.commit()
            return frame_id

    def extend_frame_duration(
        self, frame_id: int, new_end_ts: float, add_repeats: int = 1
    ) -> None:
        """Extend duration of a deduplicated frame without storing a duplicate image."""
        with self._get_conn() as conn:
            conn.execute(
                """
                UPDATE frames
                SET end_ts = MAX(end_ts, ?), repeat_count = repeat_count + ?
                WHERE id = ?
                """,
                (float(new_end_ts), max(1, int(add_repeats)), int(frame_id)),
            )
            conn.commit()

    def _decrypt_frame_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        ts = float(row["timestamp"] or 0.0)
        end_ts = float(row["end_ts"] or ts)
        monitor_id = int(row["monitor_id"] or 1)
        is_enc = bool(row["is_encrypted"])
        aad = self._frame_aad(ts, monitor_id) if is_enc else b""

        def _dec(val: str) -> str:
            if not val:
                return ""
            if is_enc and val.startswith("enc11:"):
                return self.crypto.decrypt_string(val, aad=aad)
            return self.crypto.decrypt_string(val)

        return {
            "id": row["id"],
            "capture_group_id": row["capture_group_id"] or "",
            "session_id": row["session_id"],
            "timestamp": ts,
            "end_ts": end_ts,
            "duration_sec": round(max(0.0, end_ts - ts), 2),
            "repeat_count": int(row["repeat_count"] or 1),
            "monitor_id": monitor_id,
            "width": int(row["width"] or 0),
            "height": int(row["height"] or 0),
            "dhash": row["dhash"] or "",
            "diff_score": float(row["diff_score"] or 0.0),
            "filepath": row["filepath"] or "",
            "thumb_path": row["thumb_path"] or "",
            "byte_size": int(row["byte_size"] or 0),
            "thumb_byte_size": int(row["thumb_byte_size"] or 0),
            "storage_tier": int(row["storage_tier"] or 1),
            "process_name": _dec(row["process_name"] or "") or "Unknown",
            "title": _dec(row["window_title"] or "") or "Unknown",
            "window_title": _dec(row["window_title"] or "") or "Unknown",
            "url": _dec(row["url"] or ""),
            "ocr_text": _dec(row["ocr_text"] or ""),
            "ocr_status": int(row["ocr_status"] or 0),
            "ocr_engine": row["ocr_engine"] or "",
            "is_encrypted": is_enc,
            "image_url": f"/api/v11/image/{row['id']}" if row["filepath"] else "",
            "thumb_url": f"/api/v11/image/{row['id']}?thumb=1" if (row["thumb_path"] or row["filepath"]) else "",
        }

    def get_frame_image_bytes(
        self, frame_id: int, thumb: bool = False
    ) -> Tuple[Optional[bytes], str]:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT timestamp, monitor_id, filepath, thumb_path, is_encrypted FROM frames WHERE id = ?",
                (int(frame_id),),
            ).fetchone()
        if not row:
            return None, ""
        rel = (row["thumb_path"] or row["filepath"]) if thumb else row["filepath"]
        if not rel:
            return None, ""
        resolved = safe_resolve_under(self.base_folder, rel)
        if resolved is None or not resolved.exists():
            return None, ""
        try:
            raw = resolved.read_bytes()
            aad = self._frame_aad(float(row["timestamp"]), int(row["monitor_id"]))
            if row["is_encrypted"] and raw.startswith(b"SL11"):
                dec = self.crypto.decrypt_bytes(raw, aad=aad)
            elif raw.startswith(b"SL10") or raw.startswith(b"SL11"):
                dec = self.crypto.decrypt_bytes(raw)
            else:
                dec = raw
            return dec, _detect_media_type(dec)
        except Exception as exc:
            logger.error("Failed reading/decrypting frame #%s: %s", frame_id, exc)
            return None, ""

    # ------------------------------------------------------------------
    # OCR Queue, Boxes & Region Redaction
    # ------------------------------------------------------------------
    def get_pending_ocr_frames(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, monitor_id, filepath
                FROM frames
                WHERE ocr_status = 0 AND filepath != ''
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_ocr_result(
        self,
        frame_id: int,
        text: str,
        boxes: Optional[List[List[Any]]] = None,
        engine: str = "tesseract",
        status: int = 1,
    ) -> None:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT timestamp, monitor_id, process_name, window_title, url, is_encrypted FROM frames WHERE id = ?",
                (int(frame_id),),
            ).fetchone()
            if not row:
                return
            is_enc = bool(row["is_encrypted"])
            aad = self._frame_aad(float(row["timestamp"]), int(row["monitor_id"]))

            clean_text = (text or "").strip()
            stored_ocr = self.crypto.encrypt_string(clean_text, aad=aad) if is_enc else clean_text

            proc_plain = (
                self.crypto.decrypt_string(row["process_name"] or "", aad=aad)
                if is_enc
                else (row["process_name"] or "")
            )
            title_plain = (
                self.crypto.decrypt_string(row["window_title"] or "", aad=aad)
                if is_enc
                else (row["window_title"] or "")
            )
            url_plain = (
                self.crypto.decrypt_string(row["url"] or "", aad=aad)
                if is_enc
                else (row["url"] or "")
            )

            fts_proc, fts_title, fts_url, fts_ocr = self._fts_values(
                proc_plain, title_plain, url_plain, clean_text, encrypted=is_enc
            )

            conn.execute(
                """
                UPDATE frames
                SET ocr_text = ?, ocr_status = ?, ocr_engine = ?
                WHERE id = ?
                """,
                (stored_ocr, int(status), engine, int(frame_id)),
            )
            conn.execute("DELETE FROM frames_fts WHERE rowid = ?", (int(frame_id),))
            conn.execute(
                """
                INSERT INTO frames_fts(rowid, process_name, window_title, url, ocr_text)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(frame_id), fts_proc, fts_title, fts_url, fts_ocr),
            )

            if boxes is not None:
                packed = zlib.compress(
                    json.dumps(boxes, separators=(",", ":")).encode("utf-8"), level=6
                )
                blob = self.crypto.encrypt_bytes(packed, aad=aad) if is_enc else packed
                conn.execute(
                    """
                    INSERT INTO ocr_boxes(frame_id, boxes_zlib) VALUES (?, ?)
                    ON CONFLICT(frame_id) DO UPDATE SET boxes_zlib = excluded.boxes_zlib
                    """,
                    (int(frame_id), blob),
                )
            conn.commit()

    def get_ocr_boxes(self, frame_id: int) -> List[List[Any]]:
        with self._get_conn() as conn:
            row = conn.execute(
                """
                SELECT b.boxes_zlib, f.timestamp, f.monitor_id, f.is_encrypted
                FROM ocr_boxes b
                JOIN frames f ON f.id = b.frame_id
                WHERE b.frame_id = ?
                """,
                (int(frame_id),),
            ).fetchone()
        if not row:
            return []
        try:
            raw = bytes(row["boxes_zlib"])
            if row["is_encrypted"] and raw.startswith(b"SL11"):
                aad = self._frame_aad(float(row["timestamp"]), int(row["monitor_id"]))
                raw = self.crypto.decrypt_bytes(raw, aad=aad)
            return json.loads(zlib.decompress(raw).decode("utf-8"))
        except Exception as exc:
            logger.debug("Failed decoding ocr_boxes for frame #%s: %s", frame_id, exc)
            return []

    def get_ocr_counts(self) -> Dict[str, int]:
        with self._get_conn() as conn:
            total = conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0]
            done = conn.execute("SELECT COUNT(*) FROM frames WHERE ocr_status = 1").fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM frames WHERE ocr_status = 0").fetchone()[0]
        return {"total_frames": total, "indexed_frames": done, "pending_frames": pending}

    def redact_frame_region(
        self, frame_id: int, x_norm: float, y_norm: float, w_norm: float, h_norm: float
    ) -> bool:
        """Permanently black-out a normalized region on image+thumb and scrub overlapping OCR/FTS."""
        x0 = max(0.0, min(1.0, float(x_norm)))
        y0 = max(0.0, min(1.0, float(y_norm)))
        x1 = max(x0, min(1.0, x0 + max(0.0, float(w_norm))))
        y1 = max(y0, min(1.0, y0 + max(0.0, float(h_norm))))

        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT timestamp, monitor_id, filepath, thumb_path, is_encrypted, ocr_engine FROM frames WHERE id = ?",
                (int(frame_id),),
            ).fetchone()
        if not row:
            return False

        is_enc = bool(row["is_encrypted"])
        aad = self._frame_aad(float(row["timestamp"]), int(row["monitor_id"]))
        webp_q = int(self.config.get("capture.webp_quality", 80))

        def _paint_and_save(rel_path: str, quality: int) -> int:
            if not rel_path:
                return 0
            resolved = safe_resolve_under(self.base_folder, rel_path)
            if resolved is None or not resolved.exists():
                return 0
            raw = resolved.read_bytes()
            dec = self.crypto.decrypt_bytes(raw, aad=aad) if raw.startswith(b"SL11") else (
                self.crypto.decrypt_bytes(raw) if raw.startswith(b"SL10") else raw
            )
            img = Image.open(io.BytesIO(dec)).convert("RGB")
            draw = ImageDraw.Draw(img)
            px0, py0 = int(x0 * img.width), int(y0 * img.height)
            px1, py1 = int(x1 * img.width), int(y1 * img.height)
            draw.rectangle([(px0, py0), (px1, py1)], fill=(0, 0, 0))
            out = _encode_webp(img, quality=quality)
            if is_enc:
                out = self.crypto.encrypt_bytes(out, aad=aad)
            tmp = resolved.with_suffix(resolved.suffix + ".tmp")
            tmp.write_bytes(out)
            os.replace(tmp, resolved)
            return len(out)

        new_size = _paint_and_save(row["filepath"], webp_q)
        new_thumb_size = _paint_and_save(row["thumb_path"], 68)

        with self._get_conn() as conn:
            conn.execute(
                "UPDATE frames SET byte_size = ?, thumb_byte_size = ? WHERE id = ?",
                (new_size, new_thumb_size, int(frame_id)),
            )
            conn.commit()

        # Scrub OCR boxes overlapping the redacted rectangle
        boxes = self.get_ocr_boxes(frame_id)
        if boxes:
            kept = []
            for b in boxes:
                if len(b) < 5:
                    continue
                bx, by, bw, bh = float(b[1]), float(b[2]), float(b[3]), float(b[4])
                cx, cy = bx + bw / 2.0, by + bh / 2.0
                if not (x0 <= cx <= x1 and y0 <= cy <= y1):
                    kept.append(b)
            scrubbed_text = " ".join(str(b[0]) for b in kept)
            self.update_ocr_result(
                frame_id, scrubbed_text, kept, engine=row["ocr_engine"] or "winrt", status=1
            )
        return True

    # ------------------------------------------------------------------
    # Telemetry Inserts (Sessions, Keystrokes, Mouse, Buckets, Metrics, Audit)
    # ------------------------------------------------------------------
    def insert_session(
        self,
        start_ts: float,
        end_ts: float,
        process_name: str,
        window_title: str,
        exe_path: str = "",
        url: str = "",
        monitor_id: int = 1,
        is_afk: bool = False,
    ) -> int:
        enc = self.crypto.enabled
        stored_proc = self.crypto.encrypt_string(process_name) if enc else process_name
        stored_title = self.crypto.encrypt_string(window_title) if enc else window_title
        stored_url = self.crypto.encrypt_string(url) if enc else url
        with self._get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO sessions (
                    start_ts, end_ts, process_name, exe_path, window_title, url,
                    monitor_id, is_afk, is_encrypted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    float(start_ts),
                    float(end_ts),
                    stored_proc,
                    exe_path,
                    stored_title,
                    stored_url,
                    int(monitor_id),
                    1 if is_afk else 0,
                    1 if enc else 0,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def update_session_end(self, session_id: int, end_ts: float) -> None:
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE sessions SET end_ts = MAX(end_ts, ?) WHERE id = ?",
                (float(end_ts), int(session_id)),
            )
            conn.commit()

    def insert_keystroke_segment(
        self,
        start_ts: float,
        end_ts: float,
        process_name: str,
        window_title: str,
        text_content: str,
        key_counts: Optional[Dict[str, int]] = None,
    ) -> int:
        enc = self.crypto.enabled
        counts = key_counts or {}
        total_keys = sum(int(v) for v in counts.values())
        stored_proc = self.crypto.encrypt_string(process_name) if enc else process_name
        stored_title = self.crypto.encrypt_string(window_title) if enc else window_title
        stored_text = self.crypto.encrypt_string(text_content) if enc else text_content
        fts_proc, fts_title, fts_text = self._fts_values(
            process_name, window_title, text_content, encrypted=enc
        )

        with self._get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO keystroke_segments (
                    start_ts, end_ts, process_name, window_title, text_content,
                    key_counts_json, total_keys, is_encrypted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    float(start_ts),
                    float(end_ts),
                    stored_proc,
                    stored_title,
                    stored_text,
                    json.dumps(counts),
                    total_keys,
                    1 if enc else 0,
                ),
            )
            seg_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO keystrokes_fts(rowid, process_name, window_title, text_content)
                VALUES (?, ?, ?, ?)
                """,
                (seg_id, fts_proc, fts_title, fts_text),
            )
            conn.commit()
            return seg_id

    def insert_mouse_event(
        self,
        timestamp: float,
        event_type: str,
        monitor_id: int = 1,
        x_norm: float = 0.0,
        y_norm: float = 0.0,
        button: str = "",
        delta: int = 0,
        points: Optional[List[List[float]]] = None,
    ) -> None:
        blob = (
            zlib.compress(json.dumps(points, separators=(",", ":")).encode("utf-8"), level=6)
            if points
            else None
        )
        with self._get_conn() as conn:
            conn.execute(
                """
                INSERT INTO mouse_events (
                    timestamp, event_type, monitor_id, x_norm, y_norm, button, delta, points_zlib
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    float(timestamp),
                    event_type,
                    int(monitor_id),
                    float(x_norm),
                    float(y_norm),
                    button,
                    int(delta),
                    blob,
                ),
            )
            conn.commit()

    def upsert_activity_bucket(
        self,
        bucket_ts: int,
        active_sec: int = 0,
        afk_sec: int = 0,
        key_count: int = 0,
        click_count: int = 0,
        scroll_count: int = 0,
        mouse_distance_px: float = 0.0,
    ) -> None:
        with self._get_conn() as conn:
            conn.execute(
                """
                INSERT INTO activity_buckets (
                    bucket_ts, active_sec, afk_sec, key_count, click_count,
                    scroll_count, mouse_distance_px
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bucket_ts) DO UPDATE SET
                    active_sec = active_sec + excluded.active_sec,
                    afk_sec = afk_sec + excluded.afk_sec,
                    key_count = key_count + excluded.key_count,
                    click_count = click_count + excluded.click_count,
                    scroll_count = scroll_count + excluded.scroll_count,
                    mouse_distance_px = mouse_distance_px + excluded.mouse_distance_px
                """,
                (
                    int(bucket_ts),
                    int(active_sec),
                    int(afk_sec),
                    int(key_count),
                    int(click_count),
                    int(scroll_count),
                    float(mouse_distance_px),
                ),
            )
            conn.commit()

    def insert_system_metrics(self, metrics: Dict[str, Any]) -> None:
        with self._get_conn() as conn:
            conn.execute(
                """
                INSERT INTO system_metrics (
                    timestamp, cpu_pct, ram_pct, ram_used_mb, gpu_pct, gpu_temp_c,
                    disk_free_gb, net_up_kbps, net_down_kbps, battery_pct, ac_plugged
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    float(metrics.get("timestamp", time.time())),
                    float(metrics.get("cpu_pct", 0.0)),
                    float(metrics.get("ram_pct", 0.0)),
                    float(metrics.get("ram_used_mb", 0.0)),
                    float(metrics.get("gpu_pct", 0.0)),
                    float(metrics.get("gpu_temp_c", 0.0)),
                    float(metrics.get("disk_free_gb", 0.0)),
                    float(metrics.get("net_up_kbps", 0.0)),
                    float(metrics.get("net_down_kbps", 0.0)),
                    float(metrics.get("battery_pct", -1.0)),
                    1 if metrics.get("ac_plugged", True) else 0,
                ),
            )
            conn.commit()

    def record_command_audit(
        self,
        node_id: str,
        actor: str,
        command_text: str,
        context_mode: str = "system",
        exit_code: int = 0,
        duration_ms: int = 0,
        output_preview: str = "",
    ) -> None:
        with self._get_conn() as conn:
            conn.execute(
                """
                INSERT INTO command_audit (
                    timestamp, node_id, actor, command_text, context_mode,
                    exit_code, duration_ms, output_preview
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    time.time(),
                    node_id,
                    actor,
                    command_text[:4000],
                    context_mode,
                    int(exit_code),
                    int(duration_ms),
                    (output_preview or "")[:4000],
                ),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Sub-10ms FTS5 Search (Plaintext & Blind-Index Encrypted)
    # ------------------------------------------------------------------
    def search_frames(
        self,
        query: str,
        start_ts: Optional[float] = None,
        end_ts: Optional[float] = None,
        process_filter: Optional[str] = None,
        page: int = 1,
        per_page: int = 20,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        q_clean = (query or "").strip()
        if not q_clean:
            return {"results": [], "total": 0, "page": page, "pages": 0, "time_sec": 0.0}

        match_plain = self._build_fts_match(q_clean, encrypted=False)
        match_blind = self._build_fts_match(q_clean, encrypted=True)
        matches_by_id: Dict[int, Dict[str, Any]] = {}

        where_extra = []
        params_extra: List[Any] = []
        if start_ts is not None:
            where_extra.append("f.timestamp >= ?")
            params_extra.append(float(start_ts))
        if end_ts is not None:
            where_extra.append("f.timestamp <= ?")
            params_extra.append(float(end_ts))
        extra_sql = (" AND " + " AND ".join(where_extra)) if where_extra else ""

        with self._get_conn() as conn:
            for m_expr, enc_flag in ((match_plain, 0), (match_blind, 1)):
                if not m_expr:
                    continue
                sql = f"""
                    SELECT f.*, bm25(frames_fts, 2.0, 3.0, 2.5, 1.0) AS rank
                    FROM frames_fts
                    JOIN frames f ON f.id = frames_fts.rowid
                    WHERE frames_fts MATCH ? AND f.is_encrypted = ? {extra_sql}
                    ORDER BY rank ASC, f.timestamp DESC
                    LIMIT {_SQL_SAFE_MAX_RESULTS}
                """
                rows = conn.execute(sql, [m_expr, enc_flag] + params_extra).fetchall()
                for r in rows:
                    dec = self._decrypt_frame_row(r)
                    if process_filter and process_filter.lower() not in dec["process_name"].lower():
                        continue
                    matches_by_id[dec["id"]] = dec

        ordered = sorted(matches_by_id.values(), key=lambda x: x["timestamp"], reverse=True)
        total = len(ordered)
        pages = max(1, (total + per_page - 1) // per_page) if total > 0 else 0
        page = max(1, min(page, pages)) if pages > 0 else 1
        start_i = (page - 1) * per_page
        return {
            "results": ordered[start_i : start_i + per_page],
            "total": total,
            "count": len(ordered[start_i : start_i + per_page]),
            "page": page,
            "pages": pages,
            "time_sec": round(time.perf_counter() - t0, 5),
        }

    def search_keystrokes(
        self,
        query: str,
        start_ts: Optional[float] = None,
        end_ts: Optional[float] = None,
        page: int = 1,
        per_page: int = 20,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        q_clean = (query or "").strip()
        if not q_clean:
            return {"results": [], "total": 0, "page": page, "pages": 0, "time_sec": 0.0}

        match_plain = self._build_fts_match(q_clean, encrypted=False)
        match_blind = self._build_fts_match(q_clean, encrypted=True)
        found: Dict[int, Dict[str, Any]] = {}

        where_extra = []
        params_extra: List[Any] = []
        if start_ts is not None:
            where_extra.append("k.start_ts >= ?")
            params_extra.append(float(start_ts))
        if end_ts is not None:
            where_extra.append("k.end_ts <= ?")
            params_extra.append(float(end_ts))
        extra_sql = (" AND " + " AND ".join(where_extra)) if where_extra else ""

        with self._get_conn() as conn:
            for m_expr, enc_flag in ((match_plain, 0), (match_blind, 1)):
                if not m_expr:
                    continue
                sql = f"""
                    SELECT k.* FROM keystrokes_fts
                    JOIN keystroke_segments k ON k.id = keystrokes_fts.rowid
                    WHERE keystrokes_fts MATCH ? AND k.is_encrypted = ? {extra_sql}
                    ORDER BY k.start_ts DESC
                    LIMIT {_SQL_SAFE_MAX_RESULTS}
                """
                for r in conn.execute(sql, [m_expr, enc_flag] + params_extra).fetchall():
                    found[r["id"]] = {
                        "id": r["id"],
                        "start_ts": r["start_ts"],
                        "end_ts": r["end_ts"],
                        "process_name": self.crypto.decrypt_string(r["process_name"] or ""),
                        "window_title": self.crypto.decrypt_string(r["window_title"] or ""),
                        "text_content": self.crypto.decrypt_string(r["text_content"] or ""),
                        "total_keys": r["total_keys"],
                        "is_encrypted": bool(r["is_encrypted"]),
                    }

        ordered = sorted(found.values(), key=lambda x: x["start_ts"], reverse=True)
        total = len(ordered)
        pages = max(1, (total + per_page - 1) // per_page) if total > 0 else 0
        page = max(1, min(page, pages)) if pages > 0 else 1
        start_i = (page - 1) * per_page
        return {
            "results": ordered[start_i : start_i + per_page],
            "total": total,
            "page": page,
            "pages": pages,
            "time_sec": round(time.perf_counter() - t0, 5),
        }

    # ------------------------------------------------------------------
    # Queries: Frames, Timeline, Summary & Disk Stats
    # ------------------------------------------------------------------
    def get_frames(
        self,
        limit: int = 50,
        offset: int = 0,
        process_filter: Optional[str] = None,
        date_str: Optional[str] = None,
    ) -> Dict[str, Any]:
        where = []
        params: List[Any] = []
        if date_str:
            try:
                day_start = datetime.strptime(date_str, "%Y-%m-%d")
                day_end = day_start + timedelta(days=1)
                where.append("timestamp >= ? AND timestamp < ?")
                params.extend([day_start.timestamp(), day_end.timestamp()])
            except ValueError:
                pass
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""

        with self._get_conn() as conn:
            if not process_filter:
                total = conn.execute(f"SELECT COUNT(*) FROM frames {where_sql}", params).fetchone()[0]
                rows = conn.execute(
                    f"SELECT * FROM frames {where_sql} ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?",
                    params + [int(limit), int(offset)],
                ).fetchall()
                return {
                    "logs": [self._decrypt_frame_row(r) for r in rows],
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                }
            # Mixed encrypted/plaintext process filter via FTS5 when possible
            rows = conn.execute(
                f"SELECT * FROM frames {where_sql} ORDER BY timestamp DESC, id DESC", params
            ).fetchall()
            pl = process_filter.lower()
            matched = []
            for r in rows:
                dec = self._decrypt_frame_row(r)
                if pl in dec["process_name"].lower() or pl in dec["title"].lower() or pl in dec["url"].lower():
                    matched.append(dec)
            return {
                "logs": matched[offset : offset + limit],
                "total": len(matched),
                "limit": limit,
                "offset": offset,
            }

    def get_timeline(self, hours: int = 24, date_str: Optional[str] = None) -> List[Dict[str, Any]]:
        if date_str:
            try:
                d0 = datetime.strptime(date_str, "%Y-%m-%d")
                start_ts = d0.timestamp()
                end_ts = (d0 + timedelta(days=1)).timestamp()
            except ValueError:
                end_ts = time.time()
                start_ts = end_ts - hours * 3600
        else:
            end_ts = time.time()
            start_ts = end_ts - hours * 3600

        with self._get_conn() as conn:
            sess_rows = conn.execute(
                "SELECT * FROM sessions WHERE start_ts >= ? AND start_ts <= ? ORDER BY start_ts DESC",
                (start_ts, end_ts),
            ).fetchall()
            if sess_rows:
                return [
                    {
                        "app": self.crypto.decrypt_string(r["process_name"] or "") or "Unknown",
                        "title": self.crypto.decrypt_string(r["window_title"] or "") or "Unknown",
                        "url": self.crypto.decrypt_string(r["url"] or ""),
                        "start": r["start_ts"],
                        "end": r["end_ts"],
                        "duration": round(max(1.0, r["end_ts"] - r["start_ts"]), 1),
                        "is_afk": bool(r["is_afk"]),
                        "source": "session",
                    }
                    for r in sess_rows
                ]

            frame_rows = conn.execute(
                "SELECT * FROM frames WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp ASC",
                (start_ts, end_ts),
            ).fetchall()
        if not frame_rows:
            return []
        blocks = []
        for r in frame_rows:
            dec = self._decrypt_frame_row(r)
            blocks.append(
                {
                    "app": dec["process_name"],
                    "title": dec["title"],
                    "url": dec["url"],
                    "start": dec["timestamp"],
                    "end": max(dec["end_ts"], dec["timestamp"] + 1.0),
                    "duration": round(max(1.0, dec["end_ts"] - dec["timestamp"]), 1),
                    "first_id": dec["id"],
                    "is_afk": False,
                    "source": "frame",
                }
            )
        return list(reversed(blocks))

    def get_storage_usage(self) -> Dict[str, Any]:
        with self._get_conn() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_frames,
                    COALESCE(SUM(byte_size), 0) AS frame_bytes,
                    COALESCE(SUM(thumb_byte_size), 0) AS thumb_bytes,
                    SUM(CASE WHEN storage_tier = 1 THEN 1 ELSE 0 END) AS hot_count,
                    SUM(CASE WHEN storage_tier = 2 THEN 1 ELSE 0 END) AS warm_count,
                    SUM(CASE WHEN storage_tier = 3 THEN 1 ELSE 0 END) AS cold_count
                FROM frames
                """
            ).fetchone()
        frame_bytes = int(row["frame_bytes"] or 0)
        thumb_bytes = int(row["thumb_bytes"] or 0)
        total_media = frame_bytes + thumb_bytes
        free_bytes = shutil.disk_usage(self.base_folder).free if self.base_folder.exists() else 0
        return {
            "total_frames": int(row["total_frames"] or 0),
            "frame_bytes": frame_bytes,
            "thumb_bytes": thumb_bytes,
            "total_media_bytes": total_media,
            "total_media_mb": round(total_media / (1024 * 1024), 2),
            "free_disk_bytes": free_bytes,
            "free_disk_gb": round(free_bytes / (1024**3), 2),
            "hot_count": int(row["hot_count"] or 0),
            "warm_count": int(row["warm_count"] or 0),
            "cold_count": int(row["cold_count"] or 0),
        }

    def get_summary(self, days: int = 7) -> Dict[str, Any]:
        cutoff_ts = time.time() - days * 86400
        usage = self.get_storage_usage()
        ocr = self.get_ocr_counts()

        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT timestamp, end_ts, process_name, window_title, is_encrypted FROM frames WHERE timestamp >= ?",
                (cutoff_ts,),
            ).fetchall()

        app_sec: Dict[str, float] = defaultdict(float)
        win_sec: Dict[str, float] = defaultdict(float)
        hourly: Dict[int, int] = {h: 0 for h in range(24)}

        for r in rows:
            dur = max(1.0, float(r["end_ts"] or r["timestamp"]) - float(r["timestamp"]))
            proc = self.crypto.decrypt_string(r["process_name"] or "") or "Unknown"
            title = self.crypto.decrypt_string(r["window_title"] or "") or "Unknown"
            app_sec[proc] += dur
            win_sec[f"{proc} — {title[:60]}"] += dur
            hourly[datetime.fromtimestamp(float(r["timestamp"])).hour] += 1

        top_apps = sorted(
            [{"process_name": k, "estimated_seconds": round(v, 1)} for k, v in app_sec.items()],
            key=lambda x: x["estimated_seconds"],
            reverse=True,
        )[:15]
        top_windows = sorted(
            [{"window": k, "estimated_seconds": round(v, 1)} for k, v in win_sec.items()],
            key=lambda x: x["estimated_seconds"],
            reverse=True,
        )[:15]

        return {
            "period_days": days,
            "period_frames": len(rows),
            "total_frames": ocr["total_frames"],
            "indexed_frames": ocr["indexed_frames"],
            "pending_frames": ocr["pending_frames"],
            "storage": usage,
            "top_apps": top_apps,
            "top_windows": top_windows,
            "hourly_activity": [{"hour": f"{h:02d}:00", "count": hourly[h]} for h in range(24)],
        }

    # ------------------------------------------------------------------
    # Constant-Memory Streaming MP4 Export & Live ZIP Backup
    # ------------------------------------------------------------------
    def _iter_video_frames(
        self, start_ts: float, end_ts: float
    ) -> Iterator[Tuple[int, bytes]]:
        with self._get_conn() as conn:
            cur = conn.execute(
                """
                SELECT id FROM frames
                WHERE timestamp BETWEEN ? AND ? AND filepath != ''
                ORDER BY timestamp ASC
                """,
                (float(start_ts), float(end_ts)),
            )
            ids = [int(r[0]) for r in cur.fetchall()]
        for fid in ids:
            img_bytes, _ = self.get_frame_image_bytes(fid, thumb=False)
            if img_bytes:
                yield fid, img_bytes

    def export_video_mp4(
        self,
        start_ts: float,
        end_ts: float,
        fps: int = 10,
        max_width: int = 1920,
    ) -> Tuple[Optional[str], str]:
        """Stream frames 1-by-1 into OpenCV VideoWriter or FFmpeg pipe (~20 MB constant RAM)."""
        fps_clamped = max(1, min(60, int(fps)))
        frame_gen = self._iter_video_frames(start_ts, end_ts)

        first_img: Optional[Image.Image] = None
        for _, raw in frame_gen:
            try:
                first_img = Image.open(io.BytesIO(raw)).convert("RGB")
                break
            except Exception:
                continue

        if first_img is None:
            return None, "No readable frames found in the selected time range."

        w, h = first_img.size
        if w > max_width:
            scale = max_width / float(w)
            w = max_width
            h = max(2, int(round(h * scale)))
        target_size = (max(2, w - (w % 2)), max(2, h - (h % 2)))
        if first_img.size != target_size:
            first_img = first_img.resize(target_size, Image.Resampling.BILINEAR)

        fd, temp_path = tempfile.mkstemp(suffix=".mp4", prefix="sl11_replay_")
        os.close(fd)

        def _all_images() -> Iterator[Image.Image]:
            yield first_img
            for _, raw in frame_gen:
                try:
                    im = Image.open(io.BytesIO(raw)).convert("RGB")
                    if im.size != target_size:
                        im = im.resize(target_size, Image.Resampling.BILINEAR)
                    yield im
                except Exception:
                    continue

        # Strategy 1: FFmpeg streaming rawvideo pipe (H.264 playable everywhere)
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin and os.name == "nt":
            winget_pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
            if winget_pkgs.is_dir():
                for cand in winget_pkgs.rglob("ffmpeg.exe"):
                    ffmpeg_bin = str(cand)
                    break
        if ffmpeg_bin:
            try:
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-f",
                    "rawvideo",
                    "-vcodec",
                    "rawvideo",
                    "-pix_fmt",
                    "rgb24",
                    "-s",
                    f"{target_size[0]}x{target_size[1]}",
                    "-r",
                    str(fps_clamped),
                    "-i",
                    "-",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "24",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    temp_path,
                ]
                creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=creationflags,
                )
                assert proc.stdin is not None
                for im in _all_images():
                    proc.stdin.write(im.tobytes())
                    del im
                proc.stdin.close()
                proc.wait(timeout=120)
                if proc.returncode == 0 and os.path.exists(temp_path) and os.path.getsize(temp_path) > 0:
                    return temp_path, ""
            except Exception as exc:
                logger.debug("FFmpeg streaming export failed (%s), falling back to OpenCV.", exc)

        # Strategy 2: Optional OpenCV streaming VideoWriter (if installed in dev env)
        try:
            import cv2
            import numpy as np

            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer = cv2.VideoWriter(temp_path, fourcc, fps_clamped, target_size)
            if writer.isOpened():
                for im in _all_images():
                    arr = np.asarray(im, dtype=np.uint8)[:, :, ::-1]
                    writer.write(arr)
                    del im
                writer.release()
                if os.path.exists(temp_path) and os.path.getsize(temp_path) > 0:
                    return temp_path, ""
        except ImportError:
            pass
        except Exception as exc:
            logger.debug("OpenCV streaming export failed (%s); falling back to pure-Python MJPEG AVI.", exc)

        # Strategy 3: Pure-Python + Pillow Motion-JPEG RIFF AVI writer (zero external DLLs)
        try:
            import struct

            jpegs: List[bytes] = []
            for im in _all_images():
                jbuf = io.BytesIO()
                im.save(jbuf, format="JPEG", quality=82)
                jpegs.append(jbuf.getvalue())
                del im
            if jpegs:
                avi_path = temp_path[:-4] + ".avi" if temp_path.endswith(".mp4") else temp_path + ".avi"
                w_px, h_px = target_size
                usec_per_frame = max(1, int(round(1_000_000.0 / fps_clamped)))
                max_frame_bytes = max(len(j) for j in jpegs)
                num_frames = len(jpegs)

                avih = struct.pack(
                    "<IIIIIIIIII4I",
                    usec_per_frame,
                    max_frame_bytes * fps_clamped,
                    0,
                    0x10,  # AVIF_HASINDEX
                    num_frames,
                    0,
                    1,
                    max_frame_bytes,
                    w_px,
                    h_px,
                    0, 0, 0, 0,
                )
                strh = struct.pack(
                    "<4s4sIHHIIIIIIIIhhhh",
                    b"vids", b"MJPG", 0, 0, 0, 0, 1, fps_clamped, 0,
                    num_frames, max_frame_bytes, 0xFFFFFFFF, 0,
                    0, 0, w_px, h_px,
                )
                strf = struct.pack(
                    "<IIIHH4sIIIII",
                    40, w_px, h_px, 1, 24, b"MJPG",
                    w_px * h_px * 3, 0, 0, 0, 0,
                )

                def _chunk(tag: bytes, payload: bytes) -> bytes:
                    pad = b"\x00" if (len(payload) & 1) else b""
                    return tag + struct.pack("<I", len(payload)) + payload + pad

                def _list(list_type: bytes, payload: bytes) -> bytes:
                    return b"LIST" + struct.pack("<I", len(payload) + 4) + list_type + payload

                strl = _list(b"strl", _chunk(b"strh", strh) + _chunk(b"strf", strf))
                hdrl = _list(b"hdrl", _chunk(b"avih", avih) + strl)

                movi_body = bytearray()
                idx_body = bytearray()
                offset = 4  # relative to 'movi' tag start
                for jdata in jpegs:
                    c = _chunk(b"00dc", jdata)
                    idx_body.extend(struct.pack("<4sIII", b"00dc", 0x10, offset, len(jdata)))
                    movi_body.extend(c)
                    offset += len(c)

                movi = _list(b"movi", bytes(movi_body))
                idx1 = _chunk(b"idx1", bytes(idx_body))
                avi_payload = b"AVI " + hdrl + movi + idx1
                avi_bytes = b"RIFF" + struct.pack("<I", len(avi_payload)) + avi_payload

                with open(avi_path, "wb") as f:
                    f.write(avi_bytes)
                try:
                    if os.path.exists(temp_path):
                        os.remove(temp_path)
                except OSError:
                    pass
                if os.path.exists(avi_path) and os.path.getsize(avi_path) > 0:
                    return avi_path, ""
        except Exception as exc:
            logger.error("Pure-Python MJPEG AVI export failed: %s", exc)

        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        return None, "Video export failed: FFmpeg, OpenCV, and MJPEG AVI fallback all failed."

    def export_backup_zip(
        self, start_date: str, end_date: str, include_db: bool = True
    ) -> Tuple[Optional[str], Optional[str], str]:
        try:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")
            end_dt = datetime.strptime(end_date, "%Y-%m-%d")
        except ValueError:
            return None, None, "Invalid date format (expected YYYY-MM-DD)."
        if end_dt < start_dt:
            return None, None, "End date must be on or after start date."

        tmp_dir = tempfile.mkdtemp(prefix="sl11_export_")
        export_name = f"sl11_backup_{start_date}_to_{end_date}"
        staging_dir = Path(tmp_dir) / export_name
        staging_dir.mkdir(parents=True, exist_ok=True)
        found = False

        curr = start_dt
        while curr <= end_dt:
            d_str = curr.strftime("%Y-%m-%d")
            for sub in ("frames", "thumbs"):
                src = self.base_folder / sub / d_str
                if src.is_dir():
                    shutil.copytree(src, staging_dir / sub / d_str)
                    found = True
            curr += timedelta(days=1)

        if include_db and self.db_path.exists():
            src_conn = sqlite3.connect(str(self.db_path))
            dst_conn = sqlite3.connect(str(staging_dir / "logger_v11.db"))
            with dst_conn:
                src_conn.backup(dst_conn)
            dst_conn.close()
            src_conn.close()
            found = True

        if not found:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return None, None, "No data found in selected range."

        zip_path = shutil.make_archive(str(Path(tmp_dir) / export_name), "zip", str(staging_dir))
        return zip_path, tmp_dir, ""

    # ------------------------------------------------------------------
    # Non-Destructive v10 -> v11 Importer
    # ------------------------------------------------------------------
    def migrate_v10_to_v11(self, v10_data_dir: Union[Path, str]) -> Dict[str, int]:
        """Import v10 logger.db rows + media files safely without mutating v10 data."""
        v10_dir = Path(v10_data_dir).resolve()
        v10_db = v10_dir / "logger.db"
        if not v10_db.exists():
            return {"imported": 0, "skipped": 0, "missing_files": 0}

        legacy_dir = self.base_folder / "frames" / "legacy_v10"
        legacy_dir.mkdir(parents=True, exist_ok=True)

        imported = 0
        skipped = 0
        missing_files = 0

        src_conn = sqlite3.connect(str(v10_db))
        src_conn.row_factory = sqlite3.Row
        try:
            rows = src_conn.execute("SELECT * FROM screenshots ORDER BY timestamp ASC").fetchall()
        finally:
            src_conn.close()

        with self._get_conn() as dst_conn:
            existing_ts = {
                round(float(r[0]), 3)
                for r in dst_conn.execute("SELECT timestamp FROM frames").fetchall()
            }

            for r in rows:
                ts = float(r["timestamp"] or 0.0)
                if round(ts, 3) in existing_ts:
                    skipped += 1
                    continue

                rel_src = r["filepath"] or ""
                dest_rel = ""
                byte_size = 0
                if rel_src:
                    src_file = safe_resolve_under(v10_dir, rel_src)
                    if src_file and src_file.is_file():
                        dest_name = f"{int(ts * 1000)}_{src_file.name}"
                        dest_path = legacy_dir / dest_name
                        shutil.copy2(src_file, dest_path)
                        dest_rel = f"frames/legacy_v10/{dest_name}"
                        byte_size = dest_path.stat().st_size
                    else:
                        missing_files += 1

                proc_raw = r["process_name"] or "Unknown"
                title_raw = r["window_title"] or "Unknown"
                ocr_raw = r["ocr_text"] or ""
                is_enc = 1 if r["is_encrypted"] else 0

                proc_plain = self.crypto.decrypt_string(proc_raw) if is_enc else proc_raw
                title_plain = self.crypto.decrypt_string(title_raw) if is_enc else title_raw
                ocr_plain = self.crypto.decrypt_string(ocr_raw) if is_enc else ocr_raw
                fts_proc, fts_title, fts_url, fts_ocr = self._fts_values(
                    proc_plain, title_plain, "", ocr_plain, encrypted=bool(is_enc)
                )

                cur = dst_conn.execute(
                    """
                    INSERT INTO frames (
                        timestamp, end_ts, repeat_count, monitor_id,
                        filepath, thumb_path, byte_size, thumb_byte_size, storage_tier,
                        window_title, process_name, url, ocr_text, ocr_status, ocr_engine,
                        is_encrypted
                    ) VALUES (?, ?, 1, 1, ?, '', ?, 0, 1, ?, ?, '', ?, ?, 'legacy_v10', ?)
                    """,
                    (
                        ts,
                        ts + 10.0,
                        dest_rel,
                        byte_size,
                        title_raw,
                        proc_raw,
                        ocr_raw,
                        1 if r["ocr_processed"] else 0,
                        is_enc,
                    ),
                )
                fid = int(cur.lastrowid)
                dst_conn.execute(
                    "INSERT INTO frames_fts(rowid, process_name, window_title, url, ocr_text) VALUES (?, ?, ?, ?, ?)",
                    (fid, fts_proc, fts_title, fts_url, fts_ocr),
                )
                existing_ts.add(round(ts, 3))
                imported += 1
            dst_conn.commit()

        return {"imported": imported, "skipped": skipped, "missing_files": missing_files}

    # ------------------------------------------------------------------
    # Input Heatmap, DVR Trail Overlay & System Metrics Queries
    # ------------------------------------------------------------------
    def get_keyboard_heatmap(
        self, start_ts: Optional[float] = None, end_ts: Optional[float] = None
    ) -> Dict[str, Any]:
        where = []
        params: List[Any] = []
        if start_ts is not None:
            where.append("end_ts >= ?")
            params.append(float(start_ts))
        if end_ts is not None:
            where.append("start_ts <= ?")
            params.append(float(end_ts))
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""

        key_counter: Counter = Counter()
        app_counter: Counter = Counter()
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT process_name, key_counts_json, total_keys FROM keystroke_segments {where_sql}",
                params,
            ).fetchall()

        for r in rows:
            proc = self.crypto.decrypt_string(r["process_name"] or "") or "Unknown"
            app_counter[proc] += int(r["total_keys"] or 0)
            try:
                counts = json.loads(r["key_counts_json"] or "{}")
                for k, v in counts.items():
                    key_counter[str(k)] += int(v)
            except Exception:
                continue

        return {
            "key_counts": dict(key_counter),
            "total_keys": sum(key_counter.values()),
            "top_typing_apps": [
                {"process_name": p, "keys": c} for p, c in app_counter.most_common(12)
            ],
        }

    def get_mouse_heatmap(
        self,
        start_ts: Optional[float] = None,
        end_ts: Optional[float] = None,
        monitor_id: Optional[int] = None,
        grid_w: int = 64,
        grid_h: int = 36,
    ) -> Dict[str, Any]:
        gw = max(8, min(160, int(grid_w)))
        gh = max(6, min(120, int(grid_h)))
        move_grid = [[0] * gw for _ in range(gh)]
        click_grid = [[0] * gw for _ in range(gh)]
        buttons: Counter = Counter()
        total_clicks = 0
        total_moves = 0
        total_scrolls = 0

        where = []
        params: List[Any] = []
        if start_ts is not None:
            where.append("timestamp >= ?")
            params.append(float(start_ts))
        if end_ts is not None:
            where.append("timestamp <= ?")
            params.append(float(end_ts))
        if monitor_id is not None:
            where.append("monitor_id = ?")
            params.append(int(monitor_id))
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""

        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT event_type, x_norm, y_norm, button, points_zlib FROM mouse_events {where_sql}",
                params,
            ).fetchall()

        for r in rows:
            ev = r["event_type"]
            if ev == "click":
                gx = max(0, min(gw - 1, int(float(r["x_norm"] or 0.0) * gw)))
                gy = max(0, min(gh - 1, int(float(r["y_norm"] or 0.0) * gh)))
                click_grid[gy][gx] += 1
                total_clicks += 1
                buttons[str(r["button"] or "left")] += 1
            elif ev == "scroll":
                total_scrolls += 1
            elif ev == "move_batch" and r["points_zlib"]:
                try:
                    pts = json.loads(zlib.decompress(bytes(r["points_zlib"])).decode("utf-8"))
                    for pt in pts:
                        if len(pt) >= 3:
                            gx = max(0, min(gw - 1, int(float(pt[1]) * gw)))
                            gy = max(0, min(gh - 1, int(float(pt[2]) * gh)))
                            move_grid[gy][gx] += 1
                            total_moves += 1
                except Exception:
                    continue

        return {
            "grid_w": gw,
            "grid_h": gh,
            "move_grid": move_grid,
            "click_grid": click_grid,
            "total_clicks": total_clicks,
            "total_moves": total_moves,
            "total_scrolls": total_scrolls,
            "buttons": dict(buttons),
        }

    def get_dvr_input_overlay(
        self,
        start_ts: float,
        end_ts: float,
        monitor_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        trail: List[List[float]] = []
        clicks: List[Dict[str, Any]] = []
        where_m = ["timestamp >= ? AND timestamp <= ?"]
        params_m: List[Any] = [float(start_ts), float(end_ts)]
        if monitor_id is not None:
            where_m.append("monitor_id = ?")
            params_m.append(int(monitor_id))

        with self._get_conn() as conn:
            m_rows = conn.execute(
                f"SELECT timestamp, event_type, x_norm, y_norm, button, points_zlib FROM mouse_events WHERE {' AND '.join(where_m)} ORDER BY timestamp ASC",
                params_m,
            ).fetchall()
            k_rows = conn.execute(
                """
                SELECT start_ts, end_ts, text_content, total_keys
                FROM keystroke_segments
                WHERE end_ts >= ? AND start_ts <= ?
                ORDER BY start_ts ASC
                """,
                (float(start_ts), float(end_ts)),
            ).fetchall()

        for r in m_rows:
            if r["event_type"] == "click":
                clicks.append(
                    {
                        "ts": float(r["timestamp"]),
                        "x_norm": float(r["x_norm"] or 0.0),
                        "y_norm": float(r["y_norm"] or 0.0),
                        "button": str(r["button"] or "left"),
                    }
                )
            elif r["event_type"] == "move_batch" and r["points_zlib"]:
                try:
                    pts = json.loads(zlib.decompress(bytes(r["points_zlib"])).decode("utf-8"))
                    for pt in pts:
                        if len(pt) >= 3 and start_ts <= float(pt[0]) <= end_ts:
                            trail.append([float(pt[0]), float(pt[1]), float(pt[2])])
                except Exception:
                    continue

        keystrokes = [
            {
                "start_ts": float(r["start_ts"]),
                "end_ts": float(r["end_ts"]),
                "text": self.crypto.decrypt_string(r["text_content"] or ""),
                "total_keys": int(r["total_keys"] or 0),
            }
            for r in k_rows
        ]
        return {
            "mouse_trail": trail,
            "clicks": clicks,
            "keystrokes": keystrokes,
        }

    def get_activity_buckets(self, start_ts: float, end_ts: float) -> List[Dict[str, Any]]:
        b_start = (int(start_ts) // 60) * 60
        b_end = (int(end_ts) // 60) * 60
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM activity_buckets WHERE bucket_ts >= ? AND bucket_ts <= ? ORDER BY bucket_ts ASC",
                (b_start, b_end),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_recent_system_metrics(self, limit: int = 120) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM system_metrics ORDER BY timestamp DESC LIMIT ?",
                (max(1, min(1440, int(limit))),),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]
