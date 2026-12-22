import os
import json
from pathlib import Path
from pydantic import BaseModel, Field

class AppConfig(BaseModel):
    base_folder: str = "data"
    webui_host: str = "127.0.0.1"
    webui_port: int = 8000
    capture_interval_sec: int = 10
    enable_ocr: bool = True
    encryption_key: str = "" # Should be a 32-byte base64 string or similar
    
    @classmethod
    def load(cls, path: str = "config.json") -> "AppConfig":
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return cls(**data)
        return cls()

    def save(self, path: str = "config.json"):
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.model_dump_json(indent=4))

# Global configuration instance
config = AppConfig.load()
