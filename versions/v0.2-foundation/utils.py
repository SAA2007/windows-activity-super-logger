# utils.py
from datetime import datetime
import os

def get_timestamp_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def get_save_path(base_path, timestamp):
    date_folder = os.path.join(base_path, timestamp.split(" ")[0])
    hour_folder = os.path.join(date_folder, timestamp.split(" ")[1].split(":")[0])
    os.makedirs(hour_folder, exist_ok=True)
    return os.path.join(hour_folder, f"{timestamp.replace(':','-')}.png")

def load_screenshot_list():
    # return sorted list of screenshot paths
    pass

def show_image(canvas, image_path):
    # display on canvas
    pass
