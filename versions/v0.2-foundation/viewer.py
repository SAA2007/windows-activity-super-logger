# viewer.py
import tkinter as tk
from customtkinter import CTk, CTkButton, CTkSlider
from utils import load_screenshot_list, show_image

def run():
    root = CTk()
    root.title("Screenshot Replay")
    
    # Display area
    canvas = tk.Canvas(root, width=1280, height=720)
    canvas.pack()
    
    screenshots = load_screenshot_list()
    index = 0
    speed = 1  # screenshots/sec

    def next_frame():
        nonlocal index
        show_image(canvas, screenshots[index])
        index = (index+1) % len(screenshots)
        root.after(int(1000/speed), next_frame)
    
    next_frame()
    root.mainloop()
