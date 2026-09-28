"""Unit tests for the deterministic P2-2 decision cores (``app.agents.fusion``).

Pure: no LLM, no network, no DB. Covers the ``fixed_fusion`` rule matrix
(consensus, abstentions, forecast contradiction, trader veto, deterministic
confidence) and the ``forecaster_only`` threshold mapping.
"""

from __future__ import annotations

from app.agents.fusion import (
    DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT,
    RULE_FORECAST_CONTRADICTION,
    RULE_NO_BIAS,
    RULE_NO_CONSENSUS,
    RULE_TRADE,
    RULE_TRADER_VETO,
    forecaster_direction,
    fuse_votes,
    synthesize_fixed_fusion,
)
from app.agents.state import AnalystResult, StepRecord
from app.llm.parsing import ForecastOutput, MacroOutput, TechnicalOutput

NOW_MS = 1_700_000_000_000


def _step(agent: str) -> StepRecord:
    return StepRecord(
        agent=agent,
        input_hash="h",
        output={},
        model="stub",
        prompt_version="p",
        latency_ms=0.0,
        prompt_tokens=0,
        completion_tokens=0,
        cost_usd=0.0,
        error_code=None,
        timestamp_ms=NOW_MS,
    )


def _result(output: object | None, *, agent: str, error: str | None = None) -> AnalystResult:
    return AnalystResult(output=output, error_code=error, step=_step(agent))  # type: ignore[arg-type]


def _technical(direction: str) -> AnalystResult:
    return _result(
        TechnicalOutput(direction=direction, confidence=0.7, rationale="t"),
        agent="technical",
    )


def _macro(sentiment: str) -> AnalystResult:
    return _result(
        MacroOutput(sentiment=sentiment, event_risk="none", confidence=0.6, rationale="m"),
        agent="macro",
    )


def _forecast(direction: str) -> AnalystResult:
    return _result(
        ForecastOutput(direction=direction, expected_move_pct=0.1, uncertainty=0.3, rationale="f"),
        agent="forecast",
    )


def _unavailable(agent: str) -> AnalystResult:
    return _result(None, agent=agent, error="unavailable")


# --- fuse_votes rule matrix --------------------------------------------------


def test_consensus_two_votes_trades_in_bias_direction() -> None:
    decision = fuse_votes(
        bias="long", technical_vote="long", macro_vote="bullish", forecast_direction="up"
    )
    assert decision.decision == "trade"
    assert decision.direction == "long"
    assert decision.reason is None
    assert decision.rule_trace["rule"] == RULE_TRADE
    assert decision.rule_trace["agreeing_votes"] == ["technical", "macro"]
    assert decision.rule_trace["forecast_status"] == "agree"


def test_consensus_below_two_passes() -> None:
    decision = fuse_votes(
        bias="long", technical_vote="long", macro_vote="neutral", forecast_direction="up"
    )
    assert decision.decision == "pass"
    assert decision.reason == RULE_NO_CONSENSUS
    assert decision.rule_trace["agreement_count"] == 1


def test_neutral_macro_abstains_so_one_vote_is_not_consensus() -> None:
    decision = fuse_votes(
        bias="short", technical_vote="short", macro_vote="neutral", forecast_direction="flat"
    )
    assert decision.decision == "pass"
    assert decision.reason == RULE_NO_CONSENSUS


def test_forecast_contradiction_passes() -> None:
    decision = fuse_votes(
        bias="long", technical_vote="long", macro_vote="bullish", forecast_direction="down"
    )
    assert decision.decision == "pass"
    assert decision.reason == RULE_FORECAST_CONTRADICTION
    assert decision.rule_trace["forecast_status"] == "contradiction"


def test_trader_veto_passes_after_consensus_and_forecast_agree() -> None:
    decision = fuse_votes(
        bias="long",
        technical_vote="long",
        macro_vote="bullish",
        forecast_direction="up",
        trader_veto=True,
    )
    assert decision.decision == "pass"
    assert decision.reason == RULE_TRADER_VETO


def test_neutral_bias_cannot_trade() -> None:
    decision = fuse_votes(
        bias="neutral", technical_vote="long", macro_vote="bullish", forecast_direction="up"
    )
    assert decision.decision == "pass"
    assert decision.reason == RULE_NO_BIAS


def test_confidence_is_deterministic_fraction_not_llm() -> None:
    trade = fuse_votes(
        bias="long", technical_vote="long", macro_vote="bullish", forecast_direction="up"
    )
    assert trade.confidence == 1.0  # 2 of 2 seats agreed
    # Same input -> same confidence (pure / no LLM number consulted).
    again = fuse_votes(
        bias="long", technical_vote="long", macro_vote="bullish", forecast_direction="up"
    )
    assert trade.confidence == again.confidence


# --- synthesize_fixed_fusion (analyst-slot wrapper) --------------------------


def test_synthesize_trades_when_consensus_and_forecast_agree() -> None:
    decision = synthesize_fixed_fusion(
        bias="bullish",
        technical=_technical("long"),
        macro=_macro("bullish"),
        forecast=_forecast("up"),
        trader_veto=False,
    )
    assert decision.decision == "trade"
    assert decision.direction == "long"


def test_synthesize_unavailable_seats_abstain() -> None:
    decision = synthesize_fixed_fusion(
        bias="bullish",
        technical=_unavailable("technical"),
        macro=_macro("bullish"),
        forecast=_forecast("flat"),
        trader_veto=False,
    )
    assert decision.decision == "pass"
    assert decision.reason == RULE_NO_CONSENSUS


def test_synthesize_trader_veto_blocks_consensus() -> None:
    decision = synthesize_fixed_fusion(
        bias="bearish",
        technical=_technical("short"),
        macro=_macro("bearish"),
        forecast=_forecast("down"),
        trader_veto=True,  # LLM trader said pass
    )
    assert decision.decision == "pass"
    assert decision.reason == RULE_TRADER_VETO


# --- forecaster_only threshold ----------------------------------------------


def test_forecaster_direction_threshold_boundaries() -> None:
    x = DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT
    assert forecaster_direction(x) == "long"
    assert forecaster_direction(-x) == "short"
    assert forecaster_direction(x - 1e-6) == "none"
    assert forecaster_direction(-(x - 1e-6)) == "none"
    assert forecaster_direction(0.0) == "none"
    assert forecaster_direction(None) == "none"


def test_forecaster_direction_custom_threshold() -> None:
    assert forecaster_direction(0.10, threshold_pct=0.05) == "long"
    assert forecaster_direction(0.10, threshold_pct=0.20) == "none"
