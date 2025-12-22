# capture.py
import time, os, json
from mss import mss
from PIL import Image, ImageDraw, ImageFont
from utils import get_timestamp_text, get_save_path

with open("config.json") as f:
    config = json.load(f)

interval = config["interval_sec"]
storage_path = config["storage_path"]

sct = mss()

while True:
    timestamp = get_timestamp_text()
    path = get_save_path(storage_path, timestamp)
    
    img = sct.grab(sct.monitors[1])
    img = Image.frombytes("RGB", img.size, img.rgb)
    
    # Draw timestamp
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(config["timestamp_font"], config["timestamp_size"])
    draw.text((img.width-200, img.height-30), timestamp, font=font, fill=tuple(config["timestamp_color"]))
    
    img.save(path)
    time.sleep(interval)
