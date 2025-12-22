# tray.py
import pystray
from pystray import MenuItem as item
from PIL import Image

def open_viewer():
    import viewer
    viewer.run()

def pause_resume():
    print("Toggling capture pause...")  # integrate with capture module

def exit_app(icon, item):
    icon.stop()

icon_image = Image.open("icon.png")  # small tray icon
menu = (item('Open Viewer', open_viewer), item('Pause/Resume', pause_resume), item('Exit', exit_app))

icon = pystray.Icon("ScreenshotLogger", icon_image, "Screenshot Logger", menu)
icon.run()
