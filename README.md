<p align="center">
  <img src="v11/assets/icon.png" alt="Super Logger v11" width="110">
</p>

<h1 align="center">Windows Activity Super Logger — v11.1</h1>

<p align="center">
  <strong>A personal, hands-off, multi-device Activity Telemetry &amp; Remote Command Center for Windows.</strong>
</p>

<p align="center">
  <img alt="License" src="https://img.shields.io/badge/License-Apache_2.0-blue.svg">
  <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows_10%2F11-0078D4">
  <img alt="Version" src="https://img.shields.io/badge/Release-v11.1.0-00E5A0">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB">
</p>

---

## ⚠️ Ethical & Legal Notice

This software is strictly for **self-monitoring**, **personal multi-PC management**, and **consensual supervision**. It runs without a console/taskbar window while staying transparently visible in Task Manager (`SuperLogger_v11.exe` / `pythonw.exe`), Task Scheduler (`SuperLoggerV11Desktop`), and Services (`SuperLoggerV11Svc`). Never deploy without consent. See [SECURITY.md](SECURITY.md).

---

## ⚡ 1-Click Portable Setup (`SuperLogger_v11.exe`)

The easiest way to run on **any Windows PC** (no Python, no PowerShell, no Git required) is the slim single-file **`SuperLogger_v11.exe`** from the [Releases](https://github.com/SAA2007/windows-activity-super-logger/releases/latest) page.

1. **On your main PC (Owner Hub):**
   - Double-click **`SuperLogger_v11.exe`** → choose **Owner Hub / Personal Dashboard** → click **INSTALL & START IN BACKGROUND**.
   - It installs to `%LOCALAPPDATA%\SuperLoggerV11`, sets up auto-start at Windows login, and opens **`http://127.0.0.1:8110`**.
   - In **`[08] Quota & Config`**, set your **Master Password** (and optional 2FA TOTP).
   - In **`[00] Fleet Wall`**, toggle **`[TOGGLE CF_HTTP2]`** (requires `cloudflared` on the Hub PC) and click **`[+ ENROLL_PC]`** to copy a `sl11-join://...` token.
2. **On another Windows PC (with owner's consent):**
   - Copy the `sl11-join://...` token to the clipboard.
   - Double-click **`SuperLogger_v11.exe`** → the **Join Token auto-fills from clipboard**!
   - Pick whether to opt into keyboard/mouse telemetry → click **INSTALL & START IN BACKGROUND**.
3. **To stop or uninstall anytime:**
   - Double-click **`SuperLogger_v11.exe`** → click **UNINSTALL / STOP** (optionally delete local data too), or run:
     ```powershell
     SuperLogger_v11.exe --uninstall --purge
     ```

*(You only need to install **once** per PC — it auto-starts on every Windows login.)*

---

## 🚀 Key Capabilities (`v11.1`)

- **WAN-Proof Outbound `WSS` (No Tailscale / VPN Needed)**: Pure TLS 1.3 WebSockets over `TCP 443` + **`cloudflared --protocol http2`** work across ISP UDP/WireGuard DPI blocks and fiber/5G CGNAT with zero port-forwarding.
- **Asymmetric Security (`Ed25519` + `PBKDF2` + `TOTP`)**: Only the Owner Hub holds the private signing key; managed PCs reject unsigned/replayed privileged commands (`403`).
- **Dual-Layer Persistence & Zero-Brick OTA**:
  - **Layer 1 (`SuperLoggerV11Svc` — optional Admin boot service)**: 100% Python stdlib watchdog, Admin/`SYSTEM` PowerShell & CMD runner, and 8-stage Git OTA updater with 30s auto-rollback.
  - **Layer 2 (`SuperLoggerV11Desktop` — Interactive Session)**: Headless background agent (`Per-Monitor DPI v2`).
- **Maximum Telemetry + Pure-Pillow Slim Core**:
  - Continuous 1s `sessions`, `.NET UIAutomation` browser URLs, AFK/lock tracking, searchable keystrokes (`keystrokes_fts`), 6-row keyboard heatmap, and 2D mouse heatmaps.
  - Taskbar-clock-masked `dHash` deduplication using pure Pillow (zero `cv2`/`numpy` bloat!), WebP `q=80` + `320px` thumbnails, and toggleable privacy/game guardrails (`false` by default).
- **Native Windows `WinRT` OCR (`Windows.Media.Ocr`) + Bounding Boxes**: Zero-install warm daemon returning `[word, x, y, w, h]` boxes for **Live Text drag-to-copy**, search spotlighting, and permanent region redaction.
- **True SQLite `FTS5` + 3-Stage Quota Ring-Buffer**: Sub-10ms search in plaintext or `SL11` `AES-256-GCM` blind-index encrypted modes, plus FFmpeg (or pure-Python MJPEG AVI fallback) DVR replay export.
- **9-Tab ES6 Command Center (`TUI` / `STEALTH` / `OPS`)**: Fleet Wall, Console, DVR + Dual-Track Heatbar, Sessions, Input Heatmaps, FTS5 Search, Live KVM (`RGB` delta WebP + `SendInput` + file transfer), Admin Ops (PowerShell/CMD shell, protected process killer, power actions incl. `Monitor Off` & `tscon`, Git Rollback Picker), and Quota/Config.

---

## 🛠️ Developer / Git Setup (Source Mode)

> **Why `main` branch and `v11/` folder?** `main` is the single default Git branch, and `v11/` holds the active application source while `versions/` preserves legacy snapshots (`v0.1` → `v10.0-unified`).

```powershell
# Run locally from source
.\start.bat
# or
cd v11 && pip install -r requirements.txt && python main.py

# Build the slim single-file portable EXE (v11\dist\SuperLogger_v11.exe)
.\build.bat

# Full source install (optional Admin PowerShell for boot-level SuperLoggerV11Svc)
powershell -ExecutionPolicy Bypass -File .\v11\scripts\install.ps1 -Unattended -Role owner_hub

# Run automated test suite
python -m unittest discover -s v11/tests -p "test_*.py" -v
```

---

## 📂 Repository Structure

```text
/ (main branch)
├── v11/ .................. Current Mainline (v11.1 Multi-Device Fleet)
│   ├── main.py ........... FastAPI/WS server, CLI & 1-click GUI trigger
│   ├── supervisor.py ..... Stdlib-only watchdog, Admin shell & Git OTA rollback
│   ├── service_host.py ... Optional LocalSystem Windows Service host
│   ├── core/ ............. paths, config, crypto (SL11 GCM), security (Ed25519), bootstrap (GUI)
│   ├── services/ ......... storage (FTS5/WebP/AVI), quota, ocr (WinRT), telemetry, capture, kvm, fleet
│   ├── web/ .............. REST/WS API & 9-tab ES6 Command Center SPA
│   ├── assets/ ........... Branded icon.ico, icon.png & Windows version metadata
│   ├── scripts/ .......... install.ps1, uninstall.ps1 & make_assets.py
│   └── tests/ ............ Phase 1–4 automated test suites
├── build.bat / start.bat . Convenience forwarders to v11/
├── SECURITY.md ........... Ethical policy & v11.1 security model
└── versions/ ............. Archived legacy snapshots (v0.1 → v10.0-unified)
```

Runtime files (`**/data/`, `**/config.json`, `**/secrets/`, `*.log`, `*.db*`, `*.webp`, `*.sl11`, `*.exe`, `dist/`, `build/`) are strictly `.gitignore`d.

## 📜 License

Licensed under the Apache 2.0 License. See [LICENSE](LICENSE).
