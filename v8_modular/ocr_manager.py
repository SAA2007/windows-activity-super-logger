import pytesseract
from PIL import Image
import os
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

class OCRManager:
    def __init__(self, config, db_manager, capture_manager=None):
        self.config = config
        self.db = db_manager
        self.capture = capture_manager
        self.running = False
        self.thread = None
        self.progress = {"current": 0, "total": 0, "status": "Idle"}
        self._setup_tesseract()

    def _setup_tesseract(self):
        # Check common Windows paths
        paths = [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            os.environ.get("TESSERACT_CMD")
        ]
        
        found = False
        for p in paths:
            if p and os.path.exists(p):
                pytesseract.pytesseract.tesseract_cmd = p
                found = True
                logging.info(f"Tesseract found at: {p}")
                break
        
        if not found:
            logging.warning("Tesseract-OCR not found. OCR features will be disabled.")
            self.enabled = False
        else:
            self.enabled = True

    def start_indexing(self, full_scan=False):
        if not self.enabled:
            return "OCR is disabled (Tesseract not found)."
        
        if self.running:
            return "Indexing already in progress."
            
        self.running = True
        self.thread = threading.Thread(target=self._index_loop, args=(full_scan,))
        self.thread.daemon = True
        self.thread.start()
        return "Indexing started."

    def stop_indexing(self):
        self.running = False
        if self.thread:
            self.thread.join(timeout=1)

    def get_status(self):
        # Fetch live counts
        try:
            conn = self.db.get_connection()
            total_screenshots = conn.execute("SELECT COUNT(*) FROM screenshots").fetchone()[0]
            total_indexed = conn.execute("SELECT COUNT(*) FROM ocr_text").fetchone()[0]
            conn.close()
        except:
            total_screenshots = 0
            total_indexed = 0
            
        return {
            "status": self.progress["status"],
            "batch_current": self.progress["current"],
            "batch_total": self.progress["total"],
            "total_screenshots": total_screenshots,
            "total_indexed": total_indexed
        }

    def _process_image(self, row, check_running=True):
        if check_running and not self.running: return
        
        ts = row[0]
        filename = row[1]
        
        if not os.path.exists(filename):
            return
            
        try:
            text = pytesseract.image_to_string(Image.open(filename))
            text = text.strip()
            # Always insert, even if empty, to mark as processed
            self.db.insert_ocr_result(ts, text)
        except Exception as e:
            logging.error(f"OCR Error on {filename}: {e}")
            # Insert empty string on error so we don't retry forever
            self.db.insert_ocr_result(ts, "")
        
        # Update progress safely
        self.progress["current"] += 1

    def _index_loop(self, full_scan):
        logging.info("Starting OCR Indexing (Multi-threaded)...")
        self.progress["status"] = "Indexing"
        # Note: We do NOT pause capture anymore to allow parallel operation.
        
        conn = self.db.get_connection()
        
        try:
            # Get screenshots that need indexing
            query = """
                SELECT s.timestamp, s.filename 
                FROM screenshots s 
                LEFT JOIN ocr_text o ON s.timestamp = o.timestamp 
                WHERE o.timestamp IS NULL
                ORDER BY s.timestamp DESC
            """
            
            rows = conn.execute(query).fetchall()
            total = len(rows)
            self.progress["total"] = total
            self.progress["current"] = 0
            logging.info(f"Found {total} screenshots to index.")
            
            # Use ThreadPoolExecutor for parallel processing
            # Default to 1 worker to prevent high CPU usage (fan noise)
            max_workers = self.config.get("ocr_workers", 1)
            
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                # Submit all tasks
                futures = [executor.submit(self._process_image, row) for row in rows]
                
                # Wait for completion or stop signal
                for f in futures:
                    if not self.running: 
                        executor.shutdown(wait=False, cancel_futures=True)
                        break
                    # Wait for individual result with timeout to allow checking self.running
                    try:
                        f.result(timeout=0.1)
                    except Exception:
                        pass # Timeout or error, just continue loop to check running 

        except Exception as e:
            logging.error(f"OCR Loop Error: {e}")
        finally:
            conn.close()
            self.running = False
            self.progress["status"] = "Idle"
            logging.info("OCR Indexing Finished.")

    def process_single_image(self, timestamp, filepath):
        if not self.enabled: return
        
        # Run in a separate thread to avoid blocking the caller (CaptureManager)
        # Pass check_running=False so it runs even if batch indexing is not active
        threading.Thread(target=self._process_image, args=((timestamp, filepath), False), daemon=True).start()

    def search(self, query):
        if not self.enabled: return []
        return self.db.search_ocr_smart(query)
