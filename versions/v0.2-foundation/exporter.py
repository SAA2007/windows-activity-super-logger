# exporter.py
from moviepy.editor import ImageSequenceClip

def export_timelapse(folder_path, output_path, fps=30):
    import os
    images = sorted([os.path.join(folder_path, f) for f in os.listdir(folder_path) if f.endswith(".png")])
    clip = ImageSequenceClip(images, fps=fps)
    clip.write_videofile(output_path)
