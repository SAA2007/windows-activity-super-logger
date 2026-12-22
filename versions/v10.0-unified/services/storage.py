import asyncio
from contextlib import contextmanager
import io
import logging
import os
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from PIL import Image

from core.crypto import EncryptionManager

logger = logging.getLogger(__name__)


class StorageService:
    """
    Unified SQLite WAL storage and file manager for Super Logger v10.
    Supports both fast plaintext storage (with SQLite search & direct OpenCV MP4 export)
    and AES-256-CBC encrypted storage (.enc files + encrypted DB fields),
    plus backward compatibility with v8's logger.db schema.
    """

    def __init__(self, config, bus):
        self.config = config
        self.bus = bus
        self.crypto = EncryptionManager(config)
        self._init_paths_and_db()

    def _init_paths_and_db(self) -> None:
        self.base_folder = Path(self.config.get("base_folder")).resolve()
        self.base_folder.mkdir(parents=True, exist_ok=True)
        self.db_path = self.base_folder / "logger.db"
        self.crypto.refresh_key()
        self._init_db()

    def reload_config(self) -> None:
        """Called when base_folder or encryption settings are updated via the Web UI."""
        self._init_paths_and_db()

    @contextmanager
    def _get_conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        try:
            self._init_db_tables()
        except sqlite3.DatabaseError as e:
            backup_db = self.db_path.with_suffix(f".corrupt.{int(time.time())}.db")
            logger.error(
                f"Corrupt SQLite database detected at {self.db_path} ({e}). Backing up to {backup_db} and recreating."
            )
            try:
                if self.db_path.exists():
                    os.replace(self.db_path, backup_db)
            except Exception as move_err:
                logger.error(f"Could not move corrupt DB: {move_err}")
            self._init_db_tables()

    def _init_db_tables(self) -> None:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS screenshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    iso_time TEXT DEFAULT '',
                    filepath TEXT NOT NULL,
                    window_title TEXT DEFAULT '',
                    process_name TEXT DEFAULT '',
                    ocr_text TEXT DEFAULT '',
                    ocr_processed INTEGER DEFAULT 0,
                    is_encrypted INTEGER DEFAULT 0
                )
                """
            )

            # Backward-compatible schema migrations (e.g. if opening a v8 logger.db)
            existing_cols = {
                row["name"] for row in cursor.execute("PRAGMA table_info(screenshots)").fetchall()
            }
            migrations = [
                ("iso_time", "TEXT DEFAULT ''"),
                ("window_title", "TEXT DEFAULT ''"),
                ("process_name", "TEXT DEFAULT ''"),
                ("ocr_text", "TEXT DEFAULT ''"),
                ("ocr_processed", "INTEGER DEFAULT 0"),
                ("is_encrypted", "INTEGER DEFAULT 0"),
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    logger.info(f"Migrating screenshots table: adding column '{col_name}'")
                    cursor.execute(f"ALTER TABLE screenshots ADD COLUMN {col_name} {col_def}")

            cursor.execute("CREATE INDEX IF NOT EXISTS idx_screenshots_ts ON screenshots(timestamp DESC);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_screenshots_ocr ON screenshots(ocr_processed);")
            conn.commit()

    async def start(self) -> None:
        self._init_paths_and_db()
        await asyncio.to_thread(self.cleanup_old_data)
        self.bus.subscribe("activity_processed", self.handle_activity)
        logger.info(f"StorageService started (DB: {self.db_path})")

    async def stop(self) -> None:
        self.bus.unsubscribe("activity_processed", self.handle_activity)
        logger.info("StorageService stopped.")

    async def handle_activity(self, event_data: Dict[str, Any]) -> None:
        await asyncio.to_thread(self._save_activity_sync, event_data)

    def _save_activity_sync(self, event_data: Dict[str, Any]) -> Optional[int]:
        ts = float(event_data.get("timestamp") or time.time())
        dt = datetime.fromtimestamp(ts)
        iso_time = event_data.get("iso_time") or dt.isoformat()
        title = str(event_data.get("title") or "Unknown")
        process_name = str(event_data.get("process_name") or "Unknown")
        ocr_text = str(event_data.get("ocr_text") or "")
        ocr_processed = int(event_data.get("ocr_processed", 0))
        img = event_data.get("image")

        enc_enabled = self.crypto.enabled
        date_str = dt.strftime("%Y-%m-%d")
        hour_str = dt.strftime("%H")
        ext = ".enc" if enc_enabled else ".png"
        ms = int((ts % 1) * 1000)
        filename = f"{dt.strftime('%H-%M-%S')}_{ms:03d}{ext}"

        rel_dir = Path(date_str) / hour_str
        abs_dir = self.base_folder / rel_dir
        abs_dir.mkdir(parents=True, exist_ok=True)

        rel_path = str(rel_dir / filename).replace("\\", "/")
        abs_path = abs_dir / filename

        if img is not None:
            try:
                buf = io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                raw_bytes = buf.getvalue()
                out_bytes = self.crypto.encrypt_bytes(raw_bytes) if enc_enabled else raw_bytes
                with open(abs_path, "wb") as f:
                    f.write(out_bytes)
            except Exception as e:
                logger.error(f"Failed to save screenshot file {abs_path}: {e}", exc_info=True)
                rel_path = ""
        else:
            rel_path = ""

        stored_title = self.crypto.encrypt_string(title) if enc_enabled else title
        stored_proc = self.crypto.encrypt_string(process_name) if enc_enabled else process_name
        stored_ocr = self.crypto.encrypt_string(ocr_text) if enc_enabled else ocr_text

        try:
            with self._get_conn() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO screenshots (
                        timestamp, iso_time, filepath, window_title, process_name,
                        ocr_text, ocr_processed, is_encrypted
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        iso_time,
                        rel_path,
                        stored_title,
                        stored_proc,
                        stored_ocr,
                        ocr_processed,
                        1 if enc_enabled else 0,
                    ),
                )
                row_id = cursor.lastrowid
                conn.commit()
                return row_id
        except Exception as e:
            logger.error(f"Database insert failed: {e}", exc_info=True)
            return None

    def _decrypt_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        ts = float(row["timestamp"] or 0.0)
        iso_time = row["iso_time"] or datetime.fromtimestamp(ts).isoformat()
        title = self.crypto.decrypt_string(row["window_title"] or "")
        proc = self.crypto.decrypt_string(row["process_name"] or "")
        ocr_text = self.crypto.decrypt_string(row["ocr_text"] or "")
        filepath = row["filepath"] or ""

        return {
            "id": row["id"],
            "timestamp": ts,
            "iso_time": iso_time,
            "filepath": filepath,
            "image_url": f"/api/image/{row['id']}" if filepath else "",
            "title": title or "Unknown",
            "window_title": title or "Unknown",
            "process_name": proc or "Unknown",
            "ocr_text": ocr_text,
            "ocr_processed": int(row["ocr_processed"] or 0),
            "is_encrypted": bool(row["is_encrypted"]),
        }

    def _resolve_filepath(self, stored_path: str) -> Optional[Path]:
        if not stored_path:
            return None
        p = Path(stored_path)
        if p.is_absolute() and p.exists():
            return p
        candidate = (self.base_folder / stored_path).resolve()
        if candidate.exists():
            return candidate
        # Fallback to v9 images folder if migrated
        v9_candidate = (self.base_folder / "images" / os.path.basename(stored_path)).resolve()
        if v9_candidate.exists():
            return v9_candidate
        return None

    def get_image_bytes_by_id(self, screenshot_id: int) -> Optional[bytes]:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT filepath FROM screenshots WHERE id = ?", (screenshot_id,)
            ).fetchone()
        if not row or not row["filepath"]:
            return None
        return self.get_image_bytes_by_path(row["filepath"])

    def get_image_bytes_by_path(self, stored_path: str) -> Optional[bytes]:
        resolved = self._resolve_filepath(stored_path)
        if resolved is None or not resolved.exists():
            return None
        try:
            with open(resolved, "rb") as f:
                raw = f.read()
            return self.crypto.decrypt_bytes(raw)
        except Exception as e:
            logger.error(f"Failed to read/decrypt image {resolved}: {e}")
            return None

    def get_logs(
        self,
        limit: int = 50,
        offset: int = 0,
        process_filter: Optional[str] = None,
        date_str: Optional[str] = None,
    ) -> Dict[str, Any]:
        where_clauses = []
        params: List[Any] = []

        if date_str:
            try:
                day_start = datetime.strptime(date_str, "%Y-%m-%d")
                day_end = day_start + timedelta(days=1)
                where_clauses.append("timestamp >= ? AND timestamp < ?")
                params.extend([day_start.timestamp(), day_end.timestamp()])
            except ValueError:
                pass

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        with self._get_conn() as conn:
            if not process_filter:
                total = conn.execute(
                    f"SELECT COUNT(*) FROM screenshots {where_sql}", params
                ).fetchone()[0]
                rows = conn.execute(
                    f"SELECT * FROM screenshots {where_sql} ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?",
                    params + [limit, offset],
                ).fetchall()
                logs = [self._decrypt_row(r) for r in rows]
                return {"logs": logs, "total": total, "limit": limit, "offset": offset}
            else:
                # Filter after decrypting so encrypted rows match too
                rows = conn.execute(
                    f"SELECT * FROM screenshots {where_sql} ORDER BY timestamp DESC, id DESC",
                    params,
                ).fetchall()
                proc_lower = process_filter.lower()
                matched = []
                for r in rows:
                    dec = self._decrypt_row(r)
                    if proc_lower in dec["process_name"].lower() or proc_lower in dec["title"].lower():
                        matched.append(dec)
                total = len(matched)
                return {
                    "logs": matched[offset : offset + limit],
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                }

    def get_screenshots_range(
        self, start_ts: Optional[float] = None, end_ts: Optional[float] = None, limit: int = 500
    ) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            if start_ts is not None and end_ts is not None:
                rows = conn.execute(
                    "SELECT * FROM screenshots WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp ASC LIMIT ?",
                    (start_ts, end_ts, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM screenshots ORDER BY timestamp DESC LIMIT ?", (min(limit, 1000),)
                ).fetchall()
                rows = list(reversed(rows))

        return [self._decrypt_row(r) for r in rows]

    def get_timeline(self, hours: int = 24, date_str: Optional[str] = None) -> List[Dict[str, Any]]:
        if date_str:
            try:
                day_start = datetime.strptime(date_str, "%Y-%m-%d")
                start_ts = day_start.timestamp()
                end_ts = (day_start + timedelta(days=1)).timestamp()
            except ValueError:
                end_ts = time.time()
                start_ts = end_ts - (hours * 3600)
        else:
            end_ts = time.time()
            start_ts = end_ts - (hours * 3600)

        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM screenshots WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp ASC",
                (start_ts, end_ts),
            ).fetchall()

        if not rows:
            return []

        decrypted = [self._decrypt_row(r) for r in rows]
        interval_est = max(1, int(self.config.get("capture_interval_sec", 10)))
        max_gap = max(interval_est * 3, 60)

        blocks: List[Dict[str, Any]] = []
        curr = decrypted[0]
        block = {
            "app": curr["process_name"],
            "title": curr["title"],
            "start": curr["timestamp"],
            "end": curr["timestamp"] + interval_est,
            "count": 1,
            "first_id": curr["id"],
        }

        for item in decrypted[1:]:
            gap = item["timestamp"] - block["end"]
            if item["process_name"] == block["app"] and gap <= max_gap:
                block["end"] = max(block["end"], item["timestamp"] + interval_est)
                block["count"] += 1
                if block["title"] == "Unknown" and item["title"] != "Unknown":
                    block["title"] = item["title"]
            else:
                block["duration"] = round(max(1.0, block["end"] - block["start"]), 1)
                blocks.append(block)
                block = {
                    "app": item["process_name"],
                    "title": item["title"],
                    "start": item["timestamp"],
                    "end": item["timestamp"] + interval_est,
                    "count": 1,
                    "first_id": item["id"],
                }

        block["duration"] = round(max(1.0, block["end"] - block["start"]), 1)
        blocks.append(block)
        return list(reversed(blocks))

    def get_summary(self, days: int = 7) -> Dict[str, Any]:
        cutoff_ts = time.time() - (days * 86400)
        interval_est = max(1, int(self.config.get("capture_interval_sec", 10)))

        with self._get_conn() as conn:
            total_all_time = conn.execute("SELECT COUNT(*) FROM screenshots").fetchone()[0]
            total_indexed = conn.execute(
                "SELECT COUNT(*) FROM screenshots WHERE ocr_processed = 1"
            ).fetchone()[0]
            rows = conn.execute(
                "SELECT * FROM screenshots WHERE timestamp >= ? ORDER BY timestamp DESC",
                (cutoff_ts,),
            ).fetchall()

        app_counts: Counter = Counter()
        title_counts: Counter = Counter()
        hourly_counts: Dict[int, int] = {h: 0 for h in range(24)}
        daily_counts: Dict[str, int] = defaultdict(int)

        for r in rows:
            dec = self._decrypt_row(r)
            proc = dec["process_name"] or "Unknown"
            title = dec["title"] or "Unknown"
            app_counts[proc] += 1
            title_counts[f"{proc} — {title[:60]}"] += 1
            dt = datetime.fromtimestamp(dec["timestamp"])
            hourly_counts[dt.hour] += 1
            daily_counts[dt.strftime("%Y-%m-%d")] += 1

        top_apps = [
            {
                "process_name": app,
                "count": cnt,
                "estimated_seconds": cnt * interval_est,
            }
            for app, cnt in app_counts.most_common(12)
        ]

        top_windows = [
            {"window": win, "count": cnt, "estimated_seconds": cnt * interval_est}
            for win, cnt in title_counts.most_common(12)
        ]

        # Compute storage folder size
        storage_bytes = 0
        file_count = 0
        try:
            for root, _, files in os.walk(self.base_folder):
                for f in files:
                    fp = os.path.join(root, f)
                    try:
                        storage_bytes += os.path.getsize(fp)
                        file_count += 1
                    except OSError:
                        pass
        except Exception:
            pass

        return {
            "total_screenshots": total_all_time,
            "total_indexed": total_indexed,
            "period_days": days,
            "period_screenshots": len(rows),
            "estimated_active_seconds": len(rows) * interval_est,
            "storage_mb": round(storage_bytes / (1024 * 1024), 2),
            "file_count": file_count,
            "top_apps": top_apps,
            "top_windows": top_windows,
            "hourly_activity": [{"hour": f"{h:02d}:00", "count": hourly_counts[h]} for h in range(24)],
            "daily_activity": [
                {"date": k, "count": v} for k, v in sorted(daily_counts.items())
            ],
        }

    def search(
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
            return {
                "results": [],
                "total": 0,
                "page": page,
                "pages": 0,
                "time_sec": 0.0,
            }

        where_clauses = []
        params: List[Any] = []
        if start_ts is not None:
            where_clauses.append("timestamp >= ?")
            params.append(start_ts)
        if end_ts is not None:
            where_clauses.append("timestamp <= ?")
            params.append(end_ts)

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM screenshots {where_sql} ORDER BY timestamp DESC", params
            ).fetchall()

        q_lower = q_clean.lower()
        matches: List[Dict[str, Any]] = []
        for r in rows:
            dec = self._decrypt_row(r)
            haystack_ocr = dec["ocr_text"].lower()
            haystack_title = dec["title"].lower()
            haystack_proc = dec["process_name"].lower()
            if q_lower in haystack_ocr or q_lower in haystack_title or q_lower in haystack_proc:
                matches.append(dec)

        total = len(matches)
        pages = max(1, (total + per_page - 1) // per_page) if total > 0 else 0
        page = max(1, min(page, pages)) if pages > 0 else 1
        start_idx = (page - 1) * per_page
        paginated = matches[start_idx : start_idx + per_page]
        elapsed = round(time.perf_counter() - t0, 4)

        return {
            "results": paginated,
            "total": total,
            "count": len(paginated),
            "page": page,
            "pages": pages,
            "time_sec": elapsed,
        }

    def get_unprocessed_screenshots(self) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id, timestamp, filepath FROM screenshots WHERE ocr_processed = 0 ORDER BY timestamp DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def update_ocr_result(self, screenshot_id: int, text: str) -> None:
        stored_ocr = self.crypto.encrypt_string(text) if self.crypto.enabled else text
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE screenshots SET ocr_text = ?, ocr_processed = 1 WHERE id = ?",
                (stored_ocr, screenshot_id),
            )
            conn.commit()

    def get_ocr_counts(self) -> Dict[str, int]:
        try:
            with self._get_conn() as conn:
                total = conn.execute("SELECT COUNT(*) FROM screenshots").fetchone()[0]
                indexed = conn.execute(
                    "SELECT COUNT(*) FROM screenshots WHERE ocr_processed = 1"
                ).fetchone()[0]
            return {"total_screenshots": total, "total_indexed": indexed}
        except Exception:
            return {"total_screenshots": 0, "total_indexed": 0}

    def export_video_mp4(self, start_ts: float, end_ts: float, fps: int = 10) -> Tuple[Optional[str], str]:
        """
        Renders screenshots in [start_ts, end_ts] into a video file.
        Works seamlessly for both plaintext (.png) and encrypted (.enc) images by decoding in memory via Pillow.
        Uses OpenCV VideoWriter if available, FFmpeg pipe if installed, or a pure-Python MJPEG fallback.
        Returns (temp_video_path, error_message).
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id, filepath FROM screenshots WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp ASC",
                (start_ts, end_ts),
            ).fetchall()

        if not rows:
            return None, "No screenshots found in the selected time range."

        pil_frames: List[Image.Image] = []
        target_size: Optional[Tuple[int, int]] = None

        for r in rows:
            if not r["filepath"]:
                continue
            img_bytes = self.get_image_bytes_by_path(r["filepath"])
            if not img_bytes:
                continue
            try:
                img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
                if target_size is None:
                    # Ensure even dimensions for video encoders
                    w = img.width - (img.width % 2)
                    h = img.height - (img.height % 2)
                    target_size = (max(2, w), max(2, h))
                if img.size != target_size:
                    img = img.resize(target_size, Image.Resampling.BILINEAR)
                pil_frames.append(img)
            except Exception as e:
                logger.debug(f"Skipping unreadable frame in video export: {e}")

        if not pil_frames or target_size is None:
            return None, "No readable image files found for the selected range."

        fps_clamped = max(1, min(60, int(fps)))
        fd, temp_path = tempfile.mkstemp(suffix=".mp4", prefix="superlogger_replay_")
        os.close(fd)

        # Strategy 1: OpenCV VideoWriter (if functional)
        try:
            import cv2
            import numpy as np

            if hasattr(cv2, "VideoWriter") and hasattr(cv2, "VideoWriter_fourcc"):
                fourcc = cv2.VideoWriter_fourcc(*"mp4v")
                writer = cv2.VideoWriter(temp_path, fourcc, fps_clamped, target_size)
                if writer.isOpened():
                    for p_img in pil_frames:
                        rgb_arr = np.asarray(p_img, dtype=np.uint8)
                        bgr_arr = rgb_arr[:, :, ::-1]
                        writer.write(bgr_arr)
                    writer.release()
                    if os.path.exists(temp_path) and os.path.getsize(temp_path) > 0:
                        return temp_path, ""
        except Exception as e:
            logger.debug(f"OpenCV VideoWriter unavailable or failed ({e}), trying fallback.")

        # Strategy 2: FFmpeg pipe (if available on PATH or workspace)
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            candidate_ffmpeg = Path(
                r"C:\Users\SAA\Documents\projects\ffmpeg-2026-01-05-git-2892815c45-full_build\bin\ffmpeg.exe"
            )
            if candidate_ffmpeg.exists():
                ffmpeg_bin = str(candidate_ffmpeg)

        if ffmpeg_bin:
            try:
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "-r",
                    str(fps_clamped),
                    "-i",
                    "-",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    temp_path,
                ]
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                assert proc.stdin is not None
                for p_img in pil_frames:
                    buf = io.BytesIO()
                    p_img.save(buf, format="PNG")
                    proc.stdin.write(buf.getvalue())
                proc.stdin.close()
                proc.wait(timeout=60)
                if proc.returncode == 0 and os.path.exists(temp_path) and os.path.getsize(temp_path) > 0:
                    return temp_path, ""
            except Exception as e:
                logger.debug(f"FFmpeg video export fallback failed: {e}")

        # Strategy 3: Pure-Python MJPEG stream fallback (zero external binary dependency)
        try:
            with open(temp_path, "wb") as f:
                for p_img in pil_frames:
                    buf = io.BytesIO()
                    p_img.save(buf, format="JPEG", quality=85)
                    f.write(buf.getvalue())
            return temp_path, ""
        except Exception as e:
            logger.error(f"Video export failed completely: {e}", exc_info=True)
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            return None, str(e)

    def export_backup_zip(
        self, start_date: str, end_date: str, include_db: bool = True
    ) -> Tuple[Optional[str], Optional[str], str]:
        """
        Creates a ZIP archive of screenshot date folders in [start_date, end_date]
        and an optional live SQLite backup via sqlite3.Connection.backup().
        Returns (zip_filepath, temp_dir_to_cleanup, error_message).
        """
        try:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")
            end_dt = datetime.strptime(end_date, "%Y-%m-%d")
        except ValueError:
            return None, None, "Invalid date format. Expected YYYY-MM-DD."

        if end_dt < start_dt:
            return None, None, "End date must be on or after start date."

        tmp_dir = tempfile.mkdtemp(prefix="superlogger_export_")
        export_name = f"export_{start_date}_to_{end_date}"
        staging_dir = os.path.join(tmp_dir, export_name)
        os.makedirs(staging_dir, exist_ok=True)

        found_any = False
        curr = start_dt
        while curr <= end_dt:
            d_str = curr.strftime("%Y-%m-%d")
            src_dir = self.base_folder / d_str
            if src_dir.exists() and src_dir.is_dir():
                shutil.copytree(str(src_dir), os.path.join(staging_dir, d_str))
                found_any = True
            curr += timedelta(days=1)

        if include_db and self.db_path.exists():
            try:
                src_conn = sqlite3.connect(str(self.db_path))
                dst_conn = sqlite3.connect(os.path.join(staging_dir, "logger.db"))
                with dst_conn:
                    src_conn.backup(dst_conn)
                dst_conn.close()
                src_conn.close()
                found_any = True
            except Exception as e:
                logger.error(f"SQLite backup failed: {e}")
                try:
                    shutil.copy2(str(self.db_path), os.path.join(staging_dir, "logger.db"))
                    found_any = True
                except Exception as e2:
                    logger.error(f"Fallback DB copy failed: {e2}")

        if not found_any:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return None, None, "No data found for the selected date range."

        archive_base = os.path.join(tmp_dir, export_name)
        zip_path = shutil.make_archive(archive_base, "zip", staging_dir)
        return zip_path, tmp_dir, ""

    def cleanup_old_data(self, retention_days: Optional[int] = None) -> Dict[str, int]:
        days = (
            retention_days
            if retention_days is not None
            else int(self.config.get("retention_days", 30))
        )
        if days <= 0:
            return {"deleted_folders": 0, "deleted_rows": 0}

        cutoff_dt = datetime.now() - timedelta(days=days)
        cutoff_ts = cutoff_dt.timestamp()
        deleted_folders = 0

        try:
            for entry in os.listdir(self.base_folder):
                day_path = self.base_folder / entry
                if not day_path.is_dir():
                    continue
                try:
                    folder_dt = datetime.strptime(entry, "%Y-%m-%d")
                except ValueError:
                    continue
                if folder_dt.date() < cutoff_dt.date():
                    try:
                        shutil.rmtree(day_path)
                        deleted_folders += 1
                        logger.info(f"Retention cleanup removed old folder: {day_path}")
                    except Exception as e:
                        logger.error(f"Failed to delete old folder {day_path}: {e}")
        except Exception as e:
            logger.error(f"Error scanning base_folder for retention cleanup: {e}")

        deleted_rows = 0
        try:
            with self._get_conn() as conn:
                cur = conn.execute("DELETE FROM screenshots WHERE timestamp < ?", (cutoff_ts,))
                deleted_rows = cur.rowcount
                conn.commit()
        except Exception as e:
            logger.error(f"Error cleaning old DB rows: {e}")

        return {"deleted_folders": deleted_folders, "deleted_rows": deleted_rows}
