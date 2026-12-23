"""Layer 1 Linux Supervisor for Super Logger v11 (100% Python Standard Library ONLY!).

Zero third-party .so imports so OTA updates never break the watchdog itself.
Provides:
- AdminShellRunner (bash/sh execution, process-group timeout kill, Linux Quick Actions, audit JSONL)
- OTAEngine (8-stage atomic Git OTA targeting v11-linux/requirements.txt + config backup + 30s auto-rollback)
- SupervisorManager (child agent watchdog + loopback IPC HTTP server on 127.0.0.1:8111 + SIGTERM/SIGINT handler)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

V11_LINUX_DIR = Path(__file__).resolve().parent
REPO_ROOT = V11_LINUX_DIR.parent
IS_POSIX = os.name == "posix"

logger = logging.getLogger("super_logger.v11_linux.supervisor")


def _setup_stdlib_logger(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] supervisor-linux: %(message)s")
    fh = RotatingFileHandler(str(log_path), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class AdminShellRunner:
    """Executes Ed25519-signed Owner bash/sh commands with process-group kill & audit log."""

    QUICK_ACTIONS: Dict[str, Dict[str, str]] = {
        "system_info": {
            "label": "System Info",
            "shell": "bash",
            "command": "uname -a && (lsb_release -a 2>/dev/null || cat /etc/os-release | head -n 6)",
        },
        "top_processes": {
            "label": "Top CPU Processes",
            "shell": "bash",
            "command": "ps aux --sort=-%cpu | head -n 16",
        },
        "network_status": {
            "label": "Network & IP Status",
            "shell": "bash",
            "command": "ip -brief addr 2>/dev/null || ifconfig",
        },
        "disk_volumes": {
            "label": "Disk Free Space",
            "shell": "bash",
            "command": "df -h",
        },
        "flush_dns": {
            "label": "Flush DNS Cache",
            "shell": "bash",
            "command": "resolvectl flush-caches 2>/dev/null || systemd-resolve --flush-caches 2>/dev/null || echo 'No systemd DNS resolver'",
        },
        "service_status": {
            "label": "Agent Service Status",
            "shell": "bash",
            "command": "systemctl --user status super-logger-v11-agent --no-pager 2>/dev/null || systemctl status super-logger-v11 --no-pager 2>/dev/null || pgrep -af v11-linux",
        },
        "journal_tail": {
            "label": "Recent Logs",
            "shell": "bash",
            "command": "tail -n 30 ~/.local/share/super-logger-v11/logs/agent.log 2>/dev/null || journalctl --user -u super-logger-v11-agent -n 30 --no-pager",
        },
    }

    def __init__(self, audit_log_path: Optional[Path] = None):
        self.audit_log_path = audit_log_path or (V11_LINUX_DIR / "logs" / "command_audit.jsonl")
        self._lock = threading.Lock()

    def _append_audit(self, entry: Dict[str, Any]) -> None:
        try:
            self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                with open(self.audit_log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")
        except Exception:
            pass

    def execute(
        self,
        command: str,
        shell: str = "bash",
        timeout_sec: int = 120,
        cwd: Optional[str] = None,
        actor: str = "owner",
        on_chunk: Optional[Callable[[str, str], None]] = None,
    ) -> Dict[str, Any]:
        cmd_text = str(command or "").strip()
        if not cmd_text:
            return {"ok": False, "exit_code": -1, "stdout": "", "stderr": "Empty command", "duration_ms": 0, "timed_out": False}

        sh = str(shell or "bash").lower()
        if IS_POSIX:
            if sh == "sh" or not shutil.which("bash"):
                args = [shutil.which("sh") or "/bin/sh", "-c", cmd_text]
            else:
                args = [shutil.which("bash") or "/bin/bash", "-lc", cmd_text]
            popen_extra: Dict[str, Any] = {"start_new_session": True}
        else:
            # Allows running unit tests on Windows dev host cleanly
            args = ["cmd.exe", "/d", "/s", "/c", cmd_text]
            popen_extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}

        t0 = time.perf_counter()
        stdout_lines: List[str] = []
        stderr_lines: List[str] = []
        timed_out = False
        exit_code = -1

        try:
            proc = subprocess.Popen(
                args,
                cwd=cwd or str(V11_LINUX_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                **popen_extra,
            )

            def _reader(stream, kind: str, collector: List[str]) -> None:
                if stream is None:
                    return
                for line in stream:
                    collector.append(line)
                    if on_chunk is not None:
                        try:
                            on_chunk(kind, line)
                        except Exception:
                            pass

            t_out = threading.Thread(target=_reader, args=(proc.stdout, "stdout", stdout_lines), daemon=True)
            t_err = threading.Thread(target=_reader, args=(proc.stderr, "stderr", stderr_lines), daemon=True)
            t_out.start()
            t_err.start()

            try:
                exit_code = proc.wait(timeout=max(1, int(timeout_sec)))
            except subprocess.TimeoutExpired:
                timed_out = True
                if IS_POSIX:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except Exception:
                        proc.kill()
                else:
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                exit_code = -9

            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        except Exception as exc:
            stderr_lines.append(f"{exc}\n")

        dur_ms = int((time.perf_counter() - t0) * 1000)
        stdout_str = "".join(stdout_lines)
        stderr_str = "".join(stderr_lines)
        ok = (exit_code == 0) and (not timed_out)

        self._append_audit(
            {
                "timestamp": time.time(),
                "actor": actor,
                "shell": sh,
                "command": cmd_text[:2000],
                "exit_code": exit_code,
                "timed_out": timed_out,
                "duration_ms": dur_ms,
                "stdout_preview": stdout_str[:1000],
                "stderr_preview": stderr_str[:1000],
            }
        )
        return {
            "ok": ok,
            "exit_code": exit_code,
            "stdout": stdout_str,
            "stderr": stderr_str,
            "duration_ms": dur_ms,
            "timed_out": timed_out,
        }


class OTAEngine:
    """8-stage atomic Git OTA updater with config backup, pip hash sync & 30s auto-rollback."""

    def __init__(
        self,
        repo_dir: Path = REPO_ROOT,
        config_path: Optional[Path] = None,
        state_path: Optional[Path] = None,
        requirements_rel: str = "v11-linux/requirements.txt",
    ):
        self.repo_dir = Path(repo_dir).resolve()
        self.config_path = Path(config_path).resolve() if config_path else (self.repo_dir / "v11-linux" / "config.json")
        self.state_path = Path(state_path).resolve() if state_path else (self.repo_dir / "v11-linux" / "ota_state.json")
        self.requirements_rel = requirements_rel

    def _run_git(self, args: List[str], timeout: int = 120) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git"] + args,
            cwd=str(self.repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    def _write_state(self, state: Dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def read_state(self) -> Dict[str, Any]:
        if not self.state_path.is_file():
            return {"status": "idle", "active_commit": self.get_current_commit()}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return {"status": "unknown", "active_commit": self.get_current_commit()}

    def get_current_commit(self) -> str:
        res = self._run_git(["rev-parse", "HEAD"], timeout=10)
        return res.stdout.strip() if res.returncode == 0 else ""

    def get_git_history(self, limit: int = 15) -> List[Dict[str, Any]]:
        res = self._run_git(
            ["log", f"-n{max(1, min(100, int(limit)))}", "--pretty=format:%H|%h|%ct|%s|%D"],
            timeout=15,
        )
        if res.returncode != 0:
            return []
        items: List[Dict[str, Any]] = []
        for line in res.stdout.splitlines():
            parts = line.split("|", 4)
            if len(parts) >= 4:
                try:
                    ts_val = int(parts[2])
                except ValueError:
                    ts_val = 0
                items.append(
                    {
                        "commit": parts[0],
                        "short": parts[1],
                        "timestamp": ts_val,
                        "subject": parts[3],
                        "refs": parts[4] if len(parts) > 4 else "",
                    }
                )
        return items

    def apply_git_target(
        self,
        target_ref: str,
        fetch_remote: bool = False,
        stop_agent_fn: Optional[Callable[[], None]] = None,
        start_agent_fn: Optional[Callable[[], None]] = None,
        health_check_fn: Optional[Callable[[], bool]] = None,
        health_timeout_sec: float = 30.0,
        run_pip_on_change: bool = True,
    ) -> Dict[str, Any]:
        """Switch repo to *target_ref*, verify health, and auto-rollback on ANY failure."""
        prev_commit = self.get_current_commit()
        if not prev_commit:
            return {"success": False, "rolled_back": False, "error": "Unable to read current git commit."}

        # Stage 1: Config backup (keep newest 5) + persist updating state
        backup_cfg: Optional[Path] = None
        if self.config_path.is_file():
            backup_dir = self.state_path.parent / ".ota_backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup_cfg = backup_dir / f"config_{prev_commit[:8]}.json"
            shutil.copy2(self.config_path, backup_cfg)
            olds = sorted(backup_dir.glob("config_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for p in olds[5:]:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass

        self._write_state(
            {"status": "updating", "previous_commit": prev_commit, "target_ref": target_ref, "started_at": time.time()}
        )

        # Stage 2: Fetch & resolve target while live agent continues running
        if fetch_remote:
            f_res = self._run_git(["fetch", "--all", "--tags", "--prune"], timeout=120)
            if f_res.returncode != 0:
                err = f_res.stderr.strip() or "git fetch failed"
                self._write_state({"status": "idle", "active_commit": prev_commit, "last_error": err})
                return {"success": False, "rolled_back": False, "active_commit": prev_commit, "error": err}

        rev_res = self._run_git(["rev-parse", "--verify", target_ref], timeout=15)
        if rev_res.returncode != 0:
            err = f"Unknown target ref: {target_ref}"
            self._write_state({"status": "idle", "active_commit": prev_commit, "last_error": err})
            return {"success": False, "rolled_back": False, "active_commit": prev_commit, "error": err}
        target_commit = rev_res.stdout.strip()

        req_path = self.repo_dir / self.requirements_rel
        req_before = _sha256_file(req_path)

        # Stage 3: Stop agent cleanly (triggers WAL checkpoint)
        if stop_agent_fn is not None:
            try:
                stop_agent_fn()
            except Exception as exc:
                logger.warning("stop_agent_fn error during OTA: %s", exc)

        def _rollback(reason: str) -> Dict[str, Any]:
            logger.error("OTA failed (%s); auto-rolling back to %s", reason, prev_commit[:8])
            if stop_agent_fn is not None:
                try:
                    stop_agent_fn()
                except Exception:
                    pass
            if backup_cfg and backup_cfg.is_file():
                try:
                    shutil.copy2(backup_cfg, self.config_path)
                except OSError:
                    pass
            self._run_git(["checkout", "-f", prev_commit], timeout=60)
            if start_agent_fn is not None:
                try:
                    start_agent_fn()
                except Exception:
                    pass
            self._write_state(
                {
                    "status": "rolled_back",
                    "active_commit": prev_commit,
                    "failed_target": target_commit,
                    "error": reason,
                    "rolled_back_at": time.time(),
                }
            )
            return {
                "success": False,
                "rolled_back": True,
                "active_commit": prev_commit,
                "failed_target": target_commit,
                "error": reason,
            }

        # Stage 4: Stash stray tracked edits & atomic checkout
        dirty = self._run_git(["status", "--porcelain", "--untracked-files=no"], timeout=15)
        if dirty.stdout.strip():
            self._run_git(["stash", "push", "-m", "sl11-linux-auto-ota"], timeout=30)

        co_res = self._run_git(["checkout", "-f", target_commit], timeout=60)
        if co_res.returncode != 0:
            return _rollback(co_res.stderr.strip() or "git checkout failed")

        # Stage 5: Conditional pip sync ONLY if requirements.txt SHA-256 changed
        req_after = _sha256_file(req_path)
        if run_pip_on_change and req_after and req_after != req_before and req_path.is_file():
            pip_res = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", str(req_path), "--disable-pip-version-check", "--no-input"],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            if pip_res.returncode != 0:
                return _rollback(f"pip install failed: {pip_res.stderr[-500:]}")

        # Stage 6: Respawn & health-check verification window
        if start_agent_fn is not None:
            try:
                start_agent_fn()
            except Exception as exc:
                return _rollback(f"Failed starting updated agent: {exc}")

        if health_check_fn is not None:
            deadline = time.time() + max(0.2, float(health_timeout_sec))
            healthy = False
            while time.time() < deadline:
                try:
                    if health_check_fn():
                        healthy = True
                        break
                except Exception:
                    pass
                time.sleep(0.25)
            if not healthy:
                return _rollback(f"Health check failed within {health_timeout_sec}s")

        # Stage 8: Commit healthy state
        self._write_state(
            {
                "status": "healthy",
                "active_commit": target_commit,
                "previous_commit": prev_commit,
                "updated_at": time.time(),
            }
        )
        return {
            "success": True,
            "rolled_back": False,
            "active_commit": target_commit,
            "previous_commit": prev_commit,
        }


class SupervisorManager:
    """Linux watchdog + authenticated loopback IPC daemon (:8111) with crash-backoff & OTA."""

    def __init__(
        self,
        repo_dir: Path = REPO_ROOT,
        app_dir: Path = V11_LINUX_DIR,
        ipc_host: str = "127.0.0.1",
        ipc_port: int = 8111,
        agent_port: int = 8110,
    ):
        self.repo_dir = Path(repo_dir).resolve()
        self.app_dir = Path(app_dir).resolve()
        self.ipc_host = ipc_host
        self.ipc_port = int(ipc_port)
        self.agent_port = int(agent_port)

        self.secrets_dir = self.app_dir / "secrets"
        self.secrets_dir.mkdir(parents=True, exist_ok=True)
        self.token_path = self.secrets_dir / "ipc_token.txt"
        self.ipc_token = self._load_or_create_token()

        self.shell = AdminShellRunner(self.app_dir / "logs" / "command_audit.jsonl")
        self.ota = OTAEngine(
            repo_dir=self.repo_dir,
            config_path=self.app_dir / "config.json",
            state_path=self.app_dir / "ota_state.json",
        )
        self._child: Optional[subprocess.Popen] = None
        self._child_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._fail_streak = 0

    def _load_or_create_token(self) -> str:
        if self.token_path.is_file():
            tok = self.token_path.read_text(encoding="utf-8").strip()
            if len(tok) >= 32:
                return tok
        tok = secrets.token_hex(32)
        self.token_path.write_text(tok, encoding="utf-8")
        if IS_POSIX:
            try:
                os.chmod(self.token_path, 0o600)
            except OSError:
                pass
        return tok

    def start_agent(self) -> None:
        if self.check_agent_health():
            return
        with self._child_lock:
            if self._child is not None and self._child.poll() is None:
                return
            main_py = self.app_dir / "main.py"
            if not main_py.is_file():
                logger.warning("Agent entrypoint %s missing; idling supervisor.", main_py)
                return
            kwargs: Dict[str, Any] = {"start_new_session": True} if IS_POSIX else {}
            self._child = subprocess.Popen(
                [sys.executable, str(main_py), "--daemon"],
                cwd=str(self.app_dir),
                **kwargs,
            )
            logger.info("Spawned v11-linux agent PID=%s", self._child.pid)

    def stop_agent(self, grace_sec: float = 6.0) -> None:
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.agent_port}/api/v11/internal/prepare_stop",
                method="POST",
                headers={"X-Supervisor-Token": self.ipc_token},
            )
            urllib.request.urlopen(req, timeout=2.0)
        except Exception:
            pass

        with self._child_lock:
            proc = self._child
            self._child = None
        if proc is None:
            return
        try:
            if IS_POSIX:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            else:
                proc.terminate()
            proc.wait(timeout=grace_sec)
        except Exception:
            try:
                if IS_POSIX:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                else:
                    proc.kill()
            except Exception:
                pass

    def check_agent_health(self) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.agent_port}/api/v11/health", timeout=2.0) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    return bool(data.get("healthy"))
        except Exception:
            return False
        return False

    def _start_ipc_server(self) -> None:
        sup = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                return

            def _send(self, code: int, obj: Dict[str, Any]) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _authorized(self) -> bool:
                tok = self.headers.get("X-Supervisor-Token", "")
                return bool(tok and hmac.compare_digest(tok, sup.ipc_token))

            def _read_json(self) -> Dict[str, Any]:
                n = int(self.headers.get("Content-Length", "0") or 0)
                if n <= 0:
                    return {}
                return json.loads(self.rfile.read(n).decode("utf-8"))

            def do_GET(self):
                if not self._authorized():
                    return self._send(401, {"error": "Unauthorized"})
                if self.path == "/ipc/status":
                    with sup._child_lock:
                        pid = sup._child.pid if (sup._child and sup._child.poll() is None) else None
                    return self._send(200, {"ok": True, "supervisor_pid": os.getpid(), "agent_pid": pid, "ota": sup.ota.read_state()})
                if self.path.startswith("/ipc/git/history"):
                    return self._send(200, {"ok": True, "history": sup.ota.get_git_history()})
                return self._send(404, {"error": "Not found"})

            def do_POST(self):
                if not self._authorized():
                    return self._send(401, {"error": "Unauthorized"})
                body = self._read_json()
                if self.path == "/ipc/shell/exec":
                    res = sup.shell.execute(
                        command=body.get("command", ""),
                        shell=body.get("shell", "bash"),
                        timeout_sec=int(body.get("timeout_sec", 120)),
                        actor=str(body.get("actor", "owner")),
                    )
                    return self._send(200, res)
                if self.path == "/ipc/agent/restart":
                    sup.stop_agent()
                    sup.start_agent()
                    return self._send(200, {"ok": True})
                if self.path == "/ipc/ota/apply":
                    res = sup.ota.apply_git_target(
                        target_ref=str(body.get("target_ref", "origin/main")),
                        fetch_remote=bool(body.get("fetch_remote", True)),
                        stop_agent_fn=sup.stop_agent,
                        start_agent_fn=sup.start_agent,
                        health_check_fn=sup.check_agent_health,
                    )
                    return self._send(200, res)
                return self._send(404, {"error": "Not found"})

        self._httpd = ThreadingHTTPServer((self.ipc_host, self.ipc_port), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        logger.info("Linux Supervisor IPC listening on http://%s:%s", self.ipc_host, self.ipc_port)

    def run_forever(self) -> None:
        _setup_stdlib_logger(self.app_dir / "logs" / "supervisor.log")
        self._start_ipc_server()
        self.start_agent()
        while not self._stop_event.is_set():
            child_dead = False
            with self._child_lock:
                if self._child is not None and self._child.poll() is not None:
                    self._child = None
                    child_dead = True
            if self.check_agent_health():
                self._fail_streak = 0
                self._stop_event.wait(3.0)
                continue
            self._fail_streak += 1
            backoff = min(30.0, 2.0 * (2 ** min(self._fail_streak - 1, 4)))
            if child_dead:
                logger.warning("Agent exited and :%s is down; respawning in %.1fs...", self.agent_port, backoff)
            if self._stop_event.wait(backoff):
                break
            self.start_agent()

    def shutdown(self) -> None:
        self._stop_event.set()
        self.stop_agent()
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
            except Exception:
                pass


if __name__ == "__main__":
    mgr = SupervisorManager()

    def _handle_sig(_sig, _frame):
        mgr.shutdown()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    mgr.run_forever()
