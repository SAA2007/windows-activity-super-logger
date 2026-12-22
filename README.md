# Windows Activity Monitor (Super Logger)

**A lightweight, modular activity tracking suite for self-reflection and parental supervision.**

![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)
![Platform](https://img.shields.io/badge/Platform-Windows-win)
![Status](https://img.shields.io/badge/Status-Mainline_%28v10%29-brightgreen)

---

## ⚠️ Ethical & Legal Disclaimer

**STOP AND READ:** This software is a powerful monitoring tool. It must **NEVER** be used for stalking, espionage, or non-consensual surveillance.

- **Self-Usage**: Permitted for productivity tracking.
- **Parental Control**: Permitted for legal guardians monitoring minors.
- **Unauthorized Spying**: **STRICTLY PROHIBITED.**

*See [SECURITY.md](SECURITY.md) for full privacy details and encryption options.*

---

## 📅 Evolution Timeline

- **v0.x**: Initial prototypes (Monolithic scripts, basic mouse tracking).
- **v1.0 - v5.0**: Feature expansion (Screenshots, WebUI, Reporting).
- **v6.0**: Major Beta (Monolithic, System Tray, Hotkeys, Key/Mouse Heatmaps - **Archived**).
- **v7.0**: Headless variant (**Archived**).
- **v8.0**: Modular Flask architecture with Timeline, Replay Viewer, OCR Search & Export (**Archived**).
- **v9.0**: Event-Driven FastAPI + AES-256 Prototype (**Archived as Unstable** in `versions/v9.0-unstable`).
- **v10.0 (Current Mainline)**: Unified Event-Driven Architecture combining `v9`'s async FastAPI + glassmorphic UI + configurable AES-256 encryption with `v8`'s full feature suite.

---

## 🚀 Features (v10 Unified Modular)

- **Fast Multi-Monitor Capture (`mss`)**: Configurable intervals, active window & process tracking (`win32gui` + `psutil`), manual "Capture Now" trigger, timed suspension (`10m` / `1h`), and low-disk-space auto-pause.
- **Configurable AES-256 Encryption**:
  - **Standard FTS Mode (Default)**: Fast SQLite WAL storage and direct `.png` + OpenCV `.mp4` replay export.
  - **Encrypted Mode (`AES-256-CBC`)**: Encrypts screenshots (`.enc`) and sensitive database fields using either a PBKDF2 password-derived key or an auto-persisted 256-bit key in `config.json`.
- **7-Tab Glassmorphic Web Dashboard**:
  1. **Dashboard**: Live system metrics, controls, app/date filtering, and screenshot inspection modal.
  2. **Timeline**: 24h or date-specific app activity blocks with one-click jump to Replay Viewer.
  3. **Replay Viewer & MP4 Exporter**: Scrub through frames, Play/Pause (`1–60 FPS`), Loop, and export any range to `.mp4`.
  4. **OCR Search**: Auto-detects Tesseract on Windows; supports both **"OCR As You Go" (Real-time)** and **Batch Indexing** with live progress bar, search history, and pagination.
  5. **Summary & Analytics**: Top applications and window titles by active duration, 24-hour activity distribution chart, and disk metrics.
  6. **Export & Retention**: Download a `.zip` backup of date ranges with a live `sqlite3.Connection.backup()` database snapshot, or run old-data retention cleanup.
  7. **Settings**: Live configuration editor with native folder-picker dialog, optional dashboard login protection, and Dark/Light theme toggle.

---

## 📂 Project Structure

```
/ (Root)
├── v10/ .................. Current Mainline (v10 Unified Modular)
│   ├── main.py ........... FastAPI + Uvicorn entry point
│   ├── core/ ............. ConfigManager, EncryptionManager, EventBus
│   ├── services/ ......... CaptureService, OCRService, StorageService
│   ├── web/ .............. REST API & 7-Tab Glassmorphic SPA
│   └── test_v10.py ....... Automated test suite
├── SECURITY.md ........... Ethical guidelines & privacy details
├── build.bat ............. Universal PyInstaller build script
│
└── versions/ ............. ARCHIVED legacy versions
    ├── v9.0-unstable ..... (v9 FastAPI Prototype - Unstable)
    ├── v8.0-modular ...... (v8 Modular Flask)
    ├── v7.0-headless ..... (v7 Headless)
    ├── v6.0-main-beta .... (v6 Monolithic Beta)
    └── ...
```

---

## 🛠️ Installation & Usage

```powershell
cd v10
pip install -r requirements.txt
python main.py
```

Open **http://127.0.0.1:8000** in your browser.

## 📜 License

Licensed under the Apache 2.0 License. See [LICENSE](LICENSE) for details.
