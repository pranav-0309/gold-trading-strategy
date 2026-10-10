"""Trader/Synthesis Agent node: proposed trade or pass (plan §8.2).

Schema-pinned LLM synthesis over the three analyst outputs plus trigger price
and ATR. SL = ATR × configured multiplier, TP = SL × configured R:R — the
same constants Phase 3 uses (``StrategyParams.atr_sl_multiplier`` /
``risk_reward`` defaults); lots are NEVER set here, sizing is the Risk node's
job. The proposal therefore carries no lots field by construction.

Failure mapping (§8.4): all analysts unavailable → ``pass`` with reason
``llm-unavailable`` without spending an LLM call; trader LLM/parse failure →
``pass`` with reason ``trader-unavailable``. How a ``pass`` is honoured depends
on the method: under ``fixed_fusion`` the code-owned rule in
``app/agents/fusion.py`` treats it as a VETO (``fusion-trader-veto``); under the
legacy ``multi_agent`` path it is a plain abstain. Either way the trader never
originates a trade, sets direction, or produces entry/SL/TP/lots.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal

from app.agents.state import (
    AnalystResult,
    Direction,
    LLMClient,
    SetupBundle,
    StepRecord,
    TraderProposal,
    now_ms,
    sha256_hex,
)
from app.llm.client import LLMError
from app.llm.config import AgentLLMConfig
from app.llm.parsing import MalformedResponse, TraderOutput, parse_trader
from app.llm.prompts import build_trader_prompt
from app.strategy.params import StrategyParams


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class TraderConfig:
    """Trader math knobs — identical defaults to Phase 3 (never invented here)."""

    atr_sl_multiplier: float = 1.5
    risk_reward: float = 2.0

    @classmethod
    def from_env(cls) -> TraderConfig:
        """Build from ``TRADER_*`` env vars, falling back to Phase 3 defaults."""
        return cls(
            atr_sl_multiplier=_env_float("TRADER_ATR_SL_MULTIPLIER", 1.5),
            risk_reward=_env_float("TRADER_RISK_REWARD", 2.0),
        )

    @classmethod
    def from_strategy_params(cls, params: StrategyParams) -> TraderConfig:
        """Bind the trader to the exact constants the detector/backtest used."""
        return cls(atr_sl_multiplier=params.atr_sl_multiplier, risk_reward=params.risk_reward)

    @classmethod
    def from_risk_config(
        cls, risk_config: Any | None, *, fallback: TraderConfig | None = None
    ) -> TraderConfig:
        """Bind the trader to the live ``RiskConfig`` constants (I2/I4).

        ``RiskConfig.atrSlMultiplier``/``riskReward`` are the same knobs the
        detector/backtest version as ``StrategyParams`` — reading them here
        keeps trader math from drifting. Falls back to ``fallback`` (or
        ``TRADER_*`` env, then Phase 3 defaults) when the live config
        carries no usable values.
        """
        default = fallback if fallback is not None else cls.from_env()
        if risk_config is None:
            return default
        try:
            if isinstance(risk_config, Mapping):
                mult = float(risk_config["atrSlMultiplier"])
                rr = float(risk_config["riskReward"])
            else:
                mult = float(risk_config.atrSlMultiplier)
                rr = float(risk_config.riskReward)
        except (TypeError, ValueError, AttributeError, KeyError):
            return default
        if not mult > 0 or not rr > 0:
            return default
        return cls(atr_sl_multiplier=mult, risk_reward=rr)


#: Relative tolerance for the ATR cross-check below: the LLM's SL/TP
#: distances must land within ±25% of the ATR-implied values, else the
#: proposal is rejected fail-closed (I2). 25% absorbs rounding while still
#: catching hallucinated stops (e.g. a 650-wide stop on a 3-wide expectation).
TRADER_SL_TP_TOLERANCE_RATIO = 0.25


def expected_sl_tp(
    direction: str, entry: float, atr: float, config: TraderConfig
) -> tuple[float, float]:
    """SL/TP implied by the ATR math (pure; what the prompt instructs).

    Long: ``sl = entry - atr*mult``, ``tp = entry + (entry-sl)*rr`` (mirrored
    for short). Used by tests to assert the contract; the node computes
    levels deterministically via this function; the LLM outputs direction only.
    """
    sl_distance = atr * config.atr_sl_multiplier
    tp_distance = sl_distance * config.risk_reward
    if direction == "short":
        return (entry + sl_distance, entry - tp_distance)
    return (entry - sl_distance, entry + tp_distance)


def validate_trader_levels(
    direction: str,
    entry: float,
    sl: float,
    tp: float,
    atr: float,
    config: TraderConfig,
    *,
    tolerance_ratio: float = TRADER_SL_TP_TOLERANCE_RATIO,
) -> str | None:
    """Cross-check an LLM proposal against the ATR math + TP side (pure).

    Returns ``None`` when the proposal is sane, else a human-readable reason.
    Checks (I2/I3): SL on the loss side, TP strictly on the profitable side,
    and both distances within ``tolerance_ratio`` of
    :func:`expected_sl_tp`. A non-positive ATR skips the distance check (the
    side checks still apply) so a bad detector ATR can never false-reject.
    """
    if direction == "long":
        if not sl < entry:
            return "SL must sit below entry for a long"
        if not tp > entry:
            return "TP must sit above entry for a long"
    elif direction == "short":
        if not sl > entry:
            return "SL must sit above entry for a short"
        if not tp < entry:
            return "TP must sit below entry for a short"
    else:
        return f"unknown direction {direction!r}"
    if not atr > 0:
        return None
    expected_sl, expected_tp = expected_sl_tp(direction, entry, atr, config)
    expected_sl_dist = abs(entry - expected_sl)
    expected_tp_dist = abs(expected_tp - entry)
    if expected_sl_dist <= 0 or expected_tp_dist <= 0:
        return None
    sl_dist = abs(entry - sl)
    tp_dist = abs(tp - entry)
    if abs(sl_dist - expected_sl_dist) / expected_sl_dist > tolerance_ratio:
        return (
            f"SL distance {sl_dist:.2f} deviates from ATR-implied "
            f"{expected_sl_dist:.2f} beyond {tolerance_ratio:.0%}"
        )
    if abs(tp_dist - expected_tp_dist) / expected_tp_dist > tolerance_ratio:
        return (
            f"TP distance {tp_dist:.2f} deviates from ATR-implied "
            f"{expected_tp_dist:.2f} beyond {tolerance_ratio:.0%}"
        )
    return None


def format_analyst_section(name: str, result: AnalystResult) -> str:
    """Render one analyst slot for the trader prompt (pure)."""
    if result.output is None:
        return f"{name}: unavailable ({result.error_code or 'unknown-error'})."
    return f"{name}: {json.dumps(asdict(result.output), sort_keys=True)}."


@dataclass(frozen=True, slots=True)
class TraderResult:
    """Trader outcome: proposal plus its audit step."""

    proposal: TraderProposal
    step: StepRecord


def _pass_result(
    user: str,
    model: str,
    prompt_version: str,
    reason: str,
    rationale: str,
    *,
    error_code: str | None = None,
) -> TraderResult:
    proposal = TraderProposal(
        decision="pass",
        direction="none",
        entry=None,
        sl=None,
        tp=None,
        confidence=0.0,
        rationale=rationale,
        reason=reason,
    )
    payload: dict[str, Any] = asdict(proposal)
    return TraderResult(
        proposal=proposal,
        step=StepRecord(
            agent="trader",
            input_hash=sha256_hex(user),
            output=payload,
            model=model,
            prompt_version=prompt_version,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=0.0,
            error_code=error_code or reason,
            timestamp_ms=now_ms(),
        ),
    )


async def run_trader(
    technical: AnalystResult,
    forecast: AnalystResult,
    macro: AnalystResult,
    setup: SetupBundle,
    llm: LLMClient,
    llm_config: AgentLLMConfig,
    config: TraderConfig | None = None,
) -> TraderResult:
    """Run the Trader node; returns a proposal (trade) or a pass, never lots."""
    resolved = config if config is not None else TraderConfig.from_env()
    technical_text = format_analyst_section("technical", technical)
    forecast_text = format_analyst_section("forecast", forecast)
    macro_text = format_analyst_section("macro", macro)
    system, user = build_trader_prompt(
        technical_text, forecast_text, macro_text, setup.trigger_price, setup.atr
    )
    model = llm_config.model_for("trader")
    if technical.output is None and forecast.output is None and macro.output is None:
        return _pass_result(
            user,
            model,
            llm_config.prompt_version,
            "llm-unavailable",
            "All analysts unavailable; abstaining without edge (llm-unavailable).",
            error_code="llm-unavailable",
        )
    try:
        result = await llm.chat_json("trader", system, user)
    except LLMError as exc:
        return _pass_result(
            user,
            model,
            llm_config.prompt_version,
            "trader-unavailable",
            f"Trader LLM failed ({exc.code}); abstaining (trader-unavailable).",
            error_code=exc.code,
        )
    except Exception as exc:  # noqa: BLE001 -- transport surprises degrade, never leak
        return _pass_result(
            user,
            model,
            llm_config.prompt_version,
            "trader-unavailable",
            f"Trader transport failed ({exc}); abstaining (trader-unavailable).",
            error_code="transport-error",
        )
    try:
        output: TraderOutput
        output, _dropped = parse_trader(result.raw)
    except MalformedResponse as exc:
        return _pass_result(
            user,
            result.model,
            llm_config.prompt_version,
            "trader-unavailable",
            f"Trader reply malformed ({exc.reason}); abstaining (trader-unavailable).",
            error_code="malformed",
        )
    decision: Literal["trade", "pass"] = "trade" if output.decision == "trade" else "pass"
    direction: Direction | Literal["none"]
    if output.direction == "long":
        direction = "long"
    elif output.direction == "short":
        direction = "short"
    else:
        direction = "none"
    if decision == "trade" and direction in ("long", "short"):
        # Deterministic levels: the LLM outputs direction/conviction only;
        # the engine owns entry/SL/TP from trigger price + ATR math. The
        # cross-check below is a side + tolerance sanity guard (fail-closed).
        computed_entry = float(setup.trigger_price)
        computed_sl, computed_tp = expected_sl_tp(
            direction, computed_entry, setup.atr, resolved
        )
        invalid = validate_trader_levels(
            direction, computed_entry, computed_sl, computed_tp, setup.atr, resolved
        )
        if invalid is not None:
            return _pass_result(
                user,
                result.model,
                llm_config.prompt_version,
                "trader-unavailable",
                f"Trader proposal failed ATR/TP validation ({invalid}); abstaining.",
                error_code="invalid-sltp",
            )
        entry, sl, tp = computed_entry, computed_sl, computed_tp
    else:
        entry, sl, tp = None, None, None
    proposal = TraderProposal(
        decision=decision,
        direction=direction,
        entry=entry,
        sl=sl,
        tp=tp,
        confidence=output.confidence,
        rationale=output.rationale,
        reason=None if output.decision == "trade" else "trader-pass",
    )
    payload: dict[str, Any] = {
        **asdict(proposal),
        "levels_source": "deterministic",
        "atr_used": setup.atr,
        "mult_used": resolved.atr_sl_multiplier,
        "rr_used": resolved.risk_reward,
    }
    return TraderResult(
        proposal=proposal,
        step=StepRecord(
            agent="trader",
            input_hash=sha256_hex(user),
            output=payload,
            model=result.model,
            prompt_version=llm_config.prompt_version,
            latency_ms=result.latency_ms,
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
            cost_usd=llm_config.cost_usd(
                result.model, result.prompt_tokens, result.completion_tokens
            ),
            error_code=None,
            timestamp_ms=now_ms(),
            cost_usd_actual=getattr(result, "cost_usd_actual", None),
            cost_source=getattr(result, "cost_source", "missing"),
            generation_id=getattr(result, "generation_id", None),
        ),
    )


__all__ = [
    "TRADER_SL_TP_TOLERANCE_RATIO",
    "TraderConfig",
    "TraderResult",
    "expected_sl_tp",
    "format_analyst_section",
    "run_trader",
    "validate_trader_levels",
]
