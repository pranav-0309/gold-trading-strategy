"""Risk Manager Agent node: pure code wrapping the Phase 3 engine (plan §8.2).

HARD RULE (plan §4): this module imports NOTHING from ``app.llm`` — it wraps
the Phase 3 ``RiskEngine`` + session filter only, reusing the fixed gate order
from Phase 3 §5.3 verbatim. It never calls an LLM, never sizes from prose,
never invents gates. The Trader proposes; this node disposes.

Engine-wins rule: lots come exclusively from ``RiskEngine.evaluate`` sizing
(§5.1); the trader's SL/TP are carried through but re-derived into the
``TradeIdea`` the engine sizes, so any disagreement resolves in the engine's
favour. A trader pass (or absent/invalid proposal) maps to ``pass``
(abstain), never ``veto`` — pass/veto semantics are load-bearing (§8.4).

This module is intentionally decoupled from ``app.agents.state`` (which
imports ``app.llm`` for the analyst protocol): it takes the proposal as a
plain mapping and owns its ``RiskInputs``/``RiskVerdict`` types, so the
import graph ``risk_node -> app.llm`` stays empty. The graph layer adapts.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from app.broker.base import PositionData, SymbolSpec
from app.risk.engine import TradeIdea, evaluate
from app.risk.session import BlockedWindow
from app.risk.types import Violation

#: Final pipeline outcomes for this node.
RiskOutcome = Literal["trade", "pass", "veto"]


@dataclass(frozen=True, slots=True)
class RiskInputs:
    """Everything the engine needs, frozen at trigger time (plan §9, step 2)."""

    equity: float
    spec: SymbolSpec
    now: datetime
    config: Any = None
    blocked_windows: tuple[BlockedWindow, ...] = ()
    positions: tuple[PositionData, ...] = ()
    specs: dict[str, SymbolSpec] | None = None
    paused: bool = False
    day_baseline: float | None = None
    peak_equity: float | None = None
    kelly_pct: float | None = None
    drawdown_cooldown_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class RiskVerdict:
    """The node's verdict: sized trade, abstention, or structured veto."""

    outcome: RiskOutcome
    lots: float
    risk_usd: float
    sl_distance: float
    violation: Violation | None
    reason: str | None
    latency_ms: float


def _pass(reason: str, started: float) -> RiskVerdict:
    return RiskVerdict(
        outcome="pass",
        lots=0.0,
        risk_usd=0.0,
        sl_distance=0.0,
        violation=None,
        reason=reason,
        latency_ms=(time.perf_counter() - started) * 1000.0,
    )


def run_risk(
    proposal: Mapping[str, Any] | None,
    inputs: RiskInputs,
) -> RiskVerdict:
    """Gate one trader proposal through the Phase 3 engine (synchronous, pure).

    ``proposal`` carries ``decision`` (``trade``/``pass``), ``direction``,
    ``entry``, ``sl``, ``tp`` — notably NO lots. Anything other than a
    well-formed ``trade`` proposal abstains with ``pass``.
    """
    started = time.perf_counter()
    if proposal is None:
        return _pass("no-proposal", started)
    if proposal.get("decision") != "trade":
        return _pass("trader-pass", started)
    direction = proposal.get("direction")
    if direction not in ("long", "short"):
        return _pass("invalid-proposal-direction", started)
    entry = proposal.get("entry")
    stop = proposal.get("sl")
    take = proposal.get("tp")
    if (
        not isinstance(entry, (int, float))
        or not isinstance(stop, (int, float))
        or entry <= 0
        or stop <= 0
    ):
        return _pass("invalid-proposal-prices", started)
    # I3 defense-in-depth: TP must sit strictly on the profitable side.
    # (The trader node enforces this too; the engine prices risk from SL
    # distance only, so a wrong-side TP would otherwise pass the gate.)
    if (
        not isinstance(take, (int, float))
        or isinstance(take, bool)
        or take <= 0
        or take == float(entry)
    ):
        return _pass("invalid-proposal-tp", started)
    if direction == "long" and not float(take) > float(entry):
        return _pass("invalid-proposal-tp-side", started)
    if direction == "short" and not float(take) < float(entry):
        return _pass("invalid-proposal-tp-side", started)
    if direction == "long" and not float(stop) < float(entry):
        return _pass("invalid-proposal-sl-side", started)
    if direction == "short" and not float(stop) > float(entry):
        return _pass("invalid-proposal-sl-side", started)
    sl_distance = abs(float(entry) - float(stop))
    idea = TradeIdea(
        sl_distance=sl_distance,
        price=float(entry),
        direction="long" if direction == "long" else "short",
    )
    sizing = evaluate(
        idea,
        equity=inputs.equity,
        config=inputs.config,
        spec=inputs.spec,
        now=inputs.now,
        day_baseline=inputs.day_baseline,
        peak_equity=inputs.peak_equity,
        positions=inputs.positions,
        specs=inputs.specs,
        paused=inputs.paused,
        blocked_windows=inputs.blocked_windows,
        kelly_pct=inputs.kelly_pct,
        drawdown_cooldown_until=inputs.drawdown_cooldown_until,
    )
    latency_ms = (time.perf_counter() - started) * 1000.0
    if sizing.veto is not None:
        return RiskVerdict(
            outcome="veto",
            lots=0.0,
            risk_usd=0.0,
            sl_distance=sizing.sl_distance,
            violation=sizing.veto,
            reason=f"risk-{sizing.veto.gate}",
            latency_ms=latency_ms,
        )
    return RiskVerdict(
        outcome="trade",
        lots=sizing.lots,
        risk_usd=sizing.risk_usd,
        sl_distance=sizing.sl_distance,
        violation=None,
        reason=None,
        latency_ms=latency_ms,
    )


def verdict_to_step_output(
    verdict: RiskVerdict, proposal: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Render the verdict as the risk step's stored output JSON (pure)."""
    violation: dict[str, Any] | None = None
    if verdict.violation is not None:
        violation = {
            "gate": verdict.violation.gate,
            "observed": verdict.violation.observed,
            "threshold": verdict.violation.threshold,
            "action": verdict.violation.action,
            "manual_review": verdict.violation.manual_review,
        }
    carried: dict[str, Any] = {}
    if proposal is not None:
        for key in ("direction", "entry", "sl", "tp"):
            carried[key] = proposal.get(key)
    return {
        "outcome": verdict.outcome,
        "lots": verdict.lots,
        "risk_usd": verdict.risk_usd,
        "sl_distance": verdict.sl_distance,
        "violation": violation,
        "reason": verdict.reason,
        "proposal": carried,
    }


__all__ = ["RiskInputs", "RiskOutcome", "RiskVerdict", "run_risk", "verdict_to_step_output"]
