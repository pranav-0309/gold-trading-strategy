"""Application settings loaded from ``backend/.env`` via pydantic-settings.

Field names are snake_case; pydantic-settings maps the upper-case environment
variables (``MT5_LOGIN`` → ``mt5_login``) case-insensitively. Secret-ish fields
set ``repr=False`` so an accidental ``repr(settings)`` never leaks credentials.
"""

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_DIR / ".env"

DEFAULT_TERMINAL_PATH = r"C:\Program Files\MetaTrader 5\terminal64.exe"

_OPTIONAL_FIELDS = (
    "mt5_login",
    "mt5_password",
    "mt5_server",
    "dashboard_token_secret",
)


class Settings(BaseSettings):
    """Runtime configuration for the backend.

    Values come from the environment and ``backend/.env`` (which wins over a
    missing variable, never over a real environment variable). Unknown keys in
    the env file are ignored so the file can be shared with other tooling.
    """

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")

    mt5_login: int | None = Field(
        default=None, description="MT5 account number; absent means use the terminal's session."
    )
    mt5_password: str | None = Field(default=None, repr=False, description="MT5 account password.")
    mt5_server: str | None = Field(default=None, description="MT5 broker server name.")
    mt5_terminal_path: str = Field(
        default=DEFAULT_TERMINAL_PATH, description="Path to terminal64.exe."
    )
    mt5_symbol_gold: str = Field(
        default="XAUUSD-VIP", description="Broker symbol used for gold (XAU/USD)."
    )
    mt5_symbol_dxy: str = Field(
        default="USDX.", description="Broker symbol used for the US dollar index (trailing dot)."
    )

    mongodb_uri: str = Field(
        default="mongodb://localhost:27017", description="MongoDB connection string."
    )
    mongodb_db: str = Field(default="gold_trading", description="MongoDB database name.")

    dashboard_username: str = Field(default="operator", description="Dashboard login username.")
    dashboard_password: str = Field(
        default="change_me", repr=False, description="Dashboard login password."
    )
    dashboard_token_secret: str | None = Field(
        default=None,
        repr=False,
        description="HMAC secret for dashboard tokens; derived from the password when unset.",
    )
    dashboard_token_ttl_hours: int = Field(
        default=12, description="Lifetime of an issued dashboard token, in hours."
    )

    cors_origins: str = Field(
        default="http://localhost:5173",
        description="Comma-separated list of allowed CORS origins.",
    )

    tick_poll_ms: int = Field(default=250, description="Tick poll interval for the MT5 worker.")
    raw_tick_ttl_days: int = Field(default=90, description="Retention for ticks_raw, in days.")
    account_snapshot_ms: int = Field(
        default=2000, description="Account/position snapshot emission cadence."
    )

    log_level: str = Field(default="INFO", description="Root logging level.")

    backtest_max_points: int = Field(
        default=2000, ge=2, description="Curve downsampling cap for backtest runs."
    )
    # No backtest_max_concurrent knob: the runner caps at one active run by
    # design (plan §9, §16 — full-history Backtrader runs are single-threaded
    # and memory-hungry; BacktestRunner.has_active → 409). A setting here
    # would be dead, so concurrency stays hardcoded in the runner.

    @field_validator(*_OPTIONAL_FIELDS, mode="before")
    @classmethod
    def _blank_means_unset(cls, value: Any) -> Any:
        """Treat an empty env value (``MT5_LOGIN=``) as absent rather than invalid."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        """Return ``cors_origins`` split on commas with whitespace trimmed."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached settings so the next ``get_settings()`` re-reads the env.

    Used by tests; production code never needs this.
    """
    get_settings.cache_clear()


__all__ = [
    "BACKEND_DIR",
    "DEFAULT_TERMINAL_PATH",
    "ENV_FILE",
    "Settings",
    "get_settings",
    "reset_settings_cache",
]
