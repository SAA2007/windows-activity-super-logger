"""Linux Remote KVM: adaptive RGB-delta WebP screen peek, xdotool/ydotool input,
protected process manager, systemd/loginctl power actions & safe file transfer.
"""

from __future__ import annotations

import base64
import io
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from PIL import Image

from core.paths import safe_resolve_under
from core.platform_linux import IS_LINUX, detect_session_backend, get_monitors, grab_screen_image

logger = logging.getLogger(__name__)

try:
    import psutil
except Exception:
    psutil = None

PROTECTED_PROCS = frozenset(
    {
        "systemd",
        "init",
        "sshd",
        "dbus-daemon",
        "dbus-broker",
        "xorg",
        "xwayland",
        "gnome-shell",
        "kwin_wayland",
        "kwin_x11",
        "sway",
        "hyprland",
        "gdm",
        "gdm3",
        "sddm",
        "lightdm",
        "systemd-journald",
        "systemd-logind",
    }
)


def _map_key_to_xdo(key_name: str) -> str:
    k = str(key_name or "").strip().lower()
    mapping = {
        "ctrl": "Control_L",
        "control": "Control_L",
        "alt": "Alt_L",
        "shift": "Shift_L",
        "win": "Super_L",
        "super": "Super_L",
        "cmd": "Super_L",
        "enter": "Return",
        "return": "Return",
        "esc": "Escape",
        "escape": "Escape",
        "tab": "Tab",
        "space": "space",
        "backspace": "BackSpace",
        "del": "Delete",
        "delete": "Delete",
        "up": "Up",
        "down": "Down",
        "left": "Left",
        "right": "Right",
    }
    if k in mapping:
        return mapping[k]
    if k.startswith("f") and k[1:].isdigit() and 1 <= int(k[1:]) <= 24:
        return k.upper()
    return str(key_name).strip()


class RemoteKVMService:
    """Linux screen peek, input injection, protected process manager & power controls."""

    def __init__(self, config):
        self.config = config
        self._last_peek_luma: Dict[int, bytes] = {}

    def encode_peek_image(
        self,
        img: Image.Image,
        monitor_id: int = 1,
        max_width: int = 1280,
        quality: int = 65,
        force_full: bool = False,
    ) -> Dict[str, Any]:
        orig_w, orig_h = img.size
        cur_bytes = img.convert("RGB").resize((64, 36), Image.Resampling.BILINEAR).tobytes()
        prev = self._last_peek_luma.get(int(monitor_id))
        if not force_full and prev is not None and len(prev) == len(cur_bytes):
            total_px = max(1, len(cur_bytes) // 3)
            changed_px = 0
            for i in range(0, len(cur_bytes), 3):
                if (
                    abs(cur_bytes[i] - prev[i]) > 10
                    or abs(cur_bytes[i + 1] - prev[i + 1]) > 10
                    or abs(cur_bytes[i + 2] - prev[i + 2]) > 10
                ):
                    changed_px += 1
            pct_changed = (changed_px * 100.0) / total_px
            if pct_changed < 0.4:
                return {
                    "unchanged": True,
                    "monitor_id": int(monitor_id),
                    "timestamp": time.time(),
                    "diff_pct": round(pct_changed, 3),
                }

        self._last_peek_luma[int(monitor_id)] = cur_bytes
        rgb = img.convert("RGB") if img.mode != "RGB" else img
        if rgb.width > max_width:
            ratio = max_width / float(rgb.width)
            rgb = rgb.resize((max_width, max(1, int(round(rgb.height * ratio)))), Image.Resampling.BILINEAR)

        buf = io.BytesIO()
        rgb.save(buf, format="WEBP", quality=max(25, min(95, int(quality))), method=3)
        raw = buf.getvalue()
        return {
            "unchanged": False,
            "monitor_id": int(monitor_id),
            "timestamp": time.time(),
            "width": orig_w,
            "height": orig_h,
            "stream_width": rgb.width,
            "stream_height": rgb.height,
            "webp_b64": base64.b64encode(raw).decode("ascii"),
            "byte_size": len(raw),
        }

    def grab_peek_frame(
        self, monitor_id: int = 1, max_width: int = 1280, quality: int = 65, force_full: bool = False
    ) -> Dict[str, Any]:
        if not self.config.get("remote.allow_live_peek", True):
            return {"ok": False, "error": "Live peek disabled on this node."}
        mode = "stitched" if int(monitor_id) == 0 else "active"
        img = grab_screen_image(int(monitor_id), mode=mode)
        if img is None:
            return {"ok": False, "error": f"Screen peek unavailable (backend={detect_session_backend()})."}
        res = self.encode_peek_image(img, monitor_id=int(monitor_id), max_width=max_width, quality=quality, force_full=force_full)
        res["ok"] = True
        return res

    def _map_norm_to_pixel(self, monitor_id: int, x_norm: float, y_norm: float) -> tuple[int, int]:
        monitors = get_monitors()
        target = next((m for m in monitors if int(m["index"]) == int(monitor_id)), None)
        if target is None:
            target = monitors[0] if monitors else {"left": 0, "top": 0, "width": 1920, "height": 1080}
        px = int(target["left"] + max(0.0, min(1.0, float(x_norm))) * max(1, int(target["width"]) - 1))
        py = int(target["top"] + max(0.0, min(1.0, float(y_norm))) * max(1, int(target["height"]) - 1))
        return px, py

    def inject_input(self, event: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
        if not self.config.get("remote.allow_kvm_input", True):
            return {"ok": False, "error": "KVM input disabled on this node."}
        ev_type = str(event.get("type") or "").lower()
        monitor_id = int(event.get("monitor_id", 1))
        px, py = self._map_norm_to_pixel(monitor_id, float(event.get("x_norm", 0.5)), float(event.get("y_norm", 0.5)))
        raw_keys = event.get("keys") or ([event["key"]] if event.get("key") else [])
        mapped_keys = [_map_key_to_xdo(k) for k in raw_keys if str(k).strip()]

        if dry_run or not IS_LINUX:
            return {"ok": True, "dry_run": True, "type": ev_type, "px": px, "py": py, "keys": mapped_keys}

        backend = detect_session_backend()
        xdo = shutil.which("xdotool")
        if backend == "x11" and xdo:
            try:
                if ev_type == "mouse_move":
                    subprocess.run([xdo, "mousemove", str(px), str(py)], timeout=2, check=False)
                elif ev_type == "mouse_click":
                    btn = {"left": "1", "middle": "2", "right": "3"}.get(str(event.get("button") or "left").lower(), "1")
                    repeat = "2" if str(event.get("button") or "").lower() == "double" else "1"
                    subprocess.run([xdo, "mousemove", str(px), str(py), "click", "--repeat", repeat, btn], timeout=2, check=False)
                elif ev_type == "mouse_scroll":
                    delta = int(event.get("delta", -120))
                    btn = "4" if delta > 0 else "5"
                    subprocess.run([xdo, "mousemove", str(px), str(py), "click", btn], timeout=2, check=False)
                elif ev_type in ("key_tap", "hotkey") and mapped_keys:
                    subprocess.run([xdo, "key", "+".join(mapped_keys)], timeout=2, check=False)
                elif ev_type == "type_text":
                    subprocess.run([xdo, "type", "--clearmodifiers", "--", str(event.get("text") or "")], timeout=5, check=False)
                else:
                    return {"ok": False, "error": f"Unsupported KVM event: {ev_type}"}
                return {"ok": True, "type": ev_type, "px": px, "py": py, "keys": mapped_keys}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        return {"ok": False, "error": f"KVM input requires xdotool on X11 (or ydotool on Wayland); backend={backend}"}

    def list_processes(self, limit: int = 60, sort_by: str = "cpu") -> List[Dict[str, Any]]:
        if psutil is None:
            return []
        procs: List[Dict[str, Any]] = []
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info", "username"]):
            try:
                info = p.info
                mem_mb = round((info["memory_info"].rss / (1024 * 1024)), 1) if info.get("memory_info") else 0.0
                name = str(info.get("name") or "")
                procs.append(
                    {
                        "pid": int(info["pid"]),
                        "name": name,
                        "cpu_pct": round(float(info.get("cpu_percent") or 0.0), 1),
                        "memory_mb": mem_mb,
                        "username": str(info.get("username") or ""),
                        "protected": name.lower() in PROTECTED_PROCS or int(info["pid"]) <= 1 or int(info["pid"]) == os.getpid(),
                    }
                )
            except Exception:
                continue
        procs.sort(key=(lambda x: x["memory_mb"]) if sort_by == "memory" else (lambda x: x["cpu_pct"]), reverse=True)
        return procs[: max(1, min(200, int(limit)))]

    def kill_process(self, pid: int, extra_protected_pids: Optional[Set[int]] = None) -> Dict[str, Any]:
        target_pid = int(pid)
        if target_pid <= 1 or target_pid == os.getpid():
            return {"ok": False, "error": f"Refusing to terminate protected PID {target_pid}"}
        if extra_protected_pids and target_pid in extra_protected_pids:
            return {"ok": False, "error": f"PID {target_pid} is protected by supervisor"}
        if psutil is None:
            return {"ok": False, "error": "psutil unavailable"}
        try:
            proc = psutil.Process(target_pid)
            name = proc.name()
            if name.lower() in PROTECTED_PROCS:
                return {"ok": False, "error": f"Refusing to terminate protected system process '{name}'"}
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except psutil.TimeoutExpired:
                proc.kill()
            return {"ok": True, "pid": target_pid, "name": name}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def execute_power_action(self, action: str, dry_run: bool = False) -> Dict[str, Any]:
        act = str(action or "").strip().lower()
        allowed = {"monitor_off", "monitor_on", "lock_workstation", "reboot_pc"}
        if act not in allowed:
            return {"ok": False, "error": f"Unsupported Linux power action: {act}"}
        if dry_run or not IS_LINUX:
            return {"ok": True, "dry_run": True, "action": act}
        try:
            if act == "monitor_off":
                if shutil.which("xset") and os.environ.get("DISPLAY"):
                    subprocess.run(["xset", "dpms", "force", "off"], timeout=5, check=False)
                    return {"ok": True, "action": act}
                if shutil.which("wlopm"):
                    subprocess.run(["wlopm", "--off", "*"], timeout=5, check=False)
                    return {"ok": True, "action": act}
                return {"ok": False, "error": "No xset/wlopm available for monitor_off."}
            if act == "monitor_on":
                if shutil.which("xset") and os.environ.get("DISPLAY"):
                    subprocess.run(["xset", "dpms", "force", "on"], timeout=5, check=False)
                    return {"ok": True, "action": act}
                if shutil.which("wlopm"):
                    subprocess.run(["wlopm", "--on", "*"], timeout=5, check=False)
                    return {"ok": True, "action": act}
                return {"ok": False, "error": "No xset/wlopm available for monitor_on."}
            if act == "lock_workstation":
                subprocess.run(["loginctl", "lock-session"], timeout=5, check=False)
                return {"ok": True, "action": act}
            if act == "reboot_pc":
                subprocess.Popen(["systemctl", "reboot"])
                return {"ok": True, "action": act}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": f"Failed executing {act}"}

    def save_uploaded_file(self, rel_or_abs_path: str, data_b64: str, max_bytes: int = 50 * 1024 * 1024) -> Dict[str, Any]:
        raw = base64.b64decode(data_b64)
        if len(raw) > max_bytes:
            return {"ok": False, "error": f"File exceeds {max_bytes // (1024 * 1024)} MB limit."}
        base_dir = Path(str(self.config.get("node.base_folder"))) / "transfers"
        base_dir.mkdir(parents=True, exist_ok=True)
        name = Path(rel_or_abs_path).name
        dest = safe_resolve_under(base_dir, name)
        if dest is None:
            return {"ok": False, "error": "Invalid destination filename."}
        dest.write_bytes(raw)
        return {"ok": True, "path": str(dest), "byte_size": len(raw)}

    def read_file_for_download(self, target_path: str, max_bytes: int = 50 * 1024 * 1024) -> Dict[str, Any]:
        p = Path(target_path).expanduser()
        if not p.is_file():
            return {"ok": False, "error": f"File not found: {target_path}"}
        size = p.stat().st_size
        if size > max_bytes:
            return {"ok": False, "error": f"File exceeds {max_bytes // (1024 * 1024)} MB limit."}
        return {"ok": True, "filename": p.name, "byte_size": size, "data_b64": base64.b64encode(p.read_bytes()).decode("ascii")}
