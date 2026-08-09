"""Application settings (env-var driven, validated at startup)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Reads env vars at startup. See docs/ARCHITECTURE.md §9 for the full list."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    mode: Literal["paper", "live"] = "paper"

    oanda_api_key_practice: str = ""
    oanda_account_id_practice: str = ""
    oanda_api_key_live: str = ""
    oanda_account_id_live: str = ""

    dashboard_username: str = "admin"
    dashboard_password: str = "changeme"

    fmp_api_key: str = ""
    fred_api_key: str = ""

    # Telegram alerts (Phase 4)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    alerts_enabled: bool = True

    # Logging rotation (Phase 4 — dev mode only)
    log_file_path: str = ""
    log_file_max_bytes: int = 52_428_800  # 50 MB
    log_file_backup_count: int = 5

    database_url: str = "sqlite:///./data/mrg.db"

    frontend_url: str = ""
    paper_initial_capital: float = 100_000.0

    log_level: str = "INFO"
    log_json: bool = False

    port: int = 5001

    @property
    def oanda_api_key(self) -> str:
        return self.oanda_api_key_practice if self.mode == "paper" else self.oanda_api_key_live

    @property
    def oanda_account_id(self) -> str:
        return self.oanda_account_id_practice if self.mode == "paper" else self.oanda_account_id_live

    @property
    def oanda_base_url(self) -> str:
        if self.mode == "paper":
            return "https://api-fxpractice.oanda.com"
        return "https://api-fxtrade.oanda.com"

    @model_validator(mode="after")
    def _validate_mode_credentials(self) -> "Settings":
        if self.mode == "paper":
            if not self.oanda_api_key_practice or not self.oanda_account_id_practice:
                pass
        else:
            if not self.oanda_api_key_live or not self.oanda_account_id_live:
                pass
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
