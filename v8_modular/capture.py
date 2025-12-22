import time
import threading
import queue
import logging
import os
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont
import mss
from pynput import keyboard, mouse
import win32gui
import win32process
import psutil

class CaptureManager:
    def __init__(self, config, db_manager, ocr_manager=None):
        self.config = config
        self.db = db_manager
        self.ocr = ocr_manager
        self.running = False
        self.paused = False
        
        # Buffers
        self.key_queue = queue.Queue()
        self.mouse_queue = queue.Queue()
        self.recent_keys = [] # List of (timestamp, key_str)
        self.recent_mouse = [] # List of (timestamp, x, y)
        
        # State
        self.active_modifiers = set()
        self.last_mouse_pos = (0, 0)
        self.last_key_time = {} # Map key -> timestamp for debouncing
        self.last_screenshot_time = time.time()
        
        # Threads
        self.threads = []

    def start(self):
        if self.running: return
        self.running = True
        self.paused = False
        self.threads = [
            threading.Thread(target=self._key_listener, daemon=True),
            threading.Thread(target=self._mouse_listener, daemon=True),
            threading.Thread(target=self._event_flusher, daemon=True),
            threading.Thread(target=self._screenshot_loop, daemon=True)
        ]
        for t in self.threads:
            t.start()
        logging.info("CaptureManager started")

    def stop(self):
        self.running = False
        self.paused = False
        time.sleep(1) 
        logging.info("CaptureManager stopped")

    def pause(self):
        self.paused = True
        logging.info("Capture paused.")

    def resume(self):
        self.paused = False
        logging.info("Capture resumed.")

    def _normalize_key(self, key):
        key_str = ""
        try:
            if hasattr(key, 'char') and key.char:
                key_str = key.char
            else:
                key_str = str(key).replace("Key.", "")
        except:
            key_str = str(key)

        key_str = key_str.strip("'")
        
        if key_str in ['ctrl_l', 'ctrl_r']: return "Ctrl"
        if key_str in ['alt_l', 'alt_r', 'alt_gr']: return "Alt"
        if key_str in ['shift', 'shift_r']: return "Shift"
        if key_str in ['cmd', 'cmd_r']: return "Win"

        replacements = {
            "space": "Space", "enter": "Enter", "backspace": "Backspace",
            "tab": "Tab", "caps_lock": "CapsLock", "esc": "Esc"
        }
        return replacements.get(key_str, key_str)

    def _key_listener(self):
        def on_press(key):
            if not self.running or not self.config.get("log_keys"): return
            k = self._normalize_key(key)
            now = time.time()
            
            # Debounce: Ignore same key if pressed within 0.01s (e.g. holding key)
            if k in self.last_key_time and now - self.last_key_time[k] < 0.01:
                return
            
            self.last_key_time[k] = now
            self.key_queue.put((now, k))

        with keyboard.Listener(on_press=on_press) as listener:
            listener.join()

    def _mouse_listener(self):
        def on_move(x, y):
            if not self.running or not self.config.get("log_mouse"): return
            
            # Adaptive Sampling
            interval = self.config.get("screenshot_interval", 10)
            sample_rate = 0.1 if interval > 5 else 0.05
            
            if time.time() % sample_rate < 0.01: 
                self.mouse_queue.put((time.time(), x, y))

        with mouse.Listener(on_move=on_move) as listener:
            listener.join()

    def _event_flusher(self):
        while self.running:
            # Flush Keys
            keys_batch = []
            while not self.key_queue.empty():
                keys_batch.append(self.key_queue.get())
            
            if keys_batch:
                db_events = []
                for ts, k in keys_batch:
                    self.recent_keys.append((ts, k))
                    db_events.append((ts, "key", k, None))
                
                # Keep buffer reasonable (last 5 mins)
                now = time.time()
                self.recent_keys = [x for x in self.recent_keys if now - x[0] < 300]
                
                self.db.insert_events_batch(db_events)

            # Flush Mouse
            mouse_batch = []
            while not self.mouse_queue.empty():
                mouse_batch.append(self.mouse_queue.get())
            
            if mouse_batch:
                db_events = []
                for ts, x, y in mouse_batch:
                    self.recent_mouse.append((ts, x, y))
                    db_events.append((ts, "mouse", f"{x},{y}", None))
                
                # Keep buffer reasonable (last 1 min)
                now = time.time()
                self.recent_mouse = [x for x in self.recent_mouse if now - x[0] < 60]
                
                self.db.insert_events_batch(db_events)

            time.sleep(0.5)

    def _get_active_window(self):
        try:
            hwnd = win32gui.GetForegroundWindow()
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            process = psutil.Process(pid)
            return win32gui.GetWindowText(hwnd), process.name()
        except:
            return "Unknown", "Unknown"

    def _screenshot_loop(self):
        with mss.mss() as sct:
            while self.running:
                if self.paused:
                    time.sleep(1)
                    continue

                interval = self.config.get("screenshot_interval", 10)
                now = datetime.now()
                timestamp = now.timestamp()
                
                # Align to clock
                next_ts = (int(timestamp) // interval + 1) * interval
                wait_time = next_ts - timestamp
                
                if wait_time > 0:
                    time.sleep(wait_time)
                
                # Re-check paused after sleep
                if self.paused: continue

                if self._get_free_space_gb() < self.config.get("min_free_space_gb", 10):
                    logging.warning("Low disk space. Pausing capture.")
                    self.paused = True
                    continue

                try:
                    now = datetime.now()
                    current_ts = now.timestamp()
                    
                    monitor = sct.monitors[1]
                    sct_img = sct.grab(monitor)
                    img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
                    
                    if self.config.get("log_overlay"):
                        self._draw_overlay(img, current_ts)

                    # Save
                    date_str = now.strftime("%Y-%m-%d")
                    hour_str = now.strftime("%H")
                    filename = now.strftime("%H-%M-%S.png")
                    
                    folder = os.path.join(self.config.get("base_folder"), date_str, hour_str)
                    os.makedirs(folder, exist_ok=True)
                    filepath = os.path.join(folder, filename)
                    
                    img.save(filepath, optimize=True, quality=85)
                    
                    title, proc = self._get_active_window()
                    
                    # Get current mouse position
                    try:
                        mouse_x, mouse_y = win32gui.GetCursorPos()
                    except Exception:
                        mouse_x, mouse_y = 0, 0
                    
                    self.db.insert_screenshot(current_ts, filepath, title, proc, mouse_x, mouse_y)
                    self.db.insert_event(current_ts, "window", title, proc)
                    
                    # Real-time OCR Trigger
                    if self.config.get("ocr_realtime") and self.ocr:
                        self.ocr.process_single_image(current_ts, filepath)

                    self.last_screenshot_time = current_ts

                except Exception as e:
                    logging.error(f"Screenshot failed: {e}")

                time.sleep(0.1)

    def _draw_overlay(self, img, current_ts):
        draw = ImageDraw.Draw(img, "RGBA")
        try: font = ImageFont.truetype("arial.ttf", 24)
        except: font = ImageFont.load_default()

        # Timestamp (Optional)
        if self.config.get("draw_timestamp"):
            ts_text = datetime.fromtimestamp(current_ts).strftime("%Y-%m-%d %H:%M:%S")
            draw.text((10, 10), ts_text, fill="red", font=font)

        # Mouse Trail (Adaptive) - REMOVED for "Pure" images (Client-side rendering)
        # interval = self.config.get("screenshot_interval", 10)
        # trail_duration = min(interval, 10)
        # 
        # trail = [pos for t, x, y in self.recent_mouse if current_ts - t < trail_duration for pos in [(x, y)]]
        # 
        # if len(trail) > 1:
        #     for i in range(len(trail) - 1):
        #         start = trail[i]
        #         end = trail[i+1]
        #         alpha = int(50 + (205 * (i / len(trail))))
        #         draw.line([start, end], fill=(0, 255, 0, alpha), width=3)
        #     
        #     last_pos = trail[-1]
        #     r = 5
        #     draw.ellipse((last_pos[0]-r, last_pos[1]-r, last_pos[0]+r, last_pos[1]+r), fill=(255, 0, 0, 255))

        # Keys
        start_time = self.last_screenshot_time
        if start_time == 0: start_time = current_ts - 5
        
        keys_in_interval = [k for t, k in self.recent_keys if start_time < t <= current_ts]
        
        if keys_in_interval:
            keys_text = " ".join(keys_in_interval)
            bbox = draw.textbbox((10, img.height - 40), f"Keys: {keys_text}", font=font)
            draw.rectangle((bbox[0]-5, bbox[1]-5, bbox[2]+5, bbox[3]+5), fill=(0, 0, 0, 128))
            draw.text((10, img.height - 40), f"Keys: {keys_text}", fill="yellow", font=font)

    def _get_free_space_gb(self):
        try:
            return psutil.disk_usage(self.config.get("base_folder")).free / (1024**3)
        except:
            return 100
