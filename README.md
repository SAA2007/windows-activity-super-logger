# Windows Activity Monitor (Super Logger)

**A lightweight, modular activity tracking suite for self-reflection and parental supervision.**

![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)
![Platform](https://img.shields.io/badge/Platform-Windows-win)
![Status](https://img.shields.io/badge/Status-Mainline_%28v8%29-green)

---

## ⚠️ Ethical & Legal Disclaimer

**STOP AND READ:** This software is a powerful monitoring tool. It must **NEVER** be used for stalking, espionage, or non-consensual surveillance.

- **Self-Usage**: Permitted for productivity tracking.
- **Parental Control**: Permitted for legal guardians monitoring minors.
- **Unauthorized Spying**: **STRICTLY PROHIBITED.**

*See [SECURITY.md](SECURITY.md) for full privacy details and encryption limitations.*

---

## 📅 Evolution Timeline

- **v0.x**: Initial prototypes (Monolithic scripts, basic mouse tracking).
- **v1.0 - v5.0**: Feature expansion (Screenshots, WebUI, Reporting).
- **v6.0**: Major Beta (Monolithic, introduced keylogging logic - **DEPRECATED**).
- **v7.0**: Headless variant.
- **v8.0 (Current)**: Complete rewrite. **Modular architecture**.
  - **Status**: Active Mainline.
  - **Encryption**: **NOT YET IMPLEMENTED**.

---

## 🚀 Features (v8 Modular)
> [!NOTE]
> Features listed below are based on the current modular architecture analysis.


The current mainline version (`v8`) offers a modular architecture:

- **Screenshot Logging**: Configurable intervals with retention policy.
- **Activity Tracking**: Records active window titles and timestamps.
- **Mouse Analytics**: Tracks movement trails and generates heatmaps.
- **Web Dashboard**: Local Flask-based UI to review activity.
- **OCR Integration**: (Experimental) Text extraction from screenshots for search.

## 📂 Project Structure

This repository follows a strict versioning structure:

```
/ (Root)
├── main.py ............... Entry point (v8 Modular)
├── config.py ............. Configuration manager
├── webui.py .............. Web Interface logic
├── database.py ........... SQLite manager
├── requirements.txt ...... Python dependencies
├── SECURITY.md ........... Ethical guidelines
│
└── versions/ ............. ARCHIVED legacy versions
    ├── v0.1-early-beta ... (Old v-1)
    ├── v6.0-main-beta .... (Old v6 Monolithic)
    └── ...
```

## 🛠️ Installation & Usage

### Prerequisites

- Windows 10/11
- Python 3.8+
- [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) (Optional, for OCR features)

### Setup

1. Clone the repository.
2. Install dependencies:

   ```powershell
   pip install -r requirements.txt
   ```

3. Run the application:

   ```powershell
   python main.py
   ```

   *On first run, it will ask for a storage directory.*

### Building from Source

A `build.bat` is included to compile the project into an EXE using PyInstaller (if installed).

```powershell
.\build.bat
```

## 📜 License

Licensed under the Apache 2.0 License. See [LICENSE](LICENSE) for details.
