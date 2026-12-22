"""Live adaptive delta WebP Screen Peek, Win32 SendInput KVM, protected process manager,
workstation power/session actions, and safe remote file transfer.
"""

from __future__ import annotations

import base64
import ctypes
import io
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from PIL import Image

from core.paths import safe_resolve_under
from core.win32_utils import IS_WINDOWS, get_monitors

logger = logging.getLogger(__name__)

try:
    import mss
except Exception:
    mss = None

try:
    import psutil
except Exception:
    psutil = None

MAX_TRANSFER_BYTES = 50 * 1024 * 1024

PROTECTED_PROCS = frozenset(
    {
        "system",
        "system idle process",
        "idle",
        "registry",
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "services.exe",
        "lsass.exe",
        "svchost.exe",
        "winlogon.exe",
        "dwm.exe",
        "explorer.exe",
        "cloudflared.exe",
        "tailscaled.exe",
        "sshd.exe",
    }
)

_VK_MAP: Dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}


def resolve_vk_code(key_name: str) -> Optional[int]:
    k = str(key_name or "").strip().lower()
    if k in _VK_MAP:
        return _VK_MAP[k]
    if len(k) == 1:
        ch = k.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
        if IS_WINDOWS:
            try:
                vk = ctypes.windll.user32.VkKeyScanW(ord(k)) & 0xFF
                if vk != 0xFF:
                    return vk
            except Exception:
                pass
    return None


class RemoteKVMService:
    """Remote screen peek, Win32 input injection, process/power ops & file transfer."""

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
        """Delta-check & encode a peek frame to WebP; returns unchanged heartbeat if static."""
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
            rgb = rgb.resize(
                (max_width, max(1, int(round(rgb.height * ratio)))),
                Image.Resampling.BILINEAR,
            )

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
        self,
        monitor_id: int = 1,
        max_width: int = 1280,
        quality: int = 65,
        force_full: bool = False,
    ) -> Dict[str, Any]:
        if not self.config.get("remote.allow_live_peek", True):
            return {"ok": False, "error": "Live peek disabled on this node."}
        if mss is None:
            return {"ok": False, "error": "mss library unavailable."}
        try:
            with mss.mss() as sct:
                n_phys = len(sct.monitors) - 1
                idx = 0 if monitor_id == 0 else max(1, min(max(1, n_phys), int(monitor_id)))
                shot = sct.grab(sct.monitors[idx])
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            res = self.encode_peek_image(
                img,
                monitor_id=idx,
                max_width=max_width,
                quality=quality,
                force_full=force_full,
            )
            res["ok"] = True
            return res
        except Exception as exc:
            return {"ok": False, "error": f"Screen peek unavailable: {exc}"}

    def _map_norm_to_pixel(self, monitor_id: int, x_norm: float, y_norm: float) -> tuple[int, int]:
        monitors = get_monitors()
        target = None
        for m in monitors:
            if int(m["index"]) == int(monitor_id):
                target = m
                break
        if target is None:
            target = monitors[0] if monitors else {"left": 0, "top": 0, "width": 1920, "height": 1080}
        px = int(target["left"] + max(0.0, min(1.0, float(x_norm))) * max(1, int(target["width"]) - 1))
        py = int(target["top"] + max(0.0, min(1.0, float(y_norm))) * max(1, int(target["height"]) - 1))
        return px, py

    def inject_input(self, event: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
        """Inject normalized mouse/keyboard KVM actions via Win32 user32."""
        if not self.config.get("remote.allow_kvm_input", True):
            return {"ok": False, "error": "KVM input disabled on this node."}

        ev_type = str(event.get("type") or "").lower()
        monitor_id = int(event.get("monitor_id", 1))
        px, py = self._map_norm_to_pixel(
            monitor_id,
            float(event.get("x_norm", 0.5)),
            float(event.get("y_norm", 0.5)),
        )
        vks: List[int] = []
        if ev_type in ("key_tap", "hotkey"):
            raw_keys = event.get("keys") or ([event["key"]] if event.get("key") else [])
            for k in raw_keys:
                vk = resolve_vk_code(str(k))
                if vk is not None:
                    vks.append(vk)

        if dry_run or not IS_WINDOWS:
            return {
                "ok": True,
                "dry_run": True,
                "type": ev_type,
                "px": px,
                "py": py,
                "vks": vks,
            }

        try:
            user32 = ctypes.windll.user32
            if ev_type == "mouse_move":
                user32.SetCursorPos(px, py)
            elif ev_type == "mouse_click":
                user32.SetCursorPos(px, py)
                btn = str(event.get("button") or "left").lower()
                if btn == "right":
                    user32.mouse_event(0x0008, 0, 0, 0, 0)
                    user32.mouse_event(0x0010, 0, 0, 0, 0)
                elif btn == "middle":
                    user32.mouse_event(0x0020, 0, 0, 0, 0)
                    user32.mouse_event(0x0040, 0, 0, 0, 0)
                elif btn == "double":
                    for _ in range(2):
                        user32.mouse_event(0x0002, 0, 0, 0, 0)
                        user32.mouse_event(0x0004, 0, 0, 0, 0)
                else:
                    user32.mouse_event(0x0002, 0, 0, 0, 0)
                    user32.mouse_event(0x0004, 0, 0, 0, 0)
            elif ev_type == "mouse_down":
                user32.SetCursorPos(px, py)
                user32.mouse_event(0x0008 if event.get("button") == "right" else 0x0002, 0, 0, 0, 0)
            elif ev_type == "mouse_up":
                user32.SetCursorPos(px, py)
                user32.mouse_event(0x0010 if event.get("button") == "right" else 0x0004, 0, 0, 0, 0)
            elif ev_type == "mouse_scroll":
                user32.SetCursorPos(px, py)
                delta = int(event.get("delta", -120))
                user32.mouse_event(0x0800, 0, 0, delta, 0)
            elif ev_type in ("key_tap", "hotkey"):
                if not vks:
                    return {"ok": False, "error": "No valid virtual keys supplied"}
                for vk in vks:
                    user32.keybd_event(vk, 0, 0, 0)
                for vk in reversed(vks):
                    user32.keybd_event(vk, 0, 0x0002, 0)
            elif ev_type == "type_text":
                text = str(event.get("text") or "")
                self._send_unicode_text(text)
            else:
                return {"ok": False, "error": f"Unknown KVM event type: {ev_type}"}
            return {"ok": True, "type": ev_type, "px": px, "py": py, "vks": vks}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @staticmethod
    def _send_unicode_text(text: str) -> None:
        if not IS_WINDOWS or not text:
            return
        KEYEVENTF_UNICODE = 0x0004
        KEYEVENTF_KEYUP = 0x0002
        INPUT_KEYBOARD = 1

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", ctypes.c_ushort),
                ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
            ]

        class _INPUTUNION(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", ctypes.c_ulong), ("union", _INPUTUNION)]

        user32 = ctypes.windll.user32
        for ch in text:
            code = ord(ch)
            if code == 10:
                user32.keybd_event(0x0D, 0, 0, 0)
                user32.keybd_event(0x0D, 0, KEYEVENTF_KEYUP, 0)
                continue
            inp_down = INPUT(
                type=INPUT_KEYBOARD,
                union=_INPUTUNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, None)),
            )
            inp_up = INPUT(
                type=INPUT_KEYBOARD,
                union=_INPUTUNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, None)),
            )
            arr = (INPUT * 2)(inp_down, inp_up)
            user32.SendInput(2, arr, ctypes.sizeof(INPUT))

    # ------------------------------------------------------------------
    # Protected Process Manager
    # ------------------------------------------------------------------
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
                        "protected": name.lower() in PROTECTED_PROCS or int(info["pid"]) <= 4 or int(info["pid"]) == os.getpid(),
                    }
                )
            except Exception:
                continue
        key_fn = (lambda x: x["memory_mb"]) if sort_by == "memory" else (lambda x: x["cpu_pct"])
        procs.sort(key=key_fn, reverse=True)
        return procs[: max(1, min(200, int(limit)))]

    def kill_process(
        self, pid: int, extra_protected_pids: Optional[Set[int]] = None
    ) -> Dict[str, Any]:
        target_pid = int(pid)
        if target_pid <= 4 or target_pid == os.getpid():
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

    # ------------------------------------------------------------------
    # Power & Session Actions
    # ------------------------------------------------------------------
    def execute_power_action(self, action: str, dry_run: bool = False) -> Dict[str, Any]:
        act = str(action or "").strip().lower()
        allowed = {
            "monitor_off",
            "monitor_on",
            "lock_workstation",
            "tscon_console",
            "restart_explorer",
            "reboot_pc",
        }
        if act not in allowed:
            return {"ok": False, "error": f"Unsupported power action: {act}"}
        if dry_run or not IS_WINDOWS:
            return {"ok": True, "dry_run": True, "action": act}

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            if act == "monitor_off":
                ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
                return {"ok": True, "action": act}
            if act == "monitor_on":
                ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, -1)
                return {"ok": True, "action": act}
            if act == "lock_workstation":
                ctypes.windll.user32.LockWorkStation()
                return {"ok": True, "action": act}
            if act == "restart_explorer":
                subprocess.run(
                    ["cmd.exe", "/c", "taskkill /f /im explorer.exe & start explorer.exe"],
                    creationflags=flags,
                    check=False,
                    timeout=10,
                )
                return {"ok": True, "action": act}
            if act == "reboot_pc":
                subprocess.Popen(
                    ["shutdown.exe", "/r", "/t", "5", "/c", "Super Logger v11 Remote Reboot"],
                    creationflags=flags,
                )
                return {"ok": True, "action": act}
            if act == "tscon_console":
                out = subprocess.run(
                    ["query", "session"],
                    capture_output=True,
                    text=True,
                    creationflags=flags,
                    check=False,
                    timeout=10,
                ).stdout
                for line in out.splitlines():
                    m = re.search(r"\b(\d+)\s+(Active|Disc)\b", line, re.IGNORECASE)
                    if m:
                        sid = m.group(1)
                        res = subprocess.run(
                            ["tscon.exe", sid, "/dest:console"],
                            capture_output=True,
                            text=True,
                            creationflags=flags,
                            check=False,
                            timeout=10,
                        )
                        return {
                            "ok": res.returncode == 0,
                            "action": act,
                            "session_id": sid,
                            "stderr": res.stderr.strip(),
                        }
                return {"ok": False, "action": act, "error": "No active/disconnected session found"}
        except Exception as exc:
            return {"ok": False, "action": act, "error": str(exc)}
        return {"ok": False, "action": act}

    # ------------------------------------------------------------------
    # Safe File Quick-Transfer
    # ------------------------------------------------------------------
    def save_uploaded_file(
        self, filename: str, data_b64: str, dest_dir: Optional[Path] = None
    ) -> Dict[str, Any]:
        safe_name = os.path.basename(str(filename or "").strip()).replace("..", "_")
        if not safe_name:
            return {"ok": False, "error": "Invalid filename"}
        try:
            raw = base64.b64decode(data_b64)
        except Exception:
            return {"ok": False, "error": "Invalid base64 file data"}
        if len(raw) > MAX_TRANSFER_BYTES:
            return {"ok": False, "error": "File exceeds 50 MB transfer limit"}

        base = Path(self.config.get("node.base_folder")).resolve()
        target_dir = Path(dest_dir).resolve() if dest_dir else (base / "remote_uploads")
        target_dir.mkdir(parents=True, exist_ok=True)
        dest_path = safe_resolve_under(target_dir, safe_name)
        if dest_path is None:
            return {"ok": False, "error": "Resolved path escaped target directory"}
        dest_path.write_bytes(raw)
        return {"ok": True, "path": str(dest_path), "byte_size": len(raw)}

    def read_file_for_download(
        self, path_str: str, allowed_root: Optional[Path] = None
    ) -> Dict[str, Any]:
        if allowed_root is not None:
            target = safe_resolve_under(allowed_root, path_str)
            if target is None:
                return {"ok": False, "error": "Path outside allowed root"}
        else:
            target = Path(path_str).resolve()
        if not target.is_file():
            return {"ok": False, "error": "File not found"}
        size = target.stat().st_size
        if size > MAX_TRANSFER_BYTES:
            return {"ok": False, "error": "File exceeds 50 MB transfer limit"}
        raw = target.read_bytes()
        return {
            "ok": True,
            "filename": target.name,
            "byte_size": size,
            "data_b64": base64.b64encode(raw).decode("ascii"),
        }
