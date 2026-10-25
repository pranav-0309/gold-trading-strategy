"""Live-loop WS emissions over the existing broadcaster (Phase 5 plan §10).

Phase 4 persists the pipeline transcript; Phase 5 only *emits* contract-shaped
events over the existing broadcaster/``/ws/stream`` transport (no new transport):

* ``agent_event`` — one per pipeline stage, each carrying the contract
  ``AgentRun`` with the steps completed so far. The Phase 4 runner returns the
  full transcript at completion rather than streaming stage-by-stage, so this
  is an incremental replay: stage ``i`` carries ``steps[:i + 1]``.
* ``position_update`` — on every lifecycle transition (adopt/modify/close…).
* ``account_snapshot`` — on every equity fold, throttled here at the WS fan-out.
  The engine still folds every tick; only publishing is throttled.

The slow-client guarantee lives in :meth:`Broadcaster.publish` (bounded queue,
drop-for-full, publisher never blocked) and is preserved by construction: every
helper below publishes through ``Broadcaster.publish`` only — never awaiting,
never buffering beyond the broadcaster's own bounded queue.

Hard rules (plan §4): stdlib + ``services.broadcaster`` only — no
``MetaTrader5``/``timesfm``/``torch``/``langgraph`` imports, and no imports from
``app.live`` siblings (they import this module, never the reverse).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.logging_setup import log_extra
from app.services.broadcaster import StreamEventEnvelope

logger = logging.getLogger(__name__)

#: Stream event types (match ``frontend/src/api/contract.ts`` exactly).
AGENT_EVENT_TYPE = "agent_event"
POSITION_UPDATE_TYPE = "position_update"
ACCOUNT_SNAPSHOT_TYPE = "account_snapshot"


class EventPublisher(Protocol):
    """The ``Broadcaster.publish`` surface emitters need (structural)."""

    def publish(self, event: StreamEventEnvelope) -> None:
        """Deliver ``event`` to every subscriber, dropping for full queues."""
        ...


# ---------------------------------------------------------------------------
# agent_event: one per pipeline stage (contract ``AgentRun``)
# ---------------------------------------------------------------------------


def _field(value: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a mapping or an attribute-style stub."""
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _step_output_text(step: Any) -> str:
    """Render one pipeline step as the contract ``AgentStep.output`` string."""
    output = _field(step, "output", {})
    agent = str(_field(step, "agent", "unknown"))
    if isinstance(output, dict):
        rationale = output.get("rationale")
        if isinstance(rationale, str) and rationale.strip():
            return rationale
        error = output.get("error")
        if isinstance(error, str) and error.strip():
            return f"{agent} unavailable: {error}"
        if agent == "risk":
            outcome = output.get("outcome", "pass")
            if outcome == "trade":
                return f"Risk pass: sized {output.get('lots')} lots (engine)."
            if outcome == "veto":
                violation = output.get("violation")
                gate = (
                    violation.get("gate", "unknown")
                    if isinstance(violation, dict)
                    else "unknown"
                )
                return f"Risk veto at gate {gate}."
            return f"Risk abstain ({output.get('reason') or 'no proposal'})."
        if output.get("forecastDegraded") is True:
            detail = output.get("rationale", "forecast degraded; maximum uncertainty.")
            return str(detail)
    return f"{agent} step recorded."


def _to_float(value: Any, default: float = 0.0) -> float:
    """Coerce ``value`` to float, falling back to ``default`` (bools excluded)."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    return default


def _to_int(value: Any, default: int = 0) -> int:
    """Coerce ``value`` to int, falling back to ``default`` (bools excluded)."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    return default


def to_contract_step(step: Any) -> dict[str, Any]:
    """Reshape one pipeline step to the contract ``AgentStep`` (field-for-field)."""
    return {
        "agent": str(_field(step, "agent", "unknown")),
        "model": str(_field(step, "model", "")),
        "latencyMs": _to_float(_field(step, "latency_ms", _field(step, "latencyMs", 0.0))),
        "output": _step_output_text(step),
        "timestamp": _to_int(_field(step, "timestamp_ms", _field(step, "timestamp", 0))),
    }


def _steps_of(result: Any) -> tuple[Any, ...]:
    """Return the pipeline transcript steps, or ``()`` when absent."""
    steps = _field(result, "steps", ())
    if steps is None:
        return ()
    if isinstance(steps, (list, tuple)):
        return tuple(steps)
    return ()


def build_agent_run(
    *,
    run_id: str,
    triggered_at_ms: int,
    setup: Any,
    outcome: str,
    proposal: dict[str, Any] | None,
    steps: tuple[Any, ...],
) -> dict[str, Any]:
    """Build the contract ``AgentRun`` dict for one (partial or full) transcript."""
    run: dict[str, Any] = {
        "id": run_id,
        "triggeredAt": triggered_at_ms,
        "setup": {
            "description": str(_field(setup, "description", "")),
            "timeframe": str(_field(setup, "timeframe", "M15")),
            "bias": str(_field(setup, "bias", "neutral")),
        },
        "steps": [to_contract_step(step) for step in steps],
        "outcome": outcome,
    }
    if outcome == "trade" and isinstance(proposal, dict):
        run["proposedTrade"] = {
            "direction": proposal.get("direction"),
            "entry": proposal.get("entry"),
            "sl": proposal.get("sl"),
            "tp": proposal.get("tp"),
            "lots": proposal.get("lots"),
        }
    return run


def build_agent_event_envelopes(
    *,
    run_id: str,
    triggered_at_ms: int,
    setup: Any,
    outcome: str,
    proposal: dict[str, Any] | None,
    steps: tuple[Any, ...],
) -> list[StreamEventEnvelope]:
    """Build one ``agent_event`` envelope per pipeline stage.

    Stage ``i`` carries the contract run with ``steps[:i + 1]``; a run with no
    recorded steps still yields exactly one envelope (empty ``steps``) so every
    pipeline completion stays observable.
    """
    if not steps:
        run = build_agent_run(
            run_id=run_id,
            triggered_at_ms=triggered_at_ms,
            setup=setup,
            outcome=outcome,
            proposal=proposal,
            steps=(),
        )
        return [StreamEventEnvelope(type=AGENT_EVENT_TYPE, payload={"run": run})]
    envelopes: list[StreamEventEnvelope] = []
    for index in range(len(steps)):
        run = build_agent_run(
            run_id=run_id,
            triggered_at_ms=triggered_at_ms,
            setup=setup,
            outcome=outcome,
            proposal=proposal,
            steps=steps[: index + 1],
        )
        envelopes.append(StreamEventEnvelope(type=AGENT_EVENT_TYPE, payload={"run": run}))
    return envelopes


def emit_agent_events(
    publisher: EventPublisher,
    *,
    run_id: str,
    triggered_at_ms: int,
    setup: Any,
    outcome: str,
    proposal: dict[str, Any] | None,
    steps: tuple[Any, ...],
) -> int:
    """Publish one ``agent_event`` per stage; return the envelope count.

    Never raises into the caller: emission is observability, and a malformed
    stub must not break the trading loop.
    """
    try:
        envelopes = build_agent_event_envelopes(
            run_id=run_id,
            triggered_at_ms=triggered_at_ms,
            setup=setup,
            outcome=outcome,
            proposal=proposal,
            steps=steps,
        )
    except Exception:
        logger.warning("Agent-event build failed; skipping emission", exc_info=True)
        return 0
    for envelope in envelopes:
        publisher.publish(envelope)
    return len(envelopes)


def emit_pipeline_result(publisher: EventPublisher, *, setup: Any, result: Any, now_ms: int) -> int:
    """Emit ``agent_event`` per stage for one completed pipeline run.

    ``result`` is duck-typed (the real ``PipelineSummary`` satisfies it):
    ``run_id``/``outcome``/``reason``/``proposal`` plus optional ``steps`` and
    ``triggered_at_ms``. Returns the envelope count (0 when the publisher is
    absent — there is no absent-publisher path here; the caller guards that).
    """
    raw_steps = _steps_of(result)
    raw_triggered = _field(result, "triggered_at_ms", _field(result, "triggeredAt", now_ms))
    triggered_at_ms = _to_int(raw_triggered, now_ms)
    raw_proposal = _field(result, "proposal", None)
    proposal = raw_proposal if isinstance(raw_proposal, dict) else None
    outcome = str(_field(result, "outcome", "pass"))
    run_id = str(_field(result, "run_id", _field(result, "runId", "")))
    return emit_agent_events(
        publisher,
        run_id=run_id,
        triggered_at_ms=triggered_at_ms,
        setup=setup,
        outcome=outcome,
        proposal=proposal,
        steps=raw_steps,
    )


# ---------------------------------------------------------------------------
# position_update: on every lifecycle transition (contract ``Position``)
# ---------------------------------------------------------------------------


def leg_to_contract_position(
    leg: dict[str, Any],
    *,
    current_price: float,
    pnl: float,
    equity: float,
) -> dict[str, Any]:
    """Reshape one open-leg record to the contract ``Position`` (field-for-field)."""
    pnl_pct = pnl / equity * 100 if equity > 0 else 0.0
    return {
        "id": str(leg.get("ticket", "")),
        "direction": leg.get("direction", "long"),
        "lots": leg.get("lots", 0.0),
        "entry": leg.get("entry", 0.0),
        "sl": leg.get("sl", 0.0),
        "tp": leg.get("tp", 0.0),
        "openedAt": leg.get("openedAt", 0),
        "currentPrice": current_price,
        "pnl": pnl,
        "pnlPct": pnl_pct,
        "method": leg.get("method"),
    }


def build_position_update_envelope(
    positions: list[dict[str, Any]],
    closed: dict[str, Any] | None = None,
) -> StreamEventEnvelope:
    """Build the contract ``position_update`` envelope (``closed`` optional)."""
    payload: dict[str, Any] = {"positions": positions}
    if closed is not None:
        payload["closed"] = closed
    return StreamEventEnvelope(type=POSITION_UPDATE_TYPE, payload=payload)


def emit_position_update(
    publisher: EventPublisher,
    positions: list[dict[str, Any]],
    closed: dict[str, Any] | None = None,
) -> None:
    """Publish one contract ``position_update`` (never raises into the loop)."""
    try:
        publisher.publish(build_position_update_envelope(positions, closed))
    except Exception:
        logger.warning("Position-update emission failed", exc_info=True)


# ---------------------------------------------------------------------------
# account_snapshot: every fold, throttled at the WS fan-out (not the engine)
# ---------------------------------------------------------------------------


def build_account_snapshot_envelope(
    *,
    balance: float,
    equity: float,
    open_risk_pct: float = 0.0,
    daily_pnl: float = 0.0,
    daily_loss_cap_pct: float = 0.0,
    drawdown_pct: float = 0.0,
    drawdown_gate_pct: float = 0.0,
    open_risk_cap_pct: float = 0.0,
    forming_candle: dict[str, Any] | None = None,
    last_completed_candle: dict[str, Any] | None = None,
) -> StreamEventEnvelope:
    """Build the contract ``account_snapshot`` envelope (field-for-field).

    The live fold owns ``balance``/``equity``; the remaining summary fields
    default to ``0.0`` unless the caller supplies measured values (the
    ingestion snapshot provider carries the full caps — the fold path
    carries the real-time balance/equity display). Candles stay ``None`` here:
    candle aggregation is owned by ingestion.
    """
    return StreamEventEnvelope(
        type=ACCOUNT_SNAPSHOT_TYPE,
        payload={
            "account": {
                "balance": balance,
                "equity": equity,
                "openRiskPct": open_risk_pct,
                "dailyPnl": daily_pnl,
                "dailyLossCapPct": daily_loss_cap_pct,
                "drawdownPct": drawdown_pct,
                "drawdownGatePct": drawdown_gate_pct,
                "openRiskCapPct": open_risk_cap_pct,
            },
            "formingCandle": forming_candle,
            "lastCompletedCandle": last_completed_candle,
        },
    )


@dataclass
class AccountSnapshotThrottler:
    """Throttle ``account_snapshot`` publishes at the WS fan-out.

    The engine folds every tick (never throttled); only publishing is gated:
    the first fold publishes immediately, later folds publish at most every
    ``interval_ms`` of tick time. Tick time (not wall-clock) keeps behaviour
    deterministic in tests and dry runs.
    """

    interval_ms: int = 2000
    _last_ms: int | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.interval_ms < 1:
            raise ValueError(f"interval_ms must be >= 1, got {self.interval_ms}")

    def due(self, now_ms: int) -> bool:
        """True when a publish at ``now_ms`` is allowed through."""
        if self._last_ms is None:
            return True
        return now_ms - self._last_ms >= self.interval_ms

    def mark(self, now_ms: int) -> None:
        """Record a publish at ``now_ms`` (call only after publishing)."""
        self._last_ms = now_ms

    def maybe_publish(
        self, publisher: EventPublisher, now_ms: int, envelope: StreamEventEnvelope
    ) -> bool:
        """Publish ``envelope`` when due; return True when published."""
        if not self.due(now_ms):
            return False
        try:
            publisher.publish(envelope)
        except Exception:
            logger.warning(
                "Account-snapshot emission failed", extra=log_extra(), exc_info=True
            )
            return False
        self.mark(now_ms)
        return True


__all__ = [
    "ACCOUNT_SNAPSHOT_TYPE",
    "AGENT_EVENT_TYPE",
    "POSITION_UPDATE_TYPE",
    "AccountSnapshotThrottler",
    "EventPublisher",
    "build_account_snapshot_envelope",
    "build_agent_event_envelopes",
    "build_agent_run",
    "build_position_update_envelope",
    "emit_agent_events",
    "emit_pipeline_result",
    "emit_position_update",
    "leg_to_contract_position",
    "to_contract_step",
]
