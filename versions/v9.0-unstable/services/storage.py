import os
import io
import json
import logging
import sqlite3
import base64
from datetime import datetime
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from Crypto.Random import get_random_bytes

logger = logging.getLogger(__name__)

class EncryptionManager:
    def __init__(self, key_base64: str):
        if not key_base64:
            # Generate a random key if none provided and print it to log (for first time setup)
            raw_key = get_random_bytes(32)
            key_base64 = base64.b64encode(raw_key).decode('utf-8')
            logger.warning(f"No encryption key provided. Generated new key: {key_base64}. PLEASE SAVE THIS KEY!")
        
        try:
            self.key = base64.b64decode(key_base64)
            if len(self.key) not in [16, 24, 32]:
                raise ValueError("Key must be 16, 24, or 32 bytes long.")
        except Exception as e:
            logger.error(f"Invalid encryption key: {e}. Using a fallback key (NOT SECURE).")
            self.key = b'0123456789abcdef0123456789abcdef'
    
    def encrypt_data(self, data: bytes) -> bytes:
        iv = get_random_bytes(AES.block_size)
        cipher = AES.new(self.key, AES.MODE_CBC, iv)
        padded_data = pad(data, AES.block_size)
        return iv + cipher.encrypt(padded_data)
        
    def decrypt_data(self, enc_data: bytes) -> bytes:
        iv = enc_data[:AES.block_size]
        cipher = AES.new(self.key, AES.MODE_CBC, iv)
        padded_data = cipher.decrypt(enc_data[AES.block_size:])
        return unpad(padded_data, AES.block_size)

    def encrypt_string(self, text: str) -> str:
        if not text: return ""
        enc = self.encrypt_data(text.encode('utf-8'))
        return base64.b64encode(enc).decode('utf-8')

    def decrypt_string(self, b64_text: str) -> str:
        if not b64_text: return ""
        try:
            enc = base64.b64decode(b64_text)
            return self.decrypt_data(enc).decode('utf-8')
        except Exception:
            return "(Decryption Failed)"


class StorageService:
    def __init__(self, config, bus):
        self.config = config
        self.bus = bus
        self.base_folder = config.base_folder
        os.makedirs(self.base_folder, exist_ok=True)
        
        self.images_folder = os.path.join(self.base_folder, "images")
        os.makedirs(self.images_folder, exist_ok=True)
        
        self.db_path = os.path.join(self.base_folder, "activity.db")
        self.crypto = EncryptionManager(config.encryption_key)
        self._init_db()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS activity_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    window_title_enc TEXT,
                    process_name_enc TEXT,
                    ocr_text_enc TEXT,
                    image_filename TEXT
                )
            """)
            conn.commit()

    async def start(self):
        self.bus.subscribe("activity_processed", self.handle_activity)
        logger.info("Storage Service started.")

    async def stop(self):
        logger.info("Storage Service stopped.")

    async def handle_activity(self, event_data: dict):
        timestamp = event_data.get("timestamp")
        title = event_data.get("title", "")
        process_name = event_data.get("process_name", "")
        ocr_text = event_data.get("ocr_text", "")
        img = event_data.get("image")
        
        # Format filename
        dt = datetime.fromisoformat(timestamp) if isinstance(timestamp, str) else timestamp
        filename = f"{dt.strftime('%Y%m%d_%H%M%S')}.enc"
        filepath = os.path.join(self.images_folder, filename)
        
        # Save image encrypted
        if img:
            try:
                img_byte_arr = io.BytesIO()
                img.save(img_byte_arr, format='PNG')
                img_bytes = img_byte_arr.getvalue()
                
                encrypted_img = self.crypto.encrypt_data(img_bytes)
                with open(filepath, 'wb') as f:
                    f.write(encrypted_img)
            except Exception as e:
                logger.error(f"Failed to save encrypted image: {e}")
                filename = "" # Empty if failed
                
        # Encrypt DB fields
        title_enc = self.crypto.encrypt_string(title)
        process_name_enc = self.crypto.encrypt_string(process_name)
        ocr_text_enc = self.crypto.encrypt_string(ocr_text)
        
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT INTO activity_log (timestamp, window_title_enc, process_name_enc, ocr_text_enc, image_filename) VALUES (?, ?, ?, ?, ?)",
                    (str(timestamp), title_enc, process_name_enc, ocr_text_enc, filename)
                )
                conn.commit()
                logger.info(f"Stored activity: {process_name}")
        except Exception as e:
            logger.error(f"Failed to insert into DB: {e}")

    def get_logs(self, limit=50, offset=0):
        """Helper for the Web API to fetch decrypted logs."""
        logs = []
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, timestamp, window_title_enc, process_name_enc, ocr_text_enc, image_filename FROM activity_log ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))
            rows = cursor.fetchall()
            for row in rows:
                logs.append({
                    "id": row[0],
                    "timestamp": row[1],
                    "title": self.crypto.decrypt_string(row[2]),
                    "process_name": self.crypto.decrypt_string(row[3]),
                    "ocr_text": self.crypto.decrypt_string(row[4]),
                    "image_filename": row[5]
                })
        return logs

    def get_image(self, filename: str) -> bytes:
        """Helper for the Web API to fetch decrypted image."""
        filepath = os.path.join(self.images_folder, filename)
        if not os.path.exists(filepath):
            return None
        with open(filepath, 'rb') as f:
            enc_data = f.read()
        try:
            return self.crypto.decrypt_data(enc_data)
        except Exception as e:
            logger.error(f"Image decryption failed: {e}")
            return None
