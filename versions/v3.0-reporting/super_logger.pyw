# super_logger.py

# -----------------------
# IMPORTS FOR MAIN FUNCTIONALITY
# -----------------------
import sys, os, json, time, threading, collections, logging
from datetime import datetime, timedelta
from PIL import Image, ImageDraw, ImageFont
import mss, cv2
from PyQt6 import QtWidgets, QtGui, QtCore
import keyboard as kb
from pynput import keyboard as pkb
from pynput.mouse import Controller
from tkinter import Tk, filedialog
import shutil

# -----------------------
# EXTRA IMPORTS FOR ACTIVITY + REPORTS + WEBUI
# -----------------------
import sqlite3
import psutil
import win32gui, win32process
import matplotlib.pyplot as plt
from collections import Counter
from flask import Flask, jsonify, request, send_file, render_template_string
import webbrowser


# -----------------------
# CONFIG & LOGGING
# -----------------------
APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
CONFIG_FILE = os.path.join(APP_DIR, "config.json")
LOG_FILE = os.path.join(APP_DIR, "app.log")
ICO_FILE = os.path.join(APP_DIR, "icon.ico")

DEFAULT_CONFIG = {
    "base_folder": "",
    "screenshot_interval": 10,
    "retention_days": 30,  # <-- now used for cleanup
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
    "save_mouse_json": True
}

def load_or_create_config():
    cfg = DEFAULT_CONFIG.copy()
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE,"r") as f: cfg.update(json.load(f))
        except: pass
    if not cfg["base_folder"]:
        root=Tk(); root.withdraw()
        folder=filedialog.askdirectory(title="Select Base Folder")
        root.destroy()
        if not folder: raise Exception("No folder selected")
        cfg["base_folder"]=folder
        try: json.dump(cfg, open(CONFIG_FILE,"w"), indent=2)
        except: pass
    os.makedirs(cfg["base_folder"], exist_ok=True)
    return cfg

cfg = load_or_create_config()

# -----------------------
# CLEANUP OLD DATA
# -----------------------
def cleanup_old_data():
    try:
        root = cfg["base_folder"]
        cutoff = datetime.now() - timedelta(days=cfg.get("retention_days", DEFAULT_CONFIG["retention_days"]))
        for name in os.listdir(root):
            day_folder = os.path.join(root, name)
            if not os.path.isdir(day_folder): continue
            try:
                day_dt = datetime.strptime(name, "%Y-%m-%d")
            except: continue
            if day_dt < cutoff:
                logging.info(f"Deleting old folder {day_folder}")
                try:
                    shutil.rmtree(day_folder)
                except Exception as e:
                    logging.exception(f"Error deleting {day_folder}: {e}")
    except Exception as e:
        logging.exception(f"Error during cleanup_old_data: {e}")

cleanup_old_data()  # <-- runs at startup

logging.basicConfig(filename=LOG_FILE, level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s")
logging.info("App started")

# -----------------------
# BUFFERS
# -----------------------
key_buffer = collections.deque(maxlen=5000)
mouse_buffer = collections.deque(maxlen=5000)
last_mouse_pos = None

# -----------------------
# INPUT LISTENERS
# -----------------------
def on_key_press(key):
    if not cfg.get("log_keys", True): return
    ts = time.time()
    try: k = key.char
    except AttributeError: k=str(key)
    key_buffer.append((ts,k))

def track_mouse():
    global last_mouse_pos
    m = Controller()
    while True:
        if cfg.get("log_mouse", True):
            ts = time.time()
            pos = m.position
            mouse_buffer.append((ts,pos))
            last_mouse_pos = pos
        time.sleep(0.05)

def start_listeners():
    threading.Thread(target=track_mouse, daemon=True).start()
    pkb.Listener(on_press=on_key_press).start()
    logging.info("Input listeners started")

# -----------------------
# HELPERS
# -----------------------
def free_space_gb(path):
    try:
        return shutil.disk_usage(path).free/(1024**3)
    except:
        return 1000.0

def ensure_hour_folder(base, dt):
    folder=os.path.join(base, dt.strftime("%Y-%m-%d"), dt.strftime("%H"))
    os.makedirs(folder, exist_ok=True)
    return folder

def save_path_for_dt(base, dt):
    folder = ensure_hour_folder(base, dt)
    return os.path.join(folder, dt.strftime("%H-%M-%S")+".png")

# -----------------------
# CAPTURE WORKER
# -----------------------
class CaptureWorker(threading.Thread):
    def __init__(self, cfg):
        super().__init__(daemon=True)
        self.cfg=cfg; self.sct=mss.mss(); self.interval=cfg.get("screenshot_interval",10)
        self.base=cfg.get("base_folder"); self.running=True; self.paused=False
        self.last_sec=None; self.font=None
        try: self.font = ImageFont.truetype(cfg.get("font_name","Arial"), cfg.get("font_size",18))
        except: self.font = ImageFont.load_default()
        self.prev_mouse_trail=[]

    def stop(self): self.running=False
    def toggle_pause(self): self.paused=not self.paused; logging.info(f"Paused={self.paused}")

    def run(self):
        logging.info("CaptureWorker started")
        while self.running:
            now=datetime.now(); sec=now.second
            if sec%self.interval==0 and sec!=self.last_sec and not self.paused:
                try:
                    if free_space_gb(self.base)<self.cfg.get("min_free_space_gb",10):
                        self.paused=True; logging.warning("Low disk space, pausing capture")
                    else: self.capture_and_save(now)
                except Exception as e: logging.exception(e)
                self.last_sec=sec
            else: self.last_sec=None
            time.sleep(0.4)

    def capture_and_save(self, dt):
        try:
            monitor = self.sct.monitors[1]
            sshot = self.sct.grab(monitor)
        except Exception as e:
            logging.exception(e)
            return

        img = Image.frombytes("RGB", (sshot.width, sshot.height), sshot.rgb)
        overlay_img = img.convert("RGBA")
        draw = ImageDraw.Draw(overlay_img, "RGBA")
        ts = time.time()

        # --- Mouse Trail ---
        mice = list(mouse_buffer)[-self.cfg.get("mouse_trail_length", 15):]
        if self.prev_mouse_trail:
            mice = [(ts, self.prev_mouse_trail[-1])] + mice
        self.prev_mouse_trail = [pos for _, pos in mice]

        if len(mice) > 1:
            for i in range(len(mice) - 1):
                x1, y1 = mice[i][1]
                x2, y2 = mice[i + 1][1]
                opacity = int(50 + 205 * (i + 1) / len(mice))
                draw.line([x1, y1, x2, y2], fill=(0, 255, 0, opacity), width=2)
            for i, (_, pos) in enumerate(mice):
                x, y = pos
                opacity = int(50 + 205 * (i + 1) / len(mice))
                draw.ellipse([x - 3, y - 3, x + 3, y + 3], fill=(0, 255, 0, opacity))
        if mice:
            x, y = mice[-1][1]
            draw.line([x - 6, y, x + 6, y], fill=(255, 0, 0, 255), width=2)
            draw.line([x, y - 6, x, y + 6], fill=(255, 0, 0, 255), width=2)

        # --- Keys ---
        if self.cfg.get("log_keys", True):
            keys = list(key_buffer)[-self.cfg.get("keys_per_screenshot", 20):]
            recent_keys = " ".join(k for _, k in keys)
            draw.text(
                (20, overlay_img.height - 30),
                f"Keys: {recent_keys}",
                font=self.font,
                fill=(255, 255, 0, 200),
            )

        # --- Timestamp ---
        if self.cfg.get("timestamp_overlay", True):
            draw.text(
                (10, 10),
                dt.strftime("%Y-%m-%d %H:%M:%S"),
                font=self.font,
                fill=(255, 255, 255, 255),
            )

        # --- Save ---
        raw_path = save_path_for_dt(self.base, dt)

        # if overlay enabled → save overlay on raw_path, else save raw image
        if self.cfg.get("log_overlay", True):
            overlay_img.save(raw_path)
        else:
            img.save(raw_path)

        meta_path = raw_path.replace(".png", ".json")
        events = {
            "screenshot_file": os.path.basename(raw_path),
            "keys": [{"t_rel": t - ts, "key": k} for t, k in key_buffer] if self.cfg.get("log_keys", True) else [],
            "mouse": [{"t_rel": t - ts, "pos": p} for t, p in mouse_buffer] if self.cfg.get("log_mouse", True) and self.cfg.get("save_mouse_json", True) else [],
        }
        with open(meta_path, "w") as f:
            json.dump(events, f, indent=2)

        logging.info(f"Saved {raw_path} + {meta_path}")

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
# TrayApp
# -----------------------
class TrayApp(QtWidgets.QApplication):
    def __init__(self, argv, cfg):
        super().__init__(argv)
        self.cfg = cfg
        self.capture_worker = CaptureWorker(cfg)
        self.capture_worker.start()

        self.tray = QtWidgets.QSystemTrayIcon()
        icon_path = cfg.get("tray_icon_path")
        icon = QtGui.QIcon(icon_path) if icon_path and os.path.exists(icon_path) else self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_ComputerIcon)
        self.tray.setIcon(icon)
        self.tray.setVisible(True)

        menu = QtWidgets.QMenu()
        self.toggle_action = menu.addAction("Pause Capture"); self.toggle_action.triggered.connect(self.toggle_capture)
        self.key_toggle = menu.addAction(f"Keys Logging: {'On' if cfg.get('log_keys',True) else 'Off'}"); self.key_toggle.triggered.connect(self.toggle_keys)
        self.mouse_toggle = menu.addAction(f"Mouse Logging: {'On' if cfg.get('log_mouse',True) else 'Off'}"); self.mouse_toggle.triggered.connect(self.toggle_mouse)
        self.mouse_json_toggle = menu.addAction(f"Save Mouse to JSON: {'On' if cfg.get('save_mouse_json',True) else 'Off'}"); self.mouse_json_toggle.triggered.connect(self.toggle_mouse_json)
        self.open_viewer_action = menu.addAction("Open Viewer"); self.open_viewer_action.triggered.connect(self.open_viewer)
        self.webui_action = menu.addAction("Open Web UI")
        self.webui_action.triggered.connect(self.open_webui)
        self.quit_action = menu.addAction("Exit"); self.quit_action.triggered.connect(self.quit_app)
        self.tray.setContextMenu(menu)

        start_listeners()
        self.viewer_window=None

        self.activity_tracker = ActivityTracker(os.path.join(self.cfg["base_folder"], "activity.sqlite"))
        self.activity_tracker.start()


    def toggle_capture(self): self.capture_worker.toggle_pause(); text="Resume" if self.capture_worker.paused else "Pause"; self.toggle_action.setText(f"{text} Capture"); self.tray.showMessage("Logger", text, QtWidgets.QSystemTrayIcon.MessageIcon.Information)
    def toggle_keys(self): self.cfg["log_keys"]=not self.cfg.get("log_keys",True); self.key_toggle.setText(f"Keys Logging: {'On' if self.cfg['log_keys'] else 'Off'}")
    def toggle_mouse(self): self.cfg["log_mouse"]=not self.cfg.get("log_mouse",True); self.mouse_toggle.setText(f"Mouse Logging: {'On' if self.cfg['log_mouse'] else 'Off'}")
    def toggle_mouse_json(self): self.cfg["save_mouse_json"]=not self.cfg.get("save_mouse_json",True); self.mouse_json_toggle.setText(f"Save Mouse to JSON: {'On' if self.cfg['save_mouse_json'] else 'Off'}")
    def open_viewer(self):
        if self.viewer_window is None: self.viewer_window=ViewerWindow(self.cfg)
        self.viewer_window.show(); self.viewer_window.raise_(); self.viewer_window.activateWindow()
    def open_webui(self):
        def run_server():
            flask_app = create_webui(self.cfg)
            flask_app.run(port=5000, debug=False, use_reloader=False)
        threading.Thread(target=run_server, daemon=True).start()
        webbrowser.open("http://127.0.0.1:5000")
    def quit_app(self): self.capture_worker.stop(); QtCore.QCoreApplication.quit(); self.activity_tracker.stop()

# -----------------------
# ActivityTracker
# -----------------------
class ActivityTracker(threading.Thread):
    def __init__(self, db_path, interval=5):
        super().__init__(daemon=True)
        self.db_path = db_path
        self.interval = interval
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.running = True
        self._init_db()

    def _init_db(self):
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS activity (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                app TEXT,
                title TEXT
            )
        """)
        conn.commit(); conn.close()

    def _get_active_window(self):
        try:
            hwnd = win32gui.GetForegroundWindow()
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            process = psutil.Process(pid)
            return process.name(), win32gui.GetWindowText(hwnd)
        except: return None, None

    def run(self):
        while self.running:
            app, title = self._get_active_window()
            if app:
                conn = sqlite3.connect(self.db_path)
                cur = conn.cursor()
                cur.execute("INSERT INTO activity (timestamp, app, title) VALUES (?,?,?)",
                            (datetime.now().isoformat(), app, title))
                conn.commit(); conn.close()
            time.sleep(self.interval)

    def stop(self): self.running = False

# -----------------------
# ReportGenerator
# -----------------------
class ReportGenerator:
    def __init__(self, db_path, base_folder):
        self.db_path = db_path
        self.base_folder = base_folder

    def _query_activity(self, start=None, end=None):
        conn = sqlite3.connect(self.db_path); cur = conn.cursor()
        q = "SELECT timestamp, app, title FROM activity"
        if start and end:
            q += " WHERE timestamp BETWEEN ? AND ?"
            cur.execute(q, (start, end))
        else:
            cur.execute(q)
        rows = cur.fetchall(); conn.close()
        return rows

    def generate_app_usage_pie(self, out_path="app_usage.png", start=None, end=None):
        rows = self._query_activity(start, end)
        apps = [r[1] for r in rows]
        counts = Counter(apps)
        if not counts: return None
        plt.figure(figsize=(6,6))
        plt.pie(counts.values(), labels=counts.keys(), autopct='%1.1f%%')
        plt.title("App Usage")
        plt.savefig(out_path); plt.close()
        return out_path

    def generate_key_mouse_summary(self):
        summary = {"keys": 0, "mouse_moves": 0}
        for root, _, files in os.walk(self.base_folder):
            for f in files:
                if f.endswith(".json"):
                    try:
                        data = json.load(open(os.path.join(root,f)))
                        summary["keys"] += len(data.get("keys", []))
                        summary["mouse_moves"] += len(data.get("mouse", []))
                    except: pass
        return summary

# -----------------------
# WebUI
# -----------------------
def create_webui(cfg):
    app = Flask(__name__)
    report_gen = ReportGenerator(
        db_path=os.path.join(cfg["base_folder"], "activity.sqlite"),
        base_folder=cfg["base_folder"]
    )

    @app.route("/")
    def home():
        return render_template_string("""
        <h2>Super Logger Dashboard</h2>
        <ul>
          <li><a href='/config'>View Config</a></li>
          <li><a href='/report/app'>App Usage Pie</a></li>
          <li><a href='/report/keymouse'>Key/Mouse Summary</a></li>
        </ul>
        """)

    @app.route("/config")
    def get_config(): return jsonify(cfg)

    @app.route("/report/app")
    def report_app():
        path = report_gen.generate_app_usage_pie(
            out_path=os.path.join(cfg["base_folder"], "app_usage.png")
        )
        return send_file(path, mimetype="image/png") if path else "No data yet"

    @app.route("/report/keymouse")
    def report_keymouse():
        return jsonify(report_gen.generate_key_mouse_summary())

    return app

# -----------------------
# MAIN
# -----------------------
if __name__=="__main__":
    app = TrayApp(sys.argv,cfg)
    sys.exit(app.exec())
