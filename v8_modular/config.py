import os
import json
import logging

class ConfigManager:
    def __init__(self, config_path="config.json"):
        self.config_path = config_path
        self.DEFAULT_CONFIG = {
            "base_folder": "",
            "screenshot_interval": 10,
            "min_free_space_gb": 10,
            "log_keys": True,
            "log_mouse": True,
            "log_overlay": True,
            "draw_timestamp": False,
            "webui_host": "127.0.0.1",
            "webui_port": 5000,
            "webui_username": "admin",
            "webui_password": "admin",
            "ocr_realtime": False,
            "heatmap_limit": 5000,
            "mouse_trail_thickness": 5,
            "mouse_trail_min_opacity": 10 # 0-100, percent
        }
        self.config = self.DEFAULT_CONFIG.copy()
        self.load()

    def load(self):
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r") as f:
                    loaded = json.load(f)
                    self.config.update(loaded)
            except Exception as e:
                logging.error(f"Failed to load config: {e}")

    def save(self):
        try:
            with open(self.config_path, "w") as f:
                json.dump(self.config, f, indent=4)
        except Exception as e:
            logging.error(f"Failed to save config: {e}")

    def get(self, key, default=None):
        return self.config.get(key, default)

    def set(self, key, value):
        self.config[key] = value
        self.save()

    def update(self, new_config):
        self.config.update(new_config)
        self.save()
