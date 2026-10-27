"""The 24/5 live-loop scheduler: one asyncio cycle every ``LOOP_POLL_INTERVAL_S``.

Phase 5 plan §5.1 + §5.3 + §5.4. Fixed step order per cycle so every cycle is
auditable:

1. **Heartbeat stamp** — ``loopHeartbeatMs`` + cycle counter (+ the managed
   ticket list via the ``active_tickets`` seam) to the loop-state marker (the
   watchdog's stall signal; a missing stamp means stall).
2. **Bar poll** — ``rates_from_pos`` for M15/H1/H4, staggered so the worker
   thread never receives more than one timeframe at once; closed-bar
   discipline via :class:`app.live.bars.BarTracker` (forming bars never reach
   the detector). Gaps on any polled timeframe join ``poll_notes``.
3. **Lifecycle pass first** — reconcile + manage open positions *before*
   considering new entries, so trailing/BE/weekend-close work on quiet cycles.
4. **Setup scan** — on every newly-closed M15 bar: intermediate closes are
   recorded as ``superseded`` setupSkipped rows (never silent) and only the
   latest close is scanned; the trailing H4/H1/M15 windows from *polled* bars
   feed the Phase 3 detector entry point verbatim
   (``app.strategy.detector.evaluate``). When a stored-bar reader is wired,
   the triggering close is also compared against stored bars (polled-vs-stored
   parity): mismatches append a poll note and count, and ``parity_halt_after``
   consecutive mismatches halt entries.
5. **Gate pre-check** — after the detector, before spending LLM money:
   paused? stopped? entry-halted? session blocked? calendar blocked? gates
   tripped (or probe failed)? Any ``yes`` → logged skip with reason
   (+ gate id), no pipeline run.
6. **Pipeline trigger** — accepted setup → the injected runner (production
   wires ``services.pipeline.run_pipeline_for_setup``). Busy →
   ``setupSkipped pipeline-busy``; pipeline ``TimeoutError`` (including
   ``asyncio.TimeoutError``) → ``setupSkipped pipeline-timeout``; unexpected
   non-busy errors still propagate (they are bugs, not input faults).
   ``trade`` flows to the injected trade function (production wires
   :func:`make_orders_trade_fn`, the ``orders.py`` path); ``pass`` / ``veto``
   are first-class records.
7. **Equity tick fold** — latest tick into the equity engine (display path;
   throttled persistence + broker reconcile live in the engine / later wiring).

Poll/lifecycle broker faults map through the broker taxonomy: ``MarketClosed``
→ idle-healthy (weekends are normal, not errors); ``TransientIpcError`` and
other :class:`~app.broker.base.BrokerError` faults → backoff-and-continue;
``BrokerUnavailable`` on ``N`` consecutive cycles → entry-halt signal for the
watchdog (lifecycle management continues — a halted loop never orphans
positions). All skips (busy, pre-check, stale, pass/veto) are first-class
:class:`DecisionRecord` rows counted on the status payload.

Hard rules (plan §4): this module calls ``app.risk`` / ``app.strategy`` /
``app.agents.state`` (frozen value types) and ``app.live`` siblings only — it
never imports ``MetaTrader5``, ``timesfm``, ``torch``, or ``langgraph``, and
never modifies ``risk`` / ``strategy`` / ``agents`` / ``llm`` / ``forecast`` /
``news``. The pipeline runner and trade function are *injected* callables so
this module never imports ``services.pipeline`` (which would pull ``langgraph``
transitively): the injected runner must raise an error named
``PipelineBusyError`` carrying ``setup_id`` on overlap (the real
``services.pipeline.PipelineBusyError`` satisfies this structurally), which is
duck-typed here — see :func:`_is_busy_error`.

Seams left for later build-order steps (named, not speculative): the stored-bar
parity reader (``stored_bars_fn`` + ``on_parity_mismatch``; production reads the
``OhlcRepository`` and the callback feeds the watchdog/status), the
calendar-blocked window feed (``calendar_fn``; production reads the Phase 4
news cache), the gate probe (``gate_probe_fn``; production evaluates the Phase
3 engine against a fresh snapshot), the managed-ticket list (``active_tickets``
per cycle, wired from the lifecycle pass), and lifespan wiring
(``LOOP_ENABLED``, recovery-before-start — steps 8–9).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, Protocol, TypeGuard
from uuid import uuid4

from app.agents.fusion import (
    DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT,
    forecaster_direction,
    forecaster_move_pct,
)
from app.agents.state import BarBundle, SetupBundle
from app.broker.base import (
    Bar,
    BrokerClient,
    BrokerError,
    BrokerUnavailable,
    MarketClosed,
    TransientIpcError,
)
from app.forecast.interface import ForecastResult
from app.live.bars import BarTracker
from app.live.cooldown import LossCooldown
from app.live.decisions import DecisionLog
from app.live.events import EventPublisher, emit_pipeline_result
from app.live.lifecycle import CycleResult
from app.live.orders import (
    DEFAULT_MAX_ENTRY_SLIPPAGE_POINTS,
    GateSnapshot,
    OrderOutcome,
    OrderProposal,
    place_order,
)
from app.live.parity import ParityResult, ParityTracker, compare_bars
from app.logging_setup import log_extra
from app.risk.engine import sl_distance_from_atr, tp_distance
from app.risk.session import BlockedWindow, entry_allowed, session_for_timestamp
from app.risk.types import BarSeries
from app.strategy.detector import DetectorResult, Setup, evaluate
from app.strategy.params import StrategyParams
from app.timeframes import CANDLE_TIMEFRAMES, Timeframe
from app.timeutil import now_utc, utc_to_epoch_ms

logger = logging.getLogger(__name__)

#: Poll order within the 5s window (staggered, one timeframe per step). M5 is
#: deliberately absent: the detector never consumed it (§2.4), so polling it
#: was pure worker load plus failure surface. ``BarTracker`` still tracks M5
#: for any direct caller — only the loop poll drops it.
POLL_ORDER: tuple[Timeframe, ...] = ("M15", "H1", "H4")

#: Default poll cadence in seconds (``LOOP_POLL_INTERVAL_S``).
DEFAULT_POLL_INTERVAL_S = 5.0

#: Cap on retained decision rows. The 24/5 loop appends every cycle, so the
#: in-memory audit log is a ring (oldest evicted first) while ``skip_counts``
#: stay cumulative for the status payload.
MAX_RECORDS = 5000

#: Skip-class reasons bump the loop-state ``skipCount`` marker. Execution
#: outcomes (``trade-filled`` / ``order-rejected`` / ``order-failed``) and
#: detector silence (``no-setup``) are recorded + counted on the status
#: payload but are not skips, so they never touch the marker.
SKIP_REASONS: frozenset[str] = frozenset(
    {
        "pipeline-busy",
        "pipeline-timeout",
        "detector-failed",
        "probe-error",
        "superseded",
        "paused",
        "loop-stopped",
        "entry-halted",
        "session-blocked",
        "calendar-blocked",
        "gates-tripped",
        "pass",
        "veto",
        "forecaster-pass",
        "forecaster-contradiction",
        "forecaster-unavailable",
        "forecaster-failed",
        "entry-stale",
        "gate-veto",
        "trade-no-proposal",
        "trade-no-price",
        "position-cap",
        "setup-duplicate",
        "tickets-unavailable",
        "same-direction",
        "post-loss-cooldown",
    }
)


class DetectorFn(Protocol):
    """The Phase 3 detector entry point, called verbatim on closed bars."""

    def __call__(
        self,
        h4: BarSeries,
        h1: BarSeries,
        m15: BarSeries,
        params: StrategyParams,
        *,
        m15_forming: bool = ...,
        event_windows: Sequence[tuple[int, int]] = ...,
    ) -> DetectorResult:
        """Evaluate one aligned (H4, H1, M15) window of closed bars."""
        ...


class PipelineResult(Protocol):
    """Structural runner outcome (the real ``PipelineSummary`` satisfies this)."""

    run_id: str
    outcome: Literal["trade", "pass", "veto"]
    reason: str | None
    proposal: Mapping[str, Any] | None


class PipelineRunner(Protocol):
    """One pipeline run over a frozen setup (production: the Phase 4 runner).

    Must raise an error named ``PipelineBusyError`` carrying ``setup_id``
    when a run is already active (duck-typed by :func:`_is_busy_error`).
    ``method`` (P2-1) is the resolved strategy method; runners that do not
    understand it may ignore the extra keyword (production forwards it to
    ``run_pipeline_for_setup``).
    """

    async def __call__(
        self, setup: SetupBundle, bars: BarBundle, *, run_id: str, method: str = ...
    ) -> PipelineResult:
        """Run the pipeline for ``setup`` and return its outcome."""
        ...


#: One order placement over a revalidated proposal (production: orders.py).
TradeFn = Callable[[OrderProposal, float], Awaitable[OrderOutcome]]

#: Resolves the active strategy method for the next setup (P2-1). Production
#: reads the per-setup risk config; the default is the shipped ``detector_only``
#: (deterministic — the detector owns direction/entry/stop, no LLM decider). The
#: legacy ``multi_agent`` LLM path stays selectable but is NOT the default.
MethodFn = Callable[[], str]

#: Default strategy method when no ``method_fn`` is wired. ``detector_only`` is
#: the shipped live default (roadmap §1.5): deterministic, no LLM call.
DEFAULT_STRATEGY_METHOD = "detector_only"

#: Lots ceiling carried by a ``detector_only`` proposal. The detector supplies
#: the direction/entry/stop; the order path re-sizes from the live snapshot and
#: can only shrink this (``orders.place_order``), so the executed size is always
#: engine truth — the field is a bound, never the traded volume.
DETECTOR_ONLY_LOTS_CEILING = 100.0

#: Method B (``forecaster_only``) runs **only** TimesFM: the injected
#: ``forecast_fn`` receives the setup window (H4/H1/M15) plus the frozen symbol
#: config and returns a :class:`ForecastResult`; the threshold rule in
#: :mod:`app.agents.fusion` then picks the direction. No LLM is ever called.
#: The scheduler never imports TimesFM — production injects the window
#: builder + the singleton forecaster via ``main.py``.
ForecasterFn = Callable[..., Awaitable[ForecastResult]]


class LoopMarker(Protocol):
    """Heartbeat + skip-counter seam (``LoopStateRepository`` satisfies this)."""

    async def heartbeat(
        self,
        *,
        heartbeat_ms: int,
        cycle: int,
        active_tickets: Sequence[str],
        in_flight_setup_id: str | None = ...,
        in_flight_run_id: str | None = ...,
    ) -> object:
        """Stamp the cycle heartbeat and return the marker."""
        ...

    async def record_skip(self, count: int = ...) -> object:
        """Increment the setup-skip counter and return the marker."""
        ...

    async def get(self) -> object:
        """Return the stored marker (the restart-dedup read seam).

        ``lastTradedSetupId`` is read defensively via ``getattr`` so a marker
        that does not carry the field degrades to "no marker", never a crash.
        """
        ...

    async def last_traded_setup_id(self) -> str | None:
        """Return just the newest traded setup id (projection read, review F7).

        Cheap alternative to :meth:`get` for the per-scan dedup check; a marker
        without the field or a read failure returns ``None``.
        """
        ...

    async def record_traded_setup(self, setup_id: str, at_ms: int) -> object:
        """Persist the newest traded setup id + wall-clock ms (restart dedup)."""
        ...


class LifecyclePass(Protocol):
    """One lifecycle reconcile + manage pass (``LifecycleManager`` satisfies this)."""

    async def run_cycle(
        self,
        *,
        prices: Mapping[str, tuple[float, float]],
        now_ms: int,
        now_utc: datetime,
        paused: bool = ...,
    ) -> CycleResult:
        """Reconcile then manage every ticket; never leave one unmanaged."""
        ...


class EquityFold(Protocol):
    """Tick-fold seam (``EquityEngine`` satisfies this structurally)."""

    def on_tick(
        self, *, symbol: str, bid: float, ask: float, timestamp_ms: int
    ) -> object:
        """Fold one tick into equity (pure CPU, no broker calls)."""
        ...


@dataclass(frozen=True, slots=True)
class SchedulerConfig:
    """Tuning for :class:`LiveScheduler` (all wired from settings by lifespan)."""

    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S
    #: Bars fetched per timeframe per poll. Must exceed ``window_bars``: the
    #: cold start seeds the whole closed prefix of the first poll, so a poll
    #: shorter than the retained window leaves the H4 EMA under-seeded and the
    #: detector reads ``neutral-bias`` for days after every restart (H4 only
    #: gains one closed bar per 4h, so a short seed takes ~17 days to refill).
    bar_count: int = 300
    window_bars: int = 200
    stagger_s: float = 0.25
    max_unavailable_cycles: int = 3
    parity_halt_after: int = 3
    #: Maximum concurrent open tickets allowed before entries are gated. The
    #: live loop is single-symbol, so ``active_tickets`` is effectively a global
    #: cap (see :meth:`LiveScheduler._precheck`). Wired explicitly (=1) in
    #: ``main.py`` (Phase 0 0.1).
    max_open_positions: int = 1
    #: Refuse a new entry while any *same-direction* position is open, even
    #: below the global cap (Phase 0 0.1: backtest holds one position at a
    #: time, so this is the live↔backtest concurrency-parity rule — the
    #: single-symbol loop has exactly one direction to check).
    refuse_same_direction: bool = True
    symbol: str = "XAUUSD-VIP"
    session: str = "live"
    friday_cutoff: str = "20:00"
    sunday_reopen: str = "22:05"

    def __post_init__(self) -> None:
        if self.poll_interval_s <= 0:
            raise ValueError(f"poll_interval_s must be > 0, got {self.poll_interval_s}")
        if self.bar_count < 1:
            raise ValueError(f"bar_count must be >= 1, got {self.bar_count}")
        if self.window_bars < 1:
            raise ValueError(f"window_bars must be >= 1, got {self.window_bars}")
        if self.bar_count <= self.window_bars:
            raise ValueError(
                f"bar_count ({self.bar_count}) must exceed window_bars "
                f"({self.window_bars}) so the cold start seeds a full, warm window"
            )
        if self.stagger_s < 0:
            raise ValueError(f"stagger_s must be >= 0, got {self.stagger_s}")
        if self.max_unavailable_cycles < 1:
            raise ValueError(
                f"max_unavailable_cycles must be >= 1, got {self.max_unavailable_cycles}"
            )
        if self.parity_halt_after < 1:
            raise ValueError(
                f"parity_halt_after must be >= 1, got {self.parity_halt_after}"
            )
        if self.max_open_positions < 1:
            raise ValueError(f"max_open_positions must be >= 1, got {self.max_open_positions}")
        if not self.symbol:
            raise ValueError("symbol must not be empty")


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    """One first-class audit row: every skip, pass/veto, and fill (plan §5.3)."""

    cycle: int
    timestamp_ms: int
    setup_id: str | None
    reason: str
    gate: str | None = None
    detail: str | None = None
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class Heartbeat:
    """One loop-state heartbeat stamp (in-memory marker log entry)."""

    heartbeat_ms: int
    cycle: int
    active_tickets: tuple[str, ...]
    in_flight_setup_id: str | None
    in_flight_run_id: str | None


@dataclass(frozen=True, slots=True)
class CycleReport:
    """Outcome of one scheduler cycle (audit + tests)."""

    cycle: int
    timestamp_ms: int
    lifecycle: CycleResult
    decisions: tuple[DecisionRecord, ...]
    poll_notes: tuple[str, ...]
    idle: bool
    halted: bool
    detector_ran: bool


@dataclass(frozen=True, slots=True)
class LoopStatus:
    """Status-payload snapshot: every decision reason counted (§5.3 + §10)."""

    state: Literal["running", "halted", "stopped"]
    cycle: int
    skip_counts: dict[str, int]
    total_decisions: int
    unavailable_streak: int
    entry_halt: bool
    halt_reason: str | None
    last_heartbeat_ms: int
    equity_folds: int
    parity_mismatch_count: int = 0


class InMemoryLoopMarker:
    """DB-free :class:`LoopMarker` for tests and dry runs (no Mongo)."""

    def __init__(self) -> None:
        self.heartbeats: list[Heartbeat] = []
        self.skip_count = 0
        # camelCase mirrors ``LoopStateDoc`` so the double satisfies the same
        # read seam the real repository exposes.
        self.lastTradedSetupId: str | None = None  # noqa: N815
        self.lastTradedAtMs = 0  # noqa: N815

    async def heartbeat(
        self,
        *,
        heartbeat_ms: int,
        cycle: int,
        active_tickets: Sequence[str],
        in_flight_setup_id: str | None = None,
        in_flight_run_id: str | None = None,
    ) -> None:
        """Append one heartbeat stamp to the in-memory log."""
        self.heartbeats.append(
            Heartbeat(
                heartbeat_ms=heartbeat_ms,
                cycle=cycle,
                active_tickets=tuple(active_tickets),
                in_flight_setup_id=in_flight_setup_id,
                in_flight_run_id=in_flight_run_id,
            )
        )

    async def record_skip(self, count: int = 1) -> None:
        """Increment the in-memory skip counter."""
        self.skip_count += count

    async def get(self) -> InMemoryLoopMarker:
        """Return this marker (the restart-dedup read seam)."""
        return self

    async def last_traded_setup_id(self) -> str | None:
        """Return just the newest traded setup id (projection seam, review F7)."""
        return self.lastTradedSetupId

    async def record_traded_setup(self, setup_id: str, at_ms: int) -> None:
        """Record the newest traded setup id + wall-clock ms."""
        self.lastTradedSetupId = setup_id  # noqa: N815
        self.lastTradedAtMs = at_ms  # noqa: N815


def _is_busy_error(exc: BaseException) -> bool:
    """True for single-flight rejections without importing the pipeline runner.

    The real ``services.pipeline.PipelineBusyError`` is named exactly this and
    carries ``setup_id``; matching on name + attribute keeps ``app.live`` free
    of the ``langgraph`` import the runner pulls transitively.
    """
    return type(exc).__name__ == "PipelineBusyError" and hasattr(exc, "setup_id")


def _is_number(value: Any) -> TypeGuard[int | float]:
    """True for real numerics (bools excluded — ``isinstance(True, int)``)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _ticket_strs(
    active_tickets: Sequence[str | tuple[str, str | None]],
) -> tuple[str, ...]:
    """Plain ticket strings for persistence (a tuple entry's ticket is [0])."""
    return tuple(t[0] if isinstance(t, tuple) else t for t in active_tickets)


def build_order_proposal(
    *,
    symbol: str,
    setup_id: str,
    run_id: str,
    proposal: Mapping[str, Any] | None,
    session: str = "live",
    method: str | None = None,
    atr: float | None = None,
) -> OrderProposal | None:
    """Map a pipeline ``trade`` proposal dict to :class:`OrderProposal`.

    Returns None when the proposal is absent or malformed (never builds a
    half-known order — the caller records ``trade-no-proposal`` instead).
    ``method`` is the resolved strategy method (P2-1), threaded onto the
    proposal so it lands on the ``trades.method`` tag. ``atr`` is the detector
    ATR at trigger (review F3): the proposal's SL distance is ``|entry − sl|``,
    and both ride onto the open leg's ``riskInputs`` so live trailing/BE is
    live rather than silently skipped.
    """
    if not isinstance(proposal, Mapping):
        return None
    direction = proposal.get("direction")
    if direction not in ("long", "short"):
        return None
    entry = proposal.get("entry")
    sl = proposal.get("sl")
    tp = proposal.get("tp")
    lots = proposal.get("lots")
    if not (
        _is_number(entry)
        and _is_number(sl)
        and _is_number(tp)
        and _is_number(lots)
        and entry > 0
        and sl > 0
        and tp > 0
        and lots > 0
    ):
        return None
    return OrderProposal(
        symbol=symbol,
        direction=direction,
        entry=float(entry),
        sl=float(sl),
        tp=float(tp),
        lots=float(lots),
        setup_id=setup_id,
        run_id=run_id,
        session=session,
        method=method,
        atr=float(atr) if _is_number(atr) and atr > 0 else None,
        sl_distance=abs(float(entry) - float(sl)),
    )


def build_detector_proposal(
    *,
    symbol: str,
    setup_id: str,
    run_id: str,
    setup: Setup,
    params: StrategyParams,
    session: str = "live",
    method: str = "detector_only",
    risk_config: Any = None,
) -> OrderProposal | None:
    """Build the ``detector_only`` proposal straight from the detector setup.

    The detector supplies direction/entry/stop anchor; SL distance is
    ``ATR × atrSlMultiplier`` and TP ``SL × riskReward``, resolved from the
    **live ``RiskConfig``** via ``app.risk.engine`` — the same helpers the
    backtest uses (review F4), so all four methods share one SL/TP spine and an
    operator edit to ``atrSlMultiplier``/``riskReward`` applies here too.
    ``params`` remains the fallback when no risk config is wired (parity:
    ``StrategyParams()`` defaults 1.5/2.0, per AGENTS.md). Lots is a ceiling
    only: ``orders.place_order`` re-validates and sizes from the live snapshot,
    shrinking but never growing the order, so the executed volume is always
    engine truth. Returns None when the setup carries no usable entry/ATR
    (never a half-known order).
    """
    direction = setup.direction
    entry = setup.trigger_price
    atr = setup.atr_at_trigger
    if direction not in ("long", "short") or not _is_number(entry) or entry <= 0:
        return None
    if not _is_number(atr) or atr <= 0:
        return None
    if risk_config is not None:
        sl_dist = sl_distance_from_atr(float(atr), risk_config)
        tp_dist = tp_distance(sl_dist, risk_config)
    else:
        sl_dist = float(atr) * params.atr_sl_multiplier
        tp_dist = sl_dist * params.risk_reward
    if sl_dist <= 0:
        return None
    if direction == "long":
        sl = entry - sl_dist
        tp = entry + tp_dist
    else:
        sl = entry + sl_dist
        tp = entry - tp_dist
    if sl <= 0 or tp <= 0:
        return None
    return OrderProposal(
        symbol=symbol,
        direction=direction,
        entry=float(entry),
        sl=float(sl),
        tp=float(tp),
        lots=DETECTOR_ONLY_LOTS_CEILING,
        setup_id=setup_id,
        run_id=run_id,
        session=session,
        method=method,
        atr=float(atr),
        sl_distance=sl_dist,
    )


def _violation_gate(result: PipelineResult) -> str | None:
    """Extract the risk-gate id from a ``veto`` outcome, if the runner carried one."""
    violation = getattr(result, "violation", None)
    if isinstance(violation, Mapping):
        gate = violation.get("gate")
        return gate if isinstance(gate, str) else None
    return None


def _result_cost(result: PipelineResult) -> float:
    """Extract the run cost in USD (0.0 when the runner did not carry one)."""
    cost = getattr(result, "cost_usd", 0.0)
    return float(cost) if _is_number(cost) else 0.0


def make_orders_trade_fn(
    broker: BrokerClient,
    gates_fn: Callable[[], GateSnapshot],
    *,
    max_entry_slippage_points: float = DEFAULT_MAX_ENTRY_SLIPPAGE_POINTS,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> TradeFn:
    """Build the production trade function: the ``orders.py`` path (plan §5.2).

    ``gates_fn`` must return a *fresh* account/risk snapshot per call — the
    market moved during the 30–90s pipeline run, so the proposal is
    revalidated, never blindly executed. Lifespan wires this; tests pass a
    frozen snapshot or a stub ``TradeFn`` instead.
    """

    async def _trade(proposal: OrderProposal, current_price: float) -> OrderOutcome:
        return await place_order(
            proposal,
            broker=broker,
            current_price=current_price,
            gates=gates_fn(),
            max_entry_slippage_points=max_entry_slippage_points,
            sleep=sleep if sleep is not None else asyncio.sleep,
        )

    return _trade


class LiveScheduler:
    """One supervised asyncio cycle over bars → lifecycle → detector → pipeline."""

    def __init__(
        self,
        *,
        broker: BrokerClient,
        marker: LoopMarker,
        lifecycle: LifecyclePass,
        run_pipeline: PipelineRunner,
        trade_fn: TradeFn,
        config: SchedulerConfig | None = None,
        detector: DetectorFn = evaluate,
        params: StrategyParams | None = None,
        paused_fn: Callable[[], bool] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        calendar_fn: Callable[[], Sequence[BlockedWindow]] | None = None,
        gate_probe_fn: Callable[[], tuple[bool, str | None]] | None = None,
        tick_fn: Callable[[], tuple[float, float] | None] | None = None,
        equity: EquityFold | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        broadcaster: EventPublisher | None = None,
        parity_tracker: ParityTracker | None = None,
        stored_bars_fn: Callable[[Timeframe], Sequence[Bar]] | None = None,
        bars_sink_fn: Callable[[Timeframe, Sequence[Bar]], Awaitable[None]] | None = None,
        on_parity_mismatch: Callable[[ParityResult], Awaitable[None]] | None = None,
        method_fn: Callable[[], str] | None = None,
        risk_config_fn: Callable[[], Any] | None = None,
        forecast_fn: ForecasterFn | None = None,
        forecast_threshold_pct: float = DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT,
        decision_log: DecisionLog | None = None,
        cooldown: LossCooldown | None = None,
    ) -> None:
        self._broker = broker
        self._marker = marker
        self._lifecycle = lifecycle
        self._pipeline = run_pipeline
        self._trade_fn = trade_fn
        self._config = config if config is not None else SchedulerConfig()
        self._detector = detector
        self._params = params if params is not None else StrategyParams()
        self._paused_fn = paused_fn if paused_fn is not None else (lambda: False)
        self._now_fn = now_fn if now_fn is not None else now_utc
        self._calendar_fn = calendar_fn if calendar_fn is not None else (lambda: ())
        self._gate_probe_fn = gate_probe_fn
        if gate_probe_fn is None:

            def _no_trip() -> tuple[bool, str | None]:
                return (False, None)

            self._gate_probe_fn = _no_trip
        self._tick_fn = tick_fn if tick_fn is not None else (lambda: None)
        self._equity = equity
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._broadcaster = broadcaster
        if parity_tracker is not None:
            self._parity = parity_tracker
        else:
            self._parity = ParityTracker(halt_after=self._config.parity_halt_after)
        self._stored_bars_fn = stored_bars_fn
        self._bars_sink_fn = bars_sink_fn
        self._on_parity_mismatch = on_parity_mismatch
        self._method_fn = method_fn if method_fn is not None else (lambda: DEFAULT_STRATEGY_METHOD)
        self._risk_config_fn = risk_config_fn
        self._forecast_fn = forecast_fn
        self._forecast_threshold_pct = forecast_threshold_pct
        self._decision_log = decision_log
        self._cooldown = cooldown
        #: Context for the current scan, merged into the persisted decision row.
        self._scan_context: dict[str, Any] = {}
        self._parity_mismatches = 0
        self._bars = BarTracker()
        self._windows: dict[Timeframe, list[Bar]] = {tf: [] for tf in POLL_ORDER}
        self._cycle = 0
        self._records: list[DecisionRecord] = []
        self._counts: dict[str, int] = {}
        self._unavailable_streak = 0
        self._entry_halt = False
        self._halt_reason: str | None = None
        self._stopped = False
        self._stop_reason: str | None = None
        self._last_heartbeat_ms = 0
        self._equity_folds = 0
        self._last_price: float | None = None

    @property
    def cycle(self) -> int:
        """Number of cycles completed (the heartbeat counter)."""
        return self._cycle

    @property
    def records(self) -> list[DecisionRecord]:
        """Every decision row recorded so far, oldest first."""
        return list(self._records)

    @property
    def entry_halt(self) -> bool:
        """True when the watchdog halted new entries (lifecycle continues)."""
        return self._entry_halt

    @property
    def halt_reason(self) -> str | None:
        """Why entries halted, or None while running."""
        return self._halt_reason

    @property
    def unavailable_streak(self) -> int:
        """Consecutive cycles the broker was unavailable (watchdog input)."""
        return self._unavailable_streak

    def last_closed_times(self) -> dict[Timeframe, int | None]:
        """Newest promoted closed-bar time per candle timeframe (status seam)."""
        return {tf: self._bars.last_closed_time(tf) for tf in CANDLE_TIMEFRAMES}

    def stop(self, reason: str) -> None:
        """Halt new entries; lifecycle management continues (distinct from kill)."""
        cleaned = reason.strip()
        if not cleaned:
            raise ValueError("stop reason must not be blank")
        self._stopped = True
        self._stop_reason = cleaned
        logger.warning("Loop entries stopped", extra=log_extra(reason=cleaned))

    def start(self) -> None:
        """Resume entries after a halt/stop (recovery-lite runs in later steps)."""
        self._stopped = False
        self._stop_reason = None
        self._entry_halt = False
        self._halt_reason = None
        self._unavailable_streak = 0
        logger.info("Loop entries resumed")

    def _resolve_risk_config(self) -> Any:
        """Return the live ``RiskConfig`` for the SL/TP spine, or None.

        Used by ``detector_only``/``forecaster_only`` so their SL/TP geometry
        matches the ``multi_agent`` path and the backtest (review F4). Never
        raises: a resolver fault falls back to ``StrategyParams`` defaults.
        """
        if self._risk_config_fn is None:
            return None
        try:
            return self._risk_config_fn()
        except Exception:
            logger.warning("Risk-config resolve failed; using strategy defaults", exc_info=True)
            return None

    def _resolve_strategy_params(self) -> StrategyParams:
        """Return ``_params`` with the detector switches from the live ``RiskConfig``.

        Resolved once per scan so an operator save applies to the next setup
        without a restart. Never raises: a resolver fault falls back to the
        base ``StrategyParams``.
        """
        risk = self._resolve_risk_config()
        if risk is None:
            return self._params
        try:
            return replace(
                self._params,
                allow_longs=bool(risk.allowLongs),
                counter_trend_enabled=bool(risk.counterTrendEnabled),
            )
        except Exception:
            logger.warning("Strategy-param resolve failed; using strategy defaults", exc_info=True)
            return self._params

    def status(self) -> LoopStatus:
        """Return the status-payload snapshot (skip counts included)."""
        if self._stopped:
            state: Literal["running", "halted", "stopped"] = "stopped"
        elif self._entry_halt:
            state = "halted"
        else:
            state = "running"
        return LoopStatus(
            state=state,
            cycle=self._cycle,
            skip_counts=dict(self._counts),
            total_decisions=len(self._records),
            unavailable_streak=self._unavailable_streak,
            entry_halt=self._entry_halt,
            halt_reason=self._halt_reason,
            last_heartbeat_ms=self._last_heartbeat_ms,
            equity_folds=self._equity_folds,
            parity_mismatch_count=self._parity_mismatches,
        )

    async def run_forever(self, max_cycles: int | None = None) -> None:
        """Run cycles until cancelled (supervisor restarts) or ``max_cycles``.

        ``max_cycles`` bounds dry runs and tests; production passes None and
        relies on task cancellation for shutdown ordering.
        """
        done = 0
        while True:
            await self.run_cycle()
            done += 1
            if max_cycles is not None and done >= max_cycles:
                return
            await self._sleep(self._config.poll_interval_s)

    async def run_cycle(
        self,
        *,
        active_tickets: Sequence[str | tuple[str, str | None]] = (),
        tickets_unavailable: bool = False
    ) -> CycleReport:
        """Run one fixed-order cycle: heartbeat → poll → lifecycle → scan → fold.

        ``active_tickets`` is the lifecycle pass's managed ticket list, stamped
        on every heartbeat so ``loop_state.activeTickets`` stays truthful (the
        lifespan wiring passes it; tests pass explicit tickets).

        ``tickets_unavailable`` is set by the caller when the managed-ticket
        read itself failed. The cap then fails **closed** (entries are skipped
        with ``tickets-unavailable``) rather than treating the unknown set as
        empty — an unreadable position list must never look like "no positions
        open" (P0-4 fail-closed).
        """
        self._cycle += 1
        cycle = self._cycle
        now = self._now_fn()
        stamp_ms = utc_to_epoch_ms(now)
        self._last_heartbeat_ms = stamp_ms
        tickets = _ticket_strs(active_tickets)

        # Step 1 — heartbeat stamp (the watchdog's stall signal).
        await self._marker.heartbeat(
            heartbeat_ms=stamp_ms,
            cycle=cycle,
            active_tickets=tickets,
        )

        notes: list[str] = []
        saw_unavailable = False
        idle = False

        def _note(exc: BrokerError) -> str:
            note = f"{type(exc).__name__}: {exc}"
            notes.append(note)
            logger.warning("Loop poll fault", extra=log_extra(cycle=cycle, error=note))
            return note

        # Step 2 — staggered bar poll with closed-bar discipline.
        m15_newly: Sequence[Bar] = ()
        for index, timeframe in enumerate(POLL_ORDER):
            if index > 0 and self._config.stagger_s > 0:
                await self._sleep(self._config.stagger_s)
            try:
                polled = await self._broker.rates_from_pos(
                    timeframe, self._config.bar_count
                )
            except MarketClosed as exc:
                _note(exc)
                idle = True  # weekends are idle-healthy, not errors
                self._unavailable_streak = 0
                continue
            except TransientIpcError as exc:
                _note(exc)  # backoff-and-continue on the stagger cadence
                continue
            except BrokerUnavailable as exc:
                _note(exc)
                saw_unavailable = True
                continue
            except BrokerError as exc:
                _note(exc)  # unknown taxonomy faults also backoff-and-continue
                continue
            prior_anchor = self._bars.last_closed_time(timeframe)
            outcome = self._bars.update(timeframe, polled)
            window = self._windows[timeframe]
            window.extend(outcome.newly_closed)
            del window[: max(0, len(window) - self._config.window_bars)]
            if timeframe == "M15":
                m15_newly = outcome.newly_closed
            # A gap cycle promotes nothing but advances ``last_closed_time``
            # past the hole, so this closed prefix is the only chance to
            # persist those bars — otherwise the hole is permanent. The status
            # stays "gap" on the duplicate polls that follow, so only the poll
            # that moved the anchor re-sends the prefix.
            gapped = outcome.status == "gap" and outcome.last_closed_time != prior_anchor
            sink_bars = outcome.closed if gapped else outcome.newly_closed
            if sink_bars and self._bars_sink_fn is not None:
                try:
                    await self._bars_sink_fn(timeframe, sink_bars)
                except Exception as exc:
                    # Persistence is a side effect of the poll: a fault must
                    # never crash the cycle or block trading.
                    notes.append(f"persist: {timeframe} sink failed at cycle {cycle}: {exc}")
                    logger.warning(
                        "Bar sink failed",
                        extra=log_extra(cycle=cycle, timeframe=timeframe, error=str(exc)),
                    )
            if outcome.status == "gap":
                notes.append(f"gap: {timeframe} closed-bar gap at cycle {cycle}")

        # Step 3 — lifecycle pass FIRST, before any entry consideration.
        # Read the quote at cycle start so the pass acts on this cycle's price,
        # not the previous cycle's fold. The fold below re-reads for equity, so
        # its behaviour (and the scan's `_last_price`) is unchanged.
        paused = self._paused_fn()
        quote = self._tick_fn()
        prices: dict[str, tuple[float, float]] = {}
        if quote is not None:
            prices[self._config.symbol] = quote
        elif self._last_price is not None:
            prices[self._config.symbol] = (self._last_price, self._last_price)
        try:
            lifecycle_result = await self._lifecycle.run_cycle(
                prices=prices, now_ms=stamp_ms, now_utc=now, paused=paused
            )
        except MarketClosed as exc:
            _note(exc)
            idle = True
            self._unavailable_streak = 0
            lifecycle_result = CycleResult()
        except TransientIpcError as exc:
            _note(exc)
            lifecycle_result = CycleResult()
        except BrokerUnavailable as exc:
            _note(exc)
            saw_unavailable = True
            lifecycle_result = CycleResult()
        except BrokerError as exc:
            _note(exc)
            lifecycle_result = CycleResult()

        # Watchdog input: N consecutive unavailable cycles halt entries only.
        if saw_unavailable:
            self._unavailable_streak += 1
            if (
                self._unavailable_streak >= self._config.max_unavailable_cycles
                and not self._entry_halt
            ):
                self._entry_halt = True
                self._halt_reason = "broker-unavailable"
                logger.warning(
                    "Loop entries halted: broker unavailable",
                    extra=log_extra(
                        cycle=cycle, streak=self._unavailable_streak
                    ),
                )
        elif not idle:
            self._unavailable_streak = 0

        # Calendar windows feed the per-bar pre-check; a broken feed degrades
        # to a loud poll note (fail-open: the pipeline risk node and pre-trade
        # revalidation still guard), never a task crash.
        try:
            blocked_windows = tuple(self._calendar_fn())
        except Exception as exc:
            notes.append(f"calendar: feed unavailable at cycle {cycle}: {exc}")
            logger.warning(
                "Calendar feed failed", extra=log_extra(cycle=cycle, error=str(exc))
            )
            blocked_windows = ()

        # Steps 4–6 — setup scan on every newly-closed M15 bar. Intermediate
        # closes are recorded as ``superseded`` rows (silence is the bug §5.3
        # forbids) and only the latest close is scanned, so a catch-up cycle
        # costs at most one detector + pipeline run.
        decisions: list[DecisionRecord] = []
        detector_ran = False
        if m15_newly and not idle:
            detector_ran = True
            self._scan_context = {"symbol": self._config.symbol, "timeframe": "M15"}
            latest = m15_newly[-1]
            latest_ms = latest.time * 1000
            for skipped in m15_newly[:-1]:
                decisions.append(
                    await self._record(
                        cycle=cycle,
                        stamp_ms=stamp_ms,
                        setup_id=f"M15@{skipped.time * 1000}",
                        reason="superseded",
                        detail=f"superseded by M15@{latest_ms}",
                    )
                )
            if self._stored_bars_fn is not None:
                await self._check_parity(cycle=cycle, notes=notes)
            record = await self._scan_once(
                cycle=cycle,
                now=now,
                stamp_ms=stamp_ms,
                trigger_bar=latest,
                paused=paused,
                active_tickets=active_tickets,
                tickets_unavailable=tickets_unavailable,
                blocked_windows=blocked_windows,
            )
            if record is not None:
                decisions.append(record)

        # Step 7 — equity tick fold (display path; never touches the worker).
        quote = self._tick_fn()
        if quote is not None and self._equity is not None:
            bid, ask = quote
            self._equity.on_tick(
                symbol=self._config.symbol, bid=bid, ask=ask, timestamp_ms=stamp_ms
            )
            self._last_price = (bid + ask) / 2.0
            self._equity_folds += 1

        return CycleReport(
            cycle=cycle,
            timestamp_ms=stamp_ms,
            lifecycle=lifecycle_result,
            decisions=tuple(decisions),
            poll_notes=tuple(notes),
            idle=idle,
            halted=self._entry_halt,
            detector_ran=detector_ran,
        )

    async def _check_parity(self, *, cycle: int, notes: list[str]) -> None:
        """Compare polled M15 bars against stored bars (Phase 2 seam, §6).

        No-op when no ``stored_bars_fn`` is wired (behavior is exactly today's).
        Otherwise a mismatch appends a poll note, bumps the cumulative counter,
        notifies the optional async callback, and halts entries after
        ``parity_halt_after`` consecutive mismatches. A broken reader or
        callback degrades to a note, never a task crash.
        """
        reader = self._stored_bars_fn
        if reader is None:
            return
        try:
            stored = reader("M15")
        except Exception as exc:
            notes.append(f"parity: stored-bar read failed at cycle {cycle}: {exc}")
            logger.warning(
                "Parity read failed", extra=log_extra(cycle=cycle, error=str(exc))
            )
            return
        result = compare_bars(tuple(self._windows["M15"]), tuple(stored))
        if result.match:
            self._parity.observe(result)  # reset the consecutive counter
            return
        self._parity_mismatches += 1
        notes.append(
            f"parity: M15 bar-parity-mismatch at cycle {cycle} "
            f"(diverged={len(result.mismatches)} "
            f"only-polled={len(result.only_polled)} "
            f"only-stored={len(result.only_stored)})"
        )
        logger.warning(
            "Bar parity mismatch",
            extra=log_extra(cycle=cycle, mismatches=self._parity_mismatches),
        )
        if self._on_parity_mismatch is not None:
            try:
                await self._on_parity_mismatch(result)
            except Exception:
                logger.warning("Parity-mismatch callback failed", exc_info=True)
        if self._parity.observe(result) and not self._entry_halt:
            self._entry_halt = True
            self._halt_reason = "bar-parity-mismatch"
            logger.warning(
                "Loop entries halted: bar parity mismatch",
                extra=log_extra(
                    cycle=cycle, streak=self._parity.consecutive_mismatches
                ),
            )

    async def _scan_once(
        self,
        *,
        cycle: int,
        now: datetime,
        stamp_ms: int,
        trigger_bar: Bar,
        paused: bool,
        active_tickets: Sequence[str | tuple[str, str | None]] = (),
        tickets_unavailable: bool = False,
        blocked_windows: Sequence[BlockedWindow] = (),
    ) -> DecisionRecord | None:
        """Detector → pre-checks → pipeline → trade for one M15 close.

        Returns the decision row, or None only when no row is warranted (never
        at present: every branch records — silence is the bug §5.3 forbids).
        """
        trigger_ms = trigger_bar.time * 1000
        setup_id = f"M15@{trigger_ms}"
        self._scan_context = {
            "symbol": self._config.symbol,
            "timeframe": "M15",
            "trigger_ms": trigger_ms,
        }

        # Step 4 — detector FIRST on the newly-closed bar (plan §5.1 order); a
        # raising detector is a per-cycle input fault, recorded fail-closed so
        # the loop stays alive for the next bar.
        h4_window = list(self._windows["H4"])
        h1_window = list(self._windows["H1"])
        m15_window = list(self._windows["M15"])
        params = self._resolve_strategy_params()
        try:
            result = self._detector(
                h4_window,
                h1_window,
                m15_window,
                params,
                m15_forming=False,
                event_windows=tuple(
                    (int(w.start.timestamp()), int(w.end.timestamp())) for w in blocked_windows
                ),
            )
        except Exception as exc:
            logger.warning(
                "Detector failed",
                extra=log_extra(cycle=cycle, setup_id=setup_id, error=str(exc)),
            )
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="detector-failed",
                detail=f"detector raised: {exc}",
            )
        self._scan_context.update({"bias": result.bias, "atr": result.atr, "rsi": result.rsi})
        if result.setup is None:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=None,
                reason="no-setup",
                detail="|".join(result.reasons) or "no-reason",
            )

        # Step 5 — cheap pre-checks before LLM spend (fixed order, first trip
        # wins). Still precedes any pipeline/LLM spend; skips now carry the
        # setup id since the detector already identified the setup. The
        # setup's direction feeds the same-direction refusal (Phase 0 0.1).
        setup = result.setup
        self._scan_context.update(
            {
                "direction": setup.direction,
                "trigger_price": setup.trigger_price,
                "atr": setup.atr_at_trigger,
                "touchedLevel": setup.touched_level,
                "session": session_for_timestamp(trigger_ms),
            }
        )
        precheck = self._precheck(
            now=now,
            paused=paused,
            windows=blocked_windows,
            active_tickets=active_tickets,
            tickets_unavailable=tickets_unavailable,
            direction=setup.direction,
        )
        if precheck is not None:
            reason, gate, detail = precheck
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason=reason,
                gate=gate,
                detail=detail,
            )

        # Per-setup dedup against the persisted marker. This is the restart
        # guard: a cold ``BarTracker`` re-promotes the newest closed bar, so
        # without this the same setup would fire its pipeline/order again after
        # every process restart. Checked after the cheap pre-checks (both are
        # no-spend) but before any pipeline/LLM spend.
        if await self._is_duplicate_setup(setup_id):
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="setup-duplicate",
                gate="setup-dedup",
                detail=setup_id,
            )

        # P2-1/P2-2 method routing. ``detector_only`` is the parity baseline: the
        # detector setup IS the trade, so it skips the LLM pipeline entirely
        # (cost 0) and builds the proposal straight from the setup.
        # ``forecaster_only`` also skips the LLM pipeline but derives direction
        # from TimesFM's terminal point path vs the fixed threshold, requiring
        # agreement with the detector setup. ``multi_agent``/``fixed_fusion``
        # keep the graph path (``fixed_fusion`` applies its deterministic fusion
        # node inside the graph).
        method = self._method_fn()
        if method == "detector_only":
            return await self._scan_detector_only(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                setup=setup,
                m15_window=m15_window,
                method=method,
                params=params,
            )
        if method == "forecaster_only":
            return await self._scan_forecaster_only(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                setup=setup,
                h4_window=h4_window,
                h1_window=h1_window,
                m15_window=m15_window,
                method=method,
                params=params,
            )

        bias: Literal["bullish", "bearish"] = (
            "bullish" if setup.bias == "long" else "bearish"
        )
        setup_bundle = SetupBundle(
            description="live-m15-close",
            timeframe="M15",
            bias=bias,
            direction=setup.direction,
            trigger_price=setup.trigger_price,
            atr=setup.atr_at_trigger,
            trigger_time_ms=trigger_ms,
            reason_codes=setup.reasons,
        )
        bars_bundle = BarBundle(
            h4=tuple(h4_window), h1=tuple(h1_window), m15=tuple(m15_window)
        )

        # Step 6 — pipeline trigger (single-flight skip, never queue).
        run_id = uuid4().hex
        await self._marker.heartbeat(
            heartbeat_ms=stamp_ms,
            cycle=cycle,
            active_tickets=_ticket_strs(active_tickets),
            in_flight_setup_id=setup_id,
            in_flight_run_id=run_id,
        )
        try:
            pipeline_result = await self._pipeline(
                setup_bundle, bars_bundle, run_id=run_id, method=method
            )
        except TimeoutError as exc:
            # ``asyncio.TimeoutError`` is an alias of ``TimeoutError`` (3.11+),
            # so one clause covers both: an LLM timeout is an expected input
            # fault, recorded and continued — never a loop restart.
            logger.warning(
                "Setup skipped: pipeline timeout",
                extra=log_extra(cycle=cycle, setup_id=setup_id),
            )
            timeout_record = await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="pipeline-timeout",
                detail=str(exc),
            )
            return timeout_record
        except Exception as exc:
            if not _is_busy_error(exc):
                raise
            logger.warning(
                "Setup skipped: pipeline busy",
                extra=log_extra(cycle=cycle, setup_id=setup_id),
            )
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="pipeline-busy",
                detail=str(exc),
            )
        finally:
            # Stamp the cleared in-flight heartbeat with the CURRENT time, not
            # the cycle-start ``stamp_ms``: an LLM pipeline run takes 30-300s,
            # so the cycle-start stamp is already stale when the supervisor
            # folds the cycle into the watchdog (``stall_ms`` default 30s).
            # Every completed setup then looked like a heartbeat stall and the
            # supervisor restarted the loop, losing the setup.
            refreshed_ms = utc_to_epoch_ms(self._now_fn())
            self._last_heartbeat_ms = refreshed_ms
            await self._marker.heartbeat(
                heartbeat_ms=refreshed_ms,
                cycle=cycle,
                active_tickets=_ticket_strs(active_tickets),
                in_flight_setup_id=None,
                in_flight_run_id=None,
            )

        # Phase 5 emits (Phase 4 persists): one contract ``agent_event`` per
        # pipeline stage over the existing broadcaster. Emission is
        # observability — it never breaks the trade path.
        if self._broadcaster is not None:
            try:
                emit_pipeline_result(
                    self._broadcaster,
                    setup=setup_bundle,
                    result=pipeline_result,
                    now_ms=stamp_ms,
                )
            except Exception:
                logger.warning("Agent-event emission skipped", exc_info=True)

        if pipeline_result.outcome == "pass":
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="pass",
                detail=pipeline_result.reason,
                cost_usd=_result_cost(pipeline_result),
            )
        if pipeline_result.outcome == "veto":
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="veto",
                gate=_violation_gate(pipeline_result),
                detail=pipeline_result.reason,
                cost_usd=_result_cost(pipeline_result),
            )

        # Trade verdict → orders.py (revalidated, never blind).
        proposal = build_order_proposal(
            symbol=self._config.symbol,
            setup_id=setup_id,
            run_id=pipeline_result.run_id,
            proposal=pipeline_result.proposal,
            session=self._config.session,
            method=method,
            atr=setup.atr_at_trigger,
        )
        if proposal is None:
            logger.warning(
                "Trade without a well-formed proposal; skipping",
                extra=log_extra(cycle=cycle, setup_id=setup_id),
            )
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="trade-no-proposal",
                detail=pipeline_result.reason,
                cost_usd=_result_cost(pipeline_result),
            )
        price = self._last_price
        if price is None and m15_window:
            price = m15_window[-1].close
        if price is None:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="trade-no-price",
                detail="no tick and no M15 close to price the entry",
                cost_usd=_result_cost(pipeline_result),
            )
        cooldown_detail = self._cooldown_detail(
            proposal.direction, utc_to_epoch_ms(self._now_fn())
        )
        if cooldown_detail is not None:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="post-loss-cooldown",
                gate="post-loss-cooldown",
                detail=cooldown_detail,
                cost_usd=_result_cost(pipeline_result),
            )
        order_outcome = await self._trade_fn(proposal, price)
        return await self._record_trade(
            cycle=cycle,
            stamp_ms=stamp_ms,
            setup_id=setup_id,
            order_outcome=order_outcome,
            cost_usd=_result_cost(pipeline_result),
        )

    async def _is_duplicate_setup(self, setup_id: str) -> bool:
        """True when the persisted marker says ``setup_id`` was already traded.

        Read defensively: a marker without the field (older stub) or a failing
        marker read degrades to "not a duplicate" — the read is a dedup
        optimization, never a reason to stall the loop. Uses the projection
        seam when the marker offers one (review F7) and falls back to ``get``.
        """
        reader = getattr(self._marker, "last_traded_setup_id", None)
        if callable(reader):
            try:
                current: str | None = await reader()
                return current == setup_id
            except Exception:
                logger.warning("Setup-dedup marker read failed", exc_info=True)
                return False
        try:
            state = await self._marker.get()
        except Exception:
            logger.warning("Setup-dedup marker read failed", exc_info=True)
            return False
        return getattr(state, "lastTradedSetupId", None) == setup_id

    async def _scan_detector_only(
        self,
        *,
        cycle: int,
        stamp_ms: int,
        setup_id: str,
        setup: Setup,
        m15_window: Sequence[Bar],
        method: str,
        params: StrategyParams,
    ) -> DecisionRecord:
        """``detector_only`` path: the detector setup IS the trade, no LLMs.

        Builds the proposal straight from the setup (cost 0, the pipeline is
        never called) and flows it through the same revalidated order path as
        the pipeline trade branch. A setup that yields no usable proposal or
        no entry price is recorded as a skip, never sent.
        """
        run_id = uuid4().hex
        proposal = build_detector_proposal(
            symbol=self._config.symbol,
            setup_id=setup_id,
            run_id=run_id,
            setup=setup,
            params=params,
            session=self._config.session,
            method=method,
            risk_config=self._resolve_risk_config(),
        )
        if proposal is None:
            logger.warning(
                "Detector-only setup without a well-formed proposal; skipping",
                extra=log_extra(cycle=cycle, setup_id=setup_id),
            )
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="trade-no-proposal",
                detail="detector setup yielded no usable entry/ATR",
            )
        price = self._last_price
        if price is None and m15_window:
            price = m15_window[-1].close
        if price is None:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="trade-no-price",
                detail="no tick and no M15 close to price the entry",
            )
        cooldown_detail = self._cooldown_detail(
            proposal.direction, utc_to_epoch_ms(self._now_fn())
        )
        if cooldown_detail is not None:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="post-loss-cooldown",
                gate="post-loss-cooldown",
                detail=cooldown_detail,
                cost_usd=0.0,
            )
        order_outcome = await self._trade_fn(proposal, price)
        return await self._record_trade(
            cycle=cycle,
            stamp_ms=stamp_ms,
            setup_id=setup_id,
            order_outcome=order_outcome,
            cost_usd=0.0,
        )

    async def _scan_forecaster_only(
        self,
        *,
        cycle: int,
        stamp_ms: int,
        setup_id: str,
        setup: Setup,
        h4_window: Sequence[Bar],
        h1_window: Sequence[Bar],
        m15_window: Sequence[Bar],
        method: str,
        params: StrategyParams,
    ) -> DecisionRecord:
        """``forecaster_only`` path: TimesFM terminal path vs a fixed threshold.

        No LLM is called (cost 0). The injected ``forecast_fn`` builds the
        forecast window and runs TimesFM; the terminal point-path move percent
        is compared against ``forecast_threshold_pct``. A threshold-clearing
        direction that also matches the detector setup builds the proposal
        (same ATR SL/TP construction as ``detector_only``); any other outcome —
        no forecast function wired, a failed forecast, a sub-threshold move, or
        a direction that contradicts the detector — is a recorded skip, never a
        trade. Every forecast failure is fail-closed.
        """
        if self._forecast_fn is None:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="forecaster-unavailable",
                detail="no forecast_fn wired for forecaster_only",
            )
        try:
            forecast = await self._forecast_fn(h4_window, h1_window, m15_window, params)
        except Exception as exc:  # fail-closed: a forecast fault never trades
            logger.warning(
                "Forecaster-only forecast failed",
                extra=log_extra(cycle=cycle, setup_id=setup_id, error=str(exc)),
            )
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="forecaster-failed",
                detail=f"forecast raised: {exc}",
            )
        if not forecast.success:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="forecaster-failed",
                detail=f"forecast failed: {forecast.error_code or 'forecast-error'}",
            )
        move_pct = forecaster_move_pct(forecast)
        direction = forecaster_direction(move_pct, threshold_pct=self._forecast_threshold_pct)
        if direction == "none":
            detail = (
                f"terminal move {move_pct:.4f}% below threshold {self._forecast_threshold_pct}%"
                if move_pct is not None
                else "no usable point path"
            )
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="forecaster-pass",
                detail=detail,
            )
        if direction != setup.direction:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="forecaster-contradiction",
                detail=f"forecast {direction} vs setup {setup.direction}",
            )
        run_id = uuid4().hex
        proposal = build_detector_proposal(
            symbol=self._config.symbol,
            setup_id=setup_id,
            run_id=run_id,
            setup=setup,
            params=params,
            session=self._config.session,
            method=method,
            risk_config=self._resolve_risk_config(),
        )
        if proposal is None:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="trade-no-proposal",
                detail="forecast-matched setup yielded no usable entry/ATR",
            )
        price = self._last_price
        if price is None and m15_window:
            price = m15_window[-1].close
        if price is None:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="trade-no-price",
                detail="no tick and no M15 close to price the entry",
            )
        cooldown_detail = self._cooldown_detail(
            proposal.direction, utc_to_epoch_ms(self._now_fn())
        )
        if cooldown_detail is not None:
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="post-loss-cooldown",
                gate="post-loss-cooldown",
                detail=cooldown_detail,
                cost_usd=0.0,
            )
        order_outcome = await self._trade_fn(proposal, price)
        return await self._record_trade(
            cycle=cycle,
            stamp_ms=stamp_ms,
            setup_id=setup_id,
            order_outcome=order_outcome,
            cost_usd=0.0,
        )

    def _cooldown_detail(self, direction: str, now_ms: int) -> str | None:
        """Return the post-loss-cooldown skip detail, or None when allowed."""
        if self._cooldown is None:
            return None
        cfg = self._resolve_risk_config()
        minutes = (
            int(getattr(cfg, "sameDirectionLossCooldownMinutes", 20))
            if cfg is not None
            else 20
        )
        if not self._cooldown.blocked(direction, now_ms, minutes):
            return None
        return f"same-direction {direction} blocked for {minutes}m after a loss"

    def _precheck(
        self,
        *,
        now: datetime,
        paused: bool,
        windows: Sequence[BlockedWindow],
        active_tickets: Sequence[str | tuple[str, str | None]] = (),
        tickets_unavailable: bool = False,
        direction: Literal["long", "short"] | None = None,
    ) -> tuple[str, str | None, str | None] | None:
        """Return ``(reason, gate, detail)`` when entries must not proceed.

        A raising gate probe degrades to a fail-closed ``probe-error`` skip
        (fail-closed: without a probe answer the loop must not spend) — never
        a task crash.

        ``active_tickets`` is the lifecycle pass's full managed-ticket list,
        pairs of the form ``(ticket, direction)`` may be given as tuples so
        the same-direction rule can see orientation; plain ``str`` tickets are
        treated as direction-unknown (skip the directional rule for them). The
        live loop is single-symbol, so the length is treated as the total
        open-position count and gated against
        ``SchedulerConfig.max_open_positions`` (a global cap by design).

        ``refuse_same_direction`` (Phase 0 0.1): when ``direction`` is given
        and any active ticket carries the same direction, the entry is refused
        with reason ``same-direction`` even below the global cap — the
        backtest engine holds at most one position, so stacking is a live-only
        divergence this rule removes. ``tickets_unavailable`` fails the cap
        **closed**: when the managed-ticket read failed, the open set is
        unknown, so entries are skipped rather than letting an unreadable list
        masquerade as "nothing open" (P0-4).
        """
        if paused:
            return ("paused", "paused", "kill-switch engaged")
        if self._stopped:
            return ("loop-stopped", None, self._stop_reason)
        if self._entry_halt:
            return ("entry-halted", None, self._halt_reason)
        if tickets_unavailable:
            return (
                "tickets-unavailable",
                "position-cap",
                "managed-ticket list unreadable; failing cap closed",
            )
        if self._config.refuse_same_direction and direction is not None:
            for entry in active_tickets:
                ticket_direction = entry[1] if isinstance(entry, tuple) else None
                if ticket_direction == direction:
                    return (
                        "same-direction",
                        "same-direction",
                        f"{len(active_tickets)} open, same-direction {direction} already open",
                    )
        cap = self._config.max_open_positions
        if len(active_tickets) >= cap:
            return ("position-cap", "position-cap", f"{len(active_tickets)} open >= cap {cap}")
        if self._cooldown is not None and direction is not None:
            detail = self._cooldown_detail(direction, utc_to_epoch_ms(now))
            if detail is not None:
                return ("post-loss-cooldown", "post-loss-cooldown", detail)
        allowed, session_reason = entry_allowed(
            now,
            (),
            friday_cutoff=self._config.friday_cutoff,
            sunday_reopen=self._config.sunday_reopen,
        )
        if not allowed:
            return ("session-blocked", "session", session_reason)
        for window in windows:
            if window.start <= now <= window.end:
                return ("calendar-blocked", "calendar", window.reason)
        probe = self._gate_probe_fn
        if probe is not None:
            try:
                tripped, gate_id = probe()
            except Exception as exc:
                return ("probe-error", None, f"gate probe failed: {exc}")
            if tripped:
                return ("gates-tripped", gate_id, None)
        return None

    async def _record(
        self,
        *,
        cycle: int,
        stamp_ms: int,
        setup_id: str | None,
        reason: str,
        gate: str | None = None,
        detail: str | None = None,
        cost_usd: float = 0.0,
    ) -> DecisionRecord:
        """Append one decision row; bump the marker exactly for skip-class rows."""
        record = DecisionRecord(
            cycle=cycle,
            timestamp_ms=stamp_ms,
            setup_id=setup_id,
            reason=reason,
            gate=gate,
            detail=detail,
            cost_usd=cost_usd,
        )
        self._records.append(record)
        if len(self._records) > MAX_RECORDS:
            del self._records[: len(self._records) - MAX_RECORDS]
        self._counts[reason] = self._counts.get(reason, 0) + 1
        if self._decision_log is not None:
            await self._decision_log.record(
                cycle=cycle,
                timestamp_ms=stamp_ms,
                setup_id=setup_id,
                reason=reason,
                gate=gate,
                detail=detail,
                context=self._scan_context,
            )
        if reason in SKIP_REASONS:
            await self._marker.record_skip()
            logger.info(
                "Loop skip",
                extra=log_extra(
                    cycle=cycle, reason=reason, gate=gate, setup_id=setup_id
                ),
            )
        else:
            logger.info(
                "Loop decision",
                extra=log_extra(
                    cycle=cycle, reason=reason, setup_id=setup_id
                ),
            )
        return record

    async def _record_trade(
        self,
        *,
        cycle: int,
        stamp_ms: int,
        setup_id: str,
        order_outcome: OrderOutcome,
        cost_usd: float,
    ) -> DecisionRecord:
        """Map an :class:`OrderOutcome` to its decision row (stale is a skip)."""
        status = order_outcome.status
        if status == "filled":
            # Persist the dedup marker only on a real fill: a rejected/failed
            # order leaves the setup viable for a later retry.
            await self._marker.record_traded_setup(setup_id, stamp_ms)
            self._scan_context.update(
                {"traded": True, "trade_id": str(order_outcome.ticket)}
            )
            detail = f"ticket={order_outcome.ticket}"
            if order_outcome.fill_estimated:
                detail += " fill-estimated"
            if order_outcome.reconciled:
                detail += " reconciled-after-ambiguous-failure"
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="trade-filled",
                detail=detail,
                cost_usd=cost_usd,
            )
        if status == "entry-stale":
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="entry-stale",
                detail=order_outcome.reason,
                cost_usd=cost_usd,
            )
        if status == "gate-veto":
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="gate-veto",
                gate=order_outcome.gate,
                detail=order_outcome.reason,
                cost_usd=cost_usd,
            )
        if status == "rejected":
            return await self._record(
                cycle=cycle,
                stamp_ms=stamp_ms,
                setup_id=setup_id,
                reason="order-rejected",
                detail=order_outcome.reason,
                cost_usd=cost_usd,
            )
        return await self._record(
            cycle=cycle,
            stamp_ms=stamp_ms,
            setup_id=setup_id,
            reason="order-failed",
            detail=order_outcome.reason,
            cost_usd=cost_usd,
        )


__all__ = [
    "DEFAULT_POLL_INTERVAL_S",
    "DEFAULT_STRATEGY_METHOD",
    "DETECTOR_ONLY_LOTS_CEILING",
    "ForecasterFn",
    "MAX_RECORDS",
    "POLL_ORDER",
    "SKIP_REASONS",
    "CycleReport",
    "DecisionRecord",
    "DetectorFn",
    "EquityFold",
    "Heartbeat",
    "InMemoryLoopMarker",
    "LifecyclePass",
    "LiveScheduler",
    "LoopMarker",
    "LoopStatus",
    "MethodFn",
    "PipelineResult",
    "PipelineRunner",
    "SchedulerConfig",
    "TradeFn",
    "build_detector_proposal",
    "build_order_proposal",
    "make_orders_trade_fn",
]
