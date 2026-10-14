"""Configurazione da variabili d'ambiente / file .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    tz: str = "Europe/Rome"

    # Telegram
    telegram_bot_token: str = ""
    telegram_allowed_chat_id: int | None = None

    # OpenRouter (chiave condivisa dai due stadi se non specificato altrimenti)
    openrouter_api_key: str = ""

    # Stadio 1 – trascrizione (endpoint compatibile OpenAI /audio/transcriptions)
    stt_base_url: str = "https://openrouter.ai/api/v1"
    stt_api_key: str = ""
    stt_model: str = "openai/gpt-4o-mini-transcribe"
    stt_price_per_min: float = 0.003  # usato solo se l'API non restituisce il costo

    # Stadio 2 – LLM
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_api_key: str = ""
    llm_model: str = "google/gemini-2.5-flash-lite"
    llm_price_in_per_m: float = 0.10  # $/milione token input, stima di riserva
    llm_price_out_per_m: float = 0.40  # $/milione token output, stima di riserva

    # Comportamento
    notify_time: str = "08:45"
    default_alert_days: str = "3,1"
    keep_audio: bool = False
    max_audio_minutes: int = 10
    low_confidence_threshold: float = 0.7
    data_dir: Path = Path("/data")
    log_level: str = "INFO"
    backup_keep_days: int = 14

    # Interfaccia web
    web_enabled: bool = True
    web_host: str = "0.0.0.0"
    web_port: int = 8080

    @field_validator("telegram_allowed_chat_id", mode="before")
    @classmethod
    def _empty_chat_id(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def effective_stt_key(self) -> str:
        return self.stt_api_key or self.openrouter_api_key

    @property
    def effective_llm_key(self) -> str:
        return self.llm_api_key or self.openrouter_api_key

    @property
    def db_path(self) -> Path:
        return self.data_dir / "dispensa.db"

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backup"

    @property
    def heartbeat_path(self) -> Path:
        return self.data_dir / "heartbeat"


@lru_cache
def get_settings() -> Settings:
    return Settings()
