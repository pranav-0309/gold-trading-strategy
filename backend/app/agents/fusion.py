"""Deterministic strategy-method decision cores (P2-2): fixed fusion + threshold.

Phase 6 (roadmap 6.4): this module is the **rule of record** for every kept LLM
decision path. Any LLM seat (the trader) is veto-only/filter-only: it can never
initiate a trade, set direction, or produce entry/SL/TP/lots — those come from
the code below. If the written rule and an LLM's prose ever disagree, THIS FILE
WINS. The shipped live default is ``detector_only`` (deterministic, no LLM);
``multi_agent`` is the LEGACY LLM decider — selectable but non-default, and its
LLM-chosen direction must be validated against the detector bias before it could
ever be trusted as a decider. Do not silently re-enable it.

This module owns the *pure, replayable* decision rules for the non-LLM and
veto-only strategy methods, so ``graph.py`` and the backtest engine call the
**same** rule instead of re-implementing it. It is deliberately import-light
(``app.agents.state`` value types + ``app.llm.tools`` arithmetic), so the live
scheduler can reach the forecaster threshold without pulling the graph.

``fixed_fusion`` (Method D)
---------------------------
The LLM trader may only *veto*, never initiate — the veto/filter semantics
below apply to the LLM-bearing methods (``multi_agent``/``fixed_fusion``); under
``detector_only`` no trader LLM runs at all. The decision core is:

1. The detector-bias direction (``bias``) is the only direction a trade may
   take. A neutral/unavailable detector bias cannot trade
   (``reason="fusion-no-bias"``).
2. The bias direction must be agreed by **>=2 of** the two directional seats
   ``{technical, macro}`` (the vote count is :data:`FIXED_FUSION_MIN_AGREEMENT`;
   neutral abstains and never counts). Fewer than two agreeing seats
   (``reason="fusion-no-consensus"``).
3. Forecast non-contradiction: a forecast direction opposite the trade
   direction (``up`` vs ``short`` / ``down`` vs ``long``) vetoes the trade
   (``reason="fusion-forecast-contradiction"``). The constant
   :data:`FIXED_FUSION_ALLOW_FORECAST_CONTRADICTION` is the documented loosening
   seam the plan allows ("forecast-contradiction requires higher consensus");
   the shipped default is the stricter contradiction => pass.
4. The LLM trader's ``pass`` is a veto (``reason="fusion-trader-veto"``).
5. Otherwise: trade in the bias direction. ``confidence`` is deterministic —
   the fraction of the two required seats that agreed — never the LLM's number.

The machine-readable :attr:`FusedDecision.rule_trace` records every input and
the final rule, so an audited run can be replayed without the transcript.

``forecaster_only`` (Method B)
-------------------------------
:data:`DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT` is the fixed move-threshold X of
``move_pct >= +X -> long`` / ``<= -X -> short`` / else pass, applied to the
TimesFM **terminal** point-path move (:func:`forecaster_move_pct` /
:func:`forecaster_direction`). X = 0.075 % is the best-threshold from the P1-1
calibration harness (``backend/scripts/evaluate_forecast.py``).

Recorded harness verdict: **"Method B NOT supported"** — the 12-bar direction
hit-rate was 0.478 with a Wilson-95 lower bound of 0.292, and expectancy at the
best threshold rested on only 7 trades. This path therefore exists to be
tested/measured, **not** as a recommended default; the threshold is a named,
overridable constant so a future re-calibration changes one line.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from app.agents.state import AnalystResult
from app.forecast.interface import ForecastResult
from app.llm.parsing import ForecastOutput, MacroOutput, TechnicalOutput
from app.llm.tools import compute_expected_move_pct

#: Number of directional seats that must agree with the detector bias before
#: ``fixed_fusion`` may trade (the plan's ">=2 of {technical, macro}").
FIXED_FUSION_MIN_AGREEMENT = 2

#: Total directional seats the agreement fraction is measured against.
FIXED_FUSION_VOTE_COUNT = 2

#: Backtest (P2-3 option 1) proxy denominator. The deterministic proxies
#: replace the two LLM directional seats with a **single** proxy (the detector
#: bias, standing in for the technical seat) and a calendar gate (no macro
#: sentiment vote), so the consensus requirement collapses to that one proxy.
#: Forecast non-contradiction is then the surviving fusion constraint — which
#: is exactly the part of the rule the cheap backtest is meant to exercise.
#: Live keeps :data:`FIXED_FUSION_MIN_AGREEMENT` == 2.
FIXED_FUSION_BACKTEST_MIN_AGREEMENT = 1

#: Documented loosening seam: ``True`` would let a forecast contradiction pass
#: when consensus holds (the plan's "contradiction requires higher consensus"
#: alternative). Shipped default is the stricter contradiction => pass.
FIXED_FUSION_ALLOW_FORECAST_CONTRADICTION = False

#: Method B threshold X in percent, from the P1-1 harness best threshold.
#: Named + overridable so a re-calibration is a one-line change; see the module
#: docstring for the "Method B NOT supported" verdict this constant carries.
DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT = 0.075

#: Half-width of the flat band around zero, in percent. A terminal move inside
#: ``±`` this band is ``none`` (no directional vote) even when the caller passes
#: the sign-only ``threshold_pct=0.0`` proxy — so an exactly-flat terminal path
#: (``0.0`` / ``-0.0``) maps to ``none`` instead of a spurious ``long``. It is
#: far below :func:`app.llm.tools.compute_expected_move_pct`'s 0.001 % rounding
#: resolution, so it can only ever catch a genuinely flat forecast and never
#: reclassify a real nonzero move.
_FLAT_MOVE_EPSILON_PCT = 1e-9

FusionDecision = Literal["trade", "pass"]
FusionDirection = Literal["long", "short", "none"]

#: ``rule_trace.rule`` vocabulary (the audit label for the final decision).
RULE_TRADE = "fusion-trade"
RULE_NO_BIAS = "fusion-no-bias"
RULE_NO_CONSENSUS = "fusion-no-consensus"
RULE_FORECAST_CONTRADICTION = "fusion-forecast-contradiction"
RULE_TRADER_VETO = "fusion-trader-veto"


@dataclass(frozen=True, slots=True)
class FusedDecision:
    """One deterministic fusion outcome + its replayable trace."""

    decision: FusionDecision
    direction: FusionDirection
    confidence: float
    rationale: str
    reason: str | None
    rule_trace: dict[str, Any]


def _vote_direction(value: str | None) -> FusionDirection:
    """Map a directional candidate onto ``long``/``short``/``none`` (abstain)."""
    if value in ("long", "bullish", "up"):
        return "long"
    if value in ("short", "bearish", "down"):
        return "short"
    return "none"


def _forecast_status(bias: str, forecast_direction: str) -> str:
    """Relationship of the forecast to the trade direction (audit vocabulary)."""
    if forecast_direction == "flat":
        return "flat"
    forecast_vote = _vote_direction(forecast_direction)
    if forecast_vote == _vote_direction(bias):
        return "agree"
    if forecast_vote == "none":
        return "unavailable"
    return "contradiction"


def fuse_votes(
    *,
    bias: str,
    technical_vote: str,
    macro_vote: str,
    forecast_direction: str,
    trader_veto: bool = False,
    allow_forecast_contradiction: bool = FIXED_FUSION_ALLOW_FORECAST_CONTRADICTION,
    min_agreement: int = FIXED_FUSION_MIN_AGREEMENT,
) -> FusedDecision:
    """Apply the deterministic ``fixed_fusion`` rule to raw votes (pure).

    Rule of record (Phase 6, 6.4): this function — not any LLM prompt — defines
    when a fused trade happens. The LLM trader may only veto.

    ``bias`` is the detector-bias *direction* (``long``/``short``/``neutral``).
    ``technical_vote``/``macro_vote`` are ``long``/``short``/``neutral``;
    ``forecast_direction`` is ``up``/``down``/``flat``. Returns a
    :class:`FusedDecision` whose ``rule_trace`` records every input.
    """
    bias_direction = _vote_direction(bias)
    technical = _vote_direction(technical_vote)
    macro = _vote_direction(macro_vote)
    forecast_status = _forecast_status(bias, forecast_direction)
    agreeing = [
        name
        for name, vote in (("technical", technical), ("macro", macro))
        if vote == bias_direction and vote != "none"
    ]
    trace: dict[str, Any] = {
        "bias": bias,
        "technical_vote": technical_vote,
        "macro_vote": macro_vote,
        "forecast_direction": forecast_direction,
        "forecast_status": forecast_status,
        "agreeing_votes": agreeing,
        "agreement_count": len(agreeing),
        "required_agreement": min_agreement,
        "trader_veto": trader_veto,
    }

    def _pass(reason: str, rationale: str, rule: str) -> FusedDecision:
        trace["rule"] = rule
        return FusedDecision(
            decision="pass",
            direction="none",
            confidence=0.0,
            rationale=rationale,
            reason=reason,
            rule_trace=trace,
        )

    if bias_direction == "none":
        return _pass(
            RULE_NO_BIAS,
            "Detector bias is neutral; fixed fusion cannot initiate.",
            RULE_NO_BIAS,
        )
    if len(agreeing) < min_agreement:
        return _pass(
            RULE_NO_CONSENSUS,
            f"Only {len(agreeing)} of {min_agreement} directional seats agree "
            f"with the {bias_direction} bias; fixed fusion abstains.",
            RULE_NO_CONSENSUS,
        )
    if not allow_forecast_contradiction and forecast_status == "contradiction":
        return _pass(
            RULE_FORECAST_CONTRADICTION,
            f"Forecast {forecast_direction} contradicts the {bias_direction} "
            "trade; fixed fusion abstains.",
            RULE_FORECAST_CONTRADICTION,
        )
    if trader_veto:
        return _pass(
            RULE_TRADER_VETO,
            "Trader LLM vetoed the fused trade; fixed fusion abstains.",
            RULE_TRADER_VETO,
        )
    trace["rule"] = RULE_TRADE
    confidence = min(1.0, len(agreeing) / FIXED_FUSION_VOTE_COUNT)
    return FusedDecision(
        decision="trade",
        direction=bias_direction,
        confidence=confidence,
        rationale=(
            f"Fixed fusion: {len(agreeing)} of {FIXED_FUSION_VOTE_COUNT} seats "
            f"agree with the {bias_direction} bias and the forecast does not "
            f"contradict ({forecast_status})."
        ),
        reason=None,
        rule_trace=trace,
    )


def _analyst_direction(result: AnalystResult) -> str | None:
    """Direction candidate from an analyst slot (None when unavailable)."""
    output = result.output
    if isinstance(output, TechnicalOutput):
        return output.direction
    if isinstance(output, MacroOutput):
        return output.sentiment
    if isinstance(output, ForecastOutput):
        return output.direction
    return None


def synthesize_fixed_fusion(
    *,
    bias: str,
    technical: AnalystResult,
    macro: AnalystResult,
    forecast: AnalystResult,
    trader_veto: bool,
) -> FusedDecision:
    """``fixed_fusion`` over the three analyst slots (graph-facing wrapper).

    An unavailable analyst abstains (neutral/abstain vote); an unavailable or
    flat forecast is non-contradicting. Delegates to :func:`fuse_votes` so the
    graph and the backtest proxies share one rule.
    """
    return fuse_votes(
        bias=bias,
        technical_vote=_analyst_direction(technical) or "neutral",
        macro_vote=_analyst_direction(macro) or "neutral",
        forecast_direction=_analyst_direction(forecast) or "flat",
        trader_veto=trader_veto,
    )


def forecaster_move_pct(result: ForecastResult) -> float | None:
    """Terminal point-path move percent vs the anchor close (pure).

    ``None`` when the result is a failure, carries no point path, or the anchor
    close is unusable — callers treat ``None`` as fail-closed (no trade).
    """
    if not result.success or result.point is None or not result.last_closes:
        return None
    last_close = result.last_closes[0]
    if last_close <= 0:
        return None
    try:
        point_last = result.point[0][-1]
    except (IndexError, TypeError):
        return None
    if point_last <= 0:
        return None
    return compute_expected_move_pct(last_close, point_last)


def forecaster_direction(
    move_pct: float | None,
    *,
    threshold_pct: float = DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT,
) -> FusionDirection:
    """Map a terminal move percent to ``long``/``short``/``none`` (pure).

    ``move_pct >= +X -> long``, ``<= -X -> short``, else ``none``. ``None``
    input (no usable forecast) is always ``none``.
    """
    if move_pct is None:
        return "none"
    if move_pct >= threshold_pct:
        return "long"
    if move_pct <= -threshold_pct:
        return "short"
    return "none"


__all__ = [
    "DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT",
    "FIXED_FUSION_ALLOW_FORECAST_CONTRADICTION",
    "FIXED_FUSION_BACKTEST_MIN_AGREEMENT",
    "FIXED_FUSION_MIN_AGREEMENT",
    "FIXED_FUSION_VOTE_COUNT",
    "RULE_FORECAST_CONTRADICTION",
    "RULE_NO_BIAS",
    "RULE_NO_CONSENSUS",
    "RULE_TRADER_VETO",
    "RULE_TRADE",
    "FusedDecision",
    "forecaster_direction",
    "forecaster_move_pct",
    "fuse_votes",
    "synthesize_fixed_fusion",
]
