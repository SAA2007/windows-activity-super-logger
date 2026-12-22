# Windows Activity Monitor (Super Logger) - v9.0 Unstable (Archived)

**Status:** Unstable / Deprecated (Superseded by v10)
**Type:** Asynchronous Modular Prototype
**Location:** `/versions/v9.0-unstable`

## ⚠️ Deprecation Notice (Why v9 is Marked Unstable)

While v9 introduced an asynchronous FastAPI backend, an Event Bus, and AES-256 encryption, it is archived as **unstable** due to several critical issues and feature regressions:

1. **Circular Import & Ephemeral Encryption Key Bug**: `main.py` and `web/api.py` circularly import each other when run directly (`python main.py`), instantiating two separate `StorageService` instances. Worse, when `encryption_key` is blank on first run, `EncryptionManager` generates a random AES-256 key in memory and logs it to console **without saving it to `config.json`**, causing immediate decryption failures (`(Decryption Failed)`) and permanent data loss across restarts.
2. **Missing `psutil` Dependency & Silent Window-Tracking Failure**: `requirements.txt` omitted `psutil`, causing `CaptureService.get_active_window_info()` to silently fail and record `"Unknown"` for all window titles and processes.
3. **Major Feature Regressions from v8**: Dropped Timeline, Screenshot Replay Viewer, MP4 video export, OCR full-text Search & batch indexing controls, Summary analytics, ZIP/DB backup export, Web Configuration UI, Login authentication, and low-disk-space protection.
4. **Blocking I/O on Async Loop**: `StorageService.handle_activity` executed synchronous PNG encoding, AES encryption, file writes, and SQLite queries directly on the asyncio event loop.

---

## 🚀 Overview (Historical)

Version 9 was an experimental remake designed to replace v8's circular dependencies with an `Event Bus`, FastAPI, and a glassmorphic UI. Its architectural lessons are carried forward into **v10**.

---

## ✨ Features Added

1. **Event-Driven Architecture (Stability Fix)**: 
   We eliminated the circular dependencies found in v8. The `Capture`, `OCR`, and `Storage` services now operate independently and communicate asynchronously through a central `Event Bus`.
2. **AES-256 Data Encryption**:
   A highly requested feature from previous versions. Screenshots and database entries (window titles, OCR text, process names) are now encrypted at rest using industry-standard AES-256 (CBC mode with PKCS7 padding).
3. **FastAPI Backend**:
   We migrated away from the blocking Flask server to a modern, fully asynchronous FastAPI backend. This allows the server to handle image serving and data fetching without blocking background OCR processing.
4. **Premium "Glassmorphic" Web UI**:
   The Web Dashboard received a massive visual overhaul. It now features a modern, responsive, animated, and "glassmorphic" interface written in pure HTML/CSS/JS. It includes live polling for new logs and a modal for decrypting and viewing screenshots securely on the fly.

---

## ⏭️ Features Skipped / Deferred

1. **Advanced Intrusive Tracking (e.g., Keylogging / URL sniffing)**:
   Consistent with the ethical guidelines in `SECURITY.md`, deep intrusive tracking like capturing keystrokes or browser URLs was skipped. The tracker only records the active window title.
2. **Web UI Authentication (Login Screen)**:
   The dashboard does not currently require a password to view. It binds to `127.0.0.1` by default, assuming local-only access. If remote access is needed, authentication should be added in a future update.
3. **Automated Windows Startup Service**:
   We deliberately did not include scripts to forcefully start this program on Windows boot via the Registry. The user maintains full manual control over when monitoring begins.

---

## 🛠️ How to Run v9

### Prerequisites
- Python 3.8+
- [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) (Installed and added to your System PATH)

### Installation
1. Open a terminal in this `v9` folder.
2. Install the new dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
3. Run the application:
   ```powershell
   python main.py
   ```

### First Run
On the first run, the app will generate a highly secure, random AES-256 Encryption Key. 
**Check your terminal output for this key and save it securely.** If you lose the key, all past screenshots and logs will be permanently unreadable!

### Viewing the Logs
Once running, open your web browser and navigate to:
**http://127.0.0.1:8000**
