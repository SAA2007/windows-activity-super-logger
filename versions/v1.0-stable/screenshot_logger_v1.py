# screenshot_logger_v1.py
import sys
import os
import json
import time
import threading
import logging
from datetime import datetime, timedelta

from PIL import Image, ImageDraw, ImageFont
import mss

import cv2

# PyQt6 UI
from PyQt6 import QtWidgets, QtGui, QtCore

# global hotkeys
import keyboard  # pip install keyboard

# -----------------------
# Config & Logging Setup
# -----------------------

APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))  # folder of script/exe
CONFIG_FILE = os.path.join(APP_DIR, "config.json")
LOG_FILE = os.path.join(APP_DIR, "app.log")
CAPTURE_LOG = os.path.join(APP_DIR, "capture.log")

# state for continuous range logging
_last_capture_time = None
_last_line_start = None
_last_line_end = None

DEFAULT_CONFIG = {
    "screenshot_interval": 10,          # seconds
    "storage_path": "",                 # folder for screenshots (ask user once)
    "retention_days": 30,                # keep up to 90 days
    "timestamp_overlay": True,
    "timestamp_position": "bottom-right",
    "font_name": "Arial",
    "font_size": 18,
    "tray_icon_path": None,             # path to .ico if you want
    "min_free_space_gb": 10
}

def first_time_setup():
    """
    Ask the user for storage path on first startup.
    Saves config.json in the app folder.
    """
    app = QtWidgets.QApplication([])
    storage_path = QtWidgets.QFileDialog.getExistingDirectory(
        None, "Select folder for screenshots"
    )
    if not storage_path:
        raise RuntimeError("No storage path selected. Exiting.")

    cfg = DEFAULT_CONFIG.copy()
    cfg["storage_path"] = storage_path

    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=4)

    return cfg

def load_or_create_config():
    """
    Load config.json if it exists, else run first-time setup.
    Ensures all default keys exist in loaded config.
    """
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            cfg = json.load(f)
        # ensure all defaults exist
        for k, v in DEFAULT_CONFIG.items():
            if k not in cfg:
                cfg[k] = v
        return cfg
    else:
        return first_time_setup()

# -----------------------
# Initialize config & logging
# -----------------------
cfg = load_or_create_config()

# ensure storage path exists
os.makedirs(cfg["storage_path"], exist_ok=True)

# logging setup (logs always in app folder)
logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)
logging.info("Config & Logging initialized")

# -----------------------
# Storage Cleanup (delete day-folders older than retention_days)
# -----------------------
def cleanup_old_days():
    try:
        root = cfg["storage_path"]
        cutoff = datetime.now() - timedelta(days=cfg["retention_days"])
        for name in os.listdir(root):
            full = os.path.join(root, name)
            if os.path.isdir(full):
                try:
                    day = datetime.strptime(name, "%Y-%m-%d")
                except Exception:
                    continue
                if day < cutoff:
                    logging.info(f"Deleting old folder {full}")
                    try:
                        for root_dir, dirs, files in os.walk(full, topdown=False):
                            for f in files:
                                os.remove(os.path.join(root_dir, f))
                            for d in dirs:
                                os.rmdir(os.path.join(root_dir, d))
                        os.rmdir(full)
                    except Exception as e:
                        logging.exception(f"Error deleting {full}: {e}")
    except Exception as e:
        logging.exception("Error during cleanup: %s", e)

# Run cleanup at startup
cleanup_old_days()

# -----------------------
# Helpers: path, timestamp text, free space check
# -----------------------
def ensure_hour_folder(base, dt):
    day = dt.strftime("%Y-%m-%d")
    hour = dt.strftime("%H")
    folder = os.path.join(base, day)
    hour_folder = os.path.join(folder, hour)
    os.makedirs(hour_folder, exist_ok=True)
    return hour_folder

def save_path_for_dt(base, dt):
    hour_folder = ensure_hour_folder(base, dt)
    fname = dt.strftime("%H-%M-%S") + ".png"
    return os.path.join(hour_folder, fname)

def timestamp_text(dt=None):
    if dt is None:
        dt = datetime.now()
    return dt.strftime("%Y-%m-%d %H:%M:%S")

def free_space_gb(path):
    try:
        st = os.statvfs(path)
        free = st.f_frsize * st.f_bavail
        return free / (1024**3)
    except Exception:
        import shutil
        try:
            total, used, free = shutil.disk_usage(path)
            return free / (1024**3)
        except Exception:
            return 1000.0

# -----------------------
# Capture Thread
# -----------------------
class CaptureWorker(threading.Thread):
    def __init__(self, cfg):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.sct = mss.mss()
        self.interval = int(cfg.get("screenshot_interval", 10))
        self.base = cfg.get("storage_path")
        self.running = True
        self.paused = False
        self.last_captured_second = None

        # load font (fallback to default)
        try:
            self.font = ImageFont.truetype(cfg.get("font_name", "Arial"), cfg.get("font_size", 18))
        except Exception:
            self.font = ImageFont.load_default()

        # For smart session logging
        self._session_start = None
        self._session_end = None

    def stop(self):
        self.running = False

    def toggle_pause(self):
        self.paused = not self.paused
        logging.info(f"Capture paused = {self.paused}")

    def run(self):
        logging.info("CaptureWorker started")
        while self.running:
            now = datetime.now()
            sec = now.second
            if sec % self.interval == 0:
                if self.last_captured_second != sec and not self.paused:
                    try:
                        if free_space_gb(self.base) < self.cfg.get("min_free_space_gb", 10):
                            logging.warning("Low disk space, pausing capture")
                            self.paused = True
                        else:
                            self.capture_and_save(now)
                    except Exception as e:
                        logging.exception("Error capturing: %s", e)
                        self._session_start = None
                        self._session_end = None
                    self.last_captured_second = sec
            else:
                self.last_captured_second = None
            time.sleep(0.4)

    def capture_and_save(self, dt):
        try:
            # Take screenshot
            monitor = self.sct.monitors[1]
            sshot = self.sct.grab(monitor)
            img = Image.frombytes("RGB", (sshot.width, sshot.height), sshot.rgb)
            if self.cfg.get("timestamp_overlay", True):
                self.draw_timestamp(img, dt)

            # Save image
            path = save_path_for_dt(self.base, dt)
            img.save(path, format="PNG", compress_level=6)
            CaptureWorker.log_capture(path, dt, self.interval)

        except Exception as e:
            logging.exception(f"Failed to capture screenshot: {e}")
            self._session_start = None
            self._session_end = None

    def draw_timestamp(self, img, dt):
        draw = ImageDraw.Draw(img)
        text = dt.strftime("%Y-%m-%d %H:%M:%S")
        bbox = draw.textbbox((0, 0), text, font=self.font)
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        x, y = 10, img.height - h - 10
        draw.rectangle([x-5, y-5, x+w+5, y+h+5], fill=(0, 0, 0, 128))
        draw.text((x, y), text, font=self.font, fill=(255, 255, 255))

    def log_capture(filename, dt, interval):
        """
        Write to capture.log in range format:
        - If screenshots are exactly interval apart, extend the last line.
        - Otherwise start a new line.
        """
        global _last_capture_time, _last_line_start, _last_line_end

        now = dt
        # use full path instead of basename
        path_str = filename.replace("\\", "/")  # optional: normalize slashes

        if _last_capture_time and (now - _last_capture_time).total_seconds() == interval:
            # extend last line
            try:
                with open(CAPTURE_LOG, "r+") as f:
                    lines = f.readlines()
                    if lines:
                        last_line = lines[-1].rstrip()
                        # extend the captured range
                        if "-" in last_line:
                            new_line = last_line.rsplit("-", 1)[0] + f"-<{path_str}>\n"
                        else:
                            new_line = last_line + f"-<{path_str}>\n"
                        lines[-1] = new_line
                        f.seek(0)
                        f.writelines(lines)
                        f.truncate()
            except FileNotFoundError:
                with open(CAPTURE_LOG, "a") as f:
                    f.write(f"{now:%Y-%m-%d %H:%M:%S} Captured screenshots: <{path_str}>\n")
            _last_line_end = now
        else:
            # start new entry
            with open(CAPTURE_LOG, "a") as f:
                f.write(f"{now:%Y-%m-%d %H:%M:%S} Captured screenshots: <{path_str}>\n")
            _last_line_start = now
            _last_line_end = now

        _last_capture_time = now

# -----------------------
# Viewer UI
# -----------------------
class ViewerWindow(QtWidgets.QMainWindow):
    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.base = cfg.get("storage_path")
        self.setWindowTitle("Screenshot Replay")
        self.setGeometry(200, 100, 1000, 600)

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        layout = QtWidgets.QVBoxLayout(central)

        ctrl_layout = QtWidgets.QHBoxLayout()

        self.start_date_edit = QtWidgets.QDateEdit(QtCore.QDate.currentDate())
        self.start_date_edit.setCalendarPopup(True)
        self.start_time_edit = QtWidgets.QTimeEdit(QtCore.QTime.currentTime())

        self.end_date_edit = QtWidgets.QDateEdit(QtCore.QDate.currentDate())
        self.end_date_edit.setCalendarPopup(True)
        self.end_time_edit = QtWidgets.QTimeEdit(QtCore.QTime.currentTime())

        self.load_btn = QtWidgets.QPushButton("Load Range")
        self.load_btn.clicked.connect(self.load_images_from_picker)

        ctrl_layout.addWidget(QtWidgets.QLabel("Start:"))
        ctrl_layout.addWidget(self.start_date_edit)
        ctrl_layout.addWidget(self.start_time_edit)
        ctrl_layout.addWidget(QtWidgets.QLabel("End:"))
        ctrl_layout.addWidget(self.end_date_edit)
        ctrl_layout.addWidget(self.end_time_edit)
        ctrl_layout.addWidget(self.load_btn)

        self.speed_spin = QtWidgets.QSpinBox()
        self.speed_spin.setRange(1, 60)
        self.speed_spin.setValue(10)
        ctrl_layout.addWidget(QtWidgets.QLabel("fps:"))
        ctrl_layout.addWidget(self.speed_spin)

        self.loop_checkbox = QtWidgets.QCheckBox("Loop playback")
        self.loop_checkbox.setChecked(False)
        ctrl_layout.addWidget(self.loop_checkbox)

        layout.addLayout(ctrl_layout)

        self.image_label = QtWidgets.QLabel("No images loaded")
        self.image_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.image_label, 1)

        nav_layout = QtWidgets.QHBoxLayout()
        self.prev_btn = QtWidgets.QPushButton("⏮ Prev")
        self.prev_btn.clicked.connect(self.prev_frame)
        self.play_btn = QtWidgets.QPushButton("▶ Play")
        self.play_btn.clicked.connect(self.toggle_play)
        self.next_btn = QtWidgets.QPushButton("Next ⏭")
        self.next_btn.clicked.connect(self.next_frame)
        self.export_btn = QtWidgets.QPushButton("Export MP4")
        self.export_btn.clicked.connect(self.export_mp4)

        nav_layout.addWidget(self.prev_btn)
        nav_layout.addWidget(self.play_btn)
        nav_layout.addWidget(self.next_btn)
        ctrl_layout.addWidget(self.export_btn)

        layout.addLayout(nav_layout)

        self.images = []
        self.index = 0
        self.is_playing = False
        self.timer = QtCore.QTimer()
        self.timer.timeout.connect(self._tick)

    def closeEvent(self, event: QtGui.QCloseEvent):
        event.ignore()
        self.hide()

    def load_images_from_picker(self):
        start_qdate = self.start_date_edit.date().toString("yyyy-MM-dd")
        start_qtime = self.start_time_edit.time().toString("HH-mm-ss")
        end_qdate = self.end_date_edit.date().toString("yyyy-MM-dd")
        end_qtime = self.end_time_edit.time().toString("HH-mm-ss")

        try:
            start_dt = datetime.strptime(
                start_qdate + " " + start_qtime.replace("-", ":"),
                "%Y-%m-%d %H:%M:%S"
            )
            end_dt = datetime.strptime(
                end_qdate + " " + end_qtime.replace("-", ":"),
                "%Y-%m-%d %H:%M:%S"
            )
        except Exception:
            QtWidgets.QMessageBox.warning(self, "Invalid Input",
                                          "Could not parse start or end datetime")
            return

        if end_dt <= start_dt:
            QtWidgets.QMessageBox.warning(self, "Invalid Range",
                                          "End datetime must be after start datetime")
            return

        matched = []
        for day_folder_name in sorted(os.listdir(self.base)):
            day_folder = os.path.join(self.base, day_folder_name)
            if not os.path.isdir(day_folder):
                continue
            for hour in sorted(os.listdir(day_folder)):
                hour_folder = os.path.join(day_folder, hour)
                if not os.path.isdir(hour_folder):
                    continue
                for fname in sorted(os.listdir(hour_folder)):
                    if not fname.lower().endswith(".png"):
                        continue
                    fpath = os.path.join(hour_folder, fname)
                    try:
                        ts = datetime.strptime(
                            day_folder_name + " " +
                            fname.replace(".png", "").replace("-", ":"),
                            "%Y-%m-%d %H:%M:%S"
                        )
                    except Exception:
                        continue
                    if start_dt <= ts <= end_dt:
                        matched.append(fpath)

        if not matched:
            QtWidgets.QMessageBox.information(self, "No images",
                                              "No images found in selected range.")
            return

        self.images = matched
        self.index = 0
        self.show_image(0)
        QtWidgets.QMessageBox.information(self, "Loaded",
                                          f"Loaded {len(self.images)} images between\n{start_dt} and {end_dt}")

    def show_image(self, idx):
        if not self.images:
            return
        path = self.images[idx]
        pix = QtGui.QPixmap(path)
        scaled = pix.scaled(
            self.image_label.size(),
            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            QtCore.Qt.TransformationMode.SmoothTransformation
        )
        self.image_label.setPixmap(scaled)
        self.setWindowTitle(f"Screenshot Replay - {os.path.basename(path)}")

    def toggle_play(self):
        if not self.images:
            return
        if self.is_playing:
            self.timer.stop()
            self.play_btn.setText("▶ Play")
            self.is_playing = False
        else:
            fps = max(1, self.speed_spin.value())
            interval_ms = int(1000 / fps)
            self.timer.start(interval_ms)
            self.play_btn.setText("⏸ Pause")
            self.is_playing = True

    def _tick(self):
        if not self.images:
            self.timer.stop()
            return

        if self.index <  len(self.images) - 1:
            self.index += 1
            self.show_image(self.index)
        else:
            if self.loop_checkbox.isChecked():
                self.index = 0
                self.show_image(self.index)
            else:
                self.timer.stop()
                self.play_btn.setText("▶ Play")
                self.is_playing = False

    def next_frame(self):
        if not self.images:
            return
        self.index = min(self.index + 1, len(self.images) - 1)
        self.show_image(self.index)

    def prev_frame(self):
        if not self.images:
            return
        self.index = max(self.index - 1, 0)
        self.show_image(self.index)

    def export_images_to_mp4(self, images, output_path, fps=10):
        """
        images: list of file paths (PNG)
        output_path: where to save MP4
        fps: frames per second
        """
        if not images:
            print("No images to export.")
            return

        # get size from first image
        first_img = cv2.imread(images[0])
        height, width, _ = first_img.shape

        fourcc = cv2.VideoWriter_fourcc(*'mp4v')  # codec
        out = cv2.VideoWriter(output_path, fourcc, fps, (width, height))

        for img_path in images:
            frame = cv2.imread(img_path)
            if frame.shape[1] != width or frame.shape[0] != height:
                frame = cv2.resize(frame, (width, height))
            out.write(frame)

        out.release()
        print(f"Exported video to {output_path}")

    def export_mp4(self):
        if not self.images:
            QtWidgets.QMessageBox.warning(self, "No images", "Load some images first!")
            return

        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save Video", "", "MP4 Files (*.mp4)")
        if path:
            self.export_images_to_mp4(self.images, path, fps=self.speed_spin.value())
            QtWidgets.QMessageBox.information(self, "Done", f"Video saved to {path}")

# -----------------------
# Tray App & Integration
# -----------------------
class TrayApp(QtWidgets.QApplication):
    def __init__(self, argv, cfg):
        super().__init__(argv)
        self.cfg = cfg
        self.capture_worker = CaptureWorker(cfg)
        self.capture_worker.start()

        self.tray = QtWidgets.QSystemTrayIcon()
        if cfg.get("tray_icon_path") and os.path.exists(cfg.get("tray_icon_path")):
            icon = QtGui.QIcon(cfg.get("tray_icon_path"))
        else:
            icon = self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_ComputerIcon)
        self.tray.setIcon(icon)
        self.tray.setVisible(True)

        menu = QtWidgets.QMenu()
        self.toggle_action = menu.addAction("Pause Capture")
        self.toggle_action.triggered.connect(self.toggle_capture)
        self.open_viewer_action = menu.addAction("Open Viewer")
        self.open_viewer_action.triggered.connect(self.open_viewer)
        self.quit_action = menu.addAction("Exit")
        self.quit_action.triggered.connect(self.quit_app)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.on_tray_activated)

        try:
            keyboard.add_hotkey("ctrl+alt+s", self.toggle_capture)
            keyboard.add_hotkey("ctrl+alt+v", self.open_viewer)
            keyboard.add_hotkey("ctrl+alt+q", self.quit_app)
            logging.info("Global hotkeys registered")
        except Exception as e:
            logging.exception("Failed to register hotkeys: %s", e)

        self.viewer_window = None

    def toggle_capture(self):
        self.capture_worker.toggle_pause()
        if self.capture_worker.paused:
            self.toggle_action.setText("Resume Capture")
            self.tray.showMessage("Screenshot Logger", "Capture paused", QtWidgets.QSystemTrayIcon.MessageIcon.Information)
        else:
            self.toggle_action.setText("Pause Capture")
            self.tray.showMessage("Screenshot Logger", "Capture resumed", QtWidgets.QSystemTrayIcon.MessageIcon.Information)

    def open_viewer(self):
        if self.viewer_window is None:
            self.viewer_window = ViewerWindow(self.cfg)
        self.viewer_window.show()
        self.viewer_window.raise_()
        self.viewer_window.activateWindow()

    def quit_app(self):
        logging.info("Quitting application")
        self.capture_worker.stop()
        QtCore.QCoreApplication.quit()
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass

    def on_tray_activated(self, reason):
        if reason == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger:
            self.open_viewer()

# -----------------------
# Main entry
# -----------------------
def main():
    app = TrayApp(sys.argv, cfg)
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
