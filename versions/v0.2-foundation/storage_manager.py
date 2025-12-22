# storage_manager.py
import os, json, shutil
from datetime import datetime, timedelta

with open("config.json") as f:
    config = json.load(f)

storage_path = config["storage_path"]
max_days = config["max_days"]

def cleanup():
    cutoff = datetime.now() - timedelta(days=max_days)
    for folder in os.listdir(storage_path):
        folder_path = os.path.join(storage_path, folder)
        if os.path.isdir(folder_path):
            folder_date = datetime.strptime(folder, "%Y-%m-%d")
            if folder_date < cutoff:
                shutil.rmtree(folder_path)
