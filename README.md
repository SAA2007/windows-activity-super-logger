# Windows Activity Monitor (Super Logger) — v11.0

**A personal, hands-off, multi-device Activity Telemetry & Remote Management Suite.**

![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)
![Platform](https://img.shields.io/badge/Platform-Windows-win)
![Status](https://img.shields.io/badge/Status-Mainline_%28v11.0%29-brightgreen)

---

## ⚠️ Ethical & Legal Disclaimer

This software is strictly for **self-monitoring**, **personal multi-PC management**, and **consensual parental supervision**. Unauthorized surveillance is strictly prohibited. See [SECURITY.md](SECURITY.md) for details.

---

## 🚀 What's New in `v11.0`

- **Pakistan + KSA WAN-Proof Outbound `WSS` Architecture (No Tailscale Needed)**: Pure TLS 1.3 WebSockets over `TCP 443` paired with **`cloudflared --protocol http2`** bypass both Pakistan ISP WireGuard/UDP DPI blocks and KSA Fiber/5G CGNAT with zero port-forwarding.
- **Asymmetric Owner vs. Managed-Agent Security**: Only the **Owner Hub** holds the Master Password (`PBKDF2-HMAC-SHA256`, optional `TOTP` 2FA), 15-minute Step-Up elevation tokens, and **`Ed25519` Private Signing Key**. Managed PCs hold only a scoped enrollment token + public key and reject unsigned/forged privileged commands with `403`.
- **Dual-Layer Hands-Off Windows Persistence**:
  - **Layer 1 (`SuperLoggerV11Svc` — `LocalSystem`)**: 100% Python stdlib supervisor (zero `.pyd` locks), runs at boot before login, executes **Admin/`SYSTEM` PowerShell & CMD commands**, and runs the **8-stage Git OTA Updater + 30s Auto-Rollback** (with a Dashboard Commit Rollback Picker).
  - **Layer 2 (`SuperLoggerV11Desktop` — Session 1)**: Windowless `pythonw.exe` interactive desktop agent (`Per-Monitor DPI v2`).
- **Maximum Telemetry + Toggleable Privacy/Game Guardrails**:
  - 1s continuous `sessions` + `.NET UIAutomation` browser URLs + AFK/lock detection.
  - Full non-blocking **Keyboard & Mouse Telemetry** (keystroke segments searchable in `keystrokes_fts`, Backspace folding, 6-row keyboard heatmap, 2D mouse move/click heatmaps, DVR mouse trail overlay).
  - **Taskbar-clock-masked `dHash` deduplication**, multi-monitor (`active` / `all_separate` / `stitched`), **WebP `q=80` + `320px` thumbnails**.
  - **Toggleable Guardrails** (`privacy_exclusions_enabled` & `fullscreen_game_throttle_enabled`, both `false` by default).
- **Native Windows `WinRT` OCR (`Windows.Media.Ocr`) + Bounding Boxes**: Persistent warm daemon (zero cold spawn, zero installer) returning normalized `[word, x, y, w, h]` boxes for **Live Text drag-to-copy**, search spotlighting, and permanent **region redaction**.
- **True SQLite `FTS5` + 3-Stage Self-Cleaning Quota Ring-Buffer**: Sub-10ms search in both plaintext and `SL11` `AES-256-GCM` blind-index encrypted modes. Ages old frames (`Hot WebP` → `Warm 50% WebP` → `Cold Media Prune`) without ever halting capture or losing `sessions`/`OCR`/`FTS5` metadata.
- **9-Tab Unified ES6 Command Center (`TUI` / `STEALTH` / `OPS` themes)**: Fleet Wall, Console, DVR + `<canvas>` Dual-Track Heatbar, Sessions, Input Heatmaps, FTS5 Search, Live KVM (`RGB` delta WebP + `SendInput` + file transfer), Admin Ops (PowerShell/CMD shell, protected process killer, power actions incl. `Monitor Off` & `RDP→Console tscon`, Git Rollback Picker), and Quota/Config.

---

## 🛠️ Quick Start

### 1. Run Locally (Owner Hub)
```powershell
cd v11
pip install -r requirements.txt
python main.py
```
Open **http://127.0.0.1:8110**.

### 2. Zero-Press Unattended Setup (KSA Home PC / Secondary Windows PC)
Click **`[+ ENROLL_PC]`** in the Owner Dashboard to copy a ready-made `sl11-join://` command, or run:
```powershell
powershell -ExecutionPolicy Bypass -File .\v11\scripts\install.ps1 -Unattended -Role managed_agent -JoinToken "sl11-join://..." -UnattendedHomePc -SetupCloudflared
```

### 3. Run Automated Tests (All 4 Phases)
```powershell
python -m unittest discover -s v11/tests -p "test_*.py" -v
```

---

## 📂 Project Structure & Git Time-Machine

```text
/ (Root)
├── v11/ .................. Current Mainline (v11.0 Multi-Device Fleet)
│   ├── supervisor.py ..... Stdlib-only watchdog, Admin shell & OTA rollback
│   ├── service_host.py ... Native pywin32 LocalSystem Windows Service
│   ├── main.py ........... FastAPI + WebSocket server entrypoint
│   ├── core/ ............. paths, config, crypto (SL11 GCM), security (Ed25519/TOTP), win32_utils
│   ├── services/ ......... storage (FTS5/WebP), quota, ocr (WinRT), telemetry, capture, kvm, fleet_hub/agent
│   ├── web/ .............. REST/WS API & 9-tab ES6 Command Center SPA
│   ├── scripts/ .......... install.ps1 & uninstall.ps1
│   └── tests/ ............ Phase 1–4 automated test suites
├── SECURITY.md ........... Ethical guidelines & privacy details
└── versions/ ............. Archived legacy versions (v0.1 → v10.0-unified)
```

Runtime data (`**/data/`, `**/config.json`, `**/secrets/`, `*.log`, `*.db`, `*.webp`, `*.sl11`) is strictly `.gitignore`d so Git commits, tags (`v9.0-archive`, `v10.0-stable`, `v10.0-archived`, `v11.0-phase1..3`, `v11.0.0`), and OTA rollbacks never touch captured data or keys.

## 📜 License

Licensed under the Apache 2.0 License. See [LICENSE](LICENSE) for details.
