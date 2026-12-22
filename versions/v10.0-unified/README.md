# Windows Activity Monitor (Super Logger) — v10 Unified Modular

**Status:** Active Mainline
**Type:** Asynchronous Event-Driven FastAPI + Glassmorphic SPA

## 🚀 Overview

Version 10 is the unified mainline release of the Windows Activity Monitor (Super Logger). It combines the asynchronous **FastAPI + Event Bus** foundation and **AES-256 encryption** introduced in `v9` (while fixing all of `v9`'s critical bugs) with the complete feature suite from `v8.0-modular`:

### Key Highlights & Bug Fixes
1. **Zero Circular Imports & Persisted Encryption Keys**:
   - Eliminates `v9`'s circular `main.py` $\leftrightarrow$ `web/api.py` import using `app.state` dependency injection.
   - Automatically persists newly generated AES-256 keys (or PBKDF2 salts) to `config.json` immediately on creation so data is never lost across restarts.
   - Supports **Configurable Encryption** (`encryption_enabled: false` by default for fast SQLite search and direct OpenCV MP4 export; toggleable to `true` for AES-256-CBC `.enc` files + encrypted database fields, with seamless mixed-mode reading).
2. **Fast `mss` Screen Capture + Reliable Process Detection**:
   - Uses `mss` (with `PIL.ImageGrab` fallback) and independent `win32gui` / `psutil` handlers on background worker threads (`asyncio.to_thread`).
   - Includes **Low Disk Space Auto-Pause** (`min_free_space_gb`), **Timed Suspension** (`10m` / `1h`), **Pause/Resume**, and **Immediate Manual Snapshot** (`Capture Now`).
3. **Full 7-Tab Glassmorphic Web Dashboard**:
   - **Dashboard**: Live status metrics, system controls, app/date filters, and activity cards with screenshot modal.
   - **Timeline**: Interactive 24-hour or custom-date app usage blocks; click any block to jump directly to the Replay Viewer.
   - **Replay Viewer & MP4 Exporter**: Scrub through frames with a timeline slider, Play/Pause at `1–60 FPS`, Loop, and export any range to `.mp4` (works for both `.png` and encrypted `.enc` screenshots).
   - **OCR Search**: Auto-detects Tesseract on Windows (`C:\Program Files\Tesseract-OCR\tesseract.exe` or `PATH`), supports both **"OCR As You Go" (Real-time)** and **Batch Indexing** with live progress bar, search history, and date filters.
   - **Summary & Analytics**: Visual bar charts for top applications by active time, top window titles, 24-hour activity distribution, and storage usage.
   - **Export & Retention**: Download a `.zip` backup of date ranges with a live lock-safe `sqlite3.Connection.backup()` copy of `logger.db`, or run manual/automatic retention cleanup (`retention_days`).
   - **Settings**: Live configuration editor with native folder picker dialog (`tkinter.filedialog`) and Dark/Light theme toggle.

---

## 🛠️ How to Run

```powershell
cd v10
pip install -r requirements.txt
python main.py
```

Then open **http://127.0.0.1:8000** in your browser.

---

## 🧪 Running Automated Tests

```powershell
cd v10
python -m unittest test_v10.py -v
```
