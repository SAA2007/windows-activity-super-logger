# setup.py
import json
import os

def run_setup():
    print("Welcome to Screenshot Logger Setup!")
    interval = int(input("Enter screenshot interval (sec): "))
    path = input("Enter storage path (default D:\\Screenshots): ") or "D:\\Screenshots"
    
    config = {
        "interval_sec": interval,
        "storage_path": path,
        "max_days": 90,
        "timestamp_font": "Arial",
        "timestamp_size": 18,
        "timestamp_color": [255,255,255,128],
        "tray_icon": True
    }

    os.makedirs(path, exist_ok=True)
    with open("config.json", "w") as f:
        json.dump(config, f, indent=4)
    print("Setup complete!")

if __name__ == "__main__":
    run_setup()
