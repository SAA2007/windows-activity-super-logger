"""3-Stage Hands-Off Smart Quota Ring-Buffer (never stops logging on low disk).

Stages:
  1. Hot Tier (storage_tier=1): Full-res WebP + 320px thumb + OCR + FTS5.
  2. Warm Tier (storage_tier=2): 50% downsampled WebP (q=65) when older than
     `warm_downsample_after_days` OR total storage > 85% of `max_storage_gb`.
  3. Cold Tier (storage_tier=3): Deletes oldest media files when total storage >
     `max_storage_gb` OR free disk < `min_free_disk_gb`, while KEEPING all
     `sessions`, `frames` metadata, `ocr_text`, `frames_fts`, and `keystrokes_fts` forever!
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional

from PIL import Image

from core.paths import RUNTIME_ROOT, safe_resolve_under
from services.storage import StorageService, _encode_webp

logger = logging.getLogger(__name__)


def _prune_empty_dirs(root: Path) -> None:
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(str(root), topdown=False):
        p = Path(dirpath)
        if p == root:
            continue
        if not dirnames and not filenames:
            try:
                p.rmdir()
            except OSError:
                pass


class QuotaService:
    """Periodic 3-stage aging and ring-buffer pruning service."""

    def __init__(self, config, storage: StorageService, bus=None):
        self.config = config
        self.storage = storage
        self.bus = bus
        self.running = False
        self._task: Optional[asyncio.Task] = None
        self.last_run_stats: Dict[str, Any] = {}

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("QuotaService started.")

    async def stop(self) -> None:
        self.running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("QuotaService stopped.")

    async def _loop(self) -> None:
        while self.running:
            try:
                stats = await asyncio.to_thread(self.enforce_quota_now)
                self.last_run_stats = stats
                if self.bus and (stats["downsampled"] > 0 or stats["pruned"] > 0):
                    await self.bus.publish("quota_cleaned", stats)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("QuotaService loop error: %s", exc, exc_info=True)
            interval = max(10, int(self.config.get("quota.check_interval_sec", 300)))
            await asyncio.sleep(interval)

    def enforce_quota_now(
        self,
        max_storage_bytes: Optional[int] = None,
        min_free_disk_bytes: Optional[int] = None,
        warm_age_days: Optional[float] = None,
    ) -> Dict[str, Any]:
        max_bytes = (
            int(max_storage_bytes)
            if max_storage_bytes is not None
            else int(float(self.config.get("quota.max_storage_gb", 30.0)) * (1024**3))
        )
        min_free = (
            int(min_free_disk_bytes)
            if min_free_disk_bytes is not None
            else int(float(self.config.get("quota.min_free_disk_gb", 5.0)) * (1024**3))
        )
        age_days = (
            float(warm_age_days)
            if warm_age_days is not None
            else float(self.config.get("quota.warm_downsample_after_days", 14))
        )

        downsampled = 0
        pruned = 0
        reclaimed_bytes = 0

        # Stage 1 -> Stage 2: Downsample old hot frames (or when > 85% of quota)
        usage = self.storage.get_storage_usage()
        age_cutoff = time.time() - age_days * 86400.0
        warm_trigger = usage["total_media_bytes"] > int(max_bytes * 0.85)

        with self.storage._get_conn() as conn:
            if warm_trigger:
                candidates = conn.execute(
                    """
                    SELECT id, timestamp, monitor_id, filepath, byte_size, is_encrypted
                    FROM frames
                    WHERE storage_tier = 1 AND filepath != ''
                    ORDER BY timestamp ASC
                    LIMIT 200
                    """
                ).fetchall()
            else:
                candidates = conn.execute(
                    """
                    SELECT id, timestamp, monitor_id, filepath, byte_size, is_encrypted
                    FROM frames
                    WHERE storage_tier = 1 AND filepath != '' AND timestamp < ?
                    ORDER BY timestamp ASC
                    LIMIT 200
                    """,
                    (age_cutoff,),
                ).fetchall()

        for row in candidates:
            saved = self._downsample_frame_to_warm(row)
            if saved is not None:
                downsampled += 1
                reclaimed_bytes += saved

        # Stage 2 -> Stage 3: Cold media prune preserving metadata & FTS5 forever
        usage = self.storage.get_storage_usage()
        safety_loops = 0
        while (
            (usage["total_media_bytes"] > max_bytes or usage["free_disk_bytes"] < min_free)
            and safety_loops < 200
        ):
            safety_loops += 1
            with self.storage._get_conn() as conn:
                old_rows = conn.execute(
                    """
                    SELECT id, filepath, thumb_path, byte_size, thumb_byte_size
                    FROM frames
                    WHERE storage_tier IN (1, 2) AND (filepath != '' OR thumb_path != '')
                    ORDER BY timestamp ASC
                    LIMIT 50
                    """
                ).fetchall()
            if not old_rows:
                break

            with self.storage._get_conn() as conn:
                for row in old_rows:
                    for col in ("filepath", "thumb_path"):
                        rel = row[col] or ""
                        if not rel:
                            continue
                        resolved = safe_resolve_under(self.storage.base_folder, rel)
                        if resolved and resolved.is_file():
                            try:
                                resolved.unlink()
                            except OSError:
                                pass
                    reclaimed_bytes += int(row["byte_size"] or 0) + int(
                        row["thumb_byte_size"] or 0
                    )
                    conn.execute(
                        """
                        UPDATE frames
                        SET filepath = '', thumb_path = '', byte_size = 0, thumb_byte_size = 0, storage_tier = 3
                        WHERE id = ?
                        """,
                        (int(row["id"]),),
                    )
                    pruned += 1
                conn.commit()

            usage = self.storage.get_storage_usage()

        if pruned > 0:
            _prune_empty_dirs(self.storage.base_folder / "frames")
            _prune_empty_dirs(self.storage.base_folder / "thumbs")

        cleanup_stats = self.cleanup_temp_and_backups()

        return {
            "timestamp": time.time(),
            "downsampled": downsampled,
            "pruned": pruned,
            "reclaimed_bytes": reclaimed_bytes,
            "usage_after": usage,
            "cleanup": cleanup_stats,
        }

    def cleanup_temp_and_backups(
        self,
        max_temp_age_sec: int = 86400,
        keep_ota_backups: int = 5,
        max_corrupt_age_sec: int = 7 * 86400,
        runtime_root: Optional[Path] = None,
    ) -> Dict[str, int]:
        """Automatically prune stale export temps, old OTA config backups, and *.exe.old remnants."""
        now = time.time()
        root = Path(runtime_root or RUNTIME_ROOT).resolve()
        temp_removed = 0
        backups_pruned = 0
        remnants_removed = 0

        # 1. Stale temp export folders/files (sl11_export_*, sl11_replay_*)
        tmp_dir = Path(tempfile.gettempdir())
        for pattern in ("sl11_export_*", "sl11_replay_*"):
            for entry in tmp_dir.glob(pattern):
                try:
                    age = now - entry.stat().st_mtime
                    if age >= max_temp_age_sec:
                        if entry.is_dir():
                            shutil.rmtree(entry, ignore_errors=True)
                        else:
                            entry.unlink(missing_ok=True)
                        temp_removed += 1
                except OSError:
                    pass

        # 2. Prune older OTA config backups, keeping newest N
        backup_dir = root / ".ota_backups"
        if backup_dir.is_dir():
            backups = sorted(
                backup_dir.glob("config_*.json"),
                key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
                reverse=True,
            )
            for old_bk in backups[max(0, int(keep_ota_backups)):]:
                try:
                    old_bk.unlink(missing_ok=True)
                    backups_pruned += 1
                except OSError:
                    pass

        # 3. Clean stale corrupt config backups (>7d) and *.exe.old remnants
        for old_corrupt in root.glob("config.corrupt.*.json"):
            try:
                if (now - old_corrupt.stat().st_mtime) >= max_corrupt_age_sec:
                    old_corrupt.unlink(missing_ok=True)
                    remnants_removed += 1
            except OSError:
                pass
        for old_exe in root.glob("*.exe.old"):
            try:
                old_exe.unlink(missing_ok=True)
                remnants_removed += 1
            except OSError:
                pass

        return {
            "temp_removed": temp_removed,
            "backups_pruned": backups_pruned,
            "remnants_removed": remnants_removed,
        }

    def _downsample_frame_to_warm(self, row) -> Optional[int]:
        rel = row["filepath"] or ""
        if not rel:
            return None
        resolved = safe_resolve_under(self.storage.base_folder, rel)
        if resolved is None or not resolved.is_file():
            return None

        old_size = int(row["byte_size"] or resolved.stat().st_size)
        is_enc = bool(row["is_encrypted"])
        aad = self.storage._frame_aad(float(row["timestamp"]), int(row["monitor_id"]))

        try:
            raw = resolved.read_bytes()
            dec = (
                self.storage.crypto.decrypt_bytes(raw, aad=aad)
                if raw.startswith(b"SL11")
                else (
                    self.storage.crypto.decrypt_bytes(raw)
                    if raw.startswith(b"SL10")
                    else raw
                )
            )
            img = Image.open(io.BytesIO(dec)).convert("RGB")
            new_w = max(2, img.width // 2)
            new_h = max(2, img.height // 2)
            warm_img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)
            out_bytes = _encode_webp(warm_img, quality=65)
            if is_enc:
                out_bytes = self.storage.crypto.encrypt_bytes(out_bytes, aad=aad)

            tmp = resolved.with_suffix(resolved.suffix + ".tmp")
            tmp.write_bytes(out_bytes)
            os.replace(tmp, resolved)
            new_size = len(out_bytes)

            with self.storage._get_conn() as conn:
                conn.execute(
                    "UPDATE frames SET byte_size = ?, width = ?, height = ?, storage_tier = 2 WHERE id = ?",
                    (new_size, new_w, new_h, int(row["id"])),
                )
                conn.commit()
            return max(0, old_size - new_size)
        except Exception as exc:
            logger.debug("Warm downsample failed for frame #%s: %s", row["id"], exc)
            return None
