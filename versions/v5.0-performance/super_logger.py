# super_logger.py (updated)

# -----------------------
# IMPORTS MODULE
# -----------------------
import sys, os, json, time, threading, collections, logging, shutil
from datetime import datetime, timedelta
from PIL import Image, ImageDraw, ImageFont
import mss
from PyQt6 import QtWidgets, QtGui, QtCore
from pynput import keyboard as pkb
from pynput.mouse import Controller
from tkinter import Tk, filedialog
import sqlite3, psutil, win32gui, win32process
import webbrowser
from flask import Flask, jsonify, request, render_template_string
import io, base64
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

# -----------------------
# CONFIG & LOGGING MODULE
# -----------------------
APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
CONFIG_FILE = os.path.join(APP_DIR, "config.json")
LOG_FILE = os.path.join(APP_DIR, "app.log")
ICO_FILE = os.path.join(APP_DIR, "icon.ico")

DEFAULT_CONFIG = {
    "base_folder": "",
    "screenshot_interval": 10,
    "retention_days": 30,
    "timestamp_overlay": True,
    "font_name": "Arial",
    "font_size": 18,
    "tray_icon_path": ICO_FILE if os.path.exists(ICO_FILE) else None,
    "min_free_space_gb": 10,
    "keys_per_screenshot": 20,
    "mouse_trail_length": 15,
    "log_keys": True,
    "log_mouse": True,
    "log_overlay": True,
    "capture_mode": "interval"
}

def save_config(cfg):
    try:
        with open(CONFIG_FILE, "w") as f:
            json.dump(cfg, f, indent=2)
    except Exception as e:
        logging.exception(f"Error saving config: {e}")

def load_or_create_config():
    cfg = DEFAULT_CONFIG.copy()
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r") as f:
                cfg.update(json.load(f))
        except: pass
    if not cfg["base_folder"]:
        root = Tk(); root.withdraw()
        folder = filedialog.askdirectory(title="Select Base Folder")
        root.destroy()
        if not folder: raise Exception("No folder selected")
        cfg["base_folder"] = folder
        save_config(cfg)
    os.makedirs(cfg["base_folder"], exist_ok=True)
    return cfg

cfg = load_or_create_config()

logging.basicConfig(filename=LOG_FILE, level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s")
logging.info("App started")

# -----------------------
# CLEANUP OLD DATA MODULE
# -----------------------
def cleanup_old_data():
    try:
        root = cfg["base_folder"]
        cutoff = datetime.now() - timedelta(days=cfg.get("retention_days", DEFAULT_CONFIG["retention_days"]))
        for name in os.listdir(root):
            day_folder = os.path.join(root, name)
            if not os.path.isdir(day_folder): continue
            try: day_dt = datetime.strptime(name, "%Y-%m-%d")
            except: continue
            if day_dt < cutoff:
                logging.info(f"Deleting old folder {day_folder}")
                try: shutil.rmtree(day_folder)
                except Exception as e: logging.exception(f"Error deleting {day_folder}: {e}")
    except Exception as e:
        logging.exception(f"Error during cleanup_old_data: {e}")
cleanup_old_data()

# -----------------------
# BUFFERS MODULE
# -----------------------
key_buffer = collections.deque(maxlen=5000)
mouse_buffer = collections.deque(maxlen=5000)
last_mouse_pos = None

# -----------------------
# DATABASE INIT MODULE
# -----------------------
def init_event_db():
    db_path = os.path.join(cfg["base_folder"], "events.sqlite")
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS keystrokes (
        id INTEGER PRIMARY KEY,
        timestamp REAL,
        key TEXT
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS mouse (
        id INTEGER PRIMARY KEY,
        timestamp REAL,
        x INTEGER,
        y INTEGER
    )""")
    conn.commit()
    conn.close()
    return db_path

EVENT_DB_PATH = init_event_db()

# -----------------------
# INPUT LISTENERS MODULE
# -----------------------
def on_key_press(key):
    if not cfg.get("log_keys", True): return
    ts = time.time()
    try: k = key.char
    except AttributeError: k = str(key)
    key_buffer.append((ts, k))

def track_mouse():
    global last_mouse_pos
    m = Controller()
    while True:
        if cfg.get("log_mouse", True):
            ts = time.time()
            pos = m.position
            mouse_buffer.append((ts, pos))
            last_mouse_pos = pos
        time.sleep(0.5)

def start_listeners():
    threading.Thread(target=track_mouse, daemon=True).start()
    pkb.Listener(on_press=on_key_press).start()
    logging.info("Input listeners started")

# -----------------------
# HELPERS MODULE
# -----------------------
def free_space_gb(path):
    try: return shutil.disk_usage(path).free/(1024**3)
    except: return 1000.0

def ensure_hour_folder(base, dt):
    folder = os.path.join(base, dt.strftime("%Y-%m-%d"), dt.strftime("%H"))
    os.makedirs(folder, exist_ok=True)
    return folder

def save_path_for_dt(base, dt):
    folder = ensure_hour_folder(base, dt)
    return os.path.join(folder, dt.strftime("%H-%M-%S")+".png")

# -----------------------
# CAPTURE WORKER MODULE
# -----------------------
class CaptureWorker(threading.Thread):
    def __init__(self, cfg, event_db_path=EVENT_DB_PATH, tray_app=None):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.event_db_path = event_db_path
        self.tray_app = tray_app
        self.sct = mss.mss()
        self.interval = cfg.get("screenshot_interval", 10)
        self.base = cfg.get("base_folder")
        self.running = True
        self.paused = False
        self.last_sec = None
        self.prev_mouse_trail = []
        try: self.font = ImageFont.truetype(cfg.get("font_name","Arial"), cfg.get("font_size",18))
        except: self.font = ImageFont.load_default()

    def stop(self): self.running = False
    def toggle_pause(self): self.paused = not self.paused; logging.info(f"Paused={self.paused}")

    def run(self):
        logging.info("CaptureWorker started")
        while self.running:
            now = datetime.now()
            sec = now.second
            if sec % self.interval == 0 and sec != self.last_sec and not self.paused:
                try:
                    if free_space_gb(self.base) < self.cfg.get("min_free_space_gb", 10):
                        self.paused = True
                        logging.warning("Low disk space, pausing capture")
                        if hasattr(self, 'cfg') and hasattr(self, 'tray_app'):
                            self.tray_app.tray.showMessage(
                                "Super Logger Warning",
                                "Low disk space! Capture paused.",
                                QtWidgets.QSystemTrayIcon.MessageIcon.Warning
                            )
                    else:
                        self.capture_and_save(now)
                except Exception as e:
                    logging.exception(e)
                self.last_sec = sec
            else: self.last_sec = None
            time.sleep(0.4)

    def capture_and_save(self, dt):
        try: monitor = self.sct.monitors[1]; sshot = self.sct.grab(monitor)
        except Exception as e: logging.exception(e); return

        img = Image.frombytes("RGB", (sshot.width, sshot.height), sshot.rgb)
        overlay_img = img.convert("RGBA")
        draw = ImageDraw.Draw(overlay_img, "RGBA")
        ts = time.time()

        # Mouse trail
        if self.cfg.get("log_mouse", True):
            mice = list(mouse_buffer)[-self.cfg.get("mouse_trail_length", 15):]
            if self.prev_mouse_trail: mice = [(ts, self.prev_mouse_trail[-1])] + mice
            self.prev_mouse_trail = [pos for _, pos in mice]
            if len(mice) > 1:
                for i in range(len(mice)-1):
                    x1,y1 = mice[i][1]; x2,y2 = mice[i+1][1]
                    opacity = int(50 + 205*(i+1)/len(mice))
                    draw.line([x1,y1,x2,y2], fill=(0,255,0,opacity), width=2)
                for i,(_,pos) in enumerate(mice):
                    x,y = pos; opacity = int(50 + 205*(i+1)/len(mice))
                    draw.ellipse([x-3,y-3,x+3,y+3], fill=(0,255,0,opacity))
            if mice: x,y = mice[-1][1]; draw.line([x-6,y,x+6,y], fill=(255,0,0,255), width=2); draw.line([x,y-6,x,y+6], fill=(255,0,0,255), width=2)

        # Key overlay
        if self.cfg.get("log_keys", True):
            keys = list(key_buffer)[-self.cfg.get("keys_per_screenshot",20):]
            recent_keys = " ".join(k for _,k in keys)
            draw.text((20, overlay_img.height-30), f"Keys: {recent_keys}", font=self.font, fill=(255,255,0,200))

        # Timestamp overlay
        if self.cfg.get("timestamp_overlay", True):
            draw.text((10,10), dt.strftime("%Y-%m-%d %H:%M:%S"), font=self.font, fill=(255,255,255,255))

        # Save screenshot
        raw_path = save_path_for_dt(self.base, dt)
        overlay_img.save(raw_path) if self.cfg.get("log_overlay", True) else img.save(raw_path)

        # Insert events to DB (batch insert)
        conn = sqlite3.connect(self.event_db_path); cur = conn.cursor()
        if self.cfg.get("log_keys", True):
            for t,k in list(key_buffer)[-self.cfg.get("keys_per_screenshot",20):]:
                cur.execute("INSERT INTO keystrokes (timestamp,key) VALUES (?,?)", (t,k))
        if self.cfg.get("log_mouse", True):
            for t, pos in list(mouse_buffer)[-self.cfg.get("mouse_trail_length",15):]:
                x,y = pos; cur.execute("INSERT INTO mouse (timestamp,x,y) VALUES (?,?,?)", (t,x,y))
        conn.commit(); conn.close()

        logging.info(f"Saved screenshot {raw_path} and logged events to DB")

# -----------------------
# ACTIVITY TRACKER MODULE
# -----------------------
class ActivityTracker(threading.Thread):
    def __init__(self, db_path, interval=5):
        super().__init__(daemon=True)
        self.db_path=db_path; self.interval=interval
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.running=True
        self._init_db()
    def _init_db(self):
        conn=sqlite3.connect(self.db_path); cur=conn.cursor()
        cur.execute("""CREATE TABLE IF NOT EXISTS activity (id INTEGER PRIMARY KEY, timestamp TEXT, app TEXT, title TEXT)""")
        conn.commit(); conn.close()
    def _get_active_window(self):
        try:
            hwnd=win32gui.GetForegroundWindow()
            _,pid=win32process.GetWindowThreadProcessId(hwnd)
            process=psutil.Process(pid)
            return process.name(), win32gui.GetWindowText(hwnd)
        except: return None,None
    def run(self):
        while self.running:
            app,title=self._get_active_window()
            if app:
                conn=sqlite3.connect(self.db_path)
                cur=conn.cursor()
                cur.execute("INSERT INTO activity (timestamp,app,title) VALUES (?,?,?)",
                            (datetime.now().isoformat(),app,title))
                conn.commit(); conn.close()
            time.sleep(self.interval)
    def stop(self): self.running=False

# -----------------------
# REPORT GENERATOR MODULE
# -----------------------
class ReportGenerator:
    def __init__(self, activity_db, base_folder, event_db_path=EVENT_DB_PATH):
        self.activity_db = activity_db
        self.event_db_path = event_db_path
        self.base_folder = base_folder

    def generate_key_mouse_summary(self, start=None, end=None):
        conn = sqlite3.connect(self.event_db_path)
        cur = conn.cursor()
        qk = "SELECT COUNT(*) FROM keystrokes"
        qm = "SELECT COUNT(*) FROM mouse"
        params = ()
        if start and end:
            qk += " WHERE timestamp BETWEEN ? AND ?"
            qm += " WHERE timestamp BETWEEN ? AND ?"
            params = (start, end)
        cur.execute(qk, params); keys_count = cur.fetchone()[0]
        cur.execute(qm, params); mouse_count = cur.fetchone()[0]
        conn.close()
        return {"keys": keys_count, "mouse_moves": mouse_count}

    def get_activity_summary(self):
        conn = sqlite3.connect(self.activity_db)
        cur = conn.cursor()
        cur.execute("SELECT app, COUNT(*) FROM activity GROUP BY app")
        rows = cur.fetchall()
        conn.close()
        return rows

    def keystrokes(self, start=None, end=None):
        conn = sqlite3.connect(self.event_db_path)
        cur = conn.cursor()
        q = "SELECT key, COUNT(*) FROM keystrokes"
        params = ()
        if start and end:
            q += " WHERE timestamp BETWEEN ? AND ?"
            params = (start, end)
        q += " GROUP BY key"
        cur.execute(q, params)
        rows = cur.fetchall()
        conn.close()
        return rows

    def mouse_points(self, start=None, end=None):
        conn = sqlite3.connect(self.event_db_path)
        cur = conn.cursor()
        q = "SELECT x,y FROM mouse"
        params = ()
        if start and end:
            q += " WHERE timestamp BETWEEN ? AND ?"
            params = (start, end)
        cur.execute(q, params)
        rows = cur.fetchall()
        conn.close()
        return rows

# -----------------------
# WEB UI MODULE
# -----------------------
def create_webui(cfg, tray_app=None):
    app = Flask(__name__); report_gen=ReportGenerator(os.path.join(cfg["base_folder"],"activity.sqlite"),cfg["base_folder"])
    def update_config(key, value):
        old_val = cfg.get(key); cfg[key] = value; save_config(cfg)
        if tray_app:
            if hasattr(tray_app, "capture_worker"): tray_app.capture_worker.cfg.update(cfg)
            if hasattr(tray_app, "refresh_tray_labels"): tray_app.refresh_tray_labels()
            tray_app.tray.showMessage("Super Logger", f"{key} changed: {old_val} → {value}", QtWidgets.QSystemTrayIcon.MessageIcon.Information)
    @app.route("/")
    def home():
        return render_template_string("""
        <h2>Super Logger Dashboard</h2>
        <ul>
        <li><a href='/config'>View/Edit Config</a></li>
        <li><a href='/report/app'>App Usage Report</a></li>
        <li><a href='/report/keymouse/html'>Key/Mouse Summary</a></li>
        <li><a href='/report/keys'>Keys Heatmap</a></li>
        <li><a href='/report/mouse'>Mouse Heatmap</a></li>
        </ul>
        """)
    
    @app.route("/config", methods=["GET", "POST"])
    def config():
        if request.method == "POST":
            action = request.form.get("action", "save")
            for key in cfg:
                if key in request.form:
                    val_type = type(cfg[key])
                    val_raw = request.form[key]
                    if val_type == bool: val = val_raw.lower() in ("true", "1", "yes")
                    else: val = val_type(val_raw)
                    update_config(key, val)
            return "Saved!" if action=="save" else "Applied!"
        html = "<form method='post'>"
        for k, v in cfg.items(): html += f"{k}: <input name='{k}' value='{v}'><br>"
        html += """<button name="action" value="save">Save for next restart</button><button name="action" value="apply">Apply instantly</button></form>"""
        return render_template_string(html)
    
    @app.route("/report/app")
    def report_app():
        rows = report_gen.get_activity_summary()
        if not rows: return "No activity recorded."
        rows.sort(key=lambda x: x[1], reverse=True)
        
        # Allow user to define top N apps
        try: top_n = int(request.args.get("top_n", 10))
        except: top_n = 10
        top = rows[:top_n]
        others_count = sum(r[1] for r in rows[top_n:])
        if others_count > 0: top.append(("Others", others_count))

        labels = [r[0] for r in top]
        sizes = [r[1] for r in top]

        # approximate time in seconds (replace count with interval * count)
        interval_sec = 5  # assume 5s between activity logs
        times_sec = [s*interval_sec for s in sizes]

        chart_type = request.args.get("type", "pie")
        fig, ax = plt.subplots(figsize=(8, max(4, len(labels)*0.4)))
        if chart_type=="bar":
            ax.barh(labels, times_sec, color="lightgreen")
            ax.set_xlabel("Approx. Time (s)")
            ax.set_title("Top App Usage")
        else:
            ax.pie(times_sec, labels=labels, autopct="%1.1f%%", startangle=90)
            ax.axis("equal")

        buf = io.BytesIO(); plt.savefig(buf, format="png"); buf.seek(0)
        img_base64 = base64.b64encode(buf.read()).decode("utf-8"); plt.close(fig)

        return f"""
        <h3>App Usage Report ({chart_type})</h3>
        <form method='get'>
        <label>Chart Type: </label>
        <select name='type'>
        <option value='pie'>Pie</option>
        <option value='bar'>Bar</option>
        </select>
        <label>Top N Apps: </label>
        <input name='top_n' value='{top_n}' size=2>
        <button type='submit'>Update</button>
        </form>
        <img src='data:image/png;base64,{img_base64}'>
        """
    
    @app.route("/report/keymouse/html")
    def report_keymouse_html():
        data = report_gen.generate_key_mouse_summary()
        labels = list(data.keys()); values = list(data.values())
        fig, ax = plt.subplots()
        ax.bar(labels, values, color="skyblue")
        ax.set_title("Key & Mouse Activity Summary"); ax.set_ylabel("Count")
        buf = io.BytesIO(); plt.savefig(buf, format="png"); buf.seek(0)
        img_b64 = base64.b64encode(buf.read()).decode(); plt.close(fig)
        return f"<h3>Key/Mouse Summary</h3><img src='data:image/png;base64,{img_b64}'>"
    
    @app.route("/report/keys")
    def keys():
        rows = report_gen.keystrokes()
        if not rows: return "No keys yet."
        key_map = {k: c for k, c in rows}
        layout = ["1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm"]
        fig, ax = plt.subplots(figsize=(10,4))
        for row_idx, row in enumerate(layout):
            for col_idx, k in enumerate(row):
                count = key_map.get(k,0)
                ax.text(col_idx, -row_idx, f"{k}\n{count}", ha="center", va="center", bbox=dict(boxstyle="round", facecolor="lightblue"))
        ax.set_xlim(-1,11); ax.set_ylim(-4,1); ax.axis("off")
        buf = io.BytesIO(); plt.savefig(buf, format="png"); buf.seek(0)
        b64 = base64.b64encode(buf.read()).decode(); plt.close(fig)
        return f"<h3>Keystroke Heatmap</h3><img src='data:image/png;base64,{b64}'>"
    
    @app.route("/report/mouse")
    def mouse():
        pts = report_gen.mouse_points()
        if not pts: return "No mouse data."
        xs, ys = zip(*pts)
        fig, ax = plt.subplots()
        ax.scatter(xs, ys, c='red', alpha=0.5, s=15)
        ax.invert_yaxis()
        ax.set_title("Mouse Scatter Heatmap")
        buf = io.BytesIO(); plt.savefig(buf,format="png"); buf.seek(0)
        b64 = base64.b64encode(buf.read()).decode(); plt.close(fig)
        return f"<h3>Mouse Heatmap</h3><img src='data:image/png;base64,{b64}'>"
    
    return app

# -----------------------
# TRAY APP MODULE
# -----------------------
class TrayApp(QtWidgets.QApplication):
    def __init__(self,argv,cfg):
        super().__init__(argv)
        self.cfg=cfg; self.capture_worker=CaptureWorker(cfg); self.capture_worker.start()
        self.tray=QtWidgets.QSystemTrayIcon(); icon_path=cfg.get("tray_icon_path")
        icon=QtGui.QIcon(icon_path) if icon_path and os.path.exists(icon_path) else self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_ComputerIcon)
        self.tray.setIcon(icon); self.tray.setVisible(True)
        menu=QtWidgets.QMenu()
        self.toggle_action=menu.addAction("Pause Capture"); self.toggle_action.triggered.connect(self.toggle_capture)
        self.key_toggle=menu.addAction(f"Keys Logging: {'On' if cfg.get('log_keys',True) else 'Off'}"); self.key_toggle.triggered.connect(self.toggle_keys)
        self.mouse_toggle=menu.addAction(f"Mouse Logging: {'On' if cfg.get('log_mouse',True) else 'Off'}"); self.mouse_toggle.triggered.connect(self.toggle_mouse)
        self.open_webui_action=menu.addAction("Open Web UI"); self.open_webui_action.triggered.connect(self.open_webui)
        self.quit_action=menu.addAction("Exit"); self.quit_action.triggered.connect(self.quit_app)
        self.tray.setContextMenu(menu)
        start_listeners()
        self.activity_tracker = ActivityTracker(os.path.join(self.cfg["base_folder"],"activity.sqlite")); self.activity_tracker.start()

    def toggle_keys(self):
        self.cfg["log_keys"] = not self.cfg.get("log_keys", True); save_config(self.cfg)
        self.key_toggle.setText(f"Keys Logging: {'On' if self.cfg['log_keys'] else 'Off'}")
        self.tray.showMessage("Super Logger", f"Keys Logging {'enabled' if self.cfg['log_keys'] else 'disabled'}", QtWidgets.QSystemTrayIcon.MessageIcon.Information)

    def toggle_mouse(self):
        self.cfg["log_mouse"] = not self.cfg.get("log_mouse", True); save_config(self.cfg)
        self.mouse_toggle.setText(f"Mouse Logging: {'On' if self.cfg['log_mouse'] else 'Off'}")
        self.tray.showMessage("Super Logger", f"Mouse Logging {'enabled' if self.cfg['log_mouse'] else 'disabled'}", QtWidgets.QSystemTrayIcon.MessageIcon.Information)

    def toggle_capture(self):
        self.capture_worker.toggle_pause()
        text = "Resume" if self.capture_worker.paused else "Pause"
        self.toggle_action.setText(f"{text} Capture")
        self.tray.showMessage("Super Logger", f"Capture {text.lower()}d", QtWidgets.QSystemTrayIcon.MessageIcon.Information)

    def open_webui(self):
        def run_server():
            flask_app=create_webui(self.cfg, tray_app=self)
            flask_app.run(port=5000,debug=False,use_reloader=False)
        threading.Thread(target=run_server,daemon=True).start(); webbrowser.open("http://127.0.0.1:5000")

    def refresh_tray_labels(self):
        self.key_toggle.setText(f"Keys Logging: {'On' if self.cfg.get('log_keys', True) else 'Off'}")
        self.mouse_toggle.setText(f"Mouse Logging: {'On' if self.cfg.get('log_mouse', True) else 'Off'}")
        text = "Resume" if self.capture_worker.paused else "Pause"
        self.toggle_action.setText(f"{text} Capture")

    def quit_app(self):
        self.capture_worker.stop(); self.activity_tracker.stop(); QtCore.QCoreApplication.quit()

# -----------------------
# MAIN ENTRY POINT MODULE
# -----------------------
if __name__=="__main__":
    app = TrayApp(sys.argv,cfg)
    sys.exit(app.exec())