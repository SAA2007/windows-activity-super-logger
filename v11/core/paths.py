"""Frozen-safe path resolution, path-traversal protection, and rotating logging."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional, Union

# CODE_ROOT points to bundled read-only assets/source (PyInstaller _MEIPASS or v11/).
if getattr(sys, "frozen", False):
    CODE_ROOT: Path = Path(getattr(sys, "_MEIPASS")).resolve()
    RUNTIME_ROOT: Path = Path(sys.executable).resolve().parent
else:
    CODE_ROOT = Path(__file__).resolve().parent.parent
    RUNTIME_ROOT = CODE_ROOT

DEFAULT_CONFIG_PATH: Path = RUNTIME_ROOT / "config.json"
DEFAULT_DATA_DIR: Path = RUNTIME_ROOT / "data"
DEFAULT_SECRETS_DIR: Path = RUNTIME_ROOT / "secrets"
DEFAULT_LOG_DIR: Path = RUNTIME_ROOT / "logs"


def safe_resolve_under(
    base_dir: Union[Path, str],
    target: Union[Path, str],
) -> Optional[Path]:
    """Resolve *target* and return it ONLY if it stays strictly inside *base_dir*.

    Prevents path traversal (e.g., ``../../Windows/win.ini``) and arbitrary absolute
    path reads outside the storage directory.
    """
    if target is None:
        return None
    raw = str(target).strip()
    if not raw or "\x00" in raw:
        return None

    try:
        base = Path(base_dir).resolve()
        target_path = Path(raw)
        candidate = (
            target_path.resolve()
            if target_path.is_absolute()
            else (base / target_path).resolve()
        )
        if candidate.is_relative_to(base):
            return candidate
        return None
    except (OSError, ValueError, RuntimeError):
        return None


def setup_rotating_logger(
    name: str,
    log_path: Union[Path, str],
    level: int = logging.INFO,
    max_bytes: int = 10 * 1024 * 1024,
    backup_count: int = 5,
) -> logging.Logger:
    """Configure a logger with idempotent rotating file + console handlers."""
    logger = logging.getLogger(name)
    logger.setLevel(level)

    resolved_log = Path(log_path).resolve()
    resolved_log.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )

    has_file = False
    has_stream = False
    for h in logger.handlers:
        if isinstance(h, RotatingFileHandler):
            try:
                if Path(h.baseFilename).resolve() == resolved_log:
                    has_file = True
            except OSError:
                pass
        elif isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
            has_stream = True

    if not has_file:
        fh = RotatingFileHandler(
            str(resolved_log),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        fh.setLevel(level)
        fh.setFormatter(formatter)
        logger.addHandler(fh)

    if not has_stream and sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setLevel(level)
        sh.setFormatter(formatter)
        logger.addHandler(sh)

    return logger
