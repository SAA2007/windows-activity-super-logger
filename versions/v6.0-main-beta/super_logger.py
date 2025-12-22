# super_logger.py (updated)

# -----------------------
# IMPORTS MODULE
# -----------------------
import sys, os, json, time, threading, collections, logging, shutil
from datetime import datetime, timedelta
from PIL import Image, ImageDraw, ImageFont
import mss, cv2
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
import queue
from collections import Counter
import numpy as np
import matplotlib.patches as patches
from matplotlib.ticker import FuncFormatter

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
# BUFFERS MODULE (replace original)
# -----------------------
keystroke_queue = queue.Queue()           # very cheap put() in key handler
key_buffer = collections.deque(maxlen=5000)   # recent keys shown on overlays
mouse_buffer = collections.deque(maxlen=5000)
last_mouse_pos = None
keystroke_counts = Counter()              # in-memory counts (kept in sync by flusher)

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
# INPUT LISTENERS MODULE (replace original)
# -----------------------
def on_key_press(key):
    """Very small, non-blocking key handler — just enqueue the key."""
    if not cfg.get("log_keys", True):
        return
    try:
        k = key.char
    except AttributeError:
        k = str(key)           # e.g. 'Key.space', 'Key.enter', etc.
    try:
        keystroke_queue.put_nowait(k)
    except queue.Full:
        # rare: drop if queue temporarily full
        pass

def keystroke_flusher(flush_interval=1.0):
    """
    Background thread: drains keystroke_queue regularly, appends to recent buffer,
    updates in-memory counts and DOES batch-insert into keystrokes DB.
    This keeps the key handler light and avoids per-key DB writes.
    """
    while True:
        batch = []
        try:
            while True:
                batch.append(keystroke_queue.get_nowait())
        except queue.Empty:
            pass

        if batch:
            ts = time.time()
            conn = sqlite3.connect(EVENT_DB_PATH)
            cur = conn.cursor()
            to_db = []
            for k in batch:
                # keep last-recent list (used for overlay on screenshots)
                key_buffer.append((ts, k))
                # update in-memory counts (used by heatmap route if you prefer)
                keystroke_counts[k] += 1
                to_db.append((ts, k))
            if to_db:
                try:
                    cur.executemany("INSERT INTO keystrokes (timestamp,key) VALUES (?,?)", to_db)
                    conn.commit()
                except Exception:
                    logging.exception("Error writing keystrokes batch to DB")
            conn.close()
        time.sleep(flush_interval)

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
    # start the background keystroke flusher
    threading.Thread(target=keystroke_flusher, daemon=True).start()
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
        # keystrokes are flushed to DB by background keystroke_flusher thread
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
# REPORT GENERATOR MODULE (fixed)
# -----------------------
from collections import Counter as _Counter  # local alias for clarity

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

    @staticmethod
    def normalize_key(k):
        """Normalize the DB key strings into a consistent display key.
        Handles 'Key.space', 'space', 'Space', 'shift_l', 'Shift', single chars, etc.
        Returns a short readable label like 'A', 'Enter', 'Space', 'Shift', 'F1', etc.
        """
        if k is None:
            return ""
        s = str(k)
        # remove pynput Key. prefix if present
        if s.startswith("Key."):
            s = s[4:]
        s = s.strip()
        s_l = s.lower()

        aliases = {
            "ctrl_l": "Ctrl", "ctrl_r": "Ctrl", "control": "Ctrl",
            "shift_l": "Shift", "shift_r": "Shift", "shif": "Shift",
            "alt_l": "Alt", "alt_r": "Alt", "alt_gr": "Alt",
            "win_l": "Win", "win_r": "Win", "cmd": "Win", "super": "Win",
            "return": "Enter", "enter": "Enter", "esc": "Esc", "escape": "Esc",
            "space": "Space", "tab": "Tab", "caps_lock": "CapsLock", "capslock": "CapsLock",
            "backspace": "Backspace", "delete": "Del", "del": "Del",
            "menu": "Menu", "print_screen": "PrtSc", "pause": "Pause"
        }
        if s_l in aliases:
            return aliases[s_l]

        # function keys like f1, f2 -> F1 etc
        if s_l.startswith("f") and s_l[1:].isdigit():
            return s_l.upper()

        # If single character -> uppercase (letters or digits)
        if len(s) == 1:
            return s.upper()

        # For bracket and punctuation keys keep original uppercase-ish form
        return s.upper()

    def keystrokes(self, start=None, end=None):
        """Return list of (normalized_key, count) aggregated across DB variants."""
        conn = sqlite3.connect(self.event_db_path)
        cur = conn.cursor()
        q = "SELECT key, COUNT(*) FROM keystrokes"
        params = ()
        if start and end:
            q += " WHERE timestamp BETWEEN ? AND ?"
            params = (start, end)
        q += " GROUP BY key"
        cur.execute(q, params)
        raw_rows = cur.fetchall()
        conn.close()

        # Normalize DB keys and re-aggregate counts into a Counter
        agg = _Counter()
        for raw_key, cnt in raw_rows:
            nk = self.normalize_key(raw_key)
            agg[nk] += cnt

        # Return sorted list (high -> low)
        return sorted(agg.items(), key=lambda x: (-x[1], x[0]))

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
        
        try: top_n = int(request.args.get("top_n", 10))
        except: top_n = 10
        top = rows[:top_n]
        others_count = sum(r[1] for r in rows[top_n:])
        if others_count > 0: top.append(("Others", others_count))

        labels = [r[0] for r in top]
        sizes = [r[1] for r in top]
        interval_sec = 5
        times_sec = [s*interval_sec for s in sizes]

        chart_type = request.args.get("type", "bar")
        fig, ax = plt.subplots(figsize=(12, max(6, len(labels)*0.8)))  # dynamic height

        if chart_type=="bar":
            ax.barh(labels, times_sec, color="lightgreen")
            ax.set_xlabel("Approx. Time (s)")
            ax.set_title("Top App Usage")
            plt.tight_layout()
        else:
            ax.pie(times_sec, labels=labels, autopct="%1.1f%%", startangle=90)
            ax.axis("equal")

        buf = io.BytesIO()
        plt.savefig(buf, format="png"); buf.seek(0)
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
        <button type='submit'>Update</button></form>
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
        if not rows:
            return "No keys yet."

        # rows is list of (key_label, count) after normalization
        key_map = dict(rows)

        # Full keyboard layout (display names)
        keyboard_rows = [
            ["Esc","F1","F2","F3","F4","F5","F6","F7","F8","F9","F10","F11","F12"],
            ["`","1","2","3","4","5","6","7","8","9","0","-","=","Backspace"],
            ["Tab","Q","W","E","R","T","Y","U","I","O","P","[","]","\\"],
            ["CapsLock","A","S","D","F","G","H","J","K","L",";","'","Enter"],
            ["Shift","Z","X","C","V","B","N","M",",",".","/","Shift"],
            ["Ctrl","Win","Alt","Space","Alt","Win","Menu","Ctrl"]
        ]

        widths = {
            "Backspace": 2.0, "Tab": 1.5, "CapsLock": 1.7, "Enter": 2.0,
            "Shift": 2.5, "Space": 6.0, "Ctrl": 1.2, "Win":1.2, "Alt":1.2, "Menu":1.2
        }

        def get_count_for_key(display_key):
            # Normalize using the same normalizer so display_key and DB keys align
            nk = ReportGenerator.normalize_key(display_key)
            return key_map.get(nk, 0)

        max_count = max(key_map.values()) if key_map else 1
        cmap = plt.get_cmap('Reds')

        # compute layout width
        row_widths = []
        for row in keyboard_rows:
            total = sum(widths.get(k, 1.0) for k in row) + (len(row)-1)*0.1
            row_widths.append(total)
        total_width = max(row_widths) + 0.5

        fig_h = len(keyboard_rows) * 0.95
        fig, ax = plt.subplots(figsize=(max(12, total_width/1.5), fig_h))

        for row_idx, row in enumerate(keyboard_rows):
            x = 0.2
            for key in row:
                w = widths.get(key, 1.0)
                count = get_count_for_key(key)
                norm = (count / max_count) if max_count > 0 else 0.0
                # color = light gray for zero, otherwise use cmap
                face = (0.9,0.9,0.9) if count == 0 else cmap(min(1.0, norm))
                rect = patches.Rectangle((x, -row_idx), w, 0.8, facecolor=face, edgecolor='black')
                ax.add_patch(rect)
                ax.text(x + w/2, -row_idx + 0.4, f"{key}\n{count}", ha='center', va='center', fontsize=8)
                x += w + 0.1

        ax.set_xlim(0, total_width)
        ax.set_ylim(-len(keyboard_rows)-0.2, 1)
        ax.axis("off")
        ax.set_title("Keystroke Heatmap (Counts)", fontsize=14)

        buf = io.BytesIO(); plt.savefig(buf, format="png", bbox_inches="tight"); buf.seek(0)
        b64 = base64.b64encode(buf.read()).decode(); plt.close(fig)
        return f"<h3>Keystroke Heatmap</h3><img src='data:image/png;base64,{b64}'>"


    @app.route("/report/mouse")
    def mouse():
        pts = report_gen.mouse_points()
        if not pts:
            return "No mouse data."

        # unpack points
        xs, ys = zip(*pts)
        xs = np.array(xs, dtype=float)
        ys = np.array(ys, dtype=float)

        # get monitor dimensions safely
        try:
            mon = mss.mss().monitors[1]  # primary monitor
            screen_w = mon.get('width', xs.max() if xs.size else 1)
            screen_h = mon.get('height', ys.max() if ys.size else 1)
        except Exception:
            screen_w = xs.max() if xs.size else 1
            screen_h = ys.max() if ys.size else 1

        # 2D histogram over screen pixels
        nx, ny = 60, 40  # bins
        counts, xedges, yedges = np.histogram2d(xs, ys, bins=(nx, ny),
                                                range=[[0, screen_w], [0, screen_h]])
        total = counts.sum() or 1
        percentages = (counts / total) * 100.0

        # plot with correct coordinates
        X, Y = np.meshgrid(xedges, yedges)
        fig, ax = plt.subplots(figsize=(12, 6))
        pcm = ax.pcolormesh(X, Y, percentages.T, cmap='Reds', vmin=0, vmax=percentages.max())
        ax.invert_yaxis()  # match screen coords
        ax.set_xlim(0, screen_w)
        ax.set_ylim(0, screen_h)
        ax.set_title("Mouse Heatmap (% of activity)")

        # colorbar as percentage
        cbar = fig.colorbar(pcm, ax=ax)
        cbar.ax.yaxis.set_major_formatter(FuncFormatter(lambda val, pos: f"{val:.2f}%"))
        cbar.set_label("Percent of total points")

        # render to base64
        buf = io.BytesIO()
        plt.savefig(buf, format="png", bbox_inches="tight")
        buf.seek(0)
        b64 = base64.b64encode(buf.read()).decode()
        plt.close(fig)

        return f"<h3>Mouse Heatmap</h3><img src='data:image/png;base64,{b64}'>"

    return app

# -----------------------
# ViewerWindow
# -----------------------
class ViewerWindow(QtWidgets.QMainWindow):
    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.base = cfg.get("base_folder")
        self.setWindowTitle("Screenshot Replay")
        self.setGeometry(200, 100, 1000, 600)

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        layout = QtWidgets.QVBoxLayout(central)

        ctrl_layout = QtWidgets.QHBoxLayout()
        self.start_date_edit = QtWidgets.QDateEdit(QtCore.QDate.currentDate()); self.start_date_edit.setCalendarPopup(True)
        self.start_time_edit = QtWidgets.QTimeEdit(QtCore.QTime.currentTime())
        self.end_date_edit = QtWidgets.QDateEdit(QtCore.QDate.currentDate()); self.end_date_edit.setCalendarPopup(True)
        self.end_time_edit = QtWidgets.QTimeEdit(QtCore.QTime.currentTime())
        self.load_btn = QtWidgets.QPushButton("Load Range"); self.load_btn.clicked.connect(self.load_images_from_picker)
        ctrl_layout.addWidget(QtWidgets.QLabel("Start:"))
        ctrl_layout.addWidget(self.start_date_edit)
        ctrl_layout.addWidget(self.start_time_edit)
        ctrl_layout.addWidget(QtWidgets.QLabel("End:"))
        ctrl_layout.addWidget(self.end_date_edit)
        ctrl_layout.addWidget(self.end_time_edit)
        ctrl_layout.addWidget(self.load_btn)

        self.speed_spin = QtWidgets.QSpinBox(); self.speed_spin.setRange(1, 60); self.speed_spin.setValue(10)
        ctrl_layout.addWidget(QtWidgets.QLabel("fps:"))
        ctrl_layout.addWidget(self.speed_spin)
        self.loop_checkbox = QtWidgets.QCheckBox("Loop playback"); self.loop_checkbox.setChecked(False)
        ctrl_layout.addWidget(self.loop_checkbox)
        layout.addLayout(ctrl_layout)

        self.image_label = QtWidgets.QLabel("No images loaded"); self.image_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.image_label,1)

        nav_layout = QtWidgets.QHBoxLayout()
        self.prev_btn = QtWidgets.QPushButton("⏮ Prev"); self.prev_btn.clicked.connect(self.prev_frame)
        self.play_btn = QtWidgets.QPushButton("▶ Play"); self.play_btn.clicked.connect(self.toggle_play)
        self.next_btn = QtWidgets.QPushButton("Next ⏭"); self.next_btn.clicked.connect(self.next_frame)
        self.export_btn = QtWidgets.QPushButton("Export MP4"); self.export_btn.clicked.connect(self.export_mp4)
        nav_layout.addWidget(self.prev_btn); nav_layout.addWidget(self.play_btn)
        nav_layout.addWidget(self.next_btn); nav_layout.addWidget(self.export_btn)
        layout.addLayout(nav_layout)

        self.images=[]; self.index=0; self.is_playing=False
        self.timer=QtCore.QTimer(); self.timer.timeout.connect(self._tick)

    def closeEvent(self, event: QtGui.QCloseEvent):
        event.ignore(); self.hide()

    def load_images_from_picker(self):
        start_dt = datetime.strptime(self.start_date_edit.date().toString("yyyy-MM-dd") + " " + self.start_time_edit.time().toString("HH-mm-ss").replace("-",":"), "%Y-%m-%d %H:%M:%S")
        end_dt = datetime.strptime(self.end_date_edit.date().toString("yyyy-MM-dd") + " " + self.end_time_edit.time().toString("HH-mm-ss").replace("-",":"), "%Y-%m-%d %H:%M:%S")
        if end_dt <= start_dt:
            QtWidgets.QMessageBox.warning(self,"Invalid Range","End datetime must be after start datetime"); return

        matched=[]
        for day_folder_name in sorted(os.listdir(self.base)):
            day_folder = os.path.join(self.base, day_folder_name)
            if not os.path.isdir(day_folder): continue
            for hour in sorted(os.listdir(day_folder)):
                hour_folder = os.path.join(day_folder,hour)
                if not os.path.isdir(hour_folder): continue
                for fname in sorted(os.listdir(hour_folder)):
                    if not fname.lower().endswith(".png"): continue
                    fpath = os.path.join(hour_folder,fname)
                    try: ts = datetime.strptime(day_folder_name + " " + fname.replace(".png","").replace("-",""), "%Y-%m-%d %H%M%S")
                    except: continue
                    if start_dt <= ts <= end_dt: matched.append(fpath)

        if not matched:
            QtWidgets.QMessageBox.information(self,"No images","No images found in selected range."); return
        self.images=matched; self.index=0; self.show_image(0)
        QtWidgets.QMessageBox.information(self,"Loaded",f"Loaded {len(self.images)} images")

    def show_image(self, idx):
        if not self.images: return
        path=self.images[idx]
        pix=QtGui.QPixmap(path)
        scaled=pix.scaled(self.image_label.size(),QtCore.Qt.AspectRatioMode.KeepAspectRatio,QtCore.Qt.TransformationMode.SmoothTransformation)
        self.image_label.setPixmap(scaled)
        self.setWindowTitle(f"Screenshot Replay - {os.path.basename(path)}")

    def toggle_play(self):
        if not self.images: return
        if self.is_playing: self.timer.stop(); self.play_btn.setText("▶ Play"); self.is_playing=False
        else: self.timer.start(int(1000/max(1,self.speed_spin.value()))); self.play_btn.setText("⏸ Pause"); self.is_playing=True

    def _tick(self):
        if not self.images: self.timer.stop(); return
        if self.index < len(self.images)-1: self.index+=1; self.show_image(self.index)
        else:
            if self.loop_checkbox.isChecked(): self.index=0; self.show_image(self.index)
            else: self.timer.stop(); self.play_btn.setText("▶ Play"); self.is_playing=False

    def next_frame(self): self.index=min(self.index+1,len(self.images)-1); self.show_image(self.index)
    def prev_frame(self): self.index=max(self.index-1,0); self.show_image(self.index)

    def export_images_to_mp4(self, images, output_path, fps=10):
        if not images: return
        first_img=cv2.imread(images[0]); h,w,_=first_img.shape
        out=cv2.VideoWriter(output_path, cv2.VideoWriter_fourcc(*'mp4v'), fps,(w,h))
        for img_path in images:
            frame=cv2.imread(img_path)
            if frame.shape[1]!=w or frame.shape[0]!=h: frame=cv2.resize(frame,(w,h))
            out.write(frame)
        out.release()

    def export_mp4(self):
        if not self.images: QtWidgets.QMessageBox.warning(self,"No images","Load some images first!"); return
        path,_ = QtWidgets.QFileDialog.getSaveFileName(self,"Save Video","","MP4 Files (*.mp4)")
        if path: self.export_images_to_mp4(self.images,path,fps=self.speed_spin.value()); QtWidgets.QMessageBox.information(self,"Done",f"Video saved to {path}")

# -----------------------
# TRAY APP MODULE
# -----------------------
class TrayApp(QtWidgets.QApplication):
    def __init__(self,argv,cfg):
        super().__init__(argv)
        self.cfg = cfg
        # pass tray_app and explicit event DB path so worker can show tray messages on errors
        self.capture_worker = CaptureWorker(cfg, event_db_path=EVENT_DB_PATH, tray_app=self)
        self.capture_worker.start()
        self.tray=QtWidgets.QSystemTrayIcon(); icon_path=cfg.get("tray_icon_path")
        icon=QtGui.QIcon(icon_path) if icon_path and os.path.exists(icon_path) else self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_ComputerIcon)
        self.tray.setIcon(icon); self.tray.setVisible(True)
        menu=QtWidgets.QMenu()
        self.toggle_action=menu.addAction("Pause Capture"); self.toggle_action.triggered.connect(self.toggle_capture)
        self.key_toggle=menu.addAction(f"Keys Logging: {'On' if cfg.get('log_keys',True) else 'Off'}"); self.key_toggle.triggered.connect(self.toggle_keys)
        self.mouse_toggle=menu.addAction(f"Mouse Logging: {'On' if cfg.get('log_mouse',True) else 'Off'}"); self.mouse_toggle.triggered.connect(self.toggle_mouse)
        self.open_webui_action=menu.addAction("Open Web UI"); self.open_webui_action.triggered.connect(self.open_webui)
        self.open_viewer_action = menu.addAction("Open Viewer"); self.open_viewer_action.triggered.connect(self.open_viewer)
        self.quit_action=menu.addAction("Exit"); self.quit_action.triggered.connect(self.quit_app)
        self.tray.setContextMenu(menu)
        start_listeners()
        self.activity_tracker = ActivityTracker(os.path.join(self.cfg["base_folder"],"activity.sqlite")); self.activity_tracker.start()

        self.viewer_window = None
        self._register_global_hotkeys()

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
        text = "Pause" if self.capture_worker.paused else "Resume"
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
        text = "Pause" if self.capture_worker.paused else "Resume"
        self.toggle_action.setText(f"{text} Capture")

    def open_viewer(self):
        if self.viewer_window is None: self.viewer_window=ViewerWindow(self.cfg)
        self.viewer_window.show(); self.viewer_window.raise_(); self.viewer_window.activateWindow()

    # -----------------------
    # HOTKEYS
    # -----------------------
    def _qt_run(self, fn, *a, **kw):
        QtCore.QTimer.singleShot(0, lambda: fn(*a, **kw))

    def _resolve_action(self, action):
        """Match action name to a method/callback."""
        if callable(action):
            return action
        if isinstance(action, str) and hasattr(self, action):
            return getattr(self, action)
        viewer_aliases = {
            "toggle_capture": lambda: self.toggle_capture(),
            "open_viewer": lambda: self.open_viewer(),
            "export_viewer_mp4": lambda: self.export_viewer_mp4(),
            "open_today_folder": lambda: self.open_today_folder(),
            "open_webui": lambda: self.open_webui(),
            "quit_app": lambda: self.quit_app(),
        }
        return viewer_aliases.get(action)

    def _register_global_hotkeys(self):
        """
        Register global hotkeys. Primary backend: pynput.GlobalHotKeys.
        Fallback: 'keyboard' package (if installed). Logs heavily for debugging.
        """
        hotkey_map = {
            "ctrl+alt+s": "toggle_capture",
            "ctrl+alt+v": "open_viewer",
            "ctrl+alt+e": "export_viewer_mp4",
            "ctrl+alt+o": "open_today_folder",
            "ctrl+alt+w": "open_webui",
            "ctrl+alt+q": "quit_app",
        }

        mapping = {}
        for hk, act in hotkey_map.items():
            cb = self._resolve_action(act)
            if not cb:
                logging.warning("Hotkey '%s' maps to unknown action '%s' (skipped)", hk, act)
                continue

            # capture hk & cb in default args to avoid late-binding issues
            def make_handler(cb, hk):
                def handler():
                    logging.info("Hotkey activated: %s", hk)
                    try:
                        # run in Qt thread (safe for UI). If cb internally spawns threads it's ok.
                        self._qt_run(cb)
                    except Exception as e:
                        logging.exception("Error in hotkey handler for %s: %s", hk, e)
                return handler

            mapping[hk] = make_handler(cb, hk)

        # Try primary backend: pynput GlobalHotKeys
        try:
            from pynput.keyboard import GlobalHotKeys as GHK
            # GHK expects mapping: '<ctrl>+<alt>+s' -> callable
            self._hotkeys = GHK(mapping)
            self._hotkeys.start()
            self._hotkey_backend = "pynput"
            logging.info("Hotkeys backend running: %s", self._hotkey_backend)
            logging.info("Global hotkeys registered with pynput: %s", ", ".join(mapping.keys()))
            return
        except Exception as e:
            logging.exception("pynput GlobalHotKeys failed to start: %s", e)

        # Fallback: try `keyboard` package (common on Windows). Strings like '<ctrl>+<alt>+s' -> 'ctrl+alt+s'
        try:
            import keyboard as kb
            for hk, handler in mapping.items():
                kb_string = hk.replace("<ctrl_l>", "ctrl").replace("<alt_l>", "alt").replace("<", "").replace(">", "")
                kb_string = kb_string.lower()
                try:
                    kb.add_hotkey(kb_string, handler)
                    logging.info("Registered fallback hotkey (keyboard): %s", kb_string)
                except Exception:
                    logging.exception("Failed to register fallback hotkey: %s", kb_string)
            self._hotkey_backend = "keyboard"
            logging.info("Global hotkeys registered with 'keyboard' fallback.")
            return
        except Exception as e:
            logging.exception("Fallback hotkey registration (keyboard package) failed: %s", e)

        # If we reached here, hotkeys did not register
        try:
            self.tray.showMessage("Super Logger", "Hotkey registration failed. See app.log for details.",
                                  QtWidgets.QSystemTrayIcon.MessageIcon.Warning)
        except Exception:
            pass
        logging.error("No global hotkeys available. Consider: run as Administrator, install 'keyboard' (pip), or try different combos.")

    # -----------------------
    # EXTRA SHORTCUT ACTIONS
    # -----------------------
    def export_viewer_mp4(self):
        if not self.viewer_window:
            self.open_viewer()
        QtCore.QTimer.singleShot(200, lambda: self.viewer_window and self.viewer_window.export_mp4())

    def open_today_folder(self):
        today = datetime.now().strftime("%Y-%m-%d")
        path = os.path.join(self.cfg["base_folder"], today)
        if os.path.exists(path):
            os.startfile(path)
        else:
            self.tray.showMessage("Logger", "No folder for today", QtWidgets.QSystemTrayIcon.MessageIcon.Information)

    def quit_app(self):
        # try to stop hotkeys cleanly
        try:
            if getattr(self, "_hotkey_backend", None) == "pynput" and hasattr(self, "_hotkeys"):
                try:
                    self._hotkeys.stop()
                except Exception:
                    pass
        except Exception:
            pass

        try:
            if getattr(self, "_hotkey_backend", None) == "keyboard":
                import keyboard as kb
                try:
                    kb.clear_all_hotkeys()
                except Exception:
                    pass
        except Exception:
            pass

        # stop background workers then quit
        try:
            self.capture_worker.stop()
        except Exception:
            pass
        try:
            self.activity_tracker.stop()
        except Exception:
            pass
        QtCore.QCoreApplication.quit()

# -----------------------
# MAIN ENTRY POINT MODULE
# -----------------------
if __name__=="__main__":
    app = TrayApp(sys.argv,cfg)
    sys.exit(app.exec())