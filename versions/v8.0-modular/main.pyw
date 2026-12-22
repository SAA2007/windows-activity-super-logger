import sys
import os
import threading
import logging
import time

# Ensure we can import modules from current directory
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from config import ConfigManager
from database import DatabaseManager
from capture import CaptureManager
from webui import WebUIManager
from ocr_manager import OCRManager

def main():
    # Setup Logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler("app.log"),
            logging.StreamHandler()
        ]
    )
    logging.info("Starting Super Logger V8 (Modular)")

    # Initialize Modules
    config = ConfigManager()
    
    # First Run Check
    base_folder = config.get("base_folder")
    if not base_folder:
        logging.info("First run detected. Asking for base folder...")
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            root.attributes('-topmost', True)
            folder = filedialog.askdirectory(title="Select Folder to Save Logs & Screenshots")
            root.destroy()
            
            if folder:
                config.set("base_folder", folder)
                logging.info(f"Base folder set to: {folder}")
            else:
                # Fallback if user cancels
                default_base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
                os.makedirs(default_base, exist_ok=True)
                config.set("base_folder", default_base)
                logging.warning(f"User cancelled. Defaulting to: {default_base}")
        except Exception as e:
            logging.error(f"Failed to open dialog: {e}")
            default_base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
            os.makedirs(default_base, exist_ok=True)
            config.set("base_folder", default_base)

    db = DatabaseManager(config)
    # Initialize OCR first (but it needs capture? Circular dependency?)
    # OCR needs capture for pausing? No, we removed pausing.
    # Capture needs OCR for realtime trigger.
    # Let's init OCR without capture first, then set it if needed, or just pass None to OCR if it doesn't use capture anymore.
    # OCRManager.__init__ takes (config, db, capture_manager).
    # CaptureManager.__init__ takes (config, db, ocr_manager).
    
    # Solution: Init both, then link.
    capture = CaptureManager(config, db) # Init without OCR first
    ocr = OCRManager(config, db, capture)
    capture.ocr = ocr # Link OCR to Capture
    webui = WebUIManager(config, db, ocr, capture)

    # Start Capture
    capture.start()

    # Start Web UI (runs in main thread or separate?)
    # Flask run() is blocking, so we run it here or in a thread.
    # Since we want to handle Ctrl+C gracefully, running Flask in main thread is okay,
    # but we need a way to stop capture.
    
    web_thread = threading.Thread(target=webui.run, daemon=True)
    web_thread.start()
    logging.info(f"Web UI started at http://{config.get('webui_host')}:{config.get('webui_port')}")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logging.info("Stopping...")
        capture.stop()
        if ocr: ocr.stop_indexing()
        sys.exit(0)

if __name__ == "__main__":
    main()
