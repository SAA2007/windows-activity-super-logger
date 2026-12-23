"""Thread-safe structured configuration manager with dotted-key access and secret masking."""

from __future__ import annotations

import base64
import copy
import json
import logging
import os
import secrets
import shutil
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from core.paths import DEFAULT_CONFIG_PATH, DEFAULT_DATA_DIR, RUNTIME_ROOT

logger = logging.getLogger(__name__)

SECRET_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "password_salt",
        "totp_secret",
        "session_secret",
        "owner_private_key_b64",
        "enrollment_token",
        "cloudflared_tunnel_token",
        "locator_admin_token",
        "locator_read_token",
        "relay_admin_token",
        "relay_read_token",
        "key_ring",
        "salt",
    }
)


def _deep_merge(dst: Dict[str, Any], src: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_merge(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)
    return dst


def _mask_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in data.items():
        if k in SECRET_KEYS:
            if isinstance(v, dict):
                out[k] = {sub_k: "********" for sub_k in v.keys()}
            elif isinstance(v, str) and v:
                out[k] = "********"
            else:
                out[k] = "" if isinstance(v, str) else v
        elif isinstance(v, dict):
            out[k] = _mask_dict(v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def get_lan_ips() -> List[str]:
    """Return active non-loopback IPv4 addresses for LAN display/fast-path."""
    ips: List[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.2)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if (
                ip
                and not ip.startswith("127.")
                and not ip.startswith("169.254.")
                and ip not in ips
            ):
                ips.append(ip)
    except OSError:
        pass
    return ips


class ConfigManager:
    """Thread-safe JSON config with atomic writes, corruption recovery, and dotted keys."""

    DEFAULT_CONFIG: Dict[str, Any] = {
        "node": {
            "node_id": "",
            "node_name": "",
            "role": "owner_hub",  # "standalone" | "owner_hub" | "managed_agent"
            "tags": [],
            "expose_local_ui": True,
            "base_folder": str(DEFAULT_DATA_DIR),
        },
        "network": {
            "listen_host": "127.0.0.1",
            "listen_port": 8110,
            "supervisor_port": 8111,
            "desktop_ipc_port": 8112,
            "hub_wss_urls": [],
            "cloudflared_enabled": False,
            "cloudflared_protocol": "http2",
            "cloudflared_tunnel_token": "",
            "cloudflared_public_url": "",
            "locator_url": "",
            "locator_admin_token": "",
            "locator_read_token": "",
            "relay_wss_url": "",
            "relay_admin_token": "",
            "relay_read_token": "",
            "lan_discovery_enabled": True,
        },
        "capture": {
            "monitor_mode": "active",  # "active" | "all_separate" | "stitched"
            "selected_monitors": [1],
            "adaptive_min_sec": 3,
            "adaptive_max_sec": 30,
            "dedup_enabled": True,
            "dedup_threshold_pct": 0.8,
            "webp_quality": 80,
            "thumb_width": 320,
            "draw_timestamp": False,
        },
        "telemetry": {
            "poll_interval_sec": 1.0,
            "afk_timeout_sec": 180,
            "log_keys": True,
            "log_mouse": True,
            "capture_browser_urls": True,
            "sanitize_urls": False,
            "capture_audio_sessions": True,
            "vitals_interval_sec": 15.0,
        },
        "guardrails": {
            "privacy_exclusions_enabled": False,
            "skip_password_managers": True,
            "skip_private_browsing": True,
            "skip_drm_windows": True,
            "custom_exclusion_regexes": [],
            "exclusion_action": "metadata_only",  # "metadata_only" | "skip_all"
            "fullscreen_game_throttle_enabled": False,
        },
        "ocr": {
            "enabled": True,
            "preferred_engine": "winrt",  # "winrt" | "rapidocr" | "tesseract"
            "cpu_throttle_pct": 80.0,
            "pause_on_battery": False,
            "tesseract_cmd": "",
        },
        "encryption": {
            "enabled": False,
            "password": "",
            "salt": "",
            "active_key_id": "",
            "key_ring": {},
        },
        "quota": {
            "max_storage_gb": 30.0,
            "min_free_disk_gb": 5.0,
            "warm_downsample_after_days": 14,
            "check_interval_sec": 300,
        },
        "remote": {
            "allow_live_peek": True,
            "allow_kvm_input": True,
            "allow_remote_shell": True,
            "shell_default_timeout_sec": 120,
        },
        "auth": {
            "auth_enabled": True,
            "username": "owner",
            "password_hash": "",
            "password_salt": "",
            "totp_enabled": False,
            "totp_secret": "",
            "session_secret": "",
            "owner_private_key_b64": "",
            "owner_public_key_b64": "",
            "enrollment_token": "",
        },
    }

    def __init__(self, config_path: Union[str, Path] = DEFAULT_CONFIG_PATH):
        self.config_path = Path(config_path).resolve()
        self._lock = threading.RLock()
        self.config: Dict[str, Any] = copy.deepcopy(self.DEFAULT_CONFIG)
        self.is_first_run = not self.config_path.exists()
        self.load()

    def load(self) -> Dict[str, Any]:
        dirty = False
        with self._lock:
            if self.config_path.exists():
                try:
                    with open(self.config_path, "r", encoding="utf-8-sig") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        _deep_merge(self.config, loaded)
                    else:
                        raise ValueError("Top-level config JSON must be an object")
                except Exception as exc:
                    backup_path = self.config_path.with_suffix(
                        f".corrupt.{int(time.time())}.json"
                    )
                    logger.error(
                        "Corrupt config at %s (%s). Backing up to %s and restoring defaults.",
                        self.config_path,
                        exc,
                        backup_path,
                    )
                    try:
                        shutil.copy2(self.config_path, backup_path)
                    except OSError:
                        pass
                    self.config = copy.deepcopy(self.DEFAULT_CONFIG)
                    dirty = True

            dirty = self._ensure_identity_and_normalize() or dirty
            if dirty or self.is_first_run:
                self.save()
                self.is_first_run = False
            return copy.deepcopy(self.config)

    def _ensure_identity_and_normalize(self) -> bool:
        changed = False
        node = self.config["node"]
        if not node.get("node_id"):
            node["node_id"] = uuid.uuid4().hex[:12]
            changed = True
        if not node.get("node_name"):
            node["node_name"] = socket.gethostname() or "windows-node"
            changed = True

        base = str(node.get("base_folder", "")).strip()
        if not base:
            node["base_folder"] = str(DEFAULT_DATA_DIR)
            changed = True
        elif not os.path.isabs(base):
            node["base_folder"] = str((RUNTIME_ROOT / base).resolve())

        auth = self.config["auth"]
        if not auth.get("session_secret"):
            auth["session_secret"] = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
            changed = True

        net = self.config["network"]
        net["listen_port"] = _clamp_int(net.get("listen_port", 8110), 1, 65535, 8110)
        net["supervisor_port"] = _clamp_int(net.get("supervisor_port", 8111), 1, 65535, 8111)
        net["desktop_ipc_port"] = _clamp_int(net.get("desktop_ipc_port", 8112), 1, 65535, 8112)

        cap = self.config["capture"]
        cap["adaptive_min_sec"] = _clamp_int(cap.get("adaptive_min_sec", 3), 1, 300, 3)
        cap["adaptive_max_sec"] = _clamp_int(
            cap.get("adaptive_max_sec", 30), cap["adaptive_min_sec"], 3600, 30
        )
        cap["webp_quality"] = _clamp_int(cap.get("webp_quality", 80), 20, 100, 80)
        cap["thumb_width"] = _clamp_int(cap.get("thumb_width", 320), 120, 640, 320)
        try:
            cap["dedup_threshold_pct"] = max(0.0, min(100.0, float(cap.get("dedup_threshold_pct", 0.8))))
        except (TypeError, ValueError):
            cap["dedup_threshold_pct"] = 0.8

        quota = self.config["quota"]
        try:
            quota["max_storage_gb"] = max(0.05, float(quota.get("max_storage_gb", 30.0)))
        except (TypeError, ValueError):
            quota["max_storage_gb"] = 30.0
        try:
            quota["min_free_disk_gb"] = max(0.1, float(quota.get("min_free_disk_gb", 5.0)))
        except (TypeError, ValueError):
            quota["min_free_disk_gb"] = 5.0
        quota["warm_downsample_after_days"] = _clamp_int(
            quota.get("warm_downsample_after_days", 14), 0, 3650, 14
        )
        quota["check_interval_sec"] = _clamp_int(
            quota.get("check_interval_sec", 300), 10, 86400, 300
        )

        if node.get("role") not in ("standalone", "owner_hub", "managed_agent"):
            node["role"] = "owner_hub"
        return changed

    def save(self) -> None:
        with self._lock:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.config_path.with_name(f"{self.config_path.name}.tmp")
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(self.config, f, indent=4)
                os.replace(tmp_path, self.config_path)
            except Exception as exc:
                logger.error("Failed saving config to %s: %s", self.config_path, exc)
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except OSError:
                    pass

    def _resolve_container(self, key: str) -> Tuple[Optional[Dict[str, Any]], str]:
        if "." in key:
            parts = key.split(".")
            cur: Any = self.config
            for p in parts[:-1]:
                if not isinstance(cur, dict) or p not in cur:
                    return None, parts[-1]
                cur = cur[p]
            return cur if isinstance(cur, dict) else None, parts[-1]
        if key in self.config:
            return self.config, key
        # Shorthand lookup for top-level legacy keys
        if key == "base_folder":
            return self.config["node"], "base_folder"
        return self.config, key

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            if "." in key:
                parts = key.split(".")
                cur: Any = self.config
                for p in parts:
                    if isinstance(cur, dict) and p in cur:
                        cur = cur[p]
                    else:
                        return default
                return copy.deepcopy(cur)
            if key == "base_folder":
                return self.config["node"]["base_folder"]
            if key in self.config:
                return copy.deepcopy(self.config[key])
            return default

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            if "." in key:
                parts = key.split(".")
                cur = self.config
                for p in parts[:-1]:
                    if p not in cur or not isinstance(cur[p], dict):
                        cur[p] = {}
                    cur = cur[p]
                cur[parts[-1]] = copy.deepcopy(value)
            elif key == "base_folder":
                self.config["node"]["base_folder"] = str(value)
            else:
                self.config[key] = copy.deepcopy(value)
            self._ensure_identity_and_normalize()
            self.save()

    def update(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        """Update nested dicts or dotted keys atomically, ignoring masked placeholder strings."""
        with self._lock:
            self._apply_updates(updates)
            self._ensure_identity_and_normalize()
            self.save()
            return copy.deepcopy(self.config)

    def _apply_updates(self, updates: Dict[str, Any]) -> None:
        for k, v in updates.items():
            if v == "********":
                continue
            if "." in k:
                container, leaf = self._resolve_container(k)
                if container is None:
                    parts = k.split(".")
                    cur = self.config
                    for p in parts[:-1]:
                        if p not in cur or not isinstance(cur[p], dict):
                            cur[p] = {}
                        cur = cur[p]
                    cur[parts[-1]] = copy.deepcopy(v)
                else:
                    container[leaf] = _coerce_value(container.get(leaf), v)
            elif isinstance(v, dict) and isinstance(self.config.get(k), dict):
                if k in SECRET_KEYS:
                    filtered = {sk: sv for sk, sv in v.items() if sv != "********"}
                    self.config[k].update(filtered)
                else:
                    self._apply_nested(self.config[k], v)
            elif k == "base_folder":
                self.config["node"]["base_folder"] = str(v)
            else:
                self.config[k] = _coerce_value(self.config.get(k), v)

    def _apply_nested(self, target: Dict[str, Any], patch: Dict[str, Any]) -> None:
        for k, v in patch.items():
            if v == "********":
                continue
            if isinstance(v, dict) and isinstance(target.get(k), dict):
                if k in SECRET_KEYS:
                    filtered = {sk: sv for sk, sv in v.items() if sv != "********"}
                    target[k].update(filtered)
                else:
                    self._apply_nested(target[k], v)
            else:
                target[k] = _coerce_value(target.get(k), v)

    def to_dict(self, mask_secrets: bool = True) -> Dict[str, Any]:
        with self._lock:
            raw = copy.deepcopy(self.config)
        if not mask_secrets:
            return raw
        masked = _mask_dict(raw)
        auth = raw.get("auth", {})
        enc = raw.get("encryption", {})
        masked["secret_flags"] = {
            "has_password_hash": bool(auth.get("password_hash")),
            "has_totp": bool(auth.get("totp_secret")),
            "has_owner_private_key": bool(auth.get("owner_private_key_b64")),
            "has_owner_public_key": bool(auth.get("owner_public_key_b64")),
            "has_enrollment_token": bool(auth.get("enrollment_token")),
            "has_encryption_password": bool(enc.get("password")),
            "encryption_key_count": len(enc.get("key_ring") or {}),
        }
        return masked


def _clamp_int(val: Any, lo: int, hi: int, fallback: int) -> int:
    try:
        return max(lo, min(hi, int(float(val))))
    except (TypeError, ValueError):
        return fallback


def _coerce_value(existing: Any, new_val: Any) -> Any:
    if isinstance(existing, bool):
        if isinstance(new_val, str):
            return new_val.strip().lower() in ("true", "1", "yes", "on")
        return bool(new_val)
    if isinstance(existing, int) and not isinstance(existing, bool):
        if isinstance(new_val, bool):
            return existing
        try:
            return int(float(new_val))
        except (TypeError, ValueError):
            return existing
    if isinstance(existing, float):
        if isinstance(new_val, bool):
            return existing
        try:
            return float(new_val)
        except (TypeError, ValueError):
            return existing
    return copy.deepcopy(new_val)
