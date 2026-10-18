"""Startup reconciliation for the live loop (Phase 5 plan §9.1).

Runs *before* the scheduler task starts, so no cycle ever observes a
half-recovered world:

1. Load ``RuntimeStateService`` (running/paused, peak, baseline — survives
   restart by Phase 2 design) plus the ``loop_state`` marker (heartbeat,
   active tickets, in-flight setup/pipeline-run ids).
2. Pull MT5 positions and reconcile against the open-leg ``trades`` mirror via
   :class:`~app.live.lifecycle.LifecycleManager`: broker tickets with no open
   leg are adopted (``externally-opened``), open legs absent in MT5 resolve
   via ``deals_by_time`` (``broker-close``) or ``unknown-exit``; legs present
   on both sides resume management. No orphan logic: every broker ticket ends
   managed or explicitly closed; every open leg ends matched or resolved.
3. Reclaim a stale pipeline marker per the Phase 4 guard (warning log); a
   fresh marker is left alone, a ``running`` backtest is untouched (different
   subsystem — this module never looks at it).
4. Emit a ``loop_recovered`` summary (counts per outcome) to the logs plus the
   broadcaster; the scheduler starts only after recovery completes.

Recovery failure (broker unreachable at boot) → the loop starts in
entry-halt with lifecycle-only mode and retries recovery on a backoff: it
manages what it can see and places nothing (``broker_reachable=False``,
``retry_after_s`` set).

A halted-entries loop never leaves positions unmanaged — lifecycle management
continues under every halt; only entries stop.

Hard rules (plan §4): broker access only via the ``BrokerClient`` protocol;
persistence only through the :class:`~app.live.lifecycle.TradeStore`
protocol; no ``MetaTrader5``/``timesfm``/``torch``/``langgraph`` imports;
nothing here modifies ``app/risk``, ``app/strategy``, ``app/agents``,
``app/llm``, ``app/forecast``, or ``app/news``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.broker.base import BrokerClient, BrokerError
from app.db.models import LoopStateDoc, RuntimeStateDoc
from app.live.events import EventPublisher
from app.live.lifecycle import LifecycleConfig, LifecycleManager, TradeStore
from app.logging_setup import log_extra
from app.services.broadcaster import StreamEventEnvelope

logger = logging.getLogger(__name__)

#: Stream event type for the recovery summary (existing broadcaster, no transport).
RECOVERY_EVENT_TYPE = "loop_recovered"


@dataclass(frozen=True, slots=True)
class RecoveryConfig:
    """Tuning for :func:`recover`."""

    #: A pipeline marker older than this is reclaimed (mirrors the Phase 4
    #: ``claim_pipeline_run`` default so both agree on "stale").
    stale_after_ms: int = 900_000
    #: How long the scheduler waits before retrying a broker-down boot.
    boot_retry_backoff_s: float = 30.0

    def __post_init__(self) -> None:
        if self.stale_after_ms < 1:
            raise ValueError(f"stale_after_ms must be >= 1, got {self.stale_after_ms}")
        if self.boot_retry_backoff_s <= 0:
            raise ValueError(f"boot_retry_backoff_s must be > 0, got {self.boot_retry_backoff_s}")


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    """Outcome of one startup reconciliation (counts per outcome, plan §9.1)."""

    matched: int = 0
    adopted: tuple[str, ...] = ()
    deal_closed: tuple[str, ...] = ()
    unknown_exits: tuple[str, ...] = ()
    stale_marker_reclaimed: bool = False
    broker_reachable: bool = True
    entry_halt: bool = False
    lifecycle_only: bool = False
    paused: bool = False
    retry_after_s: float | None = None


class RuntimeStateLike(Protocol):
    """The ``RuntimeStateService`` surface recovery needs (structural)."""

    async def load(self) -> None:
        """Read the persisted runtime state into memory."""
        ...

    async def snapshot(self) -> RuntimeStateDoc:
        """Return a copy of the current runtime state."""
        ...

    async def release_pipeline_run(self, run_id: str) -> None:
        """Release the single-flight marker previously claimed by ``run_id``."""
        ...


class LoopStateLike(Protocol):
    """The ``LoopStateRepository`` surface recovery needs (structural)."""

    async def get(self) -> LoopStateDoc:
        """Return the stored loop-state marker (defaults when absent)."""
        ...


def _summary_payload(result: RecoveryResult) -> dict[str, Any]:
    """Build the JSON-serializable ``loop_recovered`` payload."""
    return {
        "matched": result.matched,
        "adopted": len(result.adopted),
        "dealClosed": len(result.deal_closed),
        "unknownExits": len(result.unknown_exits),
        "staleMarkerReclaimed": result.stale_marker_reclaimed,
        "broker_reachable": result.broker_reachable,
        "entryHalt": result.entry_halt,
        "lifecycleOnly": result.lifecycle_only,
        "paused": result.paused,
    }


async def recover(
    *,
    runtime: RuntimeStateLike,
    loop_state: LoopStateLike,
    store: TradeStore,
    broker: BrokerClient,
    now_ms: int,
    now_utc: datetime,
    prices: Mapping[str, tuple[float, float]] | None = None,
    lifecycle_config: LifecycleConfig | None = None,
    config: RecoveryConfig | None = None,
    broadcaster: EventPublisher | None = None,
    decision_log: Any | None = None,
    cooldown: Any | None = None,
) -> RecoveryResult:
    """Reconcile broker truth against the ``trades`` mirror before scheduling.

    Loads runtime + loop-state markers, reclaims a stale pipeline marker,
    then delegates position-vs-leg reconciliation to the lifecycle manager
    (adopt / deal-resolve / unknown-exit / resume). Emits ``loop_recovered``
    to ``broadcaster`` when one is wired in. Never raises
    :class:`~app.broker.base.BrokerError`: a broker that cannot be read at
    boot yields a lifecycle-only entry-halt with a retry backoff instead.
    """
    settings = config if config is not None else RecoveryConfig()
    await runtime.load()
    snapshot = await runtime.snapshot()
    marker = await loop_state.get()
    logger.info(
        "Loop recovery starting",
        extra=log_extra(
            heartbeat_ms=marker.heartbeatMs,
            active_tickets=len(marker.activeTickets),
            system_state=snapshot.systemState,
        ),
    )

    stale_marker_reclaimed = False
    pipeline_run_id = snapshot.pipelineRunId
    if pipeline_run_id is not None:
        claimed_at = snapshot.pipelineClaimedAt or 0
        if now_ms - claimed_at >= settings.stale_after_ms:
            logger.warning(
                "Reclaiming stale pipeline marker at boot",
                extra=log_extra(previous_run=pipeline_run_id, age_ms=now_ms - claimed_at),
            )
            await runtime.release_pipeline_run(pipeline_run_id)
            stale_marker_reclaimed = True

    paused = snapshot.systemState == "paused"

    try:
        broker_positions = await broker.positions()
    except BrokerError as exc:
        logger.warning(
            "Broker unreachable at boot; loop starts in lifecycle-only entry-halt",
            extra=log_extra(error=str(exc)),
        )
        result = RecoveryResult(
            stale_marker_reclaimed=stale_marker_reclaimed,
            broker_reachable=False,
            entry_halt=True,
            lifecycle_only=True,
            paused=paused,
            retry_after_s=settings.boot_retry_backoff_s,
        )
        if broadcaster is not None:
            broadcaster.publish(
                StreamEventEnvelope(
                    type=RECOVERY_EVENT_TYPE, payload=dict(_summary_payload(result))
                )
            )
        logger.warning("Loop recovered (broker down)", extra=log_extra(**_summary_payload(result)))
        return result

    broker_tickets = {str(position.ticket) for position in broker_positions}
    open_before = {str(leg.get("ticket")) for leg in await store.list_open()}

    manager = LifecycleManager(
        store,
        broker,
        config=lifecycle_config or LifecycleConfig(),
        decision_log=decision_log,
        cooldown=cooldown,
    )
    try:
        cycle = await manager.run_cycle(
            prices=prices or {},
            now_ms=now_ms,
            now_utc=now_utc,
            paused=paused,
        )
    except BrokerError as exc:
        logger.warning(
            "Broker failed mid-recovery; loop starts in lifecycle-only entry-halt",
            extra=log_extra(error=str(exc)),
        )
        result = RecoveryResult(
            stale_marker_reclaimed=stale_marker_reclaimed,
            broker_reachable=False,
            entry_halt=True,
            lifecycle_only=True,
            paused=paused,
            retry_after_s=settings.boot_retry_backoff_s,
        )
        if broadcaster is not None:
            broadcaster.publish(
                StreamEventEnvelope(
                    type=RECOVERY_EVENT_TYPE, payload=dict(_summary_payload(result))
                )
            )
        return result

    open_after = {str(leg.get("ticket")) for leg in await store.list_open()}
    matched = len(open_before & broker_tickets & open_after)

    result = RecoveryResult(
        matched=matched,
        adopted=cycle.adopted,
        deal_closed=cycle.broker_closed,
        unknown_exits=cycle.unknown_exits,
        stale_marker_reclaimed=stale_marker_reclaimed,
        broker_reachable=True,
        entry_halt=paused,
        lifecycle_only=False,
        paused=paused,
    )
    if broadcaster is not None:
        broadcaster.publish(
            StreamEventEnvelope(type=RECOVERY_EVENT_TYPE, payload=dict(_summary_payload(result)))
        )
    logger.info(
        "Loop recovered",
        extra=log_extra(
            matched=matched,
            adopted=len(cycle.adopted),
            deal_closed=len(cycle.broker_closed),
            unknown_exits=len(cycle.unknown_exits),
        ),
    )
    return result


__all__ = [
    "RECOVERY_EVENT_TYPE",
    "LoopStateLike",
    "RecoveryConfig",
    "RecoveryResult",
    "RuntimeStateLike",
    "recover",
]
