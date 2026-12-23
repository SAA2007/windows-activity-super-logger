"""Linux telemetry service: 1s sessions, AFK/lock, browser URLs, input (X11 pynput) & vitals."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.platform_linux import (
    detect_session_backend,
    evaluate_guardrails,
    get_foreground_window_info,
    get_idle_seconds,
    get_monitor_for_point,
    get_monitor_index_for_hwnd,
    get_monitors,
    is_workstation_locked,
)

logger = logging.getLogger(__name__)

try:
    import psutil
except Exception:
    psutil = None

try:
    from pynput import keyboard as _pynput_kb
    from pynput import mouse as _pynput_mouse
except Exception:
    _pynput_kb = None
    _pynput_mouse = None

_BROWSER_PROCS = frozenset(
    {
        "chrome",
        "google-chrome",
        "chromium",
        "chromium-browser",
        "firefox",
        "firefox-esr",
        "brave",
        "brave-browser",
        "vivaldi-bin",
        "vivaldi",
        "opera",
        "microsoft-edge",
    }
)
_URL_SANITIZE_RE = re.compile(
    r"(?i)([?&](?:token|key|secret|password|code|auth|session|sig)=)[^&]+"
)
_TITLE_URL_RE = re.compile(r"(https?://\S+)")


def sanitize_url(url: str) -> str:
    if not url:
        return ""
    return _URL_SANITIZE_RE.sub(r"\1[REDACTED]", url)


def normalize_key_event(key: Any) -> Tuple[str, str]:
    raw_char = getattr(key, "char", None)
    if isinstance(raw_char, str) and len(raw_char) == 1:
        if raw_char in ("\r", "\n"):
            return "Enter", "\n"
        if raw_char == "\t":
            return "Tab", "\t"
        if raw_char == "\x08":
            return "Backspace", "\b"
        if raw_char == " ":
            return "Space", " "
        if ord(raw_char) >= 32:
            return raw_char.upper(), raw_char

    s = str(key)
    if s.startswith("Key."):
        s = s[4:]
    s = s.strip("'")
    low = s.lower()
    if low in ("ctrl_l", "ctrl_r", "ctrl", "control"):
        return "Ctrl", ""
    if low in ("alt_l", "alt_r", "alt_gr", "alt"):
        return "Alt", ""
    if low in ("shift_l", "shift_r", "shift"):
        return "Shift", ""
    if low in ("cmd", "cmd_l", "cmd_r", "super", "super_l", "super_r", "win"):
        return "Super", ""
    if low == "space":
        return "Space", " "
    if low in ("enter", "return"):
        return "Enter", "\n"
    if low == "tab":
        return "Tab", "\t"
    if low == "backspace":
        return "Backspace", "\b"
    if low in ("esc", "escape"):
        return "Esc", ""
    if low in ("delete", "del"):
        return "Del", ""
    if low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
        return low.upper(), ""
    if len(s) == 1:
        return s.upper(), s
    return s.capitalize() if s else "Unknown", ""


class TelemetryService:
    """1s window/session/AFK tracker, keyboard+mouse collector (X11 pynput) & cached system vitals."""

    def __init__(self, config, storage, bus=None):
        self.config = config
        self.storage = storage
        self.bus = bus

        self.running = False
        self.is_afk = False
        self.is_locked = False
        self.current_window: Dict[str, Any] = {
            "hwnd": 0,
            "pid": 0,
            "process_name": "Unknown",
            "exe_path": "",
            "title": "Unknown",
        }
        self.current_url: str = ""
        self.current_monitor_id: int = 1
        self.current_session_id: Optional[int] = None
        self._last_session_sig: Optional[Tuple[str, str, str, bool]] = None
        self._guardrail_excluded: bool = False
        self._monitors_cache: List[Dict[str, Any]] = []
        self._monitors_cache_ts: float = 0.0

        self._buf_lock = threading.Lock()
        self._key_buffer: List[Tuple[float, str, str]] = []
        self._mouse_move_buffer: List[List[float]] = []
        self._mouse_click_buffer: List[Tuple[float, int, float, float, str]] = []
        self._mouse_scroll_buffer: List[Tuple[float, int, float, float, int]] = []
        self._mouse_distance_accum: float = 0.0
        self._last_key_ts: Dict[str, float] = {}
        self._last_move_ts: float = 0.0
        self._last_move_pos: Optional[Tuple[int, int]] = None

        self._last_net_ts: float = 0.0
        self._last_net_sent: int = 0
        self._last_net_recv: int = 0
        self._nvidia_smi: Optional[str] = shutil.which("nvidia-smi")
        self._last_gpu_ts: float = 0.0
        self._last_gpu_val: Tuple[float, float] = (0.0, 0.0)

        self._kb_listener = None
        self._mouse_listener = None
        self._tasks: List[asyncio.Task] = []

    def _get_cached_monitors(self) -> List[Dict[str, Any]]:
        now = time.time()
        if not self._monitors_cache or (now - self._monitors_cache_ts) > 30.0:
            self._monitors_cache = get_monitors()
            self._monitors_cache_ts = now
        return self._monitors_cache

    def record_key_press(self, key: Any, now_ts: Optional[float] = None) -> None:
        if not bool(self.config.get("telemetry.log_keys", True)) or self._guardrail_excluded:
            return
        now = float(now_ts if now_ts is not None else time.time())
        label, token = normalize_key_event(key)
        with self._buf_lock:
            prev = self._last_key_ts.get(label, 0.0)
            if (now - prev) < 0.03 and label in ("Ctrl", "Alt", "Shift", "Super"):
                return
            self._last_key_ts[label] = now
            self._key_buffer.append((now, label, token))

    def record_mouse_move(self, x: int, y: int, now_ts: Optional[float] = None) -> None:
        if not bool(self.config.get("telemetry.log_mouse", True)):
            return
        now = float(now_ts if now_ts is not None else time.time())
        with self._buf_lock:
            if (now - self._last_move_ts) < 0.05:
                return
            self._last_move_ts = now
            if self._last_move_pos is not None:
                dx = x - self._last_move_pos[0]
                dy = y - self._last_move_pos[1]
                self._mouse_distance_accum += math.hypot(dx, dy)
            self._last_move_pos = (int(x), int(y))
            mapped = get_monitor_for_point(int(x), int(y), self._get_cached_monitors())
            self._mouse_move_buffer.append([now, mapped["monitor_id"], round(mapped["x_norm"], 4), round(mapped["y_norm"], 4)])

    def record_mouse_click(self, x: int, y: int, button: Any, pressed: bool, now_ts: Optional[float] = None) -> None:
        if not pressed or not bool(self.config.get("telemetry.log_mouse", True)):
            return
        now = float(now_ts if now_ts is not None else time.time())
        btn_name = str(button).split(".")[-1].lower()
        if btn_name not in ("left", "right", "middle"):
            btn_name = "left"
        mapped = get_monitor_for_point(int(x), int(y), self._get_cached_monitors())
        with self._buf_lock:
            self._mouse_click_buffer.append((now, mapped["monitor_id"], round(mapped["x_norm"], 4), round(mapped["y_norm"], 4), btn_name))

    def record_mouse_scroll(self, x: int, y: int, _dx: int, dy: int, now_ts: Optional[float] = None) -> None:
        if not bool(self.config.get("telemetry.log_mouse", True)):
            return
        now = float(now_ts if now_ts is not None else time.time())
        mapped = get_monitor_for_point(int(x), int(y), self._get_cached_monitors())
        with self._buf_lock:
            self._mouse_scroll_buffer.append((now, mapped["monitor_id"], round(mapped["x_norm"], 4), round(mapped["y_norm"], 4), int(dy)))

    def flush_input_buffers(self) -> Dict[str, int]:
        with self._buf_lock:
            keys = self._key_buffer
            moves = self._mouse_move_buffer
            clicks = self._mouse_click_buffer
            scrolls = self._mouse_scroll_buffer
            dist_px = self._mouse_distance_accum
            self._key_buffer = []
            self._mouse_move_buffer = []
            self._mouse_click_buffer = []
            self._mouse_scroll_buffer = []
            self._mouse_distance_accum = 0.0

        now = time.time()
        bucket_ts = (int(now) // 60) * 60
        stats = {"key_segments": 0, "move_batches": 0, "clicks": 0, "scrolls": 0}

        if keys:
            text_chars: List[str] = []
            counts: Counter = Counter()
            for _ts, label, token in keys:
                counts[label] += 1
                if token == "\b":
                    if text_chars:
                        text_chars.pop()
                elif token:
                    text_chars.append(token)
            self.storage.insert_keystroke_segment(
                start_ts=keys[0][0],
                end_ts=keys[-1][0],
                process_name=str(self.current_window.get("process_name") or "Unknown"),
                window_title=str(self.current_window.get("title") or "Unknown"),
                text_content="".join(text_chars),
                key_counts=dict(counts),
            )
            stats["key_segments"] = 1

        if moves:
            grouped: Dict[int, List[List[float]]] = defaultdict(list)
            for ts_v, mon_id, xn, yn in moves:
                grouped[int(mon_id)].append([ts_v, xn, yn])
            for mon_id, pts in grouped.items():
                self.storage.insert_mouse_event(timestamp=pts[0][0], event_type="move_batch", monitor_id=mon_id, points=pts)
                stats["move_batches"] += 1

        for ts_v, mon_id, xn, yn, btn in clicks:
            self.storage.insert_mouse_event(timestamp=ts_v, event_type="click", monitor_id=mon_id, x_norm=xn, y_norm=yn, button=btn)
            stats["clicks"] += 1

        for ts_v, mon_id, xn, yn, delta in scrolls:
            self.storage.insert_mouse_event(timestamp=ts_v, event_type="scroll", monitor_id=mon_id, x_norm=xn, y_norm=yn, delta=delta)
            stats["scrolls"] += 1

        if keys or clicks or scrolls or dist_px > 0.0:
            self.storage.upsert_activity_bucket(
                bucket_ts=bucket_ts,
                key_count=len(keys),
                click_count=len(clicks),
                scroll_count=len(scrolls),
                mouse_distance_px=round(dist_px, 1),
            )
        return stats

    def tick_session_once(
        self,
        win_override: Optional[Dict[str, Any]] = None,
        idle_override: Optional[float] = None,
        locked_override: Optional[bool] = None,
        now_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        now = float(now_ts if now_ts is not None else time.time())
        locked = bool(locked_override) if locked_override is not None else is_workstation_locked()
        idle_sec = float(idle_override) if idle_override is not None else get_idle_seconds()
        afk_limit = float(self.config.get("telemetry.afk_timeout_sec", 180))
        is_afk = locked or (idle_sec >= afk_limit)

        win = dict(win_override) if win_override is not None else get_foreground_window_info()
        proc = str(win.get("process_name") or "Unknown")
        title = str(win.get("title") or "Unknown")
        hwnd = int(win.get("hwnd") or 0)

        url = ""
        if win_override is not None and win_override.get("url"):
            url = str(win_override["url"])
        elif not is_afk and bool(self.config.get("telemetry.capture_browser_urls", True)) and proc.lower() in _BROWSER_PROCS:
            m = _TITLE_URL_RE.search(title)
            if m:
                url = m.group(1)
        if url and bool(self.config.get("telemetry.sanitize_urls", False)):
            url = sanitize_url(url)

        guardrail = evaluate_guardrails(self.config, win, url=url)
        self._guardrail_excluded = bool(guardrail["excluded"])
        self.is_locked = locked
        self.is_afk = is_afk
        self.current_window = win
        self.current_url = "" if self._guardrail_excluded else url
        self.current_monitor_id = get_monitor_index_for_hwnd(hwnd, self._get_cached_monitors())

        bucket_ts = (int(now) // 60) * 60
        self.storage.upsert_activity_bucket(bucket_ts=bucket_ts, active_sec=0 if is_afk else 1, afk_sec=1 if is_afk else 0)

        if guardrail["excluded"] and guardrail["action"] == "skip_all":
            if self.current_session_id is not None:
                self.storage.update_session_end(self.current_session_id, now)
                self.current_session_id = None
                self._last_session_sig = None
            return {"timestamp": now, "changed": False, "is_afk": is_afk, "is_locked": locked, "excluded": True, "session_id": None, "window": win, "url": ""}

        eff_title = "[EXCLUDED]" if (guardrail["excluded"] and guardrail["action"] == "metadata_only") else ("Workstation Locked / AFK" if is_afk else title)
        eff_proc = "AFK" if is_afk else proc
        eff_url = "" if (is_afk or guardrail["excluded"]) else url
        sig = (eff_proc, eff_title, eff_url, is_afk)
        changed = sig != self._last_session_sig

        if changed or self.current_session_id is None:
            if self.current_session_id is not None:
                self.storage.update_session_end(self.current_session_id, now)
            self.current_session_id = self.storage.insert_session(
                start_ts=now,
                end_ts=now,
                process_name=eff_proc,
                window_title=eff_title,
                exe_path="" if (is_afk or guardrail["excluded"]) else str(win.get("exe_path") or ""),
                url=eff_url,
                monitor_id=self.current_monitor_id,
                is_afk=is_afk,
            )
            self._last_session_sig = sig
        else:
            self.storage.update_session_end(self.current_session_id, now)

        return {
            "timestamp": now,
            "changed": changed,
            "is_afk": is_afk,
            "is_locked": locked,
            "idle_sec": idle_sec,
            "excluded": self._guardrail_excluded,
            "session_id": self.current_session_id,
            "window": win,
            "url": eff_url,
            "monitor_id": self.current_monitor_id,
        }

    def _query_gpu(self) -> Tuple[float, float]:
        now = time.time()
        if self._last_gpu_ts > 0.0 and (now - self._last_gpu_ts) < 60.0:
            return self._last_gpu_val
        self._last_gpu_ts = now

        if self._nvidia_smi:
            try:
                proc = subprocess.run(
                    [self._nvidia_smi, "--query-gpu=utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=2.0, check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
                    if len(parts) >= 2:
                        self._last_gpu_val = (float(parts[0]), float(parts[1]))
                        return self._last_gpu_val
            except Exception:
                pass

        # AMD/Intel DRM sysfs fallback (zero extra packages)
        for p in Path("/sys/class/drm").glob("card*/device/gpu_busy_percent"):
            try:
                val = float(p.read_text(encoding="utf-8").strip())
                self._last_gpu_val = (val, 0.0)
                return self._last_gpu_val
            except Exception:
                continue
        return self._last_gpu_val

    def collect_system_vitals_once(self) -> Dict[str, Any]:
        now = time.time()
        cpu_pct = ram_pct = ram_used_mb = disk_free_gb = net_up_kbps = net_down_kbps = 0.0
        battery_pct = -1.0
        ac_plugged = True

        if psutil is not None:
            try:
                cpu_pct = float(psutil.cpu_percent(interval=None))
                vm = psutil.virtual_memory()
                ram_pct = float(vm.percent)
                ram_used_mb = round((vm.total - vm.available) / (1024 * 1024), 1)
                du = psutil.disk_usage(str(self.storage.base_folder))
                disk_free_gb = round(du.free / (1024**3), 2)
                nio = psutil.net_io_counters()
                if nio and self._last_net_ts > 0:
                    dt = max(0.1, now - self._last_net_ts)
                    net_up_kbps = round(((nio.bytes_sent - self._last_net_sent) / dt) / 1024.0, 1)
                    net_down_kbps = round(((nio.bytes_recv - self._last_net_recv) / dt) / 1024.0, 1)
                if nio:
                    self._last_net_ts = now
                    self._last_net_sent = nio.bytes_sent
                    self._last_net_recv = nio.bytes_recv
                batt = psutil.sensors_battery()
                if batt is not None:
                    battery_pct = round(float(batt.percent), 1)
                    ac_plugged = bool(batt.power_plugged)
            except Exception as exc:
                logger.debug("psutil vitals error: %s", exc)

        gpu_pct, gpu_temp_c = self._query_gpu()
        metrics = {
            "timestamp": now,
            "cpu_pct": round(cpu_pct, 1),
            "ram_pct": round(ram_pct, 1),
            "ram_used_mb": ram_used_mb,
            "gpu_pct": round(gpu_pct, 1),
            "gpu_temp_c": round(gpu_temp_c, 1),
            "disk_free_gb": disk_free_gb,
            "net_up_kbps": max(0.0, net_up_kbps),
            "net_down_kbps": max(0.0, net_down_kbps),
            "battery_pct": battery_pct,
            "ac_plugged": ac_plugged,
        }
        self.storage.insert_system_metrics(metrics)
        return metrics

    def _start_os_listeners(self) -> None:
        if detect_session_backend() != "x11":
            logger.info("Skipping pynput listeners on backend=%s (requires X11 or optional evdev).", detect_session_backend())
            return
        if _pynput_kb is not None and self._kb_listener is None:
            try:
                self._kb_listener = _pynput_kb.Listener(on_press=lambda k: self.record_key_press(k))
                self._kb_listener.daemon = True
                self._kb_listener.start()
            except Exception as exc:
                logger.warning("Keyboard listener unavailable: %s", exc)
        if _pynput_mouse is not None and self._mouse_listener is None:
            try:
                self._mouse_listener = _pynput_mouse.Listener(
                    on_move=lambda x, y: self.record_mouse_move(x, y),
                    on_click=lambda x, y, btn, pressed: self.record_mouse_click(x, y, btn, pressed),
                    on_scroll=lambda x, y, dx, dy: self.record_mouse_scroll(x, y, dx, dy),
                )
                self._mouse_listener.daemon = True
                self._mouse_listener.start()
            except Exception as exc:
                logger.warning("Mouse listener unavailable: %s", exc)

    def _stop_os_listeners(self) -> None:
        for attr in ("_kb_listener", "_mouse_listener"):
            lst = getattr(self, attr, None)
            if lst is not None:
                try:
                    lst.stop()
                except Exception:
                    pass
                setattr(self, attr, None)

    async def start(self, start_os_listeners: bool = True) -> None:
        if self.running:
            return
        self.running = True
        if start_os_listeners:
            self._start_os_listeners()
        self._tasks = [
            asyncio.create_task(self._session_loop()),
            asyncio.create_task(self._flush_loop()),
            asyncio.create_task(self._vitals_loop()),
        ]
        logger.info("Linux TelemetryService started.")

    async def stop(self) -> None:
        self.running = False
        self._stop_os_listeners()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._tasks = []
        await asyncio.to_thread(self.flush_input_buffers)
        logger.info("Linux TelemetryService stopped.")

    async def _session_loop(self) -> None:
        while self.running:
            try:
                tick = await asyncio.to_thread(self.tick_session_once)
                if self.bus is not None:
                    await self.bus.publish("telemetry_tick", tick)
                    if tick.get("changed") and not tick.get("is_afk"):
                        await self.bus.publish("window_changed", tick)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Session loop error: %s", exc)
            await asyncio.sleep(max(0.5, float(self.config.get("telemetry.poll_interval_sec", 1.0))))

    async def _flush_loop(self) -> None:
        while self.running:
            try:
                await asyncio.sleep(2.0)
                await asyncio.to_thread(self.flush_input_buffers)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Flush loop error: %s", exc)

    async def _vitals_loop(self) -> None:
        while self.running:
            try:
                await asyncio.to_thread(self.collect_system_vitals_once)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Vitals loop error: %s", exc)
            await asyncio.sleep(max(5.0, float(self.config.get("telemetry.vitals_interval_sec", 15.0))))
