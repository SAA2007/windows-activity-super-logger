"""1-Click Single-EXE Self-Setup, CLI Install/Uninstall & Tkinter Quick Setup Wizard."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional

from core.config import ConfigManager
from core.paths import CODE_ROOT
from core.security import parse_join_token

INSTALL_DIR: Path = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SuperLoggerV11"
TASK_NAME: str = "SuperLoggerV11Desktop"
SERVICE_NAME: str = "SuperLoggerV11Svc"
CREATE_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _is_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _is_task_registered(task_name: str = TASK_NAME) -> bool:
    if os.name != "nt":
        return False
    try:
        res = subprocess.run(
            ["schtasks", "/Query", "/TN", task_name],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=5,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def _is_local_hub_online(port: int = 8110) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v11/health", timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _encode_ps(script: str) -> str:
    import base64

    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _run_ps(script: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            _encode_ps(script),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
        timeout=timeout,
        check=False,
    )


def configure_node_json(
    target_dir: Path,
    role: str,
    node_name: str,
    join_token: str = "",
    enable_capture: bool = True,
    enable_input: bool = False,
) -> Path:
    """Create or update config.json atomically (BOM-free UTF-8) for the given node role."""
    target = Path(target_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    cfg_path = target / "config.json"
    cfg = ConfigManager(config_path=cfg_path)

    clean_role = role if role in ("owner_hub", "managed_agent", "standalone") else "managed_agent"
    clean_name = (node_name or socket.gethostname() or "windows-node").strip()

    updates: Dict[str, Any] = {
        "node": {
            "role": clean_role,
            "node_name": clean_name,
            "base_folder": str(target / "data"),
            "expose_local_ui": clean_role != "managed_agent",
        },
        "telemetry": {
            "log_keys": bool(enable_input),
            "log_mouse": bool(enable_input),
        },
        "capture": {
            "dedup_enabled": True,
        },
    }

    tok = (join_token or "").strip()
    if tok:
        parsed = parse_join_token(tok)
        net_patch: Dict[str, Any] = {}
        if parsed.get("hub_wss_url"):
            net_patch["hub_wss_urls"] = [parsed["hub_wss_url"]]
        if parsed.get("locator_url"):
            net_patch["locator_url"] = parsed["locator_url"]
        if parsed.get("locator_read_token"):
            net_patch["locator_read_token"] = parsed["locator_read_token"]
        updates["network"] = net_patch
        updates["auth"] = {
            "enrollment_token": parsed["enrollment_token"],
            "owner_public_key_b64": parsed["owner_public_key_b64"],
        }

    cfg.update(updates)
    return cfg_path


def _cleanup_install_remnants(install_dir: Path) -> int:
    """Remove leftover *.exe.old files left behind by prior in-place EXE updates."""
    removed = 0
    for old_file in install_dir.glob("*.exe.old"):
        try:
            old_file.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def install_single_exe(
    role: str = "managed_agent",
    node_name: str = "",
    join_token: str = "",
    auto_start: bool = True,
    enable_capture: bool = True,
    enable_input: bool = False,
    target_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Install SuperLogger_v11.exe to %LOCALAPPDATA%\\SuperLoggerV11, configure it, and launch headlessly."""
    install_dir = Path(target_dir or INSTALL_DIR).resolve()
    install_dir.mkdir(parents=True, exist_ok=True)

    is_frozen = bool(getattr(sys, "frozen", False))
    target_exe = install_dir / "SuperLogger_v11.exe"

    if is_frozen:
        src_exe = Path(sys.executable).resolve()
        if src_exe != target_exe.resolve():
            # Stop any prior instance running from target_exe before overwriting
            if os.name == "nt":
                subprocess.run(
                    ["schtasks", "/End", "/TN", TASK_NAME],
                    capture_output=True,
                    creationflags=CREATE_NO_WINDOW,
                    check=False,
                )
            try:
                shutil.copy2(src_exe, target_exe)
            except PermissionError:
                old_exe = target_exe.with_suffix(".exe.old")
                try:
                    if old_exe.exists():
                        old_exe.unlink()
                    target_exe.rename(old_exe)
                    shutil.copy2(src_exe, target_exe)
                except OSError as exc:
                    return {"ok": False, "error": f"Could not update existing executable: {exc}"}
        exec_path = str(target_exe)
        arg_parts = ["--daemon"]
    else:
        py = Path(sys.executable)
        pyw = py.with_name("pythonw.exe")
        exec_path = str(pyw if (os.name == "nt" and pyw.is_file()) else py)
        main_py = Path(__file__).resolve().parent.parent / "main.py"
        arg_parts = [f'"{main_py}"', "--daemon"]

    if not enable_capture:
        arg_parts.append("--no-capture")
    arg_str = " ".join(arg_parts)

    cfg_path = configure_node_json(
        target_dir=install_dir,
        role=role,
        node_name=node_name or socket.gethostname(),
        join_token=join_token,
        enable_capture=enable_capture,
        enable_input=enable_input,
    )
    _cleanup_install_remnants(install_dir)

    task_registered = False
    started = False

    if os.name == "nt" and auto_start:
        run_level = "Highest" if _is_admin() else "Limited"
        esc_exec = exec_path.replace("'", "''")
        esc_args = arg_str.replace("'", "''")
        esc_dir = str(install_dir).replace("'", "''")
        ps_script = f"""
$ErrorActionPreference = 'Stop'
$u = "$env:USERDOMAIN\\$env:USERNAME"
$Action = New-ScheduledTaskAction -Execute '{esc_exec}' -Argument '{esc_args}' -WorkingDirectory '{esc_dir}'
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $u
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$Principal = New-ScheduledTaskPrincipal -UserId $u -LogonType Interactive -RunLevel {run_level}
Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Force | Out-Null
Start-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue
Write-Output 'TASK_OK'
"""
        res = _run_ps(ps_script, timeout=30)
        task_registered = res.returncode == 0 and "TASK_OK" in (res.stdout or "")
        started = task_registered

    if not started:
        # Fallback: launch detached headless process directly
        cmd = [exec_path, "--daemon"] if is_frozen else [exec_path, str(Path(__file__).resolve().parent.parent / "main.py"), "--daemon"]
        if not enable_capture:
            cmd.append("--no-capture")
        try:
            subprocess.Popen(cmd, cwd=str(install_dir), creationflags=CREATE_NO_WINDOW)
            started = True
        except Exception as exc:
            return {"ok": False, "error": f"Failed to start background agent: {exc}"}

    return {
        "ok": True,
        "install_dir": str(install_dir),
        "executable": exec_path,
        "config_path": str(cfg_path),
        "role": role,
        "task_registered": task_registered,
        "started": started,
    }


def uninstall_single_exe(
    purge_data: bool = False,
    target_dir: Optional[Path] = None,
    self_delete: bool = True,
) -> Dict[str, Any]:
    """Stop & unregister Super Logger v11 background tasks/services and optionally purge & self-delete."""
    install_dir = Path(target_dir or INSTALL_DIR).resolve()
    my_pid = os.getpid()

    if os.name == "nt":
        ps_script = f"""
$ErrorActionPreference = 'Continue'
Unregister-ScheduledTask -TaskName '{TASK_NAME}' -Confirm:$false -ErrorAction SilentlyContinue
if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {{
    $svc = Get-Service -Name '{SERVICE_NAME}' -ErrorAction SilentlyContinue
    if ($svc) {{
        Stop-Service -Name '{SERVICE_NAME}' -Force -ErrorAction SilentlyContinue
        sc.exe delete '{SERVICE_NAME}' | Out-Null
    }}
}}
Get-Process -Name 'SuperLogger_v11' -ErrorAction SilentlyContinue | Where-Object {{ $_.Id -ne {my_pid} }} | Stop-Process -Force -ErrorAction SilentlyContinue
Write-Output 'UNINSTALL_OK'
"""
        _run_ps(ps_script, timeout=30)

    scheduled_self_delete = False
    if purge_data:
        for sub in ("data", "logs", "secrets"):
            p = install_dir / sub
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)
        cfg = install_dir / "config.json"
        if cfg.exists():
            try:
                cfg.unlink()
            except OSError:
                pass
        _cleanup_install_remnants(install_dir)

        # Only self-delete when targeting the real AppData\Local\SuperLoggerV11 directory
        if self_delete and os.name == "nt" and install_dir == INSTALL_DIR.resolve():
            try:
                cmd = f'ping 127.0.0.1 -n 3 >nul & rmdir /s /q "{install_dir}"'
                subprocess.Popen(
                    ["cmd.exe", "/d", "/c", cmd],
                    creationflags=CREATE_NO_WINDOW,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                scheduled_self_delete = True
            except Exception:
                pass

    return {
        "ok": True,
        "install_dir": str(install_dir),
        "purged_data": bool(purge_data),
        "self_delete_scheduled": scheduled_self_delete,
    }


def run_gui_setup_wizard() -> None:
    """Launch the dark-obsidian & emerald Tkinter Quick Setup & Manager dialog."""
    import tkinter as tk
    from tkinter import messagebox

    BG = "#07100D"
    PANEL = "#0D1A15"
    BORDER = "#16382D"
    FG = "#E6FFF6"
    MUTED = "#7DA89A"
    ACCENT = "#00E5A0"
    CYAN = "#00D4FF"
    DANGER = "#FF5C72"

    root = tk.Tk()
    root.title("Super Logger v11 — Quick Setup & Manager")
    root.configure(bg=BG)
    root.resizable(False, False)

    ico_path = CODE_ROOT / "assets" / "icon.ico"
    if ico_path.is_file():
        try:
            root.iconbitmap(str(ico_path))
        except Exception:
            pass

    w, h = 540, 520
    sx = root.winfo_screenwidth()
    sy = root.winfo_screenheight()
    root.geometry(f"{w}x{h}+{max(0, (sx - w) // 2)}+{max(0, (sy - h) // 2)}")

    # Detect current state & optional clipboard join token
    task_on = _is_task_registered()
    hub_on = _is_local_hub_online(8110)
    clip_tok = ""
    try:
        raw_clip = root.clipboard_get().strip()
        if raw_clip.startswith("sl11-join://"):
            clip_tok = raw_clip
    except Exception:
        pass

    # Header
    hdr = tk.Frame(root, bg=BG, padx=20, pady=14)
    hdr.pack(fill="x")
    tk.Label(hdr, text="SL//v11  SUPER LOGGER", font=("Consolas", 15, "bold"), fg=ACCENT, bg=BG).pack(anchor="w")
    tk.Label(
        hdr,
        text="1-Click Portable Setup & Background Service Manager (Consensual Use Only)",
        font=("Segoe UI", 9),
        fg=MUTED,
        bg=BG,
    ).pack(anchor="w", pady=(2, 0))

    # Status Banner
    status_text = (
        f"STATUS: Running on http://127.0.0.1:8110  |  Task: {'Installed' if task_on else 'Not Installed'}"
        if hub_on
        else f"STATUS: Not running locally  |  Task: {'Registered' if task_on else 'Not Installed'}"
    )
    status_col = ACCENT if (hub_on or task_on) else MUTED
    banner = tk.Frame(root, bg=PANEL, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=8)
    banner.pack(fill="x", padx=20, pady=(0, 12))
    status_lbl = tk.Label(banner, text=status_text, font=("Consolas", 9), fg=status_col, bg=PANEL)
    status_lbl.pack(anchor="w")

    # Main Form Card
    card = tk.Frame(root, bg=PANEL, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=14)
    card.pack(fill="both", expand=True, padx=20, pady=(0, 12))

    role_var = tk.StringVar(value="managed_agent" if clip_tok else "owner_hub")
    node_var = tk.StringVar(value=socket.gethostname() or "windows-pc")
    tok_var = tk.StringVar(value=clip_tok)
    autostart_var = tk.BooleanVar(value=True)
    capture_var = tk.BooleanVar(value=True)
    input_var = tk.BooleanVar(value=(not bool(clip_tok)))

    def _on_role_change():
        if role_var.get() == "managed_agent":
            tok_entry.configure(state="normal")
            input_var.set(False)
        else:
            tok_entry.configure(state="disabled")
            input_var.set(True)

    tk.Label(card, text="MODE", font=("Consolas", 9, "bold"), fg=CYAN, bg=PANEL).pack(anchor="w")
    rb_frame = tk.Frame(card, bg=PANEL)
    rb_frame.pack(fill="x", pady=(4, 10))
    tk.Radiobutton(
        rb_frame,
        text="Join Owner Fleet (Managed PC — outbound WSS)",
        variable=role_var,
        value="managed_agent",
        command=_on_role_change,
        bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL, activeforeground=ACCENT,
        font=("Segoe UI", 9),
    ).pack(anchor="w")
    tk.Radiobutton(
        rb_frame,
        text="Owner Hub / Personal Dashboard (http://127.0.0.1:8110)",
        variable=role_var,
        value="owner_hub",
        command=_on_role_change,
        bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL, activeforeground=ACCENT,
        font=("Segoe UI", 9),
    ).pack(anchor="w")

    tk.Label(card, text="DEVICE NAME", font=("Consolas", 9, "bold"), fg=CYAN, bg=PANEL).pack(anchor="w")
    tk.Entry(
        card,
        textvariable=node_var,
        bg=BG, fg=FG, insertbackground=ACCENT,
        highlightbackground=BORDER, highlightthickness=1, relief="flat",
        font=("Consolas", 10),
    ).pack(fill="x", ipady=4, pady=(3, 10))

    tok_hdr = tk.Frame(card, bg=PANEL)
    tok_hdr.pack(fill="x")
    tk.Label(tok_hdr, text="JOIN TOKEN (sl11-join://...)", font=("Consolas", 9, "bold"), fg=CYAN, bg=PANEL).pack(side="left")
    if clip_tok:
        tk.Label(tok_hdr, text="Auto-filled from clipboard", font=("Segoe UI", 8), fg=ACCENT, bg=PANEL).pack(side="right")

    tok_entry = tk.Entry(
        card,
        textvariable=tok_var,
        bg=BG, fg=FG, insertbackground=ACCENT,
        disabledbackground="#050A08", disabledforeground="#415C52",
        highlightbackground=BORDER, highlightthickness=1, relief="flat",
        font=("Consolas", 9),
    )
    tok_entry.pack(fill="x", ipady=4, pady=(3, 12))
    if role_var.get() != "managed_agent":
        tok_entry.configure(state="disabled")

    tk.Label(card, text="OPTIONS & CONSENT", font=("Consolas", 9, "bold"), fg=CYAN, bg=PANEL).pack(anchor="w", pady=(0, 4))
    for txt, var in (
        ("Install to AppData & Auto-Start at Windows Login (Headless)", autostart_var),
        ("Enable Screen Capture & Native WinRT OCR", capture_var),
        ("Enable Keyboard & Mouse Input Telemetry (opt-in)", input_var),
    ):
        tk.Checkbutton(
            card,
            text=txt,
            variable=var,
            bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL, activeforeground=ACCENT,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=1)

    tk.Label(
        card,
        text="Runs without a console window; stays visibly listed in Task Manager & Task Scheduler.",
        font=("Segoe UI", 8),
        fg=MUTED,
        bg=PANEL,
    ).pack(anchor="w", pady=(10, 0))

    # Action Buttons
    btns = tk.Frame(root, bg=BG, padx=20, pady=12)
    btns.pack(fill="x")

    def _do_install():
        role = role_var.get()
        tok = tok_var.get().strip()
        if role == "managed_agent" and not tok:
            messagebox.showwarning(
                "Join Token Required",
                "Paste a sl11-join:// token from your Owner Hub Dashboard ([+ ENROLL_PC]), "
                "or switch to Owner Hub mode.",
                parent=root,
            )
            return
        if role == "managed_agent":
            try:
                parse_join_token(tok)
            except Exception as exc:
                messagebox.showerror("Invalid Join Token", str(exc), parent=root)
                return

        res = install_single_exe(
            role=role,
            node_name=node_var.get().strip(),
            join_token=tok if role == "managed_agent" else "",
            auto_start=autostart_var.get(),
            enable_capture=capture_var.get(),
            enable_input=input_var.get(),
        )
        if not res.get("ok"):
            messagebox.showerror("Install Failed", res.get("error", "Unknown error"), parent=root)
            return

        if role == "owner_hub":
            try:
                webbrowser.open("http://127.0.0.1:8110")
            except Exception:
                pass
            messagebox.showinfo(
                "Installed & Started",
                f"Super Logger v11 Owner Hub is starting in the background.\n\n"
                f"Location: {res['install_dir']}\nDashboard: http://127.0.0.1:8110",
                parent=root,
            )
        else:
            messagebox.showinfo(
                "Enrolled & Started",
                f"Connected to Owner Fleet in headless mode.\n\n"
                f"Location: {res['install_dir']}\n"
                f"Re-open SuperLogger_v11.exe anytime to stop or uninstall.",
                parent=root,
            )
        root.destroy()

    def _do_open():
        webbrowser.open("http://127.0.0.1:8110")

    def _do_uninstall():
        if not messagebox.askyesno(
            "Uninstall Super Logger v11",
            "Stop the background agent and remove the Windows auto-start task?",
            parent=root,
        ):
            return
        purge = messagebox.askyesno(
            "Delete Local Data?",
            "Also delete local captured data, config, and logs in AppData\\Local\\SuperLoggerV11?",
            parent=root,
        )
        uninstall_single_exe(purge_data=purge)
        status_lbl.configure(text="STATUS: Stopped & Uninstalled", fg=MUTED)
        messagebox.showinfo("Uninstalled", "Super Logger v11 has been stopped and unregistered.", parent=root)

    tk.Button(
        btns,
        text="INSTALL & START IN BACKGROUND",
        command=_do_install,
        bg=ACCENT, fg=BG, activebackground="#22FFBC", activeforeground=BG,
        relief="flat", font=("Consolas", 10, "bold"), padx=14, pady=8, cursor="hand2",
    ).pack(fill="x", pady=(0, 8))

    row = tk.Frame(btns, bg=BG)
    row.pack(fill="x")
    tk.Button(
        row,
        text="OPEN DASHBOARD",
        command=_do_open,
        bg=PANEL, fg=CYAN, highlightbackground=BORDER, highlightthickness=1,
        relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=6, cursor="hand2",
    ).pack(side="left", fill="x", expand=True, padx=(0, 6))
    tk.Button(
        row,
        text="UNINSTALL / STOP",
        command=_do_uninstall,
        bg=PANEL, fg=DANGER, highlightbackground=BORDER, highlightthickness=1,
        relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=6, cursor="hand2",
    ).pack(side="left", fill="x", expand=True, padx=(6, 0))

    root.mainloop()
