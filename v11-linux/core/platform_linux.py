"""Ubuntu-first Linux platform adapter (X11, Wayland GNOME/KDE/wlroots, and Headless).

Provides clean cross-platform fallbacks so the module also imports & runs unit tests
cleanly on non-Linux hosts while using native Linux tools on Ubuntu/Debian/Arch/Fedora.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

logger = logging.getLogger(__name__)

IS_LINUX = sys.platform.startswith("linux")

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

try:
    import psutil
except Exception:
    psutil = None

try:
    import mss
except Exception:
    mss = None

_PASSWORD_MANAGER_PROCS = frozenset(
    {
        "keepassxc",
        "keepass",
        "bitwarden",
        "1password",
        "seahorse",
        "dashlane",
        "enpass",
        "proton-pass",
        "gnome-keyring-daemon",
    }
)
_PRIVATE_TITLE_RE = re.compile(
    r"(?i)(\bInPrivate\b|\bIncognito\b|\bPrivate Browsing\b|\bTor Browser\b)"
)
_PRIVATE_URL_RE = re.compile(
    r"(?i)^(chrome|brave|edge|vivaldi)://(settings/passwords|wallet/passwords)"
)


def detect_session_backend() -> str:
    """Return 'wayland', 'x11', or 'headless' based on active desktop session environment."""
    if not IS_LINUX:
        return "headless"
    stype = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if stype == "wayland" or os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if stype == "x11" or os.environ.get("DISPLAY"):
        return "x11"
    return "headless"


def detect_desktop_env() -> str:
    raw = (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").lower()
    if "hyprland" in raw or os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if "sway" in raw or os.environ.get("SWAYSOCK"):
        return "sway"
    if "gnome" in raw or "ubuntu" in raw:
        return "gnome"
    if "kde" in raw or "plasma" in raw:
        return "kde"
    if "xfce" in raw:
        return "xfce"
    return raw.split(":")[0] if raw else "unknown"


def set_below_normal_priority(niceness: int = 10) -> bool:
    """Lower process scheduling priority on Linux so foreground apps/games stay responsive."""
    if not IS_LINUX or not hasattr(os, "nice"):
        return False
    try:
        os.nice(max(0, min(19, int(niceness))))
        return True
    except OSError:
        return False


def enable_per_monitor_dpi_v2() -> bool:
    """No-op on Linux (display scaling is managed by X11/Wayland compositor)."""
    return False


class SingleInstanceMutex:
    """POSIX flock()-based single-instance lockfile preventing duplicate capture agents."""

    def __init__(self, name: str = "super_logger_v11"):
        safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_") or "super_logger_v11"
        self.name = safe
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        self.lock_path = Path(runtime_dir) / f"{safe}.lock"
        self._fp = None
        self.acquired = False

    def acquire(self) -> bool:
        if fcntl is None:
            self.acquired = True
            return True
        try:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            fp = open(self.lock_path, "a+", encoding="utf-8")
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fp.seek(0)
            fp.truncate()
            fp.write(str(os.getpid()))
            fp.flush()
            self._fp = fp
            self.acquired = True
            return True
        except BlockingIOError:
            try:
                fp.close()  # type: ignore[possibly-undefined]
            except Exception:
                pass
            return False
        except Exception as exc:
            logger.debug("flock acquire error: %s", exc)
            return False

    def release(self) -> None:
        if self._fp is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(self._fp.fileno(), fcntl.LOCK_UN)
                self._fp.close()
            except Exception:
                pass
            self._fp = None
        self.acquired = False


def _run_cmd(cmd: List[str], timeout: float = 2.0) -> Tuple[int, str]:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return res.returncode, res.stdout.strip()
    except Exception:
        return -1, ""


def get_monitors() -> List[Dict[str, Any]]:
    """Enumerate monitors via mss (X11), falling back to xrandr / wlr-randr."""
    monitors: List[Dict[str, Any]] = []
    backend = detect_session_backend()

    if backend == "x11" and mss is not None:
        try:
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
            if monitors:
                return monitors
        except Exception as exc:
            logger.debug("mss monitor enumeration failed: %s", exc)

    if IS_LINUX and shutil.which("xrandr") and os.environ.get("DISPLAY"):
        rc, out = _run_cmd(["xrandr", "--query"], timeout=2.0)
        if rc == 0:
            for line in out.splitlines():
                m = re.search(r"\bconnected(?:\s+primary)?\s+(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", line)
                if m:
                    monitors.append(
                        {
                            "index": len(monitors) + 1,
                            "left": int(m.group(3)),
                            "top": int(m.group(4)),
                            "width": int(m.group(1)),
                            "height": int(m.group(2)),
                            "is_primary": "primary" in line or len(monitors) == 0,
                        }
                    )
            if monitors:
                return monitors

    if IS_LINUX and shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        rc, out = _run_cmd(["hyprctl", "monitors", "-j"], timeout=2.0)
        if rc == 0 and out:
            try:
                for idx, mon in enumerate(json.loads(out), start=1):
                    monitors.append(
                        {
                            "index": idx,
                            "left": int(mon.get("x", 0)),
                            "top": int(mon.get("y", 0)),
                            "width": int(mon.get("width", 1920)),
                            "height": int(mon.get("height", 1080)),
                            "is_primary": bool(mon.get("focused", idx == 1)),
                        }
                    )
                if monitors:
                    return monitors
            except Exception:
                pass

    return monitors or [{"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080, "is_primary": True}]


def grab_screen_image(monitor_id: int = 1, mode: str = "active") -> Optional[Image.Image]:
    """Capture a PIL RGB screenshot across X11 (mss/scrot) and Wayland (grim/gnome-screenshot/spectacle)."""
    backend = detect_session_backend()
    if backend == "headless":
        return None

    # X11 primary: fast in-memory mss capture
    if backend == "x11" and mss is not None:
        try:
            with mss.mss() as sct:
                n_phys = len(sct.monitors) - 1
                if n_phys > 0:
                    idx = 0 if mode == "stitched" else max(1, min(n_phys, int(monitor_id)))
                    shot = sct.grab(sct.monitors[idx])
                    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        except Exception as exc:
            logger.debug("mss capture failed: %s", exc)

    # Wayland wlroots (Sway / Hyprland): grim outputs PNG to stdout
    if shutil.which("grim") and os.environ.get("WAYLAND_DISPLAY"):
        try:
            res = subprocess.run(["grim", "-"], capture_output=True, timeout=4.0, check=False)
            if res.returncode == 0 and res.stdout:
                return Image.open(io.BytesIO(res.stdout)).convert("RGB")
        except Exception as exc:
            logger.debug("grim capture failed: %s", exc)

    # Ubuntu GNOME Wayland fallback: gnome-screenshot to temp file
    if shutil.which("gnome-screenshot"):
        fd, tmp_png = tempfile.mkstemp(suffix=".png", prefix="sl11_shot_")
        os.close(fd)
        try:
            res = subprocess.run(
                ["gnome-screenshot", "-f", tmp_png],
                capture_output=True,
                timeout=5.0,
                check=False,
            )
            if res.returncode == 0 and os.path.exists(tmp_png) and os.path.getsize(tmp_png) > 0:
                return Image.open(tmp_png).convert("RGB")
        except Exception as exc:
            logger.debug("gnome-screenshot failed: %s", exc)
        finally:
            try:
                os.unlink(tmp_png)
            except OSError:
                pass

    # KDE Plasma Wayland fallback: spectacle background capture
    if shutil.which("spectacle"):
        fd, tmp_png = tempfile.mkstemp(suffix=".png", prefix="sl11_shot_")
        os.close(fd)
        try:
            res = subprocess.run(
                ["spectacle", "-b", "-n", "-f", "-o", tmp_png],
                capture_output=True,
                timeout=5.0,
                check=False,
            )
            if res.returncode == 0 and os.path.exists(tmp_png) and os.path.getsize(tmp_png) > 0:
                return Image.open(tmp_png).convert("RGB")
        except Exception as exc:
            logger.debug("spectacle failed: %s", exc)
        finally:
            try:
                os.unlink(tmp_png)
            except OSError:
                pass

    return None


def _fill_proc_info(info: Dict[str, Any], pid: int) -> None:
    if pid <= 0:
        return
    info["pid"] = int(pid)
    if psutil is not None:
        try:
            proc = psutil.Process(int(pid))
            info["process_name"] = proc.name()
            try:
                info["exe_path"] = proc.exe() or ""
            except Exception:
                pass
        except Exception:
            info["process_name"] = "System"


def get_foreground_window_info() -> Dict[str, Any]:
    """Return active window metadata on X11 (xdotool/xprop) or Wayland (Hyprland/Sway)."""
    info: Dict[str, Any] = {
        "hwnd": 0,
        "pid": 0,
        "process_name": "Unknown",
        "exe_path": "",
        "title": "Unknown",
    }
    backend = detect_session_backend()
    if backend == "headless":
        return info

    # Wayland: Hyprland
    if backend == "wayland" and shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        rc, out = _run_cmd(["hyprctl", "activewindow", "-j"], timeout=1.5)
        if rc == 0 and out:
            try:
                data = json.loads(out)
                info["title"] = str(data.get("title") or "Unknown")
                pid = int(data.get("pid") or 0)
                if pid:
                    _fill_proc_info(info, pid)
                if info["process_name"] == "Unknown" and data.get("class"):
                    info["process_name"] = str(data["class"])
                return info
            except Exception:
                pass

    # Wayland: Sway
    if backend == "wayland" and shutil.which("swaymsg") and os.environ.get("SWAYSOCK"):
        rc, out = _run_cmd(["swaymsg", "-t", "get_tree"], timeout=1.5)
        if rc == 0 and out:
            try:
                def _find_focused(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
                    if node.get("focused") and node.get("pid"):
                        return node
                    for child in (node.get("nodes") or []) + (node.get("floating_nodes") or []):
                        found = _find_focused(child)
                        if found:
                            return found
                    return None

                focused = _find_focused(json.loads(out))
                if focused:
                    info["title"] = str(focused.get("name") or "Unknown")
                    info["hwnd"] = int(focused.get("id") or 0)
                    _fill_proc_info(info, int(focused.get("pid") or 0))
                    if info["process_name"] == "Unknown" and focused.get("app_id"):
                        info["process_name"] = str(focused["app_id"])
                    return info
            except Exception:
                pass

    # X11 (also works for XWayland windows on some Ubuntu setups): xdotool
    if shutil.which("xdotool") and os.environ.get("DISPLAY"):
        rc, wid = _run_cmd(["xdotool", "getactivewindow"], timeout=1.0)
        if rc == 0 and wid.isdigit():
            info["hwnd"] = int(wid)
            rc_t, title = _run_cmd(["xdotool", "getwindowname", wid], timeout=1.0)
            if rc_t == 0 and title:
                info["title"] = title
            rc_p, pid_s = _run_cmd(["xdotool", "getwindowpid", wid], timeout=1.0)
            if rc_p == 0 and pid_s.isdigit():
                _fill_proc_info(info, int(pid_s))
            return info

    # X11 fallback: xprop
    if shutil.which("xprop") and os.environ.get("DISPLAY"):
        rc, root_out = _run_cmd(["xprop", "-root", "_NET_ACTIVE_WINDOW"], timeout=1.0)
        m = re.search(r"0x[0-9a-fA-F]+", root_out) if rc == 0 else None
        if m and m.group(0) != "0x0":
            wid_hex = m.group(0)
            info["hwnd"] = int(wid_hex, 16)
            rc_w, w_out = _run_cmd(["xprop", "-id", wid_hex, "_NET_WM_NAME", "WM_NAME", "_NET_WM_PID"], timeout=1.0)
            if rc_w == 0:
                mt = re.search(r'(?:_NET_WM_NAME|WM_NAME).*?=\s*"([^"]*)"', w_out)
                if mt and mt.group(1):
                    info["title"] = mt.group(1)
                mp = re.search(r"_NET_WM_PID.*?=\s*(\d+)", w_out)
                if mp:
                    _fill_proc_info(info, int(mp.group(1)))
    return info


def get_idle_seconds() -> float:
    """Return user idle seconds via xprintidle (X11) or GNOME/Freedesktop D-Bus."""
    if not IS_LINUX:
        return 0.0

    # X11 fast path: xprintidle outputs milliseconds
    if os.environ.get("DISPLAY") and shutil.which("xprintidle"):
        rc, out = _run_cmd(["xprintidle"], timeout=1.0)
        if rc == 0 and out.isdigit():
            return round(int(out) / 1000.0, 2)

    # Ubuntu GNOME (both Wayland & X11): Mutter IdleMonitor D-Bus
    if shutil.which("gdbus"):
        rc, out = _run_cmd(
            [
                "gdbus", "call", "--session",
                "--dest", "org.gnome.Mutter.IdleMonitor",
                "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
                "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime",
            ],
            timeout=1.0,
        )
        if rc == 0:
            m = re.search(r"(\d+)", out)
            if m:
                return round(int(m.group(1)) / 1000.0, 2)

        # Generic Freedesktop ScreenSaver idle fallback (KDE/Xfce/MATE)
        rc, out = _run_cmd(
            [
                "gdbus", "call", "--session",
                "--dest", "org.freedesktop.ScreenSaver",
                "--object-path", "/ScreenSaver",
                "--method", "org.freedesktop.ScreenSaver.GetSessionIdleTime",
            ],
            timeout=1.0,
        )
        if rc == 0:
            m = re.search(r"(\d+)", out)
            if m:
                # Some desktops return ms, others seconds; normalize if huge
                val = int(m.group(1))
                return round(val / 1000.0 if val > 10_000 else float(val), 2)
    return 0.0


def is_workstation_locked() -> bool:
    """Detect locked Linux session via systemd loginctl LockedHint (works on Ubuntu X11 & Wayland)."""
    if not IS_LINUX:
        return False

    if shutil.which("loginctl"):
        sid = os.environ.get("XDG_SESSION_ID") or ""
        if not sid:
            rc, out = _run_cmd(["loginctl", "list-sessions", "--no-legend"], timeout=1.5)
            if rc == 0:
                user = os.environ.get("USER") or ""
                for line in out.splitlines():
                    parts = line.split()
                    if len(parts) >= 3 and (not user or parts[2] == user):
                        sid = parts[0]
                        break
        if sid:
            rc, out = _run_cmd(["loginctl", "show-session", sid, "-p", "LockedHint"], timeout=1.5)
            if rc == 0:
                return "LockedHint=yes" in out

    if shutil.which("gdbus"):
        rc, out = _run_cmd(
            [
                "gdbus", "call", "--session",
                "--dest", "org.gnome.ScreenSaver",
                "--object-path", "/org/gnome/ScreenSaver",
                "--method", "org.gnome.ScreenSaver.GetActive",
            ],
            timeout=1.0,
        )
        if rc == 0 and "true" in out.lower():
            return True
    return False


def is_window_drm_protected(_hwnd: int) -> bool:
    """Linux does not expose uniform DRM display affinity flags."""
    return False


def is_fullscreen_3d_active() -> bool:
    """Detect fullscreen window on X11 via _NET_WM_STATE_FULLSCREEN."""
    if not IS_LINUX:
        return False
    if os.environ.get("DISPLAY") and shutil.which("xprop"):
        rc, root_out = _run_cmd(["xprop", "-root", "_NET_ACTIVE_WINDOW"], timeout=1.0)
        m = re.search(r"0x[0-9a-fA-F]+", root_out) if rc == 0 else None
        if m and m.group(0) != "0x0":
            rc_s, st = _run_cmd(["xprop", "-id", m.group(0), "_NET_WM_STATE"], timeout=1.0)
            if rc_s == 0 and "_NET_WM_STATE_FULLSCREEN" in st:
                return True
    return False


def get_monitor_index_for_hwnd(hwnd: int, monitors: List[Dict[str, Any]]) -> int:
    """Return 1-based monitor index containing the active X11 window center."""
    if not monitors:
        return 1
    if not IS_LINUX or not hwnd or not os.environ.get("DISPLAY") or not shutil.which("xdotool"):
        return int(monitors[0].get("index", 1))
    rc, out = _run_cmd(["xdotool", "getwindowgeometry", "--shell", str(hwnd)], timeout=1.0)
    if rc == 0 and out:
        vals: Dict[str, int] = {}
        for line in out.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                if v.strip().lstrip("-").isdigit():
                    vals[k.strip()] = int(v.strip())
        if {"X", "Y", "WIDTH", "HEIGHT"}.issubset(vals.keys()):
            cx = vals["X"] + vals["WIDTH"] // 2
            cy = vals["Y"] + vals["HEIGHT"] // 2
            for m in monitors:
                if m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]:
                    return int(m["index"])
    return int(monitors[0].get("index", 1))


def get_monitor_for_point(x: int, y: int, monitors: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not monitors:
        return {"monitor_id": 1, "x_norm": 0.0, "y_norm": 0.0}
    target = monitors[0]
    for m in monitors:
        if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]:
            target = m
            break
    x_norm = max(0.0, min(1.0, (float(x) - float(target["left"])) / max(1.0, float(target["width"]))))
    y_norm = max(0.0, min(1.0, (float(y) - float(target["top"])) / max(1.0, float(target["height"]))))
    return {"monitor_id": int(target.get("index", 1)), "x_norm": x_norm, "y_norm": y_norm}


def evaluate_guardrails(config, win_info: Dict[str, Any], url: str = "") -> Dict[str, Any]:
    """Evaluate optional/toggleable privacy & fullscreen-game guardrails (Linux process names)."""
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
        elif bool(config.get("guardrails.skip_drm_windows", False)) and is_window_drm_protected(hwnd):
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
