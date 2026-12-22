import sqlite3
import logging
import os
import time

class DatabaseManager:
    def __init__(self, config):
        self.config = config
        self.db_path = os.path.join(config.get("base_folder"), "logger.db")
        self._init_db()

    def get_connection(self):
        return sqlite3.connect(self.db_path, check_same_thread=False)

    def _init_db(self):
        conn = self.get_connection()
        cursor = conn.cursor()
        
        # Enable WAL mode for concurrency
        cursor.execute("PRAGMA journal_mode=WAL;")
        
        # Events table (Key/Mouse/Window)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                type TEXT,
                timestamp REAL,
                data TEXT,
                metadata TEXT
            )
        ''')
        
        # Screenshots table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS screenshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL,
                filepath TEXT,
                ocr_text TEXT,
                ocr_processed INTEGER DEFAULT 0
            )
        ''')
        
        # Migrations (e.g. adding ocr_processed if missing)
        try:
            cursor.execute("SELECT ocr_processed FROM screenshots LIMIT 1")
        except sqlite3.OperationalError:
            logging.info("Migrating: Adding ocr_processed column to screenshots")
            cursor.execute("ALTER TABLE screenshots ADD COLUMN ocr_processed INTEGER DEFAULT 0")
            
        conn.commit()
        conn.close()

    def insert_event(self, timestamp, event_type, data, metadata=""):
        try:
            conn = self.get_connection()
            conn.execute("INSERT INTO events (type, timestamp, data, metadata) VALUES (?, ?, ?, ?)",
                         (event_type, timestamp, str(data), str(metadata)))
            conn.commit()
            conn.close()
        except Exception as e:
            logging.error(f"DB Insert Error: {e}")

    def insert_events_batch(self, events):
        try:
            conn = self.get_connection()
            for ts, event_type, data, metadata in events:
                conn.execute("INSERT INTO events (type, timestamp, data, metadata) VALUES (?, ?, ?, ?)",
                             (event_type, ts, str(data), str(metadata) if metadata else ""))
            conn.commit()
            conn.close()
        except Exception as e:
            logging.error(f"DB Batch Insert Error: {e}")

    def insert_screenshot(self, timestamp, filepath, title="", proc="", mouse_x=0, mouse_y=0):
        try:
            conn = self.get_connection()
            conn.execute("INSERT INTO screenshots (timestamp, filepath, ocr_text, ocr_processed) VALUES (?, ?, ?, ?)",
                         (timestamp, filepath, "", 0))
            conn.commit()
            conn.close()
        except Exception as e:
            logging.error(f"DB Screenshot Error: {e}")

    def insert_ocr_result(self, timestamp, text):
        # This might be for failed attempts or initial placeholder?
        # Check if screenshot exists for this timestamp
        conn = self.get_connection()
        # Find ID
        row = conn.execute("SELECT id FROM screenshots WHERE timestamp = ?", (timestamp,)).fetchone()
        if row:
            self.update_ocr_result(row[0], text)
        else:
            # If screenshot not found yet (race condition?), maybe wait or ignore?
            # Or maybe this is called when OCR fails?
            pass
        conn.close()
            
    def get_unprocessed_screenshots(self):
        conn = self.get_connection()
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM screenshots WHERE ocr_processed = 0").fetchall()
        conn.close()
        return rows

    def update_ocr_result(self, screenshot_id, text):
        conn = self.get_connection()
        conn.execute("UPDATE screenshots SET ocr_text = ?, ocr_processed = 1 WHERE id = ?", (text, screenshot_id))
        conn.commit()
        conn.close()

    def search_ocr_smart(self, query):
        conn = self.get_connection()
        conn.row_factory = sqlite3.Row
        
        # Search screenshots for the query text
        # Join with events table to get the active window title at that time
        sql = """
            SELECT s.timestamp, s.filepath, s.ocr_text,
                   (SELECT e.data FROM events e 
                    WHERE e.type='window' AND e.timestamp <= s.timestamp 
                    ORDER BY e.timestamp DESC LIMIT 1) as window_title
            FROM screenshots s
            WHERE s.ocr_text LIKE ?
            ORDER BY s.timestamp DESC
        """
        
        like_query = f"%{query}%"
        rows = conn.execute(sql, (like_query,)).fetchall()
        conn.close()
        
        results = []
        for r in rows:
            results.append({
                "timestamp": r["timestamp"],
                "filepath": r["filepath"],
                "text": r["ocr_text"],
                "window_title": r["window_title"] or "Unknown"
            })
            
        return results

