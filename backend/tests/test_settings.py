"""Tests for settings loading, env overrides, and CORS parsing."""

from pathlib import Path

import pytest

from app.settings import ENV_FILE, Settings, get_settings, reset_settings_cache


def test_defaults_load_without_an_env_file() -> None:
    settings = Settings(_env_file=None)
    assert settings.mt5_symbol_gold == "XAUUSD-VIP"
    assert settings.mt5_symbol_dxy == "USDX."
    assert settings.mongodb_uri == "mongodb://localhost:27017"
    assert settings.mongodb_db == "gold_trading"
    assert settings.dashboard_username == "operator"
    assert settings.dashboard_password == "change_me"
    assert settings.dashboard_token_secret is None
    assert settings.dashboard_token_ttl_hours == 12
    assert settings.tick_poll_ms == 250
    assert settings.raw_tick_ttl_days == 90
    assert settings.account_snapshot_ms == 2000
    assert settings.log_level == "INFO"
    assert settings.mt5_terminal_path == r"C:\Program Files\MetaTrader 5\terminal64.exe"
    assert settings.mt5_login is None


def test_env_file_is_resolved_next_to_the_backend_package() -> None:
    assert Path(__file__).resolve().parent.parent / ".env" == ENV_FILE


def test_cors_origin_list_splits_and_trims() -> None:
    settings = Settings(_env_file=None, cors_origins=" http://a.test ,http://b.test,  ")
    assert settings.cors_origin_list == ["http://a.test", "http://b.test"]


def test_cors_origin_list_single_value() -> None:
    settings = Settings(_env_file=None, cors_origins="http://localhost:5173")
    assert settings.cors_origin_list == ["http://localhost:5173"]


def test_cors_origin_list_ignores_blank_input() -> None:
    assert Settings(_env_file=None, cors_origins="").cors_origin_list == []


def test_env_override_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONGODB_DB", "override_db")
    monkeypatch.setenv("TICK_POLL_MS", "100")
    monkeypatch.setenv("MT5_SYMBOL_DXY", "USDX.CUSTOM")
    settings = Settings(_env_file=None)
    assert settings.mongodb_db == "override_db"
    assert settings.tick_poll_ms == 100
    assert settings.mt5_symbol_dxy == "USDX.CUSTOM"


def test_get_settings_is_cached_until_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    reset_settings_cache()
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    first = get_settings()
    assert first.log_level == "DEBUG"
    assert get_settings() is first
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    assert get_settings().log_level == "DEBUG"
    reset_settings_cache()
    assert get_settings().log_level == "WARNING"


def test_settings_do_not_leak_secrets_in_repr() -> None:
    settings = Settings(
        _env_file=None,
        mt5_password="super-secret",
        dashboard_password="also-secret",
        dashboard_token_secret="token-secret",
    )
    rendered = repr(settings)
    assert "super-secret" not in rendered
    assert "also-secret" not in rendered
    assert "token-secret" not in rendered


def test_login_is_coerced_to_int_from_env_string(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MT5_LOGIN", "1147396")
    assert Settings(_env_file=None).mt5_login == 1147396


def test_blank_env_values_are_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """``MT5_LOGIN=`` in a .env must not fail int parsing (it means "not configured")."""
    monkeypatch.setenv("MT5_LOGIN", "")
    monkeypatch.setenv("MT5_PASSWORD", "")
    monkeypatch.setenv("MT5_SERVER", "")
    monkeypatch.setenv("DASHBOARD_TOKEN_SECRET", "")
    settings = Settings(_env_file=None)
    assert settings.mt5_login is None
    assert settings.mt5_password is None
    assert settings.mt5_server is None
    assert settings.dashboard_token_secret is None


def test_phase4_defaults_match_the_plan() -> None:
    settings = Settings(_env_file=None)
    assert settings.openrouter_api_key is None
    assert settings.openrouter_base_url == "https://openrouter.ai/api/v1"
    assert settings.openrouter_timeout_s == 60.0
    assert settings.ai_gateway_api_key is None
    assert settings.ai_gateway_base_url == "https://ai-gateway.vercel.sh/v1"
    assert settings.agent_default_model == "zai/glm-5.3-flash"
    assert settings.agent_reasoning_technical == "high"
    assert settings.agent_reasoning_forecast == "high"
    assert settings.agent_reasoning_macro == "high"
    assert settings.agent_reasoning_trader == "high"
    assert settings.agent_model_technical is None
    assert settings.agent_model_forecast is None
    assert settings.agent_model_macro is None
    assert settings.agent_model_trader is None
    assert settings.currents_api_key is None
    assert settings.currents_cache_minutes == 60
    assert settings.calendar_feed_url == "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    assert settings.calendar_refresh_hours == 6.0
    assert settings.calendar_max_age_hours == 48.0
    assert settings.calendar_block_minutes_before == 30
    assert settings.calendar_block_minutes_after == 30
    assert settings.timesfm_model_id == "google/timesfm-3.0-pytorch"
    assert settings.timesfm_context_bars == 512
    assert settings.timesfm_horizon_bars == 12
    assert settings.timesfm_quantiles == "0.1,0.5,0.9"
    assert settings.pipeline_max_concurrent == 1
    assert settings.llm_price_per_1k_prompt == 0.003
    assert settings.llm_price_per_1k_completion == 0.015


def test_phase4_env_overrides_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_DEFAULT_MODEL", "provider/custom-model")
    monkeypatch.setenv("AGENT_MODEL_TRADER", "provider/trader-model")
    monkeypatch.setenv("OPENROUTER_TIMEOUT_S", "30")
    monkeypatch.setenv("TIMESFM_HORIZON_BARS", "6")
    settings = Settings(_env_file=None)
    assert settings.agent_default_model == "provider/custom-model"
    assert settings.agent_model_trader == "provider/trader-model"
    assert settings.openrouter_timeout_s == 30.0
    assert settings.timesfm_horizon_bars == 6


def test_phase4_blank_keys_are_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "")
    monkeypatch.setenv("CURRENTS_API_KEY", "")
    monkeypatch.setenv("AGENT_MODEL_MACRO", "")
    monkeypatch.setenv("AGENT_REASONING_MACRO", "")
    settings = Settings(_env_file=None)
    assert settings.openrouter_api_key is None
    assert settings.ai_gateway_api_key is None
    assert settings.currents_api_key is None
    assert settings.agent_model_macro is None
    assert settings.agent_reasoning_macro == "high"


def test_phase4_secrets_not_in_repr() -> None:
    settings = Settings(
        _env_file=None,
        openrouter_api_key="sk-or-secret",
        ai_gateway_api_key="sk-gw-secret",
        currents_api_key="currents-secret",
    )
    rendered = repr(settings)
    assert "sk-or-secret" not in rendered
    assert "sk-gw-secret" not in rendered
    assert "currents-secret" not in rendered
