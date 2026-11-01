"""Application settings loaded from ``backend/.env`` via pydantic-settings.

Field names are snake_case; pydantic-settings maps the upper-case environment
variables (``MT5_LOGIN`` → ``mt5_login``) case-insensitively. Secret-ish fields
set ``repr=False`` so an accidental ``repr(settings)`` never leaks credentials.
"""

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_DIR / ".env"

DEFAULT_TERMINAL_PATH = r"C:\Program Files\MetaTrader 5\terminal64.exe"

_OPTIONAL_FIELDS = (
    "mt5_login",
    "mt5_password",
    "mt5_server",
    "dashboard_token_secret",
    "openrouter_api_key",
    "ai_gateway_api_key",
    "agent_model_technical",
    "agent_model_forecast",
    "agent_model_macro",
    "agent_model_trader",
    "agent_reasoning_technical",
    "agent_reasoning_forecast",
    "agent_reasoning_macro",
    "agent_reasoning_trader",
    "exa_api_key",
    "telegram_bot_token",
    "telegram_chat_id",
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
    mt5_server_utc_offset_hours: float = Field(
        default=0.0,
        ge=-12.0,
        le=14.0,
        description=(
            "Hours the broker server clock runs ahead of UTC (VT Markets demo is +3 in "
            "US summer and +2 in US winter). "
            "Subtracted from every broker timestamp on ingress so ticks, bars, deals and "
            "session/news windows all share the true UTC base. Set 0 only for a UTC server."
        ),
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

    # --- Phase 4: AI integration (plan §11) ---
    # LLM transport (Vercel AI Gateway OpenAI-compatible endpoint; model strings
    # stay opaque `provider/model` so switching models is a config edit).
    # The ``openrouter_*`` fields are deprecated aliases kept for backward
    # compatibility; prefer the ``ai_gateway_*`` equivalents.
    openrouter_api_key: str | None = Field(
        default=None,
        repr=False,
        description="Deprecated alias for ai_gateway_api_key; pipeline runs fail without a key.",
    )
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1",
        description=(
            "Deprecated alias for ai_gateway_base_url. Operator-owned knob: only the "
            "default endpoint or an explicitly allowlisted mirror may be configured."
        ),
    )
    ai_gateway_api_key: str | None = Field(
        default=None, repr=False, description="Vercel AI Gateway API key; pipeline runs fail without it."
    )
    ai_gateway_base_url: str = Field(
        default="https://ai-gateway.vercel.sh/v1",
        description=(
            "Vercel AI Gateway base URL. Operator-owned knob: only the default "
            "endpoint or an explicitly allowlisted mirror may be configured."
        ),
    )
    openrouter_timeout_s: float = Field(
        default=60.0, description="OpenRouter chat request timeout, in seconds."
    )
    agent_default_model: str = Field(
        default="zai/glm-5.3-flash",
        description="Plan-pinned default model for all four LLM agents (config edit to change).",
    )
    agent_model_technical: str | None = Field(
        default=None, description="Per-agent override; falls back to agent_default_model."
    )
    agent_model_forecast: str | None = Field(
        default=None, description="Per-agent override; falls back to agent_default_model."
    )
    agent_model_macro: str | None = Field(
        default=None, description="Per-agent override; falls back to agent_default_model."
    )
    agent_model_trader: str | None = Field(
        default=None, description="Per-agent override; falls back to agent_default_model."
    )
    agent_reasoning_technical: str = Field(
        default="high", description="Reasoning effort for the Technical agent."
    )
    agent_reasoning_forecast: str = Field(
        default="high", description="Reasoning effort for the Forecast agent."
    )
    agent_reasoning_macro: str = Field(
        default="high", description="Reasoning effort for the Macro agent."
    )
    agent_reasoning_trader: str = Field(
        default="high", description="Reasoning effort for the Trader agent."
    )
    #: Jev exit judge (P2-2). Reuse AI_GATEWAY_API_KEY; the model is pinned.
    exit_judge_model: str = Field(
        default="typesafe-ai/jev-1.14.0", description="Pinned TypeSafe System One model."
    )
    exit_judge_base_url: str = Field(
        default="https://ai-gateway.vercel.sh/typesafe",
        description="TypeSafe-compatible base URL (Vercel AI Gateway).",
    )
    exit_judge_timeout_s: float = Field(
        default=2.0, gt=0, description="Per-call Jev timeout, in seconds."
    )

    #: Operator notifications (trade open/close). Absent credentials disable it.
    telegram_bot_token: str | None = Field(
        default=None, repr=False, description="Telegram bot token; absent disables notifications."
    )
    telegram_chat_id: str | None = Field(
        default=None, description="Telegram chat id that receives trade notifications."
    )
    telegram_timeout_s: float = Field(
        default=5.0, gt=0, description="Per-message Telegram timeout, in seconds."
    )

    # Macro ingestion via Exa MCP (plan §4 Phase A, §5 A4).
    exa_api_key: str | None = Field(
        default=None, repr=False, description="Exa API key; absent means degraded macro path."
    )
    exa_mcp_url: str = Field(
        default="https://mcp.exa.ai/mcp?tools=web_search_exa,web_fetch_exa,web_search_advanced_exa",
        description=(
            "Exa MCP endpoint URL. Operator-owned SSRF knob: "
            "only the default endpoint or an explicitly allowlisted mirror may be "
            "configured here (Phase 6 UI must enforce the allowlist)."
        ),
    )
    exa_cache_minutes: int = Field(
        default=30, description="Macro result cache window, in minutes."
    )
    exa_max_results: int = Field(
        default=10, description="Max Exa search results per query."
    )
    exa_max_age_hours: int = Field(
        default=48, description="Max age of Exa search results, in hours."
    )
    exa_max_fetch_urls: int = Field(
        default=3, description="Max URLs fetched per Exa macro run."
    )
    macro_max_tool_iters: int = Field(
        default=4, description="Max tool iterations for the Macro agent."
    )
    forecast_max_tool_iters: int = Field(
        default=2, description="Max tool iterations for the Forecast agent."
    )

    # Economic calendar (Faireconomy weekly feed, file+Mongo cached, plan §6.1).
    calendar_feed_url: str = Field(
        default="https://nfs.faireconomy.media/ff_calendar_thisweek.json",
        description=(
            "Faireconomy weekly calendar feed URL. Operator-owned SSRF knob: "
            "only the default feed or an explicitly allowlisted mirror may be "
            "configured here (Phase 6 UI must enforce the allowlist); the "
            "fetch itself is byte-capped and content-type-checked."
        ),
    )
    calendar_refresh_hours: float = Field(
        default=6.0, description="Minimum interval between live calendar fetches, in hours."
    )
    calendar_max_age_hours: float = Field(
        default=48.0, description="Last-good calendar copy older than this flags calendarStale."
    )
    calendar_block_minutes_before: int = Field(
        default=30, description="No-trade window before a high-impact release, in minutes."
    )
    calendar_block_minutes_after: int = Field(
        default=30, description="No-trade window after a high-impact release, in minutes."
    )

    # TimesFM forecasting (plan §5).
    timesfm_model_id: str = Field(
        default="google/timesfm-3.0-pytorch", description="TimesFM checkpoint id."
    )
    timesfm_context_bars: int = Field(
        default=512, description="M15 context window length, in bars."
    )
    timesfm_horizon_bars: int = Field(
        default=12, description="Forecast horizon, in M15 bars."
    )
    timesfm_quantiles: str = Field(
        default="0.1,0.5,0.9", description="Comma-separated quantiles to store per step."
    )

    # Pipeline runner (plan §9). Wired in run_pipeline_for_setup: v1 enforces
    # single-flight (overlaps return 409); values != 1 warn and still enforce.
    pipeline_max_concurrent: int = Field(
        default=1, description="Single-flight cap: 1 active pipeline run; overlaps return 409."
    )

    # Cost accounting estimates. Calibrated 2026-09-26 against gateway-actual
    # cost_usd for the current models (zai/glm-5.3-flash default) — mirrors
    # PRICE_PER_1K_* in app/llm/config.py so Settings and AgentLLMConfig agree.
    llm_price_per_1k_prompt: float = Field(
        default=0.00015, description="Estimated USD per 1K prompt tokens."
    )
    llm_price_per_1k_completion: float = Field(
        default=0.0005, description="Estimated USD per 1K completion tokens."
    )

    # --- Phase 5: live loop equity engine (plan §8, §11) ---
    equity_persist_interval_s: float = Field(
        default=5.0, gt=0, description="Throttled equity_curve write cadence, in seconds."
    )
    equity_reconcile_interval_s: float = Field(
        default=60.0, gt=0, description="Broker-truth equity reconcile cadence, in seconds."
    )
    equity_drift_warn_pct: float = Field(
        default=1.0, ge=0, description="Live-vs-broker equity drift warning threshold, in percent."
    )

    # --- Phase 5: live loop scheduler/watchdog/orders (plan §5, §9, §11) ---
    # WEEKEND_FLAT/FRIDAY_CUTOFF intentionally not re-declared here: the loop
    # reads the Phase 3 RiskConfig values, never its own copies.
    loop_poll_interval_s: float = Field(
        default=5.0, gt=0, description="Live-loop scheduler poll cadence, in seconds."
    )
    loop_bar_count: int = Field(
        default=300,
        ge=1,
        description=(
            "Bars fetched per timeframe per loop poll. Must exceed the retained "
            "window (200) so the cold start seeds a full window: an under-seeded "
            "H4 EMA reads neutral for days after a restart and no setup ever fires."
        ),
    )
    loop_window_bars: int = Field(
        default=200,
        ge=1,
        description="Closed bars retained per timeframe for the live detector windows.",
    )
    loop_enabled: bool = Field(
        default=True,
        description="False keeps the loop task installed but idle, so the API runs loop-free.",
    )
    max_entry_slippage_points: float = Field(
        default=20.0,
        ge=0,
        description="Adverse entry-slippage budget in points; favorable moves are allowed.",
    )
    loop_stall_ms: int = Field(
        default=30_000,
        ge=1,
        description="Heartbeat older than this (ms) means the loop task stalled.",
    )
    broker_unavailable_halt_cycles: int = Field(
        default=3, ge=1, description="Consecutive BrokerUnavailable cycles before entries halt."
    )
    parity_mismatch_halt_count: int = Field(
        default=3,
        ge=1,
        description="Consecutive bar-parity mismatches before entries halt (check enabled only).",
    )
    parity_check_enabled: bool = Field(
        default=False,
        description=(
            "Enable the polled-vs-stored M15 bar parity check. Default False: the two "
            "series have different provenance (broker tick_volume + OHLC vs locally "
            "aggregated sampled-tick bars) so a healthy feed still drifts, and the "
            "latched halt would silently block every entry. Leave off unless "
            "auditing the aggregator."
        ),
    )

    @field_validator(*_OPTIONAL_FIELDS, mode="before")
    @classmethod
    def _blank_means_unset(cls, value: Any, info: ValidationInfo) -> Any:
        """Treat an empty env value (``MT5_LOGIN=``) as absent rather than invalid.

        The ``agent_reasoning_*`` fields are non-optional (default ``"high"``),
        so a blank value falls back to the default instead of ``None``.
        """
        if isinstance(value, str) and not value.strip():
            if info.field_name.startswith("agent_reasoning_"):
                return "high"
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
