from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MINTFLOW_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./data/mintflow.db"
    storage_dir: Path = Path("./data/storage")
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    proxy_height: int = 1920
    proxy_width: int = 1080
    proxy_fps: int = 30
    fonts_dir: Path = Path(__file__).resolve().parents[2] / "assets" / "fonts"


@lru_cache
def get_settings() -> Settings:
    return Settings()
