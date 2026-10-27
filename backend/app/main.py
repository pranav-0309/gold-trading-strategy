"""Application factory and lifespan: the one place every module is wired together.

:func:`create_app` builds the FastAPI instance — error handlers, CORS, the
request-id middleware, and every router — and installs a lifespan that owns each
long-lived collaborator: the Mongo client, the repositories and services, the MT5
broker client, the bar aggregator, and the ingestion pipeline. Exactly one
:class:`~app.api.deps.AppContext` is built and stored on ``app.state.ctx``, which
is what the route dependencies read.

Startup order follows plan §8: DB connect and indexes, repositories and services,
broker connect, best-effort bar warm-up, ingestion start, then the context is
published. Shutdown reverses it. A missing gold symbol stops boot; any other
broker failure degrades, so the API still serves DB-backed data and reports the
degraded state on ``/health/ready``.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any, Protocol
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.agents.state import BarBundle, SetupBundle
from app.api import (
    routes_account,
    routes_agents,
    routes_auth,
    routes_backtest,
    routes_config,
    routes_control,
    routes_costs,
    routes_health,
    routes_history,
    routes_loop,
    routes_positions,
    routes_trades,
    ws,
)
from app.api.deps import AppContext
from app.api.errors import register_error_handlers
from app.api.routes_loop import LoopController, build_disabled_controller, set_loop_controller
from app.backtest.runner import BacktestRunner
from app.broker.base import Bar, BrokerError, PositionData, SymbolMissing, SymbolSpec
from app.broker.mt5_client import Mt5Client
from app.broker.symbols import SymbolMap, SymbolRegistry
from app.db.client import MongoDatabase, close_db, connect_db, get_database
from app.db.collections import ensure_indexes
from app.db.models import DEFAULT_RISK_CONFIG, LlmUsageDoc, RiskConfig
from app.db.repositories import (
    ConfigRepository,
    ConfigVersionRepository,
    DecisionRepository,
    LlmUsageRepository,
    OhlcRepository,
    RuntimeStateRepository,
    TickRepository,
)
from app.forecast.interface import ForecastResult
from app.live.cooldown import LossCooldown
from app.live.decisions import DecisionLog
from app.live.equity import EquityEngine
from app.live.exit_judge import build_exit_judge
from app.live.lifecycle import LifecycleConfig, LifecycleManager
from app.live.orders import (
    GateSnapshot,
    OrderOutcome,
    OrderProposal,
    build_order_comment,
    place_order,
)
from app.live.parity import ParityResult
from app.live.recovery import recover
from app.live.repository import (
    EquityCurveRepository,
    LoopStateRepository,
    TradeLifecycleRepository,
)
from app.live.scheduler import (
    DEFAULT_STRATEGY_METHOD,
    DecisionRecord,
    LiveScheduler,
    SchedulerConfig,
)
from app.live.watchdog import Watchdog, WatchdogConfig, WatchdogDecision
from app.logging_setup import configure_logging, log_extra, set_request_id
from app.market.aggregator import BarAggregator
from app.market.bar_warmup import warm_up
from app.market.ingestion import IngestionPipeline
from app.news.cache import CalendarSnapshotRecord, NewsCache
from app.news.calendar import CalendarConfig, parse_calendar_payload
from app.news.windows import WindowsConfig, evaluate_calendar
from app.notify.telegram import build_notifier
from app.risk import engine as risk_engine
from app.risk.engine import TradeIdea
from app.risk.session import BlockedWindow
from app.services.account import AccountService
from app.services.broadcaster import Broadcaster
from app.services.config_service import ConfigService
from app.services.runtime_state import RuntimeStateService
from app.session_transition.judge import build_entry_judge
from app.session_transition.runner import SessionTransitionRunner
from app.session_transition.strategy import ST_METHOD
from app.settings import Settings, get_settings
from app.strategy.params import StrategyParams
from app.timeframes import Timeframe
from app.timeutil import now_utc, utc_to_epoch_ms

logger = logging.getLogger(__name__)

TITLE = "Gold Trading Strategy API"
VERSION = "0.1.0"
REQUEST_ID_HEADER = "X-Request-ID"


def _fallback_snapshot() -> dict[str, Any]:
    """Return the empty ``account_snapshot`` shape used when a broker read fails."""
    return {"account": None, "formingCandle": None, "lastCompletedCandle": None}


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Correlate every log line of a request and echo the id back to the caller."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Bind a fresh request id, time the call, and log its outcome."""
        request_id = uuid4().hex
        set_request_id(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "Request failed",
                extra=log_extra(
                    method=request.method,
                    path=request.url.path,
                    status=500,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                ),
            )
            raise
        response.headers[REQUEST_ID_HEADER] = request_id
        logger.info(
            "Request completed",
            extra=log_extra(
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            ),
        )
        return response


def _loop_enabled(settings: Settings) -> bool:
    """Return False only when ``LOOP_ENABLED`` explicitly disables the loop.

    Reads the consolidated ``Settings.loop_enabled`` knob (plan §11 step 13);
    the default is enabled.
    """
    return settings.loop_enabled


def _loop_poll_interval_s(settings: Settings) -> float:
    """Return ``LOOP_POLL_INTERVAL_S`` from settings (default 5s)."""
    value = settings.loop_poll_interval_s
    return value if value > 0 else 5.0


#: Stored M15 bars fetched per parity refresh (matches the scheduler's
#: default ``window_bars`` so the compared windows are the same shape).
PARITY_STORED_BARS = 200

#: Parity stored-window refresh cadence in loop cycles (~60s at the 5s poll).
#: Staleness bound for the parity check: ~60s + poll jitter. Refreshed in
#: ``_recover_once`` too, so the first cycle already has stored truth.
PARITY_REFRESH_CYCLES = 12

#: Calendar blocked-window refresh cadence in loop cycles (~10min at the 5s
#: poll). The feed itself refreshes every ``calendar_refresh_hours``; this
#: only re-reads the last-good cache copy, so it stays cheap.
CALENDAR_REFRESH_CYCLES = 120

#: Gate-probe account snapshot refresh cadence in seconds. The probe is a
#: pre-LLM filter only (the pipeline risk node + pre-trade revalidation stay
#: authoritative), so a ≤30s stale probe is acceptable and avoids two broker
#: reads per 5s cycle.
GATE_PROBE_REFRESH_S = 30.0


def _hhmm_token(value: str) -> str:
    """Return the ``HH:MM`` head of a RiskConfig time field.

    Phase 3 fields may carry a trailing label (``"20:30 Friday"``); the
    scheduler/lifecycle seams want bare ``HH:MM``.
    """
    token = value.split()
    return token[0] if token else value


def resolve_strategy_params(persisted: StrategyParams | None = None) -> StrategyParams:
    """Return the live detector params.

    ``atr_period`` has exactly ONE source of truth (Phase 0 0.2):
    ``StrategyParams`` — not ``RiskConfig`` (``atrPeriod`` was deleted from
    it). Callers pass the doc read once at wiring via
    ``ConfigService.get_strategy_params()`` (``config`` collection,
    ``_id="strategy_params"``); the no-arg form falls back to
    ``StrategyParams()`` defaults so backtest-to-live parity holds by
    construction when nothing is persisted (a backtest may still override
    ``BacktestParams.atrPeriod`` per run; live reads the singleton).
    """
    return persisted if persisted is not None else StrategyParams()


def lifecycle_config_from_risk(
    risk: RiskConfig, strategy_params: StrategyParams | None = None
) -> LifecycleConfig:
    """Build the lifecycle tuning from the operator's risk config (no re-declared copies).

    ``strategy_params`` supplies the detector/exit knobs owned by
    ``StrategyParams`` — today the roadmap 3.3 ``time_stop_bars`` time stop — so
    live reads the same source the backtest does (parity by construction). The
    no-arg form falls back to ``StrategyParams()`` defaults.
    """
    resolved = strategy_params if strategy_params is not None else StrategyParams()
    return LifecycleConfig(
        trailing_enabled=risk.trailingStopEnabled,
        atr_trail_multiplier=risk.atrTrailMultiplier,
        break_even_buffer_points=risk.breakEvenBufferPoints,
        weekend_flat_time=_hhmm_token(risk.weekendFlatTimeGMT),
        time_stop_bars=resolved.time_stop_bars,
        time_stop_hold_min_r=resolved.time_stop_hold_min_r,
        time_stop_extended_bars=resolved.time_stop_extended_bars,
        tp_giveback_arm_r=risk.tpGivebackArmR,
        tp_giveback_r=risk.tpGivebackR,
    )


def scheduler_cutoffs_from_risk(risk: RiskConfig) -> tuple[str, str]:
    """Return ``(friday_cutoff, sunday_reopen)`` from the operator's risk config."""
    return (
        _hhmm_token(risk.fridayEntryCutoffGMT),
        _hhmm_token(risk.sundayReopenGMT),
    )


def build_trade_gates(
    *,
    equity: float,
    gold_spec: SymbolSpec,
    now: datetime,
    risk: RiskConfig,
    positions: Sequence[PositionData] = (),
    registry: SymbolRegistry | None = None,
    paused: bool = False,
    day_baseline: float | None = None,
    peak_equity: float | None = None,
    drawdown_cooldown_until: datetime | None = None,
    calendar_windows: Sequence[BlockedWindow] = (),
) -> GateSnapshot:
    """Assemble one fresh GateSnapshot for an order attempt (per-trade granularity).

    The risk config is resolved per trade (operator edits apply to the next
    trade immediately; one single-doc read) while lifecycle/scheduler cutoffs
    are resolved once at wiring (per-lifecycle-construction granularity):
    trailing/weekend/session changes take effect on restart. The per-trade
    snapshot also carries the cached calendar windows so pre-trade
    revalidation gates on news even if the pre-check raced a refresh.
    """
    specs: dict[str, SymbolSpec] = {}
    if registry is not None:
        for position in positions:
            if position.symbol not in specs and registry.has(position.symbol):
                specs[position.symbol] = registry.get_spec(position.symbol)
    specs.setdefault(gold_spec.symbol, gold_spec)
    return GateSnapshot(
        equity=equity,
        spec=gold_spec,
        now=now,
        config=risk,
        positions=tuple(positions),
        specs=specs,
        paused=paused,
        day_baseline=day_baseline,
        peak_equity=peak_equity,
        drawdown_cooldown_until=drawdown_cooldown_until,
        blocked_windows=tuple(calendar_windows),
    )


class StoredBarCache:
    """Async-refreshable stored M15 window with a sync reader for the parity seam.

    ``OhlcRepository`` is async but ``stored_bars_fn`` is sync, so the
    supervisor refreshes the window (every ``_recover_once`` + every
    ``PARITY_REFRESH_CYCLES`` cycles) and the reader serves the last-good
    copy. A refresh failure keeps last-good (logged); an empty cache (startup
    with an unreachable DB) raises so the scheduler records a
    ``parity: stored-bar read failed`` note and skips the check instead of
    comparing against a vacuous window.
    """

    def __init__(
        self, ohlc: OhlcRepository, *, symbol: str, count: int = PARITY_STORED_BARS
    ) -> None:
        self._ohlc = ohlc
        self._symbol = symbol
        self._count = count
        self._bars: list[Bar] = []
        self._filled = False

    @property
    def filled(self) -> bool:
        """True once at least one refresh has succeeded."""
        return self._filled

    async def refresh(self) -> None:
        """Re-read the stored M15 window; never raises (keeps last-good)."""
        try:
            bars = await self._ohlc.get_latest(self._symbol, "M15", self._count)
        except Exception:
            logger.warning("Parity stored-bar refresh failed; keeping last-good", exc_info=True)
            return
        self._bars = list(bars)
        self._filled = True

    def read(self, timeframe: Timeframe) -> Sequence[Bar]:
        """Serve the last-good window (the scheduler only ever asks ``M15``)."""
        if timeframe != "M15" or not self._filled:
            raise RuntimeError(f"parity-cache-empty: no stored {timeframe} window yet")
        return tuple(self._bars)


class CalendarWindowCache:
    """Async-refreshable news blocked windows with a sync fail-open reader.

    Calendar outages must not halt trading (the pipeline risk node remains
    authoritative), so ``read`` never raises — it serves last-good or ``()``
    — and ``refresh`` never raises either (failures log and keep last-good).
    Refreshed every ``_recover_once`` + every ``CALENDAR_REFRESH_CYCLES``
    cycles from the Phase 4 news cache (last-good copy, no feed fetch here).
    """

    def __init__(self, db: MongoDatabase, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._windows: tuple[BlockedWindow, ...] = ()

    def read(self) -> Sequence[BlockedWindow]:
        """Serve the last-good blocked windows (fail-open: never raises)."""
        return self._windows

    async def refresh(self, now: datetime) -> None:
        """Re-read the news cache and rebuild windows; never raises."""
        try:
            record = await NewsCache(self._db).load_calendar()
        except Exception:
            logger.warning("Calendar cache read failed; keeping last-good windows", exc_info=True)
            return
        try:
            calendar_cfg = CalendarConfig.from_settings(self._settings)
            windows_cfg = WindowsConfig.from_settings(self._settings)
            events = parse_calendar_payload(record.payload).events if record is not None else ()
            snapshot = evaluate_calendar(
                events,
                as_of=record.fetched_at if record is not None else None,
                now=now,
                max_age_hours=calendar_cfg.max_age_hours,
                before_minutes=windows_cfg.block_minutes_before,
                after_minutes=windows_cfg.block_minutes_after,
            )
        except Exception:
            logger.warning("Calendar snapshot build failed; keeping last-good", exc_info=True)
            return
        self._windows = snapshot.windows

    async def calendar_snapshots(
        self,
        *,
        from_date: date | None = None,
        to_date: date | None = None,
        limit: int = 60,
    ) -> list[CalendarSnapshotRecord]:
        """Forensics read of the dated calendar archive (post-mortem §7.3).

        Read-only audit path over ``calendar_history`` — the last-good read
        (:meth:`refresh`) is unaffected. There is no route for it today; an
        operator can reach it by resolving the live context (``app.state.ctx``)
        or by calling :meth:`NewsCache.list_calendar_snapshots` directly.
        Never raises (returns ``[]`` on failure).
        """
        return await NewsCache(self._db).list_calendar_snapshots(
            from_date=from_date, to_date=to_date, limit=limit
        )


#: Scheduler reasons whose ``gate`` field feeds the watchdog gate latch.
_GATE_LATCH_REASONS = ("gate-veto", "veto", "gates-tripped")

#: Probe veto gates that latch the watchdog. The probe runs on a dummy idea
#: (fixed 1.0 sl-distance/price), so idea-dependent vetoes (sizing,
#: open-risk, session, max-notional) are ignored by design — only the
#: account-level gates that a dummy idea can faithfully report latch.
_PROBE_LATCH_GATES = ("paused", "daily_loss", "drawdown")


def _probe_engine_eval(snapshot: GateSnapshot) -> Any:
    """Evaluate a dummy idea against ``snapshot`` (the cheap account-gate probe)."""
    return risk_engine.evaluate(
        TradeIdea(sl_distance=1.0, price=1.0, direction="long"),
        equity=snapshot.equity,
        config=snapshot.config,
        spec=snapshot.spec,
        now=now_utc(),
        day_baseline=snapshot.day_baseline,
        peak_equity=snapshot.peak_equity,
        positions=snapshot.positions,
        specs=snapshot.specs,
        paused=snapshot.paused,
        blocked_windows=(),
        drawdown_cooldown_until=snapshot.drawdown_cooldown_until,
    )


class GateProbeCache:
    """Async-refreshable account snapshot with a sync cheap-gate probe.

    The scheduler's ``gate_probe_fn`` is sync, but account/position/config
    reads are async, so the supervisor refreshes a :class:`GateSnapshot`
    every ``GATE_PROBE_REFRESH_S`` and ``probe`` evaluates the Phase 3 engine
    against it. A missing snapshot (startup before the first refresh) raises
    so the scheduler records a fail-closed ``probe-error`` skip; a failed
    refresh keeps last-good (logged).
    """

    def __init__(self) -> None:
        self._snapshot: GateSnapshot | None = None

    @property
    def has_snapshot(self) -> bool:
        """True once at least one snapshot refresh has succeeded."""
        return self._snapshot is not None

    @property
    def snapshot(self) -> GateSnapshot:
        """Return the last-good snapshot; raise before the first refresh.

        The scan only reaches the pipeline after :meth:`probe` succeeded, so a
        caller on that path can trust this is present. Raises to match
        :meth:`probe`'s fail-closed contract rather than guess an equity/spec.
        """
        snapshot = self._snapshot
        if snapshot is None:
            raise RuntimeError("gate-probe snapshot unavailable")
        return snapshot

    def update(self, snapshot: GateSnapshot) -> None:
        """Install a freshly fetched snapshot."""
        self._snapshot = snapshot

    def probe(self) -> tuple[bool, str | None]:
        """Return ``(tripped, gate)`` for paused/daily-loss/drawdown only."""
        snapshot = self._snapshot
        if snapshot is None:
            raise RuntimeError("gate-probe snapshot unavailable")
        veto = _probe_engine_eval(snapshot).veto
        if veto is not None and veto.gate in _PROBE_LATCH_GATES:
            return (True, veto.gate)
        return (False, None)


class _OpenTicketCounter(Protocol):
    """The ``count_open`` shape the status seam needs (repository-compatible)."""

    async def count_open(self) -> int:
        """Return the number of open legs (the managed-ticket count)."""
        ...


class _ParityMarker(Protocol):
    """The ``record_parity_mismatch`` shape the parity callback needs."""

    async def record_parity_mismatch(self, count: int = ...) -> object:
        """Increment the bar-parity-mismatch counter and return the marker."""
        ...


def gate_from_decisions(decisions: Sequence[DecisionRecord]) -> str | None:
    """Return the first tripped gate id in ``decisions``, if any (watchdog input)."""
    for record in decisions:
        if record.reason in _GATE_LATCH_REASONS and record.gate:
            return record.gate
    return None


def observe_loop_watchdog(
    *,
    watchdog: Watchdog,
    scheduler: LiveScheduler,
    engine: EquityEngine | None,
    decisions: Sequence[DecisionRecord],
    paused: bool,
    now_ms: int,
    last_parity_count: int,
) -> tuple[WatchdogDecision, int]:
    """Fold one scheduler cycle into the watchdog matrix and return its verdict.

    Mapping: ``broker_unavailable`` from the scheduler's unavailable streak
    (streak > 0 while the broker is flaky; the watchdog auto-resumes with
    recovery-lite once the streak resets — gate/parity latches never
    auto-resume, only an operator start clears them); ``parity_mismatch``
    when the scheduler's cumulative counter moved since the last cycle;
    ``equity_drift_warn`` from the engine; ``gate`` from the first gated
    decision row; ``paused`` from runtime state. The second return value is
    the current parity count for the next cycle's delta.
    """
    status = scheduler.status()
    current_parity = status.parity_mismatch_count
    decision = watchdog.observe(
        now_ms=now_ms,
        heartbeat_ms=status.last_heartbeat_ms,
        broker_unavailable=scheduler.unavailable_streak > 0,
        parity_mismatch=current_parity != last_parity_count,
        equity_drift_warn=engine.drift_warn if engine is not None else False,
        gate=gate_from_decisions(decisions),
        paused=paused,
    )
    return (decision, current_parity)


def _pipeline_busy() -> bool:
    """Best-effort pipeline-busy peek for the status seam (never raises).

    Lazily imported: ``services.pipeline`` pulls ``langgraph`` transitively,
    which ``app.live`` (and this module's top level) must not import.
    """
    try:
        from app.services.pipeline import is_pipeline_busy
    except Exception:
        return False
    try:
        return bool(is_pipeline_busy())
    except Exception:
        return False


async def refresh_loop_status(
    *,
    controller: LoopController,
    scheduler: LiveScheduler,
    store: _OpenTicketCounter,
    engine: EquityEngine | None,
    now_ms: int,
    last_fold_ms: int | None,
    last_folds: int,
) -> tuple[int | None, int]:
    """Refresh the controller status seams once per cycle; return ``(fold_ms, folds)``.

    Cadence: every cycle — every read is cheap (in-memory scheduler/engine
    state, one ``count_open`` doc count, one busy-flag peek). The equity
    snapshot age tracks the last cycle whose fold counter moved (``None``
    until the first fold); drift fields mirror the engine directly.
    """
    closed = scheduler.last_closed_times()
    for timeframe, stamped in closed.items():
        controller.last_closed_bar[timeframe] = stamped
    status = scheduler.status()
    controller.open_tickets = await store.count_open()
    controller.parity_mismatch_count = status.parity_mismatch_count
    controller.pipeline_busy = _pipeline_busy()
    if engine is not None:
        controller.equity_drift_warned = engine.drift_warn
        controller.equity_drift_pct = engine.drift_pct
    folds = status.equity_folds
    if folds != last_folds:
        last_fold_ms = now_ms
        last_folds = folds
    controller.equity_snapshot_age_ms = (
        None if last_fold_ms is None else max(0, now_ms - last_fold_ms)
    )
    return (last_fold_ms, last_folds)


async def record_parity_mismatch(
    *,
    marker: _ParityMarker,
    controller: LoopController,
    scheduler: LiveScheduler,
    result: ParityResult,
) -> None:
    """Record one parity mismatch: marker counter + immediate controller mirror.

    The per-cycle status refresh mirrors the counter too; this immediate
    mirror keeps ``GET /api/loop/status`` truthful between cycles. A broken
    marker write logs and keeps the loop alive (the scheduler already counted
    the mismatch in-memory).
    """
    _ = result
    try:
        await marker.record_parity_mismatch()
    except Exception:
        logger.warning("Parity-mismatch record failed; keeping in-memory count", exc_info=True)
    controller.parity_mismatch_count = scheduler.status().parity_mismatch_count


async def _loop_supervisor(
    scheduler: LiveScheduler,
    recover_once: Callable[[], Awaitable[None]],
    run_forever: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Run recovery, then cycles forever; crash → backoff → recovery → restart.

    Cancellation is always re-raised (shutdown ordering owns it). After five
    consecutive crashes the loop is entry-halted instead of hot-spinning —
    the watchdog-visible ``crash-loop`` reason requires an operator start.
    ``run_forever`` defaults to the scheduler's own loop; production passes
    the supervisor wrapper (watchdog/equity/status/parity/refresh wiring).
    """
    runner = run_forever if run_forever is not None else scheduler.run_forever
    backoff_s = 5.0
    crashes = 0
    while True:
        try:
            await recover_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Loop recovery failed; retrying with backoff", exc_info=True)
            await asyncio.sleep(backoff_s)
            continue
        try:
            await runner()
        except asyncio.CancelledError:
            raise
        except Exception:
            crashes += 1
            logger.exception("Loop task crashed; restarting with recovery")
            if crashes >= 5:
                try:
                    scheduler.stop("crash-loop")
                except Exception:
                    logger.warning("Loop stop after crash-loop failed", exc_info=True)
                await asyncio.sleep(30.0)
            else:
                await asyncio.sleep(backoff_s)
            continue
        return


def _core_tickets(legs: list[dict[str, Any]]) -> list[str | tuple[str, str]]:
    """Managed tickets for the core scheduler; ST legs have their own slot."""
    tickets: list[str | tuple[str, str]] = []
    for leg in legs:
        if leg.get("method") == ST_METHOD:
            continue
        ticket = str(leg.get("ticket", ""))
        if not ticket:
            continue
        direction = leg.get("direction")
        tickets.append((ticket, direction) if direction in ("long", "short") else ticket)
    return tickets


async def _wire_live_loop(
    app: FastAPI,
    settings: Settings,
    db: MongoDatabase,
    broker: Mt5Client,
    runtime: RuntimeStateService,
    broadcaster: Broadcaster,
    symbol_registry: SymbolRegistry,
    *,
    config_service: ConfigService,
    aggregator: BarAggregator,
) -> tuple[LoopController, asyncio.Task[None] | None]:
    """Build the loop controller and, when enabled, its supervised task.

    Recovery runs before the first cycle and before every operator start
    (recovery-lite); a crash restarts the task with recovery (the watchdog
    stall signal surfaces as heartbeat age on the status payload). Any wiring
    failure degrades to a stopped controller so boot never fails because of
    the loop — the API stays fully working.

    Config granularity (review §1.1): the risk config is resolved per trade
    (operator edits apply to the next order; one single-doc read) while the
    scheduler cutoffs + lifecycle trailing/weekend values are resolved once
    at wiring (per-lifecycle-construction) — those need a restart. Detector
    params are resolved once at wiring too: the persisted StrategyParams
    singleton (single source of truth, Phase 0 0.2) read via
    ``get_strategy_params()``, or defaults when absent — needs a restart.
    """
    if not _loop_enabled(settings):
        logger.info("Live loop disabled (LOOP_ENABLED=false); API serves loop-free")
        controller = build_disabled_controller()
        set_loop_controller(app, controller)
        return controller, None
    try:
        marker = LoopStateRepository(db)
        notifier = build_notifier(settings)
        reader = getattr(broker, "clock_offset", None)
        offset = reader() if callable(reader) else None
        # Only reached when the live loop is wired: LOOP_ENABLED=false logged above.
        if offset is not None and not offset.ok and notifier is not None:
            notifier.notify_text(
                f"Broker clock drift: the server stamp is {offset.skew_minutes:+.1f} min "
                f"from the configured UTC{offset.expected_hours:+g}; "
                "broker-time windows are shifted"
            )
        store = TradeLifecycleRepository(
            db, notifier=notifier.notify_trade if notifier is not None else None
        )
        decision_log = DecisionLog(DecisionRepository(db))
        cooldown = LossCooldown()
        exit_judge = build_exit_judge(settings)
        entry_judge = build_entry_judge(settings)
        ohlc_repo = OhlcRepository(db)
        equity_writer = EquityCurveRepository(db)
        llm_usage = LlmUsageRepository(db)

        async def _log_judge_usage(record: Mapping[str, Any]) -> None:
            """Persist one exit-judge call so models can be compared and replayed."""
            model = record.get("model")
            tokens = int(record.get("promptTokens") or 0)
            judged = str(record.get("judged") or "error")
            action = record.get("action")
            await llm_usage.insert_many(
                [
                    LlmUsageDoc(
                        runId=str(record.get("ticket")),
                        agent="exit_judge",
                        model=str(model or "unavailable"),
                        promptVersion="exit-judge-v1",
                        promptTokens=tokens,
                        completionTokens=0,
                        totalTokens=tokens,
                        costUsd=record.get("costUsd"),
                        costSource="gateway" if model else "missing",
                        generationId=None,
                        latencyMs=float(record.get("latencyMs") or 0.0),
                        timestamp=int(record.get("timestamp") or 0),
                        outcome=judged if action is None else f"{judged}:{action}",
                        errorCode=None if model else "judge-unavailable",
                        toolCallCount=0,
                        detail={
                            key: record.get(key)
                            for key in (
                                "setupId",
                                "barsHeld",
                                "rNow",
                                "confidence",
                                "holdProbability",
                                "closeProbability",
                                "extendProbability",
                                "stateHash",
                                "state",
                            )
                        },
                    )
                ]
            )

        try:
            risk_initial = await config_service.get()
        except Exception:
            logger.warning(
                "Live loop using default risk config; operator config unreadable",
                exc_info=True,
            )
            risk_initial = DEFAULT_RISK_CONFIG
        exit_judge_settings_cell: dict[str, Any] = {"value": risk_initial}
        friday_cutoff, sunday_reopen = scheduler_cutoffs_from_risk(risk_initial)
        gold = settings.mt5_symbol_gold
        try:
            persisted_params = await config_service.get_strategy_params()
        except Exception:
            persisted_params = None

        async def _lifecycle_bars(symbol: str, from_ms: int, to_ms: int) -> Sequence[Bar]:
            # OhlcRepository.get_range speaks epoch SECONDS; the lifecycle
            # hands over epoch MILLISECONDS (PositionData.time_ms).
            return await ohlc_repo.get_range(symbol, "M15", from_ms // 1000, to_ms // 1000)

        async def _persist_polled_bars(timeframe: Timeframe, bars: Sequence[Bar]) -> None:
            # MT5 is the single H4 writer; M5/M15/H1 come from the tick aggregator.
            if timeframe != "H4":
                return
            await ohlc_repo.upsert_bars(gold, "H4", list(bars))

        gold_spec = (
            symbol_registry.get_spec(gold) if symbol_registry.has(gold) else broker.spec_for(gold)
        )
        lifecycle = LifecycleManager(
            store,
            broker,
            config=lifecycle_config_from_risk(
                risk_initial, resolve_strategy_params(persisted_params)
            ),
            bars_fn=_lifecycle_bars,
            contract_size=gold_spec.contract_size if gold_spec is not None else None,
            decision_log=decision_log,
            cooldown=cooldown,
            exit_judge=exit_judge,
            exit_judge_settings_fn=lambda: exit_judge_settings_cell["value"],
            judge_usage_fn=_log_judge_usage,
        )

        engine = EquityEngine(
            symbol_registry,
            persist_interval_s=settings.equity_persist_interval_s,
            reconcile_interval_s=settings.equity_reconcile_interval_s,
            drift_warn_pct=settings.equity_drift_warn_pct,
        )
        parity_cache = StoredBarCache(ohlc_repo, symbol=gold)
        calendar_cache = CalendarWindowCache(db, settings)
        probe_cache = GateProbeCache()

        async def _pipeline_runner(
            setup: SetupBundle, bars: BarBundle, *, run_id: str, method: str = "multi_agent"
        ) -> Any:
            # Lazy import: services.pipeline pulls langgraph transitively.
            from app.services.pipeline import run_pipeline_for_setup

            # Freeze the engine inputs at trigger time (plan §9.2) exactly as
            # the 202 trigger route does: without equity + spec the runner
            # fail-fasts before the single-flight guard, which the supervisor
            # would otherwise treat as a crash. The scan only reaches here
            # after the gate probe succeeded this cycle, so the last-good
            # snapshot is present (raising here would mean wiring is broken).
            frozen = probe_cache.snapshot
            return await run_pipeline_for_setup(
                setup,
                bars,
                reason="live-loop",
                db=db,
                ohlc=ohlc_repo,
                equity=frozen.equity,
                spec=frozen.spec,
                config_service=config_service,
                runtime=runtime,
                settings=settings,
                run_id=run_id,
                method=method,
            )

        async def _trade_fn(proposal: OrderProposal, current_price: float) -> OrderOutcome:
            try:
                risk_cfg = await config_service.get()
            except Exception:
                logger.warning(
                    "Trade using default risk config; operator config unreadable",
                    exc_info=True,
                )
                risk_cfg = DEFAULT_RISK_CONFIG
            try:
                account_data = await broker.account_info()
                positions = await broker.positions()
            except Exception as exc:
                return OrderOutcome(
                    status="failed",
                    setup_id=proposal.setup_id,
                    run_id=proposal.run_id,
                    ticket=None,
                    reason=f"gates snapshot failed: {exc}",
                    gate=None,
                    attempts=0,
                    comment=build_order_comment(proposal.setup_id),
                    reconciled=False,
                )
            spec: SymbolSpec | None = None
            if symbol_registry.has(gold):
                spec = symbol_registry.get_spec(gold)
            if spec is None:
                spec = broker.spec_for(gold)
            if spec is None:
                return OrderOutcome(
                    status="failed",
                    setup_id=proposal.setup_id,
                    run_id=proposal.run_id,
                    ticket=None,
                    reason=f"unknown symbol spec for {gold}",
                    gate=None,
                    attempts=0,
                    comment=build_order_comment(proposal.setup_id),
                    reconciled=False,
                )
            snapshot = await runtime.snapshot()
            # Resolve the drawdown state before gating, matching ``observe_equity``
            # and the backtest: a passed cooldown resets the stale peak to the
            # current equity so the order path cannot emit a spurious fresh-trip
            # veto (and re-arm) against a peak that will never be revisited.
            trade_now = now_utc()
            trade_peak, trade_cooldown = risk_engine.resolve_drawdown_state(
                trade_now,
                account_data.equity,
                snapshot.peakEquity,
                runtime.drawdown_cooldown_until,
            )
            gates = build_trade_gates(
                equity=account_data.equity,
                gold_spec=spec,
                now=trade_now,
                risk=risk_cfg,
                positions=tuple(positions),
                registry=symbol_registry,
                paused=snapshot.systemState == "paused",
                day_baseline=snapshot.dayBaseline,
                peak_equity=trade_peak,
                drawdown_cooldown_until=trade_cooldown,
                calendar_windows=calendar_cache.read(),
            )
            return await place_order(
                proposal,
                broker=broker,
                current_price=current_price,
                gates=gates,
                max_entry_slippage_points=settings.max_entry_slippage_points,
                trades=store,
                opened_at_ms=utc_to_epoch_ms(trade_now),
                on_drawdown_trip=lambda: runtime.arm_drawdown_cooldown(now_utc()),
            )

        def _tick_fn() -> tuple[float, float] | None:
            # Latest gold quote from the ingestion-fed aggregator (forming M1
            # close), NOT broker.drain_ticks(): the tick queue is the
            # ingestion pipeline's single-consumer food source — a second
            # drainer would steal ticks from persistence/broadcast — and this
            # read never touches the MT5 worker thread (pure in-memory, same
            # event loop). bid=ask=close is a fold-only approximation for the
            # display path; the periodic broker reconcile corrects it.
            forming = aggregator.forming(gold, "M1")
            if forming is None:
                return None
            return (forming.close, forming.close)

        def _gate_probe() -> tuple[bool, str | None]:
            # Probe failures raise → the scheduler seam records a fail-closed
            # ``probe-error`` skip (never a task crash, never a silent pass).
            return probe_cache.probe()

        # P2-1 method + risk-config resolution: sync readers over the latest
        # operator config. Both cells are refreshed by the THROTTLED gate-probe
        # read (``GATE_PROBE_REFRESH_S``) that already fetches ``config_service``
        # — no extra per-scan Mongo round-trip. The method resolves per setup
        # (an edit applies to the next scan, bounded by the throttle window);
        # the risk config feeds the detector_only/forecaster_only SL/TP spine so
        # all four methods share one geometry source (P2-1 / review F4-F5).
        method_cell = {"value": getattr(risk_initial, "strategyMethod", DEFAULT_STRATEGY_METHOD)}
        risk_config_cell: dict[str, Any] = {"value": risk_initial}

        def _method_fn() -> str:
            return method_cell["value"]

        def _risk_config_fn() -> Any:
            return risk_config_cell["value"]

        async def _forecast_fn(
            h4: Sequence[Bar],
            h1: Sequence[Bar],
            m15: Sequence[Bar],
            params: StrategyParams,
        ) -> ForecastResult:
            """Method B (forecaster_only): build the window + run TimesFM, no LLM.

            The scheduler's polled (h4, h1, m15) windows are deliberately not
            used: the bivariate TimesFM window needs aligned gold **and** DXY
            M15 bars, and the scheduler polls gold only. The window is built
            from stored ``ticks_ohlc`` (the same path ``multi_agent`` uses), so
            the forecast is identical whether the method runs live or through
            the pipeline. ``build_forecast_window`` / the singleton forecaster
            are imported lazily so a loop-free boot never pulls numpy.
            """
            _ = (h4, h1, m15, params)  # window rebuilt from stored bars (needs DXY)
            from app.forecast.interface import ForecastError
            from app.forecast.timesfm_service import get_singleton as get_forecaster
            from app.forecast.windows import ForecastConfig, build_forecast_window

            config = ForecastConfig.from_settings(settings)
            try:
                window = await build_forecast_window(ohlc_repo, config)
            except ForecastError as exc:
                return ForecastResult(
                    success=False,
                    model_id=config.model_id,
                    timeframe=config.timeframe,
                    symbol_gold=config.gold_symbol,
                    symbol_dxy=config.dxy_symbol,
                    context_bars=config.context_bars,
                    horizon_bars=config.horizon_bars,
                    quantile_levels=config.quantile_levels,
                    error_code=exc.error_code,
                )
            return await get_forecaster(config).forecast(window)

        async def _on_parity_mismatch(result: ParityResult) -> None:
            await record_parity_mismatch(
                marker=marker, controller=controller, scheduler=scheduler, result=result
            )

        scheduler = LiveScheduler(
            broker=broker,
            marker=marker,
            lifecycle=lifecycle,
            run_pipeline=_pipeline_runner,
            trade_fn=_trade_fn,
            config=SchedulerConfig(
                poll_interval_s=_loop_poll_interval_s(settings),
                bar_count=settings.loop_bar_count,
                window_bars=settings.loop_window_bars,
                max_unavailable_cycles=settings.broker_unavailable_halt_cycles,
                parity_halt_after=settings.parity_mismatch_halt_count,
                symbol=gold,
                friday_cutoff=friday_cutoff,
                sunday_reopen=sunday_reopen,
                # Phase 0 (0.1): explicit, not the dataclass default — the cap
                # is a deliberate live-safety decision (post-mortem RC-3
                # stacking), and an explicit value pins it against future
                # default changes. Same-direction stacking is additionally
                # refused in scheduler._precheck (reason ``same-direction``).
                max_open_positions=1,
            ),
            method_fn=_method_fn,
            risk_config_fn=_risk_config_fn,
            params=resolve_strategy_params(persisted_params),
            paused_fn=lambda: runtime.system_state == "paused",
            calendar_fn=calendar_cache.read,
            gate_probe_fn=_gate_probe,
            tick_fn=_tick_fn,
            equity=engine,
            stored_bars_fn=parity_cache.read if settings.parity_check_enabled else None,
            bars_sink_fn=_persist_polled_bars,
            on_parity_mismatch=_on_parity_mismatch,
            forecast_fn=_forecast_fn,
            decision_log=decision_log,
            cooldown=cooldown,
        )
        watchdog = Watchdog(
            config=WatchdogConfig(
                stall_ms=settings.loop_stall_ms,
                broker_halt_cycles=settings.broker_unavailable_halt_cycles,
                parity_halt_count=settings.parity_mismatch_halt_count,
            )
        )
        controller = LoopController(scheduler, watchdog=watchdog)

        st_runner = SessionTransitionRunner(
            broker=broker,
            symbol=gold,
            trade_fn=_trade_fn,
            tick_fn=_tick_fn,
            store=store,
            config_fn=_risk_config_fn,
            notifier=notifier,
            decision_log=decision_log,
            paused_fn=lambda: runtime.system_state == "paused",
            loop_ok_fn=lambda: scheduler.status().state == "running",
            offset_hours=settings.mt5_server_utc_offset_hours,
            judge=entry_judge,
        )

        async def _st_supervisor() -> None:
            while True:
                try:
                    await st_runner.run_forever()
                    return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Session-transition runner crashed; restarting in 30 s")
                    await asyncio.sleep(30.0)

        # Supervisor wrapper state cells (bound before the nested defs below).
        probe_last_m: float | None = None
        last_reconcile_m: float | None = None
        last_fold_ms: int | None = None
        last_folds = 0
        last_parity = 0

        async def _refresh_gate_probe(force: bool = False) -> None:
            """Refresh the probe snapshot when due; never raises (keeps last-good)."""
            nonlocal probe_last_m
            now_m = time.monotonic()
            if (
                not force
                and probe_cache.has_snapshot
                and probe_last_m is not None
                and now_m - probe_last_m < GATE_PROBE_REFRESH_S
            ):
                return
            try:
                risk = await config_service.get()
            except Exception:
                # Operator config must land even when the broker is unhealthy:
                # this read is independent of account/positions/snapshot.
                logger.warning(
                    "Gate-probe config read failed; probe keeps last-good", exc_info=True
                )
                return
            # P2-1: the method + risk-config cells refresh on this same
            # throttled read — one Mongo round-trip, not three (review F4/F5).
            method_cell["value"] = getattr(risk, "strategyMethod", DEFAULT_STRATEGY_METHOD)
            risk_config_cell["value"] = risk
            exit_judge_settings_cell["value"] = risk
            try:
                account = await broker.account_info()
                positions = await broker.positions()
                snap = await runtime.snapshot()
            except Exception:
                logger.warning("Gate-probe refresh failed; probe keeps last-good", exc_info=True)
                return
            probe_spec: SymbolSpec | None = None
            if symbol_registry.has(gold):
                probe_spec = symbol_registry.get_spec(gold)
            if probe_spec is None:
                probe_spec = broker.spec_for(gold)
            if probe_spec is None:
                logger.warning("Gate-probe refresh skipped; unknown gold spec")
                return
            # Resolve the drawdown state before assembling gates, exactly as
            # ``observe_equity`` does: once the cooldown has expired the frozen
            # peak must reset to the current equity, otherwise this out-of-band
            # probe emits a numeric fresh-trip veto and re-arms on the stale
            # peak (a live-vs-backtest divergence; the backtest resolves per bar).
            probe_now = now_utc()
            probe_peak, probe_cooldown = risk_engine.resolve_drawdown_state(
                probe_now,
                account.equity,
                snap.peakEquity,
                runtime.drawdown_cooldown_until,
            )
            snapshot = build_trade_gates(
                equity=account.equity,
                gold_spec=probe_spec,
                now=probe_now,
                risk=risk,
                positions=tuple(positions),
                registry=symbol_registry,
                paused=snap.systemState == "paused",
                day_baseline=snap.dayBaseline,
                peak_equity=probe_peak,
                drawdown_cooldown_until=probe_cooldown,
                calendar_windows=(),
            )
            probe_cache.update(snapshot)
            # A FRESH drawdown trip seen by the cheap probe arms the persisted
            # cooldown through the one runtime-state source; the next scan (and
            # any order attempt this cycle) then reads a cooldown verdict.
            veto = _probe_engine_eval(snapshot).veto
            if (
                veto is not None
                and veto.gate == "drawdown"
                and isinstance(veto.observed, (int, float))
            ):
                await runtime.arm_drawdown_cooldown(now_utc())
            probe_last_m = now_m

        async def _recover_once() -> None:
            now = now_utc()
            result = await recover(
                runtime=runtime,
                loop_state=marker,
                store=store,
                broker=broker,
                now_ms=utc_to_epoch_ms(now),
                now_utc=now,
                broadcaster=broadcaster,
                decision_log=decision_log,
                cooldown=cooldown,
            )
            # Best-effort async-feed refresh (refreshers never raise; a
            # missing cache just means the seams skip/note until it fills).
            await parity_cache.refresh()
            await calendar_cache.refresh(now)
            await _refresh_gate_probe(force=True)
            if result.entry_halt:
                scheduler.stop("recovery entry-halt")
            try:
                marker_state = await marker.get()
                controller.open_tickets = len(marker_state.activeTickets)
                controller.parity_mismatch_count = marker_state.parityMismatchCount
            except Exception:
                logger.warning("Loop seam refresh failed; keeping idle defaults", exc_info=True)

        async def _cycle_once() -> None:
            """One supervised cycle: refresh feeds → run → watchdog → equity → status."""
            nonlocal probe_last_m, last_reconcile_m, last_fold_ms, last_folds, last_parity
            # Async feed refresh BEFORE the cycle so checks use fresh truth.
            if scheduler.cycle % PARITY_REFRESH_CYCLES == 0:
                await parity_cache.refresh()
            if scheduler.cycle % CALENDAR_REFRESH_CYCLES == 0:
                await calendar_cache.refresh(now_utc())
            await _refresh_gate_probe()
            # Managed tickets are INPUT to run_cycle (stamped on the
            # heartbeat): previous-cycle DB truth, fetched before the cycle.
            # A failed read must NOT look like "no positions open" — it fails
            # the P0-4 cap closed via ``tickets_unavailable``. Ticket rows are
            # ``(ticket, direction)`` pairs so the scheduler's same-direction
            # refusal (Phase 0 0.1) can see orientation; legs missing a
            # readable direction fall back to position-cap only.
            tickets_unavailable = False
            try:
                open_legs = await store.list_open()
            except Exception:
                logger.warning(
                    "Open-leg list failed; failing the position cap closed",
                    exc_info=True,
                )
                open_legs = []
                tickets_unavailable = True
            # ST legs are excluded: the session-transition runner owns its own slot.
            tickets = _core_tickets(open_legs)
            report = await scheduler.run_cycle(
                active_tickets=tickets, tickets_unavailable=tickets_unavailable
            )
            now_ms = utc_to_epoch_ms(now_utc())
            # Watchdog observe + verdict wiring (no new scheduler params: wrapped here).
            verdict, last_parity = observe_loop_watchdog(
                watchdog=watchdog,
                scheduler=scheduler,
                engine=engine,
                decisions=report.decisions,
                paused=runtime.system_state == "paused",
                now_ms=now_ms,
                last_parity_count=last_parity,
            )
            if verdict.entries_halted and scheduler.status().state == "running":
                scheduler.stop(verdict.halt_reason or "watchdog-halt")
            # Never auto-resume gate latches: the watchdog latches gates and
            # parity until an operator start; auto_resumed fires only for
            # broker recovery, and recovery_lite_due only after resume().
            if verdict.auto_resumed or verdict.recovery_lite_due:
                await _recover_once()
            if verdict.restart_task:
                # A live task with a stale heartbeat is stalled: raise so the
                # supervisor takes the crash path (backoff → recovery → restart).
                raise RuntimeError(
                    "watchdog heartbeat-stale: restarting loop task "
                    f"(stall_ms={watchdog.config.stall_ms})"
                )
            # Equity persistence (time-throttled inside the engine + on every
            # lifecycle event) and periodic broker-truth reconcile (feeds
            # RuntimeStateService.observe_equity + the reconciled curve docs).
            try:
                transition = report.lifecycle
                had_events = bool(
                    transition.adopted
                    or transition.broker_closed
                    or transition.unknown_exits
                    or transition.modified
                    or transition.weekend_closed
                    or transition.kill_closed
                )
                await engine.maybe_persist(
                    equity_writer,
                    now_ms,
                    lifecycle_event=had_events,
                    drawdown_pct=runtime.drawdown_pct(engine.equity),
                )
            except Exception:
                logger.warning("Equity persist failed; continuing", exc_info=True)
            try:
                now_m = time.monotonic()
                if (
                    last_reconcile_m is None
                    or now_m - last_reconcile_m >= settings.equity_reconcile_interval_s
                ):
                    await engine.reconcile(
                        broker,
                        runtime,
                        equity_writer,
                        now_ms=now_ms,
                        drawdown_pct=runtime.drawdown_pct(engine.equity),
                    )
                    last_reconcile_m = time.monotonic()
            except Exception:
                logger.warning("Equity reconcile failed; continuing", exc_info=True)
            # Status seams, every cycle (all cheap reads; failures keep last-good).
            try:
                last_fold_ms, last_folds = await refresh_loop_status(
                    controller=controller,
                    scheduler=scheduler,
                    store=store,
                    engine=engine,
                    now_ms=now_ms,
                    last_fold_ms=last_fold_ms,
                    last_folds=last_folds,
                )
            except Exception:
                logger.warning("Loop status refresh failed; keeping last-good", exc_info=True)

        async def _run_forever() -> None:
            poll = _loop_poll_interval_s(settings)
            while True:
                await _cycle_once()
                await asyncio.sleep(poll)

        controller.recovery_lite_fn = _recover_once
        task: asyncio.Task[None] = asyncio.create_task(
            _loop_supervisor(scheduler, _recover_once, _run_forever), name="live-loop"
        )
        app.state.session_transition_task = asyncio.create_task(
            _st_supervisor(), name="session-transition"
        )
        set_loop_controller(app, controller)
        return controller, task
    except Exception:
        logger.warning("Live loop wiring failed; API serves loop-free", exc_info=True)
        controller = build_disabled_controller(reason="loop-wiring-failed")
        set_loop_controller(app, controller)
        return controller, None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Own every long-lived collaborator for the lifetime of the process."""
    settings: Settings = app.state.settings

    client = await connect_db(settings.mongodb_uri)
    db = get_database(client, settings.mongodb_db)
    await ensure_indexes(db, settings.raw_tick_ttl_days)

    ohlc_repo = OhlcRepository(db)
    tick_repo = TickRepository(db)
    # Read-only repository for API joins (no notifier: routes never emit).
    trades_repo = TradeLifecycleRepository(db)
    config = ConfigService(ConfigRepository(db), ConfigVersionRepository(db))
    runtime = RuntimeStateService(RuntimeStateRepository(db), config)
    await runtime.load()
    account = AccountService(runtime, config)
    broadcaster = Broadcaster()
    aggregator = BarAggregator()

    broker = Mt5Client(settings, [settings.mt5_symbol_gold, settings.mt5_symbol_dxy])
    broker_connected = False
    try:
        await broker.connect()
    except SymbolMissing:
        logger.error(
            "Gold symbol is missing; refusing to start",
            extra=log_extra(symbol=settings.mt5_symbol_gold),
        )
        await close_db(client)
        raise
    except BrokerError as exc:
        logger.warning(
            "Broker unavailable; starting in degraded mode",
            extra=log_extra(error=str(exc)),
        )
    except Exception:
        logger.warning("Broker connect failed; starting in degraded mode", exc_info=True)
    else:
        broker_connected = True

    if broker_connected:
        try:
            await warm_up(aggregator, broker, settings.mt5_symbol_gold)
        except Exception:
            logger.warning("Bar warm-up failed; continuing without seeded history", exc_info=True)

    # Built after broker.connect(): auto-backfill reuses the live session, or
    # None in degraded mode (cache-only backfill, truncated when gaps remain).
    # Single-run cap is intentional (plan §9, §16); the runner enforces it
    # via has_active → 409, so there is no concurrency knob to wire here.
    backtest = BacktestRunner(
        db,
        max_points=settings.backtest_max_points,
        broker=broker if broker_connected else None,
    )

    symbol_registry = SymbolRegistry(SymbolMap.from_settings(settings))
    for symbol in (settings.mt5_symbol_gold, settings.mt5_symbol_dxy):
        spec = broker.spec_for(symbol)
        if spec is not None:
            symbol_registry.set_spec(spec)

    pipeline_holder: dict[str, IngestionPipeline] = {}
    last_snapshot: dict[str, Any] = _fallback_snapshot()

    async def snapshot_provider() -> dict[str, Any]:
        """Build the ``account_snapshot`` payload without ever raising into ingestion."""
        pipeline = pipeline_holder.get("pipeline")
        try:
            account_data = await broker.account_info()
            positions = await broker.positions()
            specs: dict[str, SymbolSpec] = {}
            for position in positions:
                if symbol_registry.has(position.symbol):
                    specs[position.symbol] = symbol_registry.get_spec(position.symbol)
            summary = await account.summarize(account_data, positions, specs)
            await runtime.observe_equity(account_data.equity)
            forming, last_completed = (
                (None, None) if pipeline is None else pipeline.gold_m5_candles()
            )
            payload = {
                "account": summary.model_dump(by_alias=True),
                "formingCandle": None if forming is None else forming.model_dump(by_alias=True),
                "lastCompletedCandle": (
                    None if last_completed is None else last_completed.model_dump(by_alias=True)
                ),
            }
        except Exception:
            logger.warning(
                "Account snapshot failed; publishing the last known payload", exc_info=True
            )
            return last_snapshot
        last_snapshot.clear()
        last_snapshot.update(payload)
        return payload

    pipeline = IngestionPipeline(
        client=broker,
        aggregator=aggregator,
        ohlc_repo=ohlc_repo,
        tick_repo=tick_repo,
        broadcaster=broadcaster,
        settings=settings,
        snapshot_provider=snapshot_provider,
        gold_symbol=settings.mt5_symbol_gold,
    )
    pipeline_holder["pipeline"] = pipeline
    await pipeline.start()

    _, loop_task = await _wire_live_loop(
        app,
        settings,
        db,
        broker,
        runtime,
        broadcaster,
        symbol_registry,
        config_service=config,
        aggregator=aggregator,
    )

    app.state.ctx = AppContext(
        settings=settings,
        db=db,
        broker=broker,
        aggregator=aggregator,
        ingestion=pipeline,
        broadcaster=broadcaster,
        runtime=runtime,
        config=config,
        account=account,
        ohlc=ohlc_repo,
        tick_repo=tick_repo,
        symbol_registry=symbol_registry,
        backtest=backtest,
        trades=trades_repo,
        started_at=time.monotonic(),
    )
    logger.info("Application startup complete", extra=log_extra(broker_connected=broker_connected))

    try:
        yield
    finally:
        st_task = getattr(app.state, "session_transition_task", None)
        if st_task is not None:
            st_task.cancel()
            try:
                await st_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("Session-transition task shutdown failed", exc_info=True)
        if loop_task is not None:
            loop_task.cancel()
            try:
                await loop_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("Loop task shutdown failed", exc_info=True)
        await pipeline.stop()
        try:
            await broker.shutdown()
        except Exception:
            logger.warning("Broker shutdown failed", exc_info=True)
        await close_db(client)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application: logging, error handlers, middleware, routers, lifespan."""
    resolved = settings if settings is not None else get_settings()
    configure_logging(resolved.log_level)

    app = FastAPI(title=TITLE, version=VERSION, lifespan=lifespan)
    app.state.settings = resolved
    register_error_handlers(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestIdMiddleware)

    app.include_router(routes_health.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_account.router)
    app.include_router(routes_positions.router)
    app.include_router(routes_history.router)
    app.include_router(routes_config.router)
    app.include_router(routes_control.router)
    app.include_router(routes_loop.router)
    app.include_router(routes_backtest.router)
    app.include_router(routes_agents.router)
    app.include_router(routes_costs.router)
    app.include_router(routes_trades.router)
    app.include_router(ws.router)
    return app


app = create_app()

__all__ = ["REQUEST_ID_HEADER", "RequestIdMiddleware", "app", "create_app", "lifespan"]
