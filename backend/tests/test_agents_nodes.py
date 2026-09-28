"""Node unit tests for the Phase 4 agent pipeline (plan §13, steps 7–8).

Covers: indicator reuse (no private recompute), uncertainty pinning on
forecast failure, degraded-input reporting, trader schema + ATR math, risk
sizing/veto parity with direct engine calls, and the risk-node LLM-purity
import-graph assertion. No network, no weights, no live MT5, no real keys —
all LLM traffic goes through ``FakeLLM``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.agents.forecast_node import (
    band_width_percentile,
    build_forecast_summary,
    compute_expected_move_pct,
    run_forecast,
    terminal_band_width,
)
from app.agents.macro import build_calendar_status, build_headlines_text, run_macro
from app.agents.risk_node import RiskInputs, run_risk
from app.agents.state import BarBundle, SetupBundle
from app.agents.technical import TechnicalConfig, build_technical_summary, run_technical
from app.agents.trader import TraderConfig, expected_sl_tp, run_trader
from app.broker.base import Bar, SymbolSpec
from app.forecast.interface import ForecastResult
from app.llm.config import PROMPT_VERSION, AgentLLMConfig
from app.llm.fake import FakeLLM
from app.llm.parsing import ForecastOutput, TechnicalOutput
from app.llm.prompts import build_forecast_prompt
from app.llm.tools import CALC_TOOL_NAME
from app.news.cache import Headline, NewsResult
from app.news.windows import CalendarSnapshot
from app.risk.engine import TradeIdea, evaluate
from app.risk.session import BlockedWindow

AGENTS_DIR = Path(__file__).resolve().parents[1] / "app" / "agents"
RISK_NOW = datetime(2026, 9, 16, 12, 0, tzinfo=UTC)  # Wednesday noon UTC


def make_bars(
    n: int, *, start: float = 2600.0, drift: float = 0.5, step_s: int = 900
) -> list[Bar]:
    """Deterministic upward-drift bars (pure fixture builder)."""
    bars: list[Bar] = []
    price = start
    base = 1_700_000_000
    for i in range(n):
        opened, closed = price, price + drift
        bars.append(
            Bar(
                time=base + i * step_s,
                open=opened,
                high=max(opened, closed) + 0.3,
                low=min(opened, closed) - 0.3,
                close=closed,
                volume=10,
            )
        )
        price = closed
    return bars


def make_bar_bundle() -> BarBundle:
    return BarBundle(
        h4=tuple(make_bars(60, step_s=14400)),
        h1=tuple(make_bars(60, step_s=3600)),
        m15=tuple(make_bars(30, step_s=900)),
    )


def make_setup() -> SetupBundle:
    return SetupBundle(
        description="H4 up + H1 level touch + M15 confirm",
        timeframe="M15",
        bias="bullish",
        direction="long",
        trigger_price=2650.0,
        atr=2.0,
        trigger_time_ms=1_700_000_000_000,
        reason_codes=("setup-ok",),
    )


def make_forecast_ok() -> ForecastResult:
    point = tuple(2650.0 + i * 0.4 for i in range(12))
    dxy = tuple(100.0 - i * 0.01 for i in range(12))
    bands = {
        0.1: (tuple(v - 3.0 for v in point), tuple(v - 0.2 for v in dxy)),
        0.5: (point, dxy),
        0.9: (tuple(v + 3.0 for v in point), tuple(v + 0.2 for v in dxy)),
    }
    return ForecastResult(
        success=True,
        model_id="timesfm-3.0-stub",
        timeframe="M15",
        symbol_gold="XAUUSD-VIP",
        symbol_dxy="USDX.",
        context_bars=32,
        horizon_bars=12,
        quantile_levels=(0.1, 0.5, 0.9),
        max_bar_time=1_700_000_000,
        latency_ms=5.0,
        last_closes=(2650.0, 100.0),
        point=(point, dxy),
        quantiles=bands,
    )


def make_forecast_failed(code: str = "dxy-gap-abort") -> ForecastResult:
    return ForecastResult(
        success=False,
        model_id="timesfm-3.0-stub",
        timeframe="M15",
        symbol_gold="XAUUSD-VIP",
        symbol_dxy="USDX.",
        context_bars=32,
        horizon_bars=12,
        max_bar_time=1_700_000_000,
        latency_ms=1.0,
        last_closes=(2650.0, 100.0),
        error_code=code,
    )


def make_calendar() -> CalendarSnapshot:
    return CalendarSnapshot(
        windows=(),
        calendar_stale=False,
        degraded_reason=None,
        as_of=RISK_NOW,
        event_count=0,
    )


def make_news() -> NewsResult:
    return NewsResult(
        headlines=(),
        degraded=False,
        degraded_reason=None,
        from_cache=False,
        as_of=RISK_NOW,
    )


def make_spec() -> SymbolSpec:
    return SymbolSpec(
        symbol="XAUUSD-VIP",
        digits=2,
        point=0.01,
        contract_size=100.0,
        tick_value=1.0,
        volume_min=0.01,
        volume_step=0.01,
        visible=True,
    )


def make_risk_config() -> dict[str, Any]:
    return {
        "riskPerTradePct": 1.0,
        "dailyLossCapPct": 4.0,
        "drawdownGatePct": 5.0,
        "openRiskCapPct": 3.0,
        "maxPositionPct": 1000.0,
        "atrSlMultiplier": 1.5,
        "riskReward": 2.0,
        "coolingOffHours": 24,
        "fridayEntryCutoffGMT": "21:30",
        "sundayReopenGMT": "22:05",
    }


def make_risk_inputs(**overrides: Any) -> RiskInputs:
    kwargs: dict[str, Any] = {
        "equity": 100_000.0,
        "spec": make_spec(),
        "now": RISK_NOW,
        "config": make_risk_config(),
        "day_baseline": 100_000.0,
        "peak_equity": 100_000.0,
    }
    kwargs.update(overrides)
    return RiskInputs(**kwargs)


# --- technical -------------------------------------------------------------


async def test_technical_happy_parses_and_logs() -> None:
    llm = FakeLLM()
    result = await run_technical(make_bar_bundle(), llm, AgentLLMConfig())
    assert isinstance(result.output, TechnicalOutput)
    assert result.error_code is None
    assert result.step.agent == "technical"
    assert result.step.prompt_version == PROMPT_VERSION
    assert result.step.cost_usd > 0.0
    assert len(result.step.input_hash) == 16


def test_technical_summary_reuses_shared_indicators() -> None:
    summary = build_technical_summary(make_bar_bundle(), TechnicalConfig())
    assert "EMA20" in summary and "ATR14" in summary and "RSI14" in summary
    assert "levels" in summary


def test_technical_summary_short_series_reports_insufficient() -> None:
    bars = BarBundle(h4=tuple(make_bars(3)), h1=(), m15=tuple(make_bars(3)))
    summary = build_technical_summary(bars, TechnicalConfig())
    assert "insufficient-data" in summary


async def test_technical_malformed_maps_to_unavailable() -> None:
    llm = FakeLLM()
    llm.script_malformed("technical")
    result = await run_technical(make_bar_bundle(), llm, AgentLLMConfig())
    assert result.output is None
    assert result.error_code == "malformed"


async def test_technical_timeout_maps_to_unavailable() -> None:
    llm = FakeLLM()
    llm.script_timeout("technical")
    result = await run_technical(make_bar_bundle(), llm, AgentLLMConfig())
    assert result.output is None
    assert result.error_code == "timeout"


# --- forecast --------------------------------------------------------------


def script_forecast_ok(
    llm: FakeLLM, result: ForecastResult | None = None, *, llm_pct: float | None = None
) -> float:
    """Script one calculator call + final JSON for ``llm``; returns truth pct.

    ``run_forecast`` executes the call via the real ``CalcToolExecutor``, so
    the recorded tool result is exact math, not a canned string. Pass
    ``llm_pct`` to make the final JSON disagree with the tool (drift case).
    """
    target = result if result is not None else make_forecast_ok()
    last_close = target.last_closes[0]
    point_last = target.point[0][-1] if target.point is not None else last_close
    truth = compute_expected_move_pct(last_close, point_last)
    final = json.dumps(
        {
            "direction": "up",
            "expected_move_pct": truth if llm_pct is None else llm_pct,
            "uncertainty": 0.3,
            "rationale": "Calc tool value used verbatim.",
        }
    )
    llm.script_tools(
        "forecast",
        [
            {
                "tool_calls": [
                    {
                        "name": CALC_TOOL_NAME,
                        "args": {"last_close": last_close, "point_last": point_last},
                    }
                ]
            },
            {"final": final},
        ],
    )
    return truth


async def test_forecast_success_calls_llm() -> None:
    llm = FakeLLM()
    truth = script_forecast_ok(llm)
    result = await run_forecast(make_forecast_ok(), llm, AgentLLMConfig())
    assert isinstance(result.output, ForecastOutput)
    assert result.error_code is None
    assert [call[0] for call in llm.calls] == ["forecast"]
    assert result.output.expected_move_pct == truth
    assert result.step.output["move_pct_corrected"] is False
    assert result.step.output["move_pct_source"] == "tool"
    assert result.step.output["llm_move_pct"] == truth


async def test_forecast_wrong_pct_is_corrected_to_truth() -> None:
    llm = FakeLLM()
    truth = script_forecast_ok(llm, llm_pct=0.99)
    result = await run_forecast(make_forecast_ok(), llm, AgentLLMConfig())
    assert result.output is not None
    assert result.output.expected_move_pct == truth
    assert result.step.output["move_pct_corrected"] is True
    assert result.step.output["llm_move_pct"] == 0.99


def test_forecast_summary_names_bands() -> None:
    summary = build_forecast_summary(make_forecast_ok())
    assert "timesfm-3.0-stub" in summary
    assert "quantile-0.1" in summary


# --- P1-3: terminal band statistic + bias wiring ----------------------------


def replace_forecast(result: ForecastResult, **overrides: Any) -> ForecastResult:
    """Local ``dataclasses.replace`` wrapper for forecast-result fixtures."""
    from dataclasses import replace

    return replace(result, **overrides)


def test_terminal_band_width_returns_last_bar_spread() -> None:
    result = make_forecast_ok()
    # Fixture bands: hi = point + 3.0, lo = point - 3.0 → terminal spread = 6.0.
    assert terminal_band_width(result) == 6.0


def test_terminal_band_width_none_without_quantiles() -> None:
    result = make_forecast_failed()
    assert terminal_band_width(result) is None


def test_terminal_band_width_none_with_single_level() -> None:
    point = tuple(2650.0 + i for i in range(12))
    single = replace_forecast(
        make_forecast_ok(),
        quantile_levels=(0.5,),
        quantiles={0.5: (point, tuple(100.0 for _ in point))},
    )
    assert terminal_band_width(single) is None


def test_forecast_summary_reports_terminal_spread_not_sum() -> None:
    """RC-2: the fed statistic is the terminal spread, never the 12-bar sum."""
    result = make_forecast_ok()
    summary = build_forecast_summary(result)
    # Per-bar spread is a constant 6.0 across the fixture's 12 bars.
    assert "terminal 80% band = 6.00 pts at bar 12" in summary
    assert "mean per-bar spread = 6.00 pts" in summary
    # The old misleading aggregate (sum ≈ 72) must be gone.
    assert "width-sum" not in summary
    assert "72.00" not in summary


def test_forecast_summary_terminal_matches_last_bar_spread() -> None:
    """A widening band set: terminal number tracks the LAST bar, not the sum."""
    point = tuple(2650.0 + i * 0.4 for i in range(12))
    lo = tuple(v - (3.0 + i) for i, v in enumerate(point))
    hi = tuple(v + (3.0 + i) for i, v in enumerate(point))
    result = replace_forecast(
        make_forecast_ok(),
        quantiles={0.1: (lo, ()), 0.5: (point, ()), 0.9: (hi, ())},
    )
    summary = build_forecast_summary(result)
    # Last bar (i=11): hi-lo = 2*(3+11) = 28.0; sum over bars = 204.0.
    assert "terminal 80% band = 28.00 pts at bar 12" in summary
    assert "204" not in summary


# --- P1-2: computed uncertainty (band-width percentile) ---------------------


def test_band_width_percentile_below_history() -> None:
    """A width below every historical value counts zero at-or-below."""
    assert band_width_percentile(1.0, (5.0, 6.0, 7.0, 8.0)) == 0.0


def test_band_width_percentile_above_history() -> None:
    assert band_width_percentile(9.0, (5.0, 6.0, 7.0, 8.0)) == 1.0


def test_band_width_percentile_midpoint_is_fraction_at_or_below() -> None:
    # Two of four history values are <= 6.5.
    assert band_width_percentile(6.5, (5.0, 6.0, 7.0, 8.0)) == 0.5


def test_band_width_percentile_ties_count_at_or_below() -> None:
    """Equal widths count toward the current width (deterministic, never 0)."""
    assert band_width_percentile(6.0, (5.0, 6.0, 6.0, 8.0)) == 0.75
    assert band_width_percentile(6.0, (6.0, 6.0, 6.0)) == 1.0


def test_band_width_percentile_none_inputs() -> None:
    assert band_width_percentile(None, (5.0, 6.0)) is None
    assert band_width_percentile(5.0, ()) is None
    assert band_width_percentile(5.0, (float("nan"), float("inf"))) is None


async def test_run_forecast_with_history_overrides_uncertainty() -> None:
    llm = FakeLLM()
    script_forecast_ok(llm)
    # Fixture terminal spread is 6.0; history all wider -> percentile 0.0.
    result = await run_forecast(
        replace_forecast(make_forecast_ok(), band_width_history=(10.0, 12.0, 14.0, 16.0)),
        llm,
        AgentLLMConfig(),
    )
    assert result.output is not None
    assert result.output.uncertainty == 0.0
    assert result.step.output["uncertainty_source"] == "computed-band-percentile"
    assert result.step.output["llm_uncertainty"] == 0.3
    assert result.step.output["band_width_percentile"] == 0.0


async def test_run_forecast_without_history_keeps_llm_uncertainty() -> None:
    llm = FakeLLM()
    script_forecast_ok(llm)
    result = await run_forecast(make_forecast_ok(), llm, AgentLLMConfig())
    assert result.output is not None
    assert result.output.uncertainty == 0.3  # the scripted LLM value
    assert result.step.output["uncertainty_source"] == "llm"
    assert result.step.output["llm_uncertainty"] == 0.3
    assert result.step.output["band_width_percentile"] is None


def test_build_forecast_prompt_includes_bias_when_given() -> None:
    _system, user = build_forecast_prompt("summary-text", bias="short")
    assert "Detector H4 bias: short." in user


def test_build_forecast_prompt_omits_bias_when_absent() -> None:
    _system, user = build_forecast_prompt("summary-text")
    assert "Detector H4 bias" not in user


async def test_run_forecast_threads_bias_into_prompt() -> None:
    llm = FakeLLM()
    script_forecast_ok(llm)
    await run_forecast(make_forecast_ok(), llm, AgentLLMConfig(), bias="bearish")
    forecast_calls = [call for call in llm.calls if call[0] == "forecast"]
    assert forecast_calls
    assert "Detector H4 bias: bearish." in forecast_calls[0][2]


async def test_forecast_failure_pins_max_uncertainty_without_llm() -> None:
    llm = FakeLLM()
    result = await run_forecast(make_forecast_failed(), llm, AgentLLMConfig())
    assert llm.calls == []
    assert result.output is not None
    assert result.output.uncertainty == 1.0
    assert result.output.direction == "flat"
    assert result.step.error_code == "dxy-gap-abort"
    assert result.step.output.get("forecastDegraded") is True
    # Degraded path is unchanged: no computed percentile is stamped.
    assert "uncertainty_source" not in result.step.output


# --- macro -----------------------------------------------------------------


def test_macro_empty_headlines_is_valid_input() -> None:
    text = build_headlines_text(make_news())
    assert "No fresh headlines" in text


def test_macro_calendar_status_reports_fresh() -> None:
    status = build_calendar_status(make_calendar(), RISK_NOW)
    assert "blocked windows: 0" in status
    assert "stale: False" in status


async def test_macro_happy_parses() -> None:
    llm = FakeLLM()
    result = await run_macro(make_calendar(), make_news(), llm, AgentLLMConfig())
    assert result.output is not None
    assert result.output.sentiment == "neutral"
    assert result.error_code is None


async def test_macro_headlines_render_into_prompt() -> None:
    headline = Headline(
        title="Gold steady as dollar slips",
        description="",
        url="https://example.invalid/gold",
        published_at=RISK_NOW,
        source_name="Example",
    )
    news = NewsResult(
        headlines=(headline,), degraded=False, degraded_reason=None, from_cache=True, as_of=RISK_NOW
    )
    text = build_headlines_text(news)
    assert "Gold steady as dollar slips" in text


# --- trader ----------------------------------------------------------------


async def test_trader_happy_carries_no_lots() -> None:
    llm = FakeLLM()
    script_forecast_ok(llm)
    technical = await run_technical(make_bar_bundle(), llm, AgentLLMConfig())
    forecast = await run_forecast(make_forecast_ok(), llm, AgentLLMConfig())
    macro = await run_macro(make_calendar(), make_news(), llm, AgentLLMConfig())
    result = await run_trader(technical, forecast, macro, make_setup(), llm, AgentLLMConfig())
    assert result.proposal.decision == "trade"
    assert result.proposal.direction == "long"
    assert result.proposal.entry == 2650.0
    # Deterministic engine levels: exact ATR math, never LLM numbers.
    expected_sl, expected_tp = expected_sl_tp("long", 2650.0, 2.0, TraderConfig())
    assert (result.proposal.sl, result.proposal.tp) == (expected_sl, expected_tp)
    assert result.step.output["levels_source"] == "deterministic"
    assert not hasattr(result.proposal, "lots")
    assert "lots" not in result.step.output


async def test_trader_all_analysts_down_abstains_without_llm_call() -> None:
    llm = FakeLLM()
    for agent in ("technical", "forecast", "macro"):
        llm.script_timeout(agent)
    technical = await run_technical(make_bar_bundle(), llm, AgentLLMConfig())
    forecast = await run_forecast(make_forecast_ok(), llm, AgentLLMConfig())
    macro = await run_macro(make_calendar(), make_news(), llm, AgentLLMConfig())
    calls_before = len(llm.calls)
    result = await run_trader(technical, forecast, macro, make_setup(), llm, AgentLLMConfig())
    assert result.proposal.decision == "pass"
    assert result.proposal.reason == "llm-unavailable"
    assert len(llm.calls) == calls_before


async def test_trader_malformed_maps_to_trader_unavailable() -> None:
    llm = FakeLLM()
    llm.script_malformed("trader")
    script_forecast_ok(llm)
    technical = await run_technical(make_bar_bundle(), llm, AgentLLMConfig())
    forecast = await run_forecast(make_forecast_ok(), llm, AgentLLMConfig())
    macro = await run_macro(make_calendar(), make_news(), llm, AgentLLMConfig())
    result = await run_trader(technical, forecast, macro, make_setup(), llm, AgentLLMConfig())
    assert result.proposal.decision == "pass"
    assert result.proposal.reason == "trader-unavailable"


def test_trader_expected_sl_tp_math_matches_phase3_constants() -> None:
    sl, tp = expected_sl_tp("long", 2650.0, 2.0, TraderConfig())
    assert sl == 2650.0 - 2.0 * 1.5
    assert tp == 2650.0 + (2.0 * 1.5) * 2.0
    sl_s, tp_s = expected_sl_tp("short", 2650.0, 2.0, TraderConfig())
    assert sl_s == 2650.0 + 3.0
    assert tp_s == 2650.0 - 6.0


# --- risk node -------------------------------------------------------------


def _imported_modules(source_path: Path) -> list[str]:
    """Top-level imported module names via AST (docstrings can't false-positive)."""
    import ast

    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


def test_risk_node_imports_nothing_from_app_llm() -> None:
    modules = _imported_modules(AGENTS_DIR / "risk_node.py")
    assert not [name for name in modules if name == "app.llm" or name.startswith("app.llm.")]
    assert "app.agents.state" not in modules  # state imports app.llm; stay decoupled


def test_only_graph_module_touches_langgraph() -> None:
    for name in (
        "state.py",
        "technical.py",
        "forecast_node.py",
        "macro.py",
        "trader.py",
        "risk_node.py",
        "repository.py",
    ):
        source = (AGENTS_DIR / name).read_text(encoding="utf-8")
        assert "langgraph" not in source, name


def test_risk_sizing_matches_direct_engine_call() -> None:
    inputs = make_risk_inputs()
    proposal = {
        "decision": "trade",
        "direction": "long",
        "entry": 2650.0,
        "sl": 2645.0,
        "tp": 2660.0,
    }
    verdict = run_risk(proposal, inputs)
    direct = evaluate(
        TradeIdea(sl_distance=5.0, price=2650.0, direction="long"),
        equity=inputs.equity,
        config=inputs.config,
        spec=inputs.spec,
        now=inputs.now,
        day_baseline=inputs.day_baseline,
        peak_equity=inputs.peak_equity,
    )
    assert verdict.outcome == "trade"
    assert verdict.lots == direct.lots == 2.0
    assert verdict.risk_usd == direct.risk_usd == 1000.0


def test_risk_veto_carries_gate_struct() -> None:
    verdict = run_risk(
        {"decision": "trade", "direction": "long", "entry": 2650.0, "sl": 2645.0, "tp": 2660.0},
        make_risk_inputs(paused=True),
    )
    assert verdict.outcome == "veto"
    assert verdict.violation is not None
    assert verdict.violation.gate == "paused"
    assert verdict.reason == "risk-paused"


def test_risk_trader_pass_is_pass_not_veto() -> None:
    verdict = run_risk({"decision": "pass", "direction": "none"}, make_risk_inputs())
    assert verdict.outcome == "pass"
    assert verdict.violation is None
    assert verdict.reason == "trader-pass"


def test_risk_invalid_proposal_abstains() -> None:
    assert run_risk(None, make_risk_inputs()).outcome == "pass"
    bad = {"decision": "trade", "direction": "sideways", "entry": 2650.0, "sl": 2645.0}
    assert run_risk(bad, make_risk_inputs()).outcome == "pass"


def test_risk_session_block_maps_to_veto() -> None:
    window = BlockedWindow(
        start=datetime(2026, 9, 16, 11, 30, tzinfo=UTC),
        end=datetime(2026, 9, 16, 12, 30, tzinfo=UTC),
        reason="High-impact news: NFP [USD]",
    )
    verdict = run_risk(
        {"decision": "trade", "direction": "long", "entry": 2650.0, "sl": 2645.0, "tp": 2660.0},
        make_risk_inputs(blocked_windows=(window,)),
    )
    assert verdict.outcome == "veto"
    assert verdict.violation is not None
    assert verdict.violation.gate == "session"
