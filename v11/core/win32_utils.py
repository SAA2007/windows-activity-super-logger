"""Windows DPI v2, monitor topology, lock/AFK detection, DRM, fullscreen & mutex helpers."""

from __future__ import annotations

import ctypes
import logging
import re
import sys
from ctypes import wintypes
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

_PASSWORD_MANAGER_PROCS = frozenset(
    {
        "bitwarden.exe",
        "1password.exe",
        "keepass.exe",
        "keepassxc.exe",
        "lastpass.exe",
        "dashlane.exe",
        "credentialuibroker.exe",
    }
)
_PRIVATE_TITLE_RE = re.compile(
    r"(?i)(\bInPrivate\b|\bIncognito\b|\bPrivate Browsing\b|\bTor Browser\b)"
)
_PRIVATE_URL_RE = re.compile(
    r"(?i)^(chrome|edge|brave)://(settings/passwords|wallet/passwords)"
)

IS_WINDOWS = sys.platform == "win32"

try:
    import win32gui
    import win32process
except Exception:
    win32gui = None
    win32process = None

try:
    import psutil
except Exception:
    psutil = None


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def enable_per_monitor_dpi_v2() -> bool:
    """Enable Per-Monitor DPI Awareness v2 so multi-monitor captures aren't cropped."""
    if not IS_WINDOWS:
        return False
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return True
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return True
    except Exception:
        return False


class SingleInstanceMutex:
    """Win32 Named Mutex preventing duplicate capture instances against the same DB."""

    def __init__(self, name: str = r"Global\SuperLoggerV11Desktop"):
        self.name = name
        self._handle = None
        self.acquired = False

    def acquire(self) -> bool:
        if not IS_WINDOWS:
            self.acquired = True
            return True
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateMutexW(None, False, self.name)
            if not handle:
                return False
            ERROR_ALREADY_EXISTS = 183
            if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                return False
            self._handle = handle
            self.acquired = True
            return True
        except Exception as exc:
            logger.debug("Mutex acquire error: %s", exc)
            return False

    def release(self) -> None:
        if IS_WINDOWS and self._handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        self.acquired = False


def get_monitors() -> List[Dict[str, Any]]:
    """Enumerate physical monitors using mss (with DPI-aware bounds)."""
    monitors: List[Dict[str, Any]] = []
    try:
        import mss

        with mss.mss() as sct:
            for idx, m in enumerate(sct.monitors[1:], start=1):
                monitors.append(
                    {
                        "index": idx,
                        "left": int(m["left"]),
                        "top": int(m["top"]),
                        "width": int(m["width"]),
                        "height": int(m["height"]),
                        "is_primary": idx == 1,
                    }
                )
    except Exception as exc:
        logger.debug("Monitor enumeration failed: %s", exc)
    return monitors


def get_foreground_window_info() -> Dict[str, Any]:
    """Return foreground window hwnd, pid, process_name, exe_path, and title."""
    info: Dict[str, Any] = {
        "hwnd": 0,
        "pid": 0,
        "process_name": "Unknown",
        "exe_path": "",
        "title": "Unknown",
    }
    if not IS_WINDOWS or win32gui is None:
        return info

    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return info
        info["hwnd"] = int(hwnd)
        raw_title = win32gui.GetWindowText(hwnd) or ""
        if raw_title.strip():
            info["title"] = raw_title.strip()

        if win32process is not None:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            info["pid"] = int(pid or 0)
            if pid and pid > 0 and psutil is not None:
                try:
                    proc = psutil.Process(pid)
                    info["process_name"] = proc.name()
                    try:
                        info["exe_path"] = proc.exe() or ""
                    except Exception:
                        pass
                except Exception:
                    info["process_name"] = "System"
    except Exception as exc:
        logger.debug("get_foreground_window_info error: %s", exc)
    return info


def get_idle_seconds() -> float:
    """Return seconds since the last mouse/keyboard input via GetLastInputInfo."""
    if not IS_WINDOWS:
        return 0.0
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return 0.0
        now_tick = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
        elapsed_ms = (now_tick - (lii.dwTime & 0xFFFFFFFF)) & 0xFFFFFFFF
        return round(elapsed_ms / 1000.0, 2)
    except Exception:
        return 0.0


def is_workstation_locked() -> bool:
    """Detect locked workstation / UAC secure desktop without leaking desktop handles."""
    if not IS_WINDOWS:
        return False
    DESKTOP_SWITCHDESKTOP = 0x0100
    hdesk = None
    try:
        user32 = ctypes.windll.user32
        hdesk = user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
        if not hdesk:
            return True
        return False
    except Exception:
        return False
    finally:
        if hdesk:
            try:
                ctypes.windll.user32.CloseDesktop(hdesk)
            except Exception:
                pass


def is_window_drm_protected(hwnd: int) -> bool:
    """Return True if window sets WDA_MONITOR or WDA_EXCLUDEFROMCAPTURE display affinity."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        affinity = wintypes.DWORD(0)
        ok = ctypes.windll.user32.GetWindowDisplayAffinity(
            wintypes.HWND(hwnd), ctypes.byref(affinity)
        )
        return bool(ok and affinity.value != 0)
    except Exception:
        return False


def is_fullscreen_3d_active() -> bool:
    """Detect fullscreen D3D games / exclusive fullscreen apps via SHQueryUserNotificationState."""
    if not IS_WINDOWS:
        return False
    try:
        state = ctypes.c_int(0)
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
        if hr == 0:
            # 3 = QUNS_RUNNING_D3D_FULL_SCREEN
            return state.value == 3
        return False
    except Exception:
        return False


def get_monitor_index_for_hwnd(hwnd: int, monitors: List[Dict[str, Any]]) -> int:
    """Return 1-based monitor index containing the center of *hwnd*."""
    if not monitors:
        return 1
    if not IS_WINDOWS or win32gui is None or not hwnd:
        return int(monitors[0].get("index", 1))
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        cx = (left + right) // 2
        cy = (top + bottom) // 2
        for m in monitors:
            if (
                m["left"] <= cx < m["left"] + m["width"]
                and m["top"] <= cy < m["top"] + m["height"]
            ):
                return int(m["index"])
        # Fallback to nearest monitor center
        best = min(
            monitors,
            key=lambda m: (cx - (m["left"] + m["width"] / 2)) ** 2
            + (cy - (m["top"] + m["height"] / 2)) ** 2,
        )
        return int(best["index"])
    except Exception:
        return int(monitors[0].get("index", 1))


def get_monitor_for_point(
    x: int, y: int, monitors: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Map desktop coordinates (x, y) to monitor_id and normalized [0..1] coordinates."""
    if not monitors:
        return {
            "monitor_id": 1,
            "x_norm": 0.0,
            "y_norm": 0.0,
        }
    target = monitors[0]
    for m in monitors:
        if (
            m["left"] <= x < m["left"] + m["width"]
            and m["top"] <= y < m["top"] + m["height"]
        ):
            target = m
            break
    x_norm = max(0.0, min(1.0, (float(x) - float(target["left"])) / max(1.0, float(target["width"]))))
    y_norm = max(0.0, min(1.0, (float(y) - float(target["top"])) / max(1.0, float(target["height"]))))
    return {
        "monitor_id": int(target.get("index", 1)),
        "x_norm": x_norm,
        "y_norm": y_norm,
    }


def evaluate_guardrails(
    config, win_info: Dict[str, Any], url: str = ""
) -> Dict[str, Any]:
    """Evaluate optional/toggleable privacy & fullscreen-game guardrails."""
    result: Dict[str, Any] = {
        "excluded": False,
        "action": "none",
        "reason": "",
        "throttle_game": False,
    }

    priv_on = bool(config.get("guardrails.privacy_exclusions_enabled", False))
    game_on = bool(config.get("guardrails.fullscreen_game_throttle_enabled", False))

    if priv_on:
        proc = str(win_info.get("process_name") or "")
        proc_lower = proc.lower()
        title = str(win_info.get("title") or "")
        hwnd = int(win_info.get("hwnd") or 0)
        url_str = str(url or "")
        action = str(config.get("guardrails.exclusion_action", "metadata_only"))
        if action not in ("metadata_only", "skip_all"):
            action = "metadata_only"

        if bool(config.get("guardrails.skip_password_managers", True)) and proc_lower in _PASSWORD_MANAGER_PROCS:
            result.update({"excluded": True, "action": action, "reason": f"password_manager:{proc}"})
        elif bool(config.get("guardrails.skip_private_browsing", True)) and (
            _PRIVATE_TITLE_RE.search(title) or _PRIVATE_URL_RE.search(url_str)
        ):
            result.update({"excluded": True, "action": action, "reason": "private_browsing"})
        elif bool(config.get("guardrails.skip_drm_windows", True)) and is_window_drm_protected(hwnd):
            result.update({"excluded": True, "action": action, "reason": "drm_protected"})
        else:
            combined = f"{proc} | {title} | {url_str}"
            for pattern in config.get("guardrails.custom_exclusion_regexes", []) or []:
                pat = str(pattern or "").strip()
                if not pat:
                    continue
                try:
                    if re.search(pat, combined, re.IGNORECASE):
                        result.update({"excluded": True, "action": action, "reason": f"regex:{pat}"})
                        break
                except re.error:
                    continue

    if game_on and is_fullscreen_3d_active():
        result["throttle_game"] = True

    return result

