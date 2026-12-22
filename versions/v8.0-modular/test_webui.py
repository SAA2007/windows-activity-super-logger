import unittest
import os
import sys
import json
import tempfile
from unittest.mock import MagicMock

# Ensure we can import the modules
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from config import ConfigManager
from database import DatabaseManager
from webui import WebUIManager

class TestWebUIAPI(unittest.TestCase):
    def setUp(self):
        # Create a temporary directory for the test database
        self.test_dir = tempfile.TemporaryDirectory()
        
        # Setup mock config
        self.config = ConfigManager()
        self.config.config["base_folder"] = self.test_dir.name
        self.config.config["webui_username"] = "testuser"
        self.config.config["webui_password"] = "testpass"
        
        # Setup real database in temp dir
        self.db = DatabaseManager(self.config)
        
        # Insert some dummy data
        ts = 1600000000.0
        self.db.insert_screenshot(ts, os.path.join(self.test_dir.name, "test1.png"), "Browser", "chrome.exe")
        self.db.insert_screenshot(ts+10, os.path.join(self.test_dir.name, "test2.png"), "Editor", "code.exe")
        
        # Mark one as processed with OCR text
        self.db.update_ocr_result(1, "hello world this is a test")
        
        self.db.insert_event(ts, "window", "Browser", "chrome.exe")
        self.db.insert_event(ts+10, "window", "Editor", "code.exe")
        
        self.db.insert_event(ts+1, "key", "h", None)
        self.db.insert_event(ts+2, "key", "e", None)
        self.db.insert_event(ts+3, "mouse", "100,200", None)
        
        # Setup mock OCR manager
        self.ocr_mock = MagicMock()
        self.ocr_mock.search.return_value = [{"timestamp": ts, "filepath": "test1.png", "text": "hello world", "window_title": "Browser"}]
        self.ocr_mock.get_status.return_value = {"status": "Idle", "current": 0, "total": 0}
        
        # Setup WebUI
        self.webui = WebUIManager(self.config, self.db, self.ocr_mock)
        self.app = self.webui.app.test_client()

    def tearDown(self):
        self.test_dir.cleanup()

    def login(self):
        return self.app.post('/login', data=dict(
            username='testuser',
            password='testpass'
        ), follow_redirects=True)

    def test_login_required(self):
        # Accessing API without login should redirect or return 302
        response = self.app.get('/api/stats')
        self.assertEqual(response.status_code, 302)

    def test_api_stats(self):
        self.login()
        response = self.app.get('/api/stats')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data)
        self.assertEqual(data["total_screenshots"], 2)
        self.assertEqual(data["total_keys"], 2)
        self.assertEqual(data["total_mouse"], 1)

    def test_api_screenshots(self):
        self.login()
        response = self.app.get('/api/screenshots')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data)
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["ocr_text"], "hello world this is a test")
        self.assertEqual(data[1]["ocr_text"], "")

    def test_api_timeline(self):
        self.login()
        response = self.app.get('/api/timeline')
        self.assertEqual(response.status_code, 200)
        # We inserted events very far in the past (1600000000), but timeline fetches > yesterday
        # So it should be empty
        data = json.loads(response.data)
        self.assertEqual(len(data), 0)

    def test_api_search(self):
        self.login()
        response = self.app.get('/api/search?q=hello')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["text"], "hello world")

    def test_api_ocr_status(self):
        self.login()
        response = self.app.get('/api/ocr/status')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data)
        self.assertEqual(data["status"], "Idle")
        self.assertIn("realtime_enabled", data)

if __name__ == '__main__':
    unittest.main()
