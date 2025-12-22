import os
import time
import threading
import sqlite3
from config import ConfigManager
from database import DatabaseManager
from capture import CaptureManager

def verify():
    print("Starting Verification...")
    
    # Setup Test Environment
    test_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_data")
    os.makedirs(test_dir, exist_ok=True)
    
    config = ConfigManager()
    config.set("base_folder", test_dir)
    config.set("screenshot_interval", 2) # Fast interval for testing
    
    db = DatabaseManager(test_dir)
    capture = CaptureManager(config, db)
    
    # Start Capture
    print("Starting Capture...")
    capture.start()
    
    # Simulate Activity
    print("Simulating activity for 5 seconds...")
    time.sleep(5)
    
    # Stop Capture
    print("Stopping Capture...")
    capture.stop()
    
    # Verify DB
    conn = db.get_connection()
    events = conn.execute("SELECT * FROM events").fetchall()
    screenshots = conn.execute("SELECT * FROM screenshots").fetchall()
    conn.close()
    
    print(f"Events Captured: {len(events)}")
    print(f"Screenshots Captured: {len(screenshots)}")
    
    if len(screenshots) > 0:
        print("✅ Screenshots captured successfully.")
    else:
        print("❌ No screenshots found.")
        
    if len(events) > 0:
        print("✅ Events captured successfully.")
    else:
        print("❌ No events found (might be normal if no input was given).")
        
    print("Verification Complete.")

if __name__ == "__main__":
    verify()
