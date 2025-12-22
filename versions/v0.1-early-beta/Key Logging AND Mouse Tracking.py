#key Logging AND Mouse Tracking.py
import os
import json
import time
import threading
import collections
from pynput import keyboard
from pynput.mouse import Controller
from PIL import Image, ImageDraw, ImageFont
from tkinter import Tk, filedialog
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# -------------------------
# Default config
# -------------------------
DEFAULT_CFG = {
    "base_folder": "",               # Will ask at first run
    "keys_per_screenshot": 20,       # Show last N keys
    "mouse_trail_length": 15,        # Number of mouse points in overlay
    "font_size": 16                   # Overlay font size
}
CONFIG_FILE = "config.json"

# -------------------------
# Load or create config
# -------------------------
def init_config():
    cfg = DEFAULT_CFG.copy()
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            try:
                saved_cfg = json.load(f)
                cfg.update(saved_cfg)
            except:
                print("[WARN] Config JSON corrupted, using defaults")
    if not cfg.get("base_folder"):
        root = Tk()
        root.withdraw()
        folder = filedialog.askdirectory(title="Select Base Folder for Screenshots/Overlays")
        root.destroy()
        if not folder:
            raise Exception("No folder selected, aborting!")
        cfg["base_folder"] = folder
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)
        print(f"[INIT] Config saved/updated at {CONFIG_FILE}")
    return cfg

CFG = init_config()
os.makedirs(CFG["base_folder"], exist_ok=True)

# --------------------------
# Buffers
# --------------------------
key_buffer = collections.deque(maxlen=500)
mouse_buffer = collections.deque(maxlen=500)

# --------------------------
# Keyboard + Mouse listeners
# --------------------------
def on_key_press(key):
    ts = time.time()
    try:
        key_str = key.char
        if key_str == " ":
            key_str = "SPACE"
    except AttributeError:
        key_str = str(key)
    key_buffer.append((ts, key_str))

def track_mouse():
    m = Controller()
    while True:
        ts = time.time()
        mouse_buffer.append((ts, m.position))
        time.sleep(0.05)  # higher freq = smoother line

def start_listeners():
    threading.Thread(target=track_mouse, daemon=True).start()
    listener = keyboard.Listener(on_press=on_key_press)
    listener.start()
    print("[LISTENERS] Keyboard & Mouse listeners started")
    return listener

# --------------------------
# Folder helpers
# --------------------------
def make_overlay_path(ts, original_file):
    date_str = time.strftime("%Y-%m-%d", time.localtime(ts))
    hour_str = time.strftime("%H", time.localtime(ts))
    folder = os.path.join(CFG["base_folder"], date_str, hour_str)
    os.makedirs(folder, exist_ok=True)
    filename = os.path.basename(original_file).replace(".png","_overlay.png")
    return os.path.join(folder, filename)

# --------------------------
# Screenshot augmentation
# --------------------------
def augment_screenshot(img, file_path):
    ts = time.time()
    overlay_path = make_overlay_path(ts, file_path)
    # Overlay
    img = img.convert("RGBA")
    draw = ImageDraw.Draw(img, "RGBA")
    font = ImageFont.load_default()

    # Filter last keys/mouse within last 2s
    keys = [(t,k) for t,k in key_buffer if t >= ts-2]
    mice = [(t,p) for t,p in mouse_buffer if t >= ts-2]

    # Mouse trail: fading lines + points
    recent_mice = mice[-CFG["mouse_trail_length"]:]
    if len(recent_mice) > 1:
        for i in range(len(recent_mice)-1):
            x1, y1 = recent_mice[i][1]
            x2, y2 = recent_mice[i+1][1]
            opacity = int(50 + 205*(i+1)/len(recent_mice))
            draw.line([x1,y1,x2,y2], fill=(0,255,0,opacity), width=2)
        for i, (_, pos) in enumerate(recent_mice):
            x, y = pos
            opacity = int(50 + 205*(i+1)/len(recent_mice))
            draw.ellipse([x-3,y-3,x+3,y+3], fill=(0,255,0,opacity))

    # Current mouse position cross
    if recent_mice:
        x, y = recent_mice[-1][1]
        draw.line([x-6,y,x+6,y], fill=(255,0,0,255), width=2)
        draw.line([x,y-6,x,y+6], fill=(255,0,0,255), width=2)

    # Keys overlay
    recent_keys = " ".join([k for _,k in keys[-CFG["keys_per_screenshot"]:]])
    draw.text((20, img.height-30), f"Keys: {recent_keys}", font=font, fill=(255,255,0,200))

    # Save overlay
    img.save(overlay_path)

    # Save JSON metadata
    meta_path = overlay_path.replace(".png",".json")
    events = {
        "screenshot_file": os.path.basename(file_path),
        "keys": [{"t_rel": t-ts, "key": k} for t,k in keys],
        "mouse": [{"t_rel": t-ts, "pos": p} for t,p in mice]
    }
    with open(meta_path,"w") as f:
        json.dump(events,f,indent=2)
    print(f"[SAVED] {overlay_path} + {meta_path}")

# --------------------------
# Watchdog handler
# --------------------------
class ScreenshotHandler(FileSystemEventHandler):
    def on_created(self, event):
        # Ignore overlays to prevent infinite loop
        if not event.is_directory and event.src_path.lower().endswith(".png") \
           and "_overlay" not in event.src_path.lower():
            # Wait for file to be fully written
            for i in range(10):
                try:
                    img = Image.open(event.src_path)
                    img.verify()  # quick check
                    img = Image.open(event.src_path)  # reopen for editing
                    break
                except Exception:
                    time.sleep(0.2)
            else:
                print(f"[WARN] Could not open {event.src_path}")
                return
            augment_screenshot(img, event.src_path)

# --------------------------
# Main
# --------------------------
if __name__ == "__main__":
    start_listeners()
    event_handler = ScreenshotHandler()
    observer = Observer()
    observer.schedule(event_handler, CFG["base_folder"], recursive=True)
    observer.start()
    print(f"[WATCHER] Watching folder: {CFG['base_folder']} for new screenshots...")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        observer.stop()
        print("[EXIT] User terminated.")
    observer.join()
