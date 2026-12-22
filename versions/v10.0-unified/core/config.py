import json
import logging
import os
import shutil
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

V10_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = V10_ROOT / "config.json"
DEFAULT_DATA_DIR = V10_ROOT / "data"


def get_lan_ips() -> List[str]:
    """Returns all active non-loopback IPv4 addresses for remote access."""
    ips: List[str] = []
    try:
        # Primary outbound interface IP
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.2)
            s.connect(("8.8.8.8", 80))
            primary_ip = s.getsockname()[0]
            if primary_ip and not primary_ip.startswith("127."):
                ips.append(primary_ip)
    except Exception:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass

    return ips


class ConfigManager:
    """Thread-safe configuration manager with atomic JSON persistence and corruption recovery."""

    DEFAULT_CONFIG: Dict[str, Any] = {
        "base_folder": str(DEFAULT_DATA_DIR),
        "prompt_first_run": False,
        "webui_host": "0.0.0.0",
        "webui_port": 8000,
        "auth_enabled": False,
        "webui_username": "admin",
        "webui_password": "admin",
        "capture_interval_sec": 10,
        "min_free_space_gb": 5.0,
        "retention_days": 30,
        "draw_timestamp": False,
        "enable_ocr": True,
        "ocr_realtime": True,
        "auto_install_tesseract": True,
        "ocr_workers": 1,
        "tesseract_cmd": "",
        "encryption_enabled": False,
        "encryption_password": "",
        "encryption_key": "",
        "encryption_salt": "",
    }

    def __init__(self, config_path: str | Path = DEFAULT_CONFIG_PATH):
        self.config_path = Path(config_path).resolve()
        self._lock = threading.RLock()
        self.config: Dict[str, Any] = self.DEFAULT_CONFIG.copy()
        self.is_first_run = not self.config_path.exists()
        self.load()

    def load(self) -> Dict[str, Any]:
        with self._lock:
            if self.config_path.exists():
                try:
                    with open(self.config_path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        self.config.update(loaded)
                except Exception as e:
                    backup_path = self.config_path.with_suffix(f".corrupt.{int(time.time())}.json")
                    logger.error(
                        f"Corrupt config file at {self.config_path} ({e}). Backing up to {backup_path} and restoring defaults."
                    )
                    try:
                        shutil.copy2(self.config_path, backup_path)
                    except Exception:
                        pass

            self._normalize_paths()
            return self.config.copy()

    def _normalize_paths(self) -> None:
        base = str(self.config.get("base_folder", "")).strip()
        if not base:
            self.config["base_folder"] = str(DEFAULT_DATA_DIR)
        elif not os.path.isabs(base):
            self.config["base_folder"] = str((V10_ROOT / base).resolve())

        # Clamp numeric fields to safe ranges
        try:
            self.config["capture_interval_sec"] = max(1, min(3600, int(self.config.get("capture_interval_sec", 10))))
        except (ValueError, TypeError):
            self.config["capture_interval_sec"] = 10

        try:
            self.config["webui_port"] = max(1, min(65535, int(self.config.get("webui_port", 8000))))
        except (ValueError, TypeError):
            self.config["webui_port"] = 8000

    def save(self) -> None:
        with self._lock:
            try:
                self.config_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = self.config_path.with_suffix(".json.tmp")
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(self.config, f, indent=4)
                os.replace(tmp_path, self.config_path)
            except Exception as e:
                logger.error(f"Failed to save config to {self.config_path}: {e}")

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self.config.get(key, default)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self.config[key] = value
            self._normalize_paths()
            self.save()

    def update(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            for k, v in updates.items():
                if k in self.DEFAULT_CONFIG:
                    expected_type = type(self.DEFAULT_CONFIG[k])
                    try:
                        if expected_type is bool and isinstance(v, str):
                            v = v.strip().lower() in ("true", "1", "yes", "on")
                        elif expected_type is int and not isinstance(v, bool):
                            v = int(float(v))
                        elif expected_type is float and not isinstance(v, bool):
                            v = float(v)
                    except (ValueError, TypeError):
                        pass
                self.config[k] = v

            self._normalize_paths()
            self.save()
            return self.config.copy()

    def to_dict(self, mask_secrets: bool = False) -> Dict[str, Any]:
        with self._lock:
            data = self.config.copy()
        if mask_secrets:
            data["has_encryption_key"] = bool(data.get("encryption_key"))
        return data
