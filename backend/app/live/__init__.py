"""The live execution loop (Phase 5): 24/5 autonomous trading on the MT5 demo account.

Hard rules (plan §4): nothing in ``app.live`` may import ``MetaTrader5``,
``timesfm``, ``torch``, or ``langgraph`` — broker access only via the
``BrokerClient`` protocol, AI only via the Phase 4 runner, decisions only via
the Phase 3 detector/engine. Nothing here modifies ``app.risk``,
``app.strategy``, ``app.agents``, ``app.llm``, ``app.forecast``, or
``app.news``.
"""

from app.live.bars import BarTracker, PollOutcome, PollStatus, TimeframePollState, update_poll_state
from app.live.equity import EquityEngine
from app.live.events import (
    ACCOUNT_SNAPSHOT_TYPE,
    AGENT_EVENT_TYPE,
    POSITION_UPDATE_TYPE,
    AccountSnapshotThrottler,
    EventPublisher,
    build_account_snapshot_envelope,
    build_agent_event_envelopes,
    build_agent_run,
    build_position_update_envelope,
    emit_agent_events,
    emit_pipeline_result,
    emit_position_update,
    leg_to_contract_position,
    to_contract_step,
)
from app.live.lifecycle import (
    CycleResult,
    InMemoryTradeStore,
    LifecycleConfig,
    LifecycleManager,
    TradeStore,
)
from app.live.orders import (
    GateSnapshot,
    InMemoryOrderAudit,
    OrderAuditSink,
    OrderOutcome,
    OrderProposal,
    OrderStatus,
    adverse_drift_points,
    build_order_comment,
    entry_drift_points,
    place_order,
    revalidate,
)
from app.live.parity import BarMismatch, ParityResult, ParityTracker, compare_bars
from app.live.recovery import (
    RECOVERY_EVENT_TYPE,
    LoopStateLike,
    RecoveryConfig,
    RecoveryResult,
    RuntimeStateLike,
    recover,
)
from app.live.watchdog import Watchdog, WatchdogConfig, WatchdogDecision

__all__ = [
    "ACCOUNT_SNAPSHOT_TYPE",
    "AGENT_EVENT_TYPE",
    "POSITION_UPDATE_TYPE",
    "AccountSnapshotThrottler",
    "BarMismatch",
    "BarTracker",
    "CycleResult",
    "EquityEngine",
    "EventPublisher",
    "GateSnapshot",
    "InMemoryOrderAudit",
    "InMemoryTradeStore",
    "LifecycleConfig",
    "LifecycleManager",
    "LoopStateLike",
    "OrderAuditSink",
    "OrderOutcome",
    "OrderProposal",
    "OrderStatus",
    "ParityResult",
    "ParityTracker",
    "PollOutcome",
    "PollStatus",
    "RECOVERY_EVENT_TYPE",
    "RecoveryConfig",
    "RecoveryResult",
    "RuntimeStateLike",
    "TimeframePollState",
    "TradeStore",
    "Watchdog",
    "WatchdogConfig",
    "WatchdogDecision",
    "build_account_snapshot_envelope",
    "build_agent_event_envelopes",
    "build_agent_run",
    "adverse_drift_points",
    "build_order_comment",
    "build_position_update_envelope",
    "compare_bars",
    "emit_agent_events",
    "emit_pipeline_result",
    "emit_position_update",
    "entry_drift_points",
    "leg_to_contract_position",
    "place_order",
    "recover",
    "revalidate",
    "to_contract_step",
    "update_poll_state",
]
