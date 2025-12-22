# Super Logger

**Disclaimer:** This tool is intended **strictly for personal, recreational use**. It is designed to help you track your daily computer activity to improve productivity. **Do not use it to spy on anyone**. By using this program, you assume full responsibility.

---

## ⚡ Overview

Super Logger is a lightweight Windows activity tracker that records:

- Keyboard strokes (local, self-use only)
- Mouse movement and trails
- Active application usage
- Periodic screenshots with overlays

It includes a **system tray interface** and a **local web dashboard** for viewing reports.

---

## 🛠 Features

- Configurable screenshot intervals and retention days
- Key/mouse logging with optional overlays
- Activity tracking (active app/window)
- Reports: keystrokes, mouse scatter heatmaps, app usage
- Local Flask Web UI
- Pause/resume capture from tray icon

---

## 🚨 Important Notes

- **DO NOT place the EXE in folders with special characters in the path.** Seriously… don’t. 😅  
- Make sure you have **enough free disk space** (default 10GB min).  
- Works on **Windows only**.  

---

## 💻 Installation

1. Copy `SuperLogger.exe` to a folder with a **simple path** (no weird symbols).  
2. Run it once to **select a base folder** for logs/screenshots.  
3. The tray icon will appear—use it to pause/resume capture or open the Web UI.

---

## ⏱ Run on Startup (Task Scheduler)

To automatically start Super Logger at login:

1. Open **Task Scheduler** → `Create Task`.
2. Name it: `Super Logger`.
3. **Security options:** Run with **highest privileges**.
4. Trigger → `At log on` for your user account.
5. Action → `Start a program` → browse to `SuperLogger.exe`.
6. Conditions → uncheck `Start the task only if the computer is on AC power` (optional).  
7. Save → log out and log back in to confirm it launches.

---

## ⚙ Configuration

- Config file: `config.json` in the EXE folder
- Screenshot interval, retention days, keys/mouse logging toggle, font settings, etc.
- Changes can be applied via **Tray Icon → Open Web UI → Config**.

---

## 📝 Notes

- Logs are **stored locally** in your selected base folder.  
- Screenshots and events may use CPU/memory, but it’s lightweight.  
- **Stop the app properly** via tray icon to avoid corrupting the DB.  

---

## 🧠 Usage Tips

- Check your daily app usage and keystrokes to **reflect on habits**.  
- Pause capture if doing sensitive tasks unrelated to self-tracking.  
- Periodically clean old data (automatic via retention_days in config).

---

Enjoy tracking yourself—safely and responsibly! 😉
