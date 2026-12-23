"""Continuous 1s telemetry service: sessions, browser URLs, full keyboard/mouse & system vitals."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Tuple

from core.win32_utils import (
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
        "chrome.exe",
        "msedge.exe",
        "brave.exe",
        "firefox.exe",
        "vivaldi.exe",
        "opera.exe",
        "arc.exe",
    }
)
_URL_SANITIZE_RE = re.compile(
    r"(?i)([?&](?:token|key|secret|password|code|auth|session|sig)=)[^&]+"
)
_UIA_URL_WORKER_PS = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Write-Output '{"ready":true}'
$cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::Edit
)
while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ($line -eq 'EXIT') { break }
    $url = ''
    try {
        $hwndVal = [IntPtr][int64]$line.Trim()
        $el = [System.Windows.Automation.AutomationElement]::FromHandle($hwndVal)
        if ($null -ne $el) {
            $edits = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
            foreach ($ed in $edits) {
                $vp = $null
                if ($ed.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
                    $val = [string]$vp.Current.Value
                    if ($val -match '^(https?://|[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(/|$))') {
                        $url = $val
                        break
                    }
                }
            }
        }
    } catch {}
    Write-Output (@{ url = $url } | ConvertTo-Json -Compress)
}
"""


def sanitize_url(url: str) -> str:
    if not url:
        return ""
    return _URL_SANITIZE_RE.sub(r"\1[REDACTED]", url)


def normalize_key_event(key: Any) -> Tuple[str, str]:
    """Convert a pynput key object or string name into (heatmap_label, text_token)."""
    raw_char = getattr(key, "char", None)
    if isinstance(raw_char, str) and len(raw_char) == 1:
        if raw_char == "\r" or raw_char == "\n":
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
    if low in ("shift", "shift_l", "shift_r"):
        return "Shift", ""
    if low in ("alt", "alt_l", "alt_r", "alt_gr"):
        return "Alt", ""
    if low in ("cmd", "cmd_l", "cmd_r", "win", "win_l", "win_r", "super"):
        return "Win", ""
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
    if low in ("caps_lock", "capslock"):
        return "CapsLock", ""
    if low in ("delete", "del"):
        return "Del", ""
    if low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
        return low.upper(), ""
    if len(s) == 1:
        return s.upper(), s
    return s.capitalize() if s else "Unknown", ""


class _BrowserUrlHelper:
    """Persistent warm PowerShell .NET UIAutomation worker with caching."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._ready = False
        self._cache_key: Tuple[int, str] = (0, "")
        self._cache_url: str = ""

    def start(self) -> bool:
        if os.name != "nt":
            return False
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._ready:
                return True
            self._stop_locked()
            encoded = base64.b64encode(_UIA_URL_WORKER_PS.encode("utf-16-le")).decode("ascii")
            try:
                self._proc = subprocess.Popen(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-EncodedCommand",
                        encoded,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                assert self._proc.stdout is not None
                banner = self._proc.stdout.readline().strip()
                if banner and json.loads(banner).get("ready"):
                    self._ready = True
                    return True
            except Exception as exc:
                logger.debug("Browser UIA worker start failed: %s", exc)
            self._stop_locked()
            return False

    def query(self, hwnd: int, title: str, timeout_sec: float = 0.25) -> str:
        if not hwnd:
            return ""
        if (hwnd, title) == self._cache_key:
            return self._cache_url

        if not self._ready:
            if not self.start():
                return ""

        result_holder: List[str] = [""]

        def _do_io() -> None:
            with self._lock:
                if self._proc is None or self._proc.poll() is not None or not self._proc.stdin or not self._proc.stdout:
                    return
                try:
                    self._proc.stdin.write(f"{int(hwnd)}\n")
                    self._proc.stdin.flush()
                    line = self._proc.stdout.readline().strip()
                    if line:
                        data = json.loads(line)
                        result_holder[0] = str(data.get("url") or "")
                except Exception:
                    self._ready = False

        t = threading.Thread(target=_do_io, daemon=True)
        t.start()
        t.join(timeout=timeout_sec)
        if t.is_alive():
            return self._cache_url if self._cache_key[0] == hwnd else ""

        url = result_holder[0]
        self._cache_key = (hwnd, title)
        self._cache_url = url
        return url

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._ready = False
        if proc is None:
            return
        try:
            if proc.poll() is None:
                if proc.stdin:
                    try:
                        proc.stdin.write("EXIT\n")
                        proc.stdin.flush()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass


class TelemetryService:
    """1s window/session/AFK/URL tracker, full keyboard+mouse collector & system vitals."""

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

        # Thread-safe input buffers
        self._buf_lock = threading.Lock()
        self._key_buffer: List[Tuple[float, str, str]] = []
        self._mouse_move_buffer: List[List[float]] = []  # [ts, monitor_id, x_norm, y_norm]
        self._mouse_click_buffer: List[Tuple[float, int, float, float, str]] = []
        self._mouse_scroll_buffer: List[Tuple[float, int, float, float, int]] = []
        self._mouse_distance_accum: float = 0.0
        self._last_key_ts: Dict[str, float] = {}
        self._last_move_ts: float = 0.0
        self._last_move_pos: Optional[Tuple[int, int]] = None

        # Network delta tracking & optional nvidia-smi probe (cached 60s to avoid dGPU wake-ups)
        self._last_net_ts: float = 0.0
        self._last_net_sent: int = 0
        self._last_net_recv: int = 0
        self._nvidia_smi: Optional[str] = shutil.which("nvidia-smi")
        self._last_gpu_ts: float = 0.0
        self._last_gpu_val: Tuple[float, float] = (0.0, 0.0)

        # Helpers & async tasks
        self._url_helper = _BrowserUrlHelper()
        self._kb_listener = None
        self._mouse_listener = None
        self._tasks: List[asyncio.Task] = []

    def _get_cached_monitors(self) -> List[Dict[str, Any]]:
        now = time.time()
        if not self._monitors_cache or (now - self._monitors_cache_ts) > 30.0:
            mons = get_monitors()
            if mons:
                self._monitors_cache = mons
                self._monitors_cache_ts = now
        return self._monitors_cache

    # ------------------------------------------------------------------
    # Input Event Ingestion (OS hooks or direct unit-test injection)
    # ------------------------------------------------------------------
    def record_key_press(self, key_or_name: Any, ts: Optional[float] = None) -> None:
        if not self.config.get("telemetry.log_keys", True):
            return
        if self._guardrail_excluded:
            return
        now = float(ts if ts is not None else time.time())
        label, token = normalize_key_event(key_or_name)
        with self._buf_lock:
            if not token:
                prev = self._last_key_ts.get(label, 0.0)
                if now - prev < 0.015:
                    return
            self._last_key_ts[label] = now
            self._key_buffer.append((now, label, token))

    def record_mouse_move(self, x: int, y: int, ts: Optional[float] = None) -> None:
        if not self.config.get("telemetry.log_mouse", True):
            return
        now = float(ts if ts is not None else time.time())
        with self._buf_lock:
            if (now - self._last_move_ts) < 0.05:
                return
            if self._last_move_pos is not None:
                dist = math.hypot(x - self._last_move_pos[0], y - self._last_move_pos[1])
                if dist < 3.0:
                    return
                self._mouse_distance_accum += dist
            self._last_move_ts = now
            self._last_move_pos = (int(x), int(y))

        mapped = get_monitor_for_point(int(x), int(y), self._get_cached_monitors())
        with self._buf_lock:
            self._mouse_move_buffer.append(
                [round(now, 3), float(mapped["monitor_id"]), round(mapped["x_norm"], 4), round(mapped["y_norm"], 4)]
            )

    def record_mouse_click(
        self,
        x: int,
        y: int,
        button: str = "left",
        pressed: bool = True,
        ts: Optional[float] = None,
    ) -> None:
        if not pressed or not self.config.get("telemetry.log_mouse", True):
            return
        now = float(ts if ts is not None else time.time())
        mapped = get_monitor_for_point(int(x), int(y), self._get_cached_monitors())
        btn_name = str(button).replace("Button.", "").lower()
        with self._buf_lock:
            self._mouse_click_buffer.append(
                (now, int(mapped["monitor_id"]), float(mapped["x_norm"]), float(mapped["y_norm"]), btn_name)
            )

    def record_mouse_scroll(
        self, x: int, y: int, dx: int, dy: int, ts: Optional[float] = None
    ) -> None:
        if not self.config.get("telemetry.log_mouse", True):
            return
        now = float(ts if ts is not None else time.time())
        mapped = get_monitor_for_point(int(x), int(y), self._get_cached_monitors())
        delta = int(dy) if dy else int(dx)
        with self._buf_lock:
            self._mouse_scroll_buffer.append(
                (now, int(mapped["monitor_id"]), float(mapped["x_norm"]), float(mapped["y_norm"]), delta)
            )

    def flush_input_buffers_sync(self) -> Dict[str, int]:
        """Atomically drain queued keyboard/mouse events and persist into SQLite."""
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
            seg_text = "".join(text_chars)
            proc = str(self.current_window.get("process_name") or "Unknown")
            title = str(self.current_window.get("title") or "Unknown")
            self.storage.insert_keystroke_segment(
                start_ts=keys[0][0],
                end_ts=keys[-1][0],
                process_name=proc,
                window_title=title,
                text_content=seg_text,
                key_counts=dict(counts),
            )
            stats["key_segments"] = 1

        if moves:
            grouped: Dict[int, List[List[float]]] = defaultdict(list)
            for ts_v, mon_id, xn, yn in moves:
                grouped[int(mon_id)].append([ts_v, xn, yn])
            for mon_id, pts in grouped.items():
                self.storage.insert_mouse_event(
                    timestamp=pts[0][0],
                    event_type="move_batch",
                    monitor_id=mon_id,
                    points=pts,
                )
                stats["move_batches"] += 1

        for ts_v, mon_id, xn, yn, btn in clicks:
            self.storage.insert_mouse_event(
                timestamp=ts_v,
                event_type="click",
                monitor_id=mon_id,
                x_norm=xn,
                y_norm=yn,
                button=btn,
            )
            stats["clicks"] += 1

        for ts_v, mon_id, xn, yn, delta in scrolls:
            self.storage.insert_mouse_event(
                timestamp=ts_v,
                event_type="scroll",
                monitor_id=mon_id,
                x_norm=xn,
                y_norm=yn,
                delta=delta,
            )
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

    # ------------------------------------------------------------------
    # 1s Session / Window / URL / AFK Tracker
    # ------------------------------------------------------------------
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
        if (
            not is_afk
            and bool(self.config.get("telemetry.capture_browser_urls", True))
            and proc.lower() in _BROWSER_PROCS
            and win_override is None
        ):
            url = self._url_helper.query(hwnd, title)
            if url and bool(self.config.get("telemetry.sanitize_urls", False)):
                url = sanitize_url(url)
        elif win_override is not None and win_override.get("url"):
            url = str(win_override["url"])
            if bool(self.config.get("telemetry.sanitize_urls", False)):
                url = sanitize_url(url)

        guardrail = evaluate_guardrails(self.config, win, url=url)
        self._guardrail_excluded = bool(guardrail["excluded"])
        self.is_locked = locked
        self.is_afk = is_afk
        self.current_window = win
        self.current_url = "" if self._guardrail_excluded else url
        self.current_monitor_id = get_monitor_index_for_hwnd(hwnd, self._get_cached_monitors())

        bucket_ts = (int(now) // 60) * 60
        self.storage.upsert_activity_bucket(
            bucket_ts=bucket_ts,
            active_sec=0 if is_afk else 1,
            afk_sec=1 if is_afk else 0,
        )

        if guardrail["excluded"] and guardrail["action"] == "skip_all":
            if self.current_session_id is not None:
                self.storage.update_session_end(self.current_session_id, now)
                self.current_session_id = None
                self._last_session_sig = None
            return {
                "timestamp": now,
                "changed": False,
                "is_afk": is_afk,
                "is_locked": locked,
                "excluded": True,
                "session_id": None,
                "window": win,
                "url": "",
            }

        eff_title = "[EXCLUDED]" if (guardrail["excluded"] and guardrail["action"] == "metadata_only") else (
            "Workstation Locked / AFK" if is_afk else title
        )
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

    # ------------------------------------------------------------------
    # System Vitals Collector (CPU, RAM, GPU, Disk, Net, Battery)
    # ------------------------------------------------------------------
    def _query_gpu(self) -> Tuple[float, float]:
        if not self._nvidia_smi:
            return 0.0, 0.0
        now = time.time()
        if self._last_gpu_ts > 0.0 and (now - self._last_gpu_ts) < 60.0:
            return self._last_gpu_val
        self._last_gpu_ts = now
        try:
            proc = subprocess.run(
                [
                    self._nvidia_smi,
                    "--query-gpu=utilization.gpu,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=2.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                first = proc.stdout.strip().splitlines()[0]
                parts = [p.strip() for p in first.split(",")]
                if len(parts) >= 2:
                    self._last_gpu_val = (float(parts[0]), float(parts[1]))
                    return self._last_gpu_val
        except Exception:
            pass
        return self._last_gpu_val

    def collect_system_vitals_once(self) -> Dict[str, Any]:
        now = time.time()
        cpu_pct = 0.0
        ram_pct = 0.0
        ram_used_mb = 0.0
        disk_free_gb = 0.0
        net_up_kbps = 0.0
        net_down_kbps = 0.0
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

    # ------------------------------------------------------------------
    # Async Lifecycle
    # ------------------------------------------------------------------
    def _start_os_listeners(self) -> None:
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
            asyncio.create_task(self._input_flusher_loop()),
            asyncio.create_task(self._vitals_loop()),
        ]
        logger.info("TelemetryService started (os_listeners=%s).", start_os_listeners)

    async def stop(self) -> None:
        self.running = False
        self._stop_os_listeners()
        for t in self._tasks:
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks = []
        await asyncio.to_thread(self.flush_input_buffers_sync)
        await asyncio.to_thread(self._url_helper.stop)
        logger.info("TelemetryService stopped.")

    async def _session_loop(self) -> None:
        while self.running:
            try:
                snap = await asyncio.to_thread(self.tick_session_once)
                if snap.get("changed") and self.bus is not None:
                    await self.bus.publish("window_changed", snap)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Telemetry session loop error: %s", exc, exc_info=True)
            poll = max(0.25, float(self.config.get("telemetry.poll_interval_sec", 1.0)))
            await asyncio.sleep(poll)

    async def _input_flusher_loop(self) -> None:
        while self.running:
            try:
                await asyncio.sleep(2.0)
                await asyncio.to_thread(self.flush_input_buffers_sync)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Input flusher error: %s", exc)

    async def _vitals_loop(self) -> None:
        while self.running:
            try:
                metrics = await asyncio.to_thread(self.collect_system_vitals_once)
                if self.bus is not None:
                    await self.bus.publish(
                        "telemetry_tick",
                        {
                            "metrics": metrics,
                            "active_app": self.current_window.get("process_name", "Unknown"),
                            "window_title": self.current_window.get("title", "Unknown"),
                            "url": self.current_url,
                            "is_afk": self.is_afk,
                            "is_locked": self.is_locked,
                        },
                    )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Vitals loop error: %s", exc)
            interval = max(2.0, float(self.config.get("telemetry.vitals_interval_sec", 5.0)))
            await asyncio.sleep(interval)
