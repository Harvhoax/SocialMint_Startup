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
    # Host names the internal dashboard answers to. It is meant for this computer only;
    # other names are refused so a web page can't reach it by DNS tricks.
    dashboard_hosts: list[str] = ["127.0.0.1", "localhost", "testserver"]
    # Approval reminders only go out between these local (IST) hours.
    reminder_hours: tuple[int, int] = (9, 21)
    # Approvals. Secrets come from .env only; never commit them.
    telegram_bot_token: str | None = None
    whatsapp_token: str | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_app_secret: str | None = None
    whatsapp_verify_token: str | None = None
    agency_name: str = "SocialMint"
    reminder_after_hours: float = 24.0
    escalate_after_hours: float = 48.0
    # Optional local LLM for feedback parsing (free): https://ollama.com
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str | None = None   # e.g. qwen2.5:3b ; unset = rules parser only
    feedback_stt_model: str = "whisper-small"  # voice notes; switch after the bake-off
    # Instagram publishing (official Graph API, free; app needs Meta review).
    # Tokens per client slug, JSON in .env: MINTFLOW_INSTAGRAM_TOKENS={"brew": "IGAA..."}
    instagram_tokens: dict[str, str] = {}
    instagram_login: str = "instagram"   # instagram (graph.instagram.com) | facebook
    instagram_graph_version: str = "v21.0"
    publish_retry_minutes: float = 15.0
    # Public address of `uvicorn mintflow.public:app` (e.g. a Cloudflare Tunnel URL).
    # Short links and QR codes point here. Local default works only on this PC.
    public_base_url: str = "http://127.0.0.1:8001"
    fonts_dir: Path = Path(__file__).resolve().parents[2] / "assets" / "fonts"


@lru_cache
def get_settings() -> Settings:
    return Settings()
