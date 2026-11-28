from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KFM_", env_file=".env", extra="ignore")

    db_path: Path = Path("data/kfm.db")
    # seconds between two status queries per printer (Moonraker /printer/objects/query)
    poll_seconds: float = 2.0
    # an offline printer is retried less often, so a switched-off printer costs nothing
    offline_poll_seconds: float = 15.0
    request_timeout: float = 5.0
    # largest G-code upload through the web UI, in MB
    max_upload_mb: int = 1024

    # notifications through a Telegram bot (app/notify.py)
    telegram_token: str = ""
    telegram_chat_id: str = ""
    # print finished / failed / paused / printer went offline: all | failures | off
    notify: Literal["off", "failures", "all"] = "all"
    notify_language: str = "en"

    # web UI login, set with: venv/bin/python -m app.passwd
    auth_file: Path = Path("data/auth.json")
    secret_file: Path = Path("data/secret.key")
    session_hours: int = 12
    auth_disabled: bool = False
    cookie_secure: bool = False

    # true = simulated printers, no network (for UI development)
    demo: bool = False

    @model_validator(mode="after")
    def _check(self):
        import re

        if not 0.5 <= self.poll_seconds <= 60:
            raise ValueError("KFM_POLL_SECONDS must be between 0.5 and 60")
        if self.offline_poll_seconds < self.poll_seconds:
            raise ValueError("KFM_OFFLINE_POLL_SECONDS must not be smaller than KFM_POLL_SECONDS")
        if self.telegram_token and not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", self.telegram_token):
            raise ValueError("KFM_TELEGRAM_TOKEN looks wrong - it is like 123456789:AAH… (from @BotFather)")
        if self.telegram_chat_id and not re.fullmatch(r"-?\d+|@[A-Za-z][A-Za-z0-9_]{4,}", self.telegram_chat_id):
            raise ValueError("KFM_TELEGRAM_CHAT_ID: a number (groups are negative) or @channelname")
        from .i18n import languages

        if self.notify_language not in languages():
            raise ValueError(f"KFM_NOTIFY_LANGUAGE: one of {', '.join(languages())}")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
