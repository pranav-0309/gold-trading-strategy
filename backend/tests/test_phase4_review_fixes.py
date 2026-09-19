"""Regression tests for the Phase 4 code-review findings (I1–I7, S1–S4, minors).

Each test names the finding it pins so a future refactor that reopens a hole
fails loudly: racy single-flight (I1), prompt-only ATR math (I2), TP-side
validity (I3), Settings wiring (I4), early-exit provenance (I5), singleton
drift (I6), 202 trigger protocol (I7 — covered in test_routes_agents),
sanitized provenance (S1), oversized LLM bodies (S3), and the degraded-forecast
validity counting (minor 4). No network, no weights, no live MT5.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest
from test_agents_nodes import (
    make_bar_bundle,
    make_calendar,
    make_forecast_failed,
    make_forecast_ok,
    make_news,
    make_risk_inputs,
    make_setup,
    script_forecast_ok,
)
from test_pipeline_runner import FakeDB

from app.agents.risk_node import run_risk
from app.agents.trader import TraderConfig, expected_sl_tp, validate_trader_levels
from app.agents.trader import run_trader as _run_trader
from app.forecast.timesfm_service import get_singleton, reset_singleton
from app.forecast.windows import ForecastConfig
from app.llm.config import AgentLLMConfig
from app.llm.fake import FakeLLM
from app.llm.parsing import MalformedResponse, parse_trader
from app.services.pipeline import (
    PipelineBusyError,
    default_trader_config,
    resolve_phase4_configs,
    run_pipeline_for_setup,
)
from app.settings import Settings
from app.strategy.params import StrategyParams


def _harness(**overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "db": FakeDB(),
        "llm": FakeLLM(),
        "forecast": make_forecast_ok(),
        "calendar_snapshot": make_calendar(),
        "news": make_news(),
        "risk_inputs": make_risk_inputs(),
    }
    kwargs.update(overrides)
    if isinstance(kwargs.get("llm"), FakeLLM):
        # Forecast runs the calculator tool loop: script one exact call so
        # the node stays valid (fail_with timeouts still take precedence).
        script_forecast_ok(kwargs["llm"])
    return kwargs


def _trade_body(entry: float, sl: float, tp: float, direction: str = "long") -> str:
    return json.dumps(
        {
            "decision": "trade",
            "direction": direction,
            "entry": entry,
            "sl": sl,
            "tp": tp,
            "confidence": 0.7,
            "rationale": "Review-fix fixture.",
        }
    )


# --- I1: concurrent triggers fail fast ---------------------------------------


async def test_concurrent_second_trigger_raises_without_waiting() -> None:
    """Two overlapping runs: the loser gets PipelineBusyError while held (I1)."""
    started = asyncio.Event()
    release = asyncio.Event()
    inner = FakeLLM()

    async def slow_chat(agent: str, system: str, user: str) -> Any:
        started.set()
        await release.wait()
        return await inner.chat_json(agent, system, user)

    class SlowLLM:
        async def chat_json(self, agent: str, system: str, user: str) -> Any:
            return await slow_chat(agent, system, user)

    first_harness = _harness(llm=SlowLLM())  # type: ignore[arg-type]
    setup, bars = make_setup(), make_bar_bundle()
    first = asyncio.ensure_future(run_pipeline_for_setup(setup, bars, **first_harness))
    await started.wait()
    with pytest.raises(PipelineBusyError):
        await run_pipeline_for_setup(setup, bars, **_harness())
    release.set()
    summary = await first
    assert summary.outcome == "trade"


# --- I2: ATR math is enforced, bound to versioned constants ------------------


def test_validate_trader_levels_accepts_atr_consistent_proposal() -> None:
    assert (
        validate_trader_levels("long", 2650.0, 2647.0, 2656.0, 2.0, TraderConfig())
        is None
    )


def test_validate_trader_levels_rejects_hallucinated_stop() -> None:
    reason = validate_trader_levels("long", 2650.0, 2000.0, 2656.0, 2.0, TraderConfig())
    assert reason is not None and "SL distance" in reason


def test_default_trader_config_matches_strategy_params() -> None:
    """from_strategy_params has a production caller; constants cannot drift (I2)."""
    assert default_trader_config() == TraderConfig.from_strategy_params(StrategyParams())
    assert default_trader_config().atr_sl_multiplier == 1.5
    assert default_trader_config().risk_reward == 2.0


async def test_trader_node_rejects_atr_deviation_fail_closed() -> None:
    """A degenerate detector ATR (<= 0) breaks engine levels → abstain (I2).

    The LLM no longer sends prices (deterministic engine levels), so the
    fail-closed path is exercised via a bad ATR: ``sl == entry`` fails the
    side check. The pure guard still rejects hallucinated LLM-style numbers
    when checked directly.
    """
    from app.agents.forecast_node import run_forecast
    from app.agents.macro import run_macro
    from app.agents.technical import run_technical

    llm = FakeLLM()
    script_forecast_ok(llm)
    technical = await run_technical(make_bar_bundle(), llm, AgentLLMConfig())
    forecast = await run_forecast(make_forecast_ok(), llm, AgentLLMConfig())
    macro = await run_macro(make_calendar(), make_news(), llm, AgentLLMConfig())
    bad_setup = replace(make_setup(), atr=0.0)
    result = await _run_trader(technical, forecast, macro, bad_setup, llm, AgentLLMConfig())
    assert result.proposal.decision == "pass"
    assert result.proposal.reason == "trader-unavailable"
    assert result.step.error_code == "invalid-sltp"
    # The pure cross-check is unchanged: a 650-wide hallucinated stop fails it.
    assert (
        validate_trader_levels("long", 2650.0, 2000.0, 2656.0, 2.0, TraderConfig())
        is not None
    )


# --- I3: TP-side validity -----------------------------------------------------


async def test_trader_node_ignores_llm_levels_uses_engine() -> None:
    """LLM-sent prices (even a wrong-side TP) never flow through (I3).

    The engine owns entry/SL/TP from trigger price + ATR math; the LLM body
    contributes direction/conviction only. The pure guard still rejects such
    numbers when checked directly, and the risk node re-checks TP side.
    """
    from app.agents.forecast_node import run_forecast
    from app.agents.macro import run_macro
    from app.agents.technical import run_technical

    llm = FakeLLM()
    script_forecast_ok(llm)
    technical = await run_technical(make_bar_bundle(), llm, AgentLLMConfig())
    forecast = await run_forecast(make_forecast_ok(), llm, AgentLLMConfig())
    macro = await run_macro(make_calendar(), make_news(), llm, AgentLLMConfig())
    llm.script("trader", _trade_body(2650.0, 2647.0, 2640.0))
    result = await _run_trader(technical, forecast, macro, make_setup(), llm, AgentLLMConfig())
    assert result.proposal.decision == "trade"
    expected_sl, expected_tp = expected_sl_tp("long", 2650.0, 2.0, TraderConfig())
    assert (result.proposal.sl, result.proposal.tp) == (expected_sl, expected_tp)
    assert result.step.output["levels_source"] == "deterministic"
    assert (
        validate_trader_levels("long", 2650.0, 2647.0, 2640.0, 2.0, TraderConfig())
        is not None
    )


def test_risk_node_rejects_wrong_side_tp_defense_in_depth() -> None:
    """run_risk re-checks TP side for direct callers that bypass the trader (I3)."""
    assert (
        run_risk(
            {"decision": "trade", "direction": "long", "entry": 2650.0,
             "sl": 2647.0, "tp": 2640.0},
            make_risk_inputs(),
        ).reason
        == "invalid-proposal-tp-side"
    )
    assert (
        run_risk(
            {"decision": "trade", "direction": "short", "entry": 2650.0,
             "sl": 2653.0, "tp": 2660.0},
            make_risk_inputs(),
        ).reason
        == "invalid-proposal-tp-side"
    )


# --- I4: Settings wiring ------------------------------------------------------


def test_resolve_phase4_configs_with_exa_appends_exa_config() -> None:
    """The 6-tuple carries the Exa tool config; the 5-tuple stays for compat."""
    from app.services.pipeline import resolve_phase4_configs_with_exa

    settings = Settings(_env_file=None)
    wired = resolve_phase4_configs_with_exa(settings)
    assert len(wired) == 6
    exa_cfg = wired[5]
    assert exa_cfg.max_results == settings.exa_max_results
    assert exa_cfg.max_age_hours == settings.exa_max_age_hours
    assert exa_cfg.max_fetch_urls == settings.exa_max_fetch_urls
    assert exa_cfg.cache_minutes == settings.exa_cache_minutes


def test_resolve_phase4_configs_reads_settings_not_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production configs come from Settings even when env disagrees (I4)."""
    monkeypatch.setenv("AGENT_DEFAULT_MODEL", "env-model/should-lose")
    monkeypatch.setenv("TIMESFM_CONTEXT_BARS", "123")
    settings = Settings(
        _env_file=None,
        agent_default_model="settings-model/wins",
        timesfm_context_bars=64,
        timesfm_horizon_bars=6,
        timesfm_quantiles="0.2,0.5,0.8",
        timesfm_model_id="custom/checkpoint",
        mt5_symbol_gold="GOLD-TEST",
        mt5_symbol_dxy="DXY-TEST",
        currents_cache_minutes=15,
        calendar_refresh_hours=2.0,
        calendar_max_age_hours=12.0,
        calendar_block_minutes_before=10,
        calendar_block_minutes_after=20,
    )
    llm_cfg, fc_cfg, cal_cfg, win_cfg, cur_cfg = resolve_phase4_configs(settings)
    assert llm_cfg.default_model == "settings-model/wins"
    assert fc_cfg.context_bars == 64
    assert fc_cfg.horizon_bars == 6
    assert fc_cfg.quantile_levels == (0.2, 0.5, 0.8)
    assert fc_cfg.model_id == "custom/checkpoint"
    assert fc_cfg.gold_symbol == "GOLD-TEST"
    assert cur_cfg.cache_minutes == 15
    assert cal_cfg.refresh_hours == 2.0
    assert (win_cfg.block_minutes_before, win_cfg.block_minutes_after) == (10, 20)


# --- I5: early-exit measures instead of asserting ------------------------------


async def test_no_key_run_still_persists_forecast_with_measured_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """llm-unavailable short-circuits AFTER freeze: forecast persisted (I5)."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    harness = _harness()
    del harness["llm"]
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    assert summary.outcome == "pass"
    assert summary.reason == "llm-unavailable"
    assert len(harness["db"]["predictions"].documents) == 1
    # Injected healthy forecast/calendar/news were measured, not asserted-degraded.
    assert summary.forecast_degraded is False
    assert summary.calendar_stale is False
    assert summary.news_degraded is False


# --- I6: singleton rebuilds on drift ------------------------------------------


def test_timesfm_singleton_rebuilds_on_config_drift() -> None:
    reset_singleton()
    try:
        first = get_singleton(ForecastConfig(model_id="model-a"))
        same = get_singleton(ForecastConfig(model_id="model-a"))
        assert same is first
        rebuilt = get_singleton(ForecastConfig(model_id="model-b"))
        assert rebuilt is not first
        assert rebuilt.config.model_id == "model-b"
    finally:
        reset_singleton()


# --- S3: oversized LLM bodies --------------------------------------------------


def test_oversize_trader_body_rejected() -> None:
    from app.llm.parsing import MAX_LLM_RAW_CHARS

    body = '{"decision": "pass", "direction": "none", "confidence": 0.1, "rationale": "x"'
    body += " " * (MAX_LLM_RAW_CHARS + 1) + "}"
    try:
        parse_trader(body)
    except MalformedResponse as exc:
        assert "exceeds" in exc.reason
    else:
        raise AssertionError("oversize body must raise MalformedResponse")


# --- Minor 4: degraded forecast counts as a valid analyst ----------------------


async def test_degraded_forecast_stub_counts_as_valid_analyst() -> None:
    """Forecast-error stub + 2 analysts down still lets the trader proceed."""
    from app.agents.forecast_node import run_forecast
    from app.agents.macro import run_macro
    from app.agents.technical import run_technical

    llm = FakeLLM()
    llm.script_timeout("technical")
    llm.script_timeout("macro")
    technical = await run_technical(make_bar_bundle(), llm, AgentLLMConfig())
    forecast = await run_forecast(make_forecast_failed(), llm, AgentLLMConfig())
    assert forecast.output is not None  # max-uncertainty stub, error_code=None
    assert forecast.error_code is None
    macro = await run_macro(make_calendar(), make_news(), llm, AgentLLMConfig())
    result = await _run_trader(technical, forecast, macro, make_setup(), llm, AgentLLMConfig())
    # Not all-None → the llm-unavailable gate must NOT fire; the trader spends a call.
    assert result.proposal.reason != "llm-unavailable"
    assert any(call[0] == "trader" for call in llm.calls)

