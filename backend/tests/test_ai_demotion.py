"""Phase 6.4: the trader is veto-only and the deterministic rule is the rule of
record — no invented-policy invitation, no LLM-owned size/levels, and the shipped
default method is the LLM-free ``detector_only``. Zero network.
"""

from __future__ import annotations

import dataclasses

import pytest

from app.agents.fusion import fuse_votes
from app.agents.graph import build_graph
from app.backtest.runner import BacktestParams
from app.db.models import DEFAULT_RISK_CONFIG, RiskConfig
from app.live.scheduler import DEFAULT_STRATEGY_METHOD
from app.llm import parsing
from app.llm.config import PROMPT_VERSION
from app.llm.fake import FakeLLM
from app.llm.prompts import TRADER_SCHEMA, TRADER_SYSTEM

# --- prompt content --------------------------------------------------------


def test_trader_prompt_no_invented_policy_invitation() -> None:
    assert "clears the bar" not in TRADER_SYSTEM


def test_trader_prompt_is_veto_only_and_names_rule_of_record() -> None:
    lowered = TRADER_SYSTEM.lower()
    assert "veto-only" in lowered
    assert "veto" in lowered
    assert "rule of record" in lowered
    assert "fixed-fusion" in lowered
    assert "app/agents/fusion.py" in TRADER_SYSTEM
    # The veto-only role is scoped to the LLM-bearing methods; the shipped default
    # runs no trader LLM at all.
    assert "detector_only" in lowered


def test_prompt_version_unchanged() -> None:
    assert PROMPT_VERSION == "phase6-v1"


def test_trader_schema_has_no_size_or_level_fields() -> None:
    assert set(TRADER_SCHEMA) == {"decision", "direction", "confidence", "rationale"}


def test_trader_output_dataclass_has_no_size_or_level_fields() -> None:
    fields = {f.name for f in dataclasses.fields(parsing.TraderOutput)}
    assert fields == {"decision", "direction", "confidence", "rationale"}
    for forbidden in ("entry", "sl", "tp", "lots", "size"):
        assert forbidden not in fields


def test_parse_trader_rejects_unknown_level_fields() -> None:
    body = (
        '{"decision": "trade", "direction": "long", "confidence": 0.8, '
        '"rationale": "ok", "entry": 4200.0, "sl": 4190.0, "tp": 4220.0}'
    )
    output, dropped = parsing.parse_trader(body)
    assert output.decision == "trade"
    assert output.direction == "long"
    assert {"entry", "sl", "tp"} <= set(dropped)
    assert not any(hasattr(output, name) for name in ("entry", "sl", "tp"))


# --- default is detector_only (no LLM decider) -----------------------------


def test_default_strategy_method_is_detector_only() -> None:
    """Shipped default is the deterministic detector path, not an LLM decider."""
    assert DEFAULT_STRATEGY_METHOD == "detector_only"
    assert DEFAULT_RISK_CONFIG.strategyMethod == "detector_only"
    without = DEFAULT_RISK_CONFIG.model_dump()
    without.pop("strategyMethod")
    assert RiskConfig.model_validate(without).strategyMethod == "detector_only"
    assert BacktestParams.model_fields["method"].default == "detector_only"


def test_detector_only_is_not_a_graph_owned_method() -> None:
    """detector_only never runs the LLM trader -> risk graph (no LLM decider)."""
    from test_agents_graph import make_deps

    deps = make_deps(FakeLLM(), method="detector_only")
    with pytest.raises(ValueError, match="detector_only"):
        build_graph(deps)


# --- fusion keeps the detector bias even if the LLM says the opposite ------


def test_fuse_votes_ignores_llm_direction_and_keeps_bias() -> None:
    """The LLM has no direction input to the fusion rule; bias wins."""
    result = fuse_votes(
        bias="long",
        technical_vote="long",
        macro_vote="bullish",
        forecast_direction="up",
    )
    assert result.decision == "trade"
    assert result.direction == "long"


async def test_fixed_fusion_short_trader_does_not_produce_short_direction() -> None:
    """A trader saying "trade short" against a long detector bias cannot flip it."""
    from test_agents_graph import make_deps, run_pipeline

    llm = FakeLLM()
    llm.script(
        "macro",
        '{"sentiment": "bullish", "event_risk": "none", "confidence": 0.6, '
        '"rationale": "USD soft."}',
    )
    llm.script(
        "trader",
        '{"decision": "trade", "direction": "short", "confidence": 0.9, '
        '"rationale": "I want to short."}',
    )
    result = await run_pipeline(make_deps(llm, method="fixed_fusion"))
    assert result.outcome == "trade"
    assert result.proposal is not None
    assert result.proposal["direction"] == "long"
