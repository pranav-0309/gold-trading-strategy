"""Backtest job lifecycle: validate → load bars → run → persist (plan §9).

Owns the ``queued → running → complete | failed | cancelled`` lifecycle over
the ``backtest_runs`` collection (see :mod:`app.backtest.repository`) with at
most **one active run** — a second ``start`` while one is queued/running
raises :class:`ConcurrencyBusy` (the routes layer maps it to 409).

Execution model: asyncio in-process background tasks (no Celery). ``start``
validates, persists the ``queued`` run, and returns its id immediately; a
worker coroutine loads bars and runs Cerebro inside ``asyncio.to_thread`` so
the event loop stays responsive. Progress (0..1) is recorded as bars are
consumed via a Backtrader analyzer hook; setting the cancel flag makes the
hook abort the run at the next bar, keeping partial progress and partial
outputs.

Backtrader note: this module never imports backtrader (plan §4 hard rule —
only ``adapter.py`` and ``bt_strategy.py`` may). Cerebro is driven through
:func:`app.backtest.adapter.run_cerebro` inside ``asyncio.to_thread``; the
progress/cancel bridge here is plain asyncio with no engine dependency.
Detector, risk, cost, and stats logic live in the shared pure modules. Bars
come from ``ticks_ohlc`` through
:class:`~app.db.repositories.OhlcRepository`; when ``BacktestParams``
requests it (the default), the worker first asks
:class:`~app.market.history_backfill.HistoryBackfillService` to fill the
warm-up-aware gaps from the broker (cache-only when no broker was wired),
then loads the warm-up-extended window while evaluating only M15 bars inside
the run range. MT5 is never touched directly — only through that service.

Per-run economics: Cerebro runs the record-only path (``trade_enabled=False``,
the parity-pinned mode — no broker orders, so margin/cash never binds) and
the runner derives the books from the sizing decisions: entries at the
trigger close, exits at the strategy-recorded ``exit_mid`` (the rolled,
trailing-aware stop on ``sl`` exits — never the original SL once the trail
ratcheted; target on ``tp``; bar close for weekend-flatten), each side
worsened by :mod:`app.backtest.costs`. The strategy sizes on the live
simulated equity (run ``equity`` plus realized net and the open mark — the
daily-loss/drawdown gates need the live value), shrunk by the Kelly pct it
computed over the run's own simulated closed trades; the equity curve marks
open positions at each bar close. Reported trades are enriched with
``riskInputs`` (run equity-at-entry, ATR recomputed with the same
``indicators.atr`` call the detector used, SL distance, lots from the sizing
decision, configured Kelly fraction, applied Kelly pct) and never carry
``agentRunId``.
``sl``/``tp`` are the idea's levels — the strategy enforces stops on
closed-bar extremes, not resting orders. Curves are downsampled to
``max_points``. Cancelled runs re-run the consumed prefix (same code path)
so partial curves and trades stay exact.

Public API for the routes layer (Wave 4b)::

    runner = BacktestRunner(db)
    run_id = await runner.start(BacktestParams(...))   # ConcurrencyBusy → 409
    run = await runner.get(run_id)                     # BacktestNotFoundError → 404
    history = await runner.list_runs()                 # newest-first summaries
    run = await runner.cancel(run_id)                  # BacktestStateError → 409

Error mapping: ``BacktestParams``/pydantic failures and
:class:`BacktestValidationError` → 422; :class:`ConcurrencyBusy` and
:class:`BacktestStateError` → 409; :class:`BacktestNotFoundError` → 404.
Failed runs persist ``error: {code, message}`` with codes ``NO_BARS``,
``INSUFFICIENT_HISTORY``, ``VALIDATION``, or ``INTERNAL``.
"""

# ruff: noqa: N815 - field names are camelCase to match the frontend contract
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from statistics import median
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from app.agents.fusion import (
    DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT,
    forecaster_direction,
    forecaster_move_pct,
)
from app.backtest.adapter import run_cerebro
from app.backtest.bt_strategy import DecisionRecord, sim_close_pnl
from app.backtest.costs import (
    CostConfig,
    Direction,
    entry_fill_price,
    exit_fill_price,
    round_trip_usd_cost,
)
from app.backtest.repository import BacktestRunDoc, BacktestRunRepository
from app.backtest.stats import (
    classify_trade,
    compute_stats,
    downsample_curve,
    oos_distribution_summary,
)
from app.backtest.warmup import required_fetch_start
from app.broker.base import Bar, SymbolSpec
from app.db.client import MongoDatabase
from app.db.collections import BACKTEST_RUNS
from app.db.models import DEFAULT_RISK_CONFIG, StrategyMethod
from app.db.repositories import OhlcRepository
from app.forecast.interface import ForecastResult
from app.market.history_backfill import (
    BackfillReport,
    HistoryBackfillService,
    RangeBroker,
)
from app.risk.engine import sl_distance_from_atr, tp_distance
from app.risk.session import BlockedWindow, TradingSession
from app.risk.session import session_for_timestamp as session_for_timestamp
from app.strategy import indicators
from app.strategy.params import StrategyParams

BacktestTimeframe = Literal["M5", "M15", "H1", "H4"]

DEFAULT_SYMBOL = "XAUUSD-VIP"
DEFAULT_EQUITY = 100_000.0
DEFAULT_MAX_POINTS = 2000
LOAD_LIMIT = 500_000

#: Risk-config base for runs: the formal ``RiskConfig`` defaults (plan §11)
#: plus the runner-only ``sundayReopenGMT`` interim key. The engine reads
#: these defensively; ``BacktestParams`` fields and per-run
#: ``risk_overrides`` win over the values below.
RISK_DEFAULTS: dict[str, Any] = {
    **DEFAULT_RISK_CONFIG.model_dump(by_alias=True),
    "sundayReopenGMT": "22:05",
}


class ConcurrencyBusy(Exception):  # noqa: N818 - name fixed by the runner/routes contract
    """A second run was started while one is queued/running (→ HTTP 409)."""


class BacktestValidationError(ValueError):
    """Run inputs failed semantic validation (→ HTTP 422)."""


class BacktestNotFoundError(Exception):
    """Unknown run id (→ HTTP 404)."""


class BacktestStateError(Exception):
    """The run is terminal and immutable, so cancel is refused (→ HTTP 409)."""


class _CancelRun(Exception):  # noqa: N818 - private control-flow signal, never crosses layers
    """Raised from the analyzer hook to abort a cancelled run at the next bar."""


class _RunFailed(Exception):  # noqa: N818 - private carrier for failure code + message
    """A worker failure with the persisted ``error`` code and message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class BacktestParams(BaseModel):
    """Runner input: the frontend ``BacktestParams`` contract fields verbatim."""

    riskPct: float = Field(ge=0, le=100)
    kellyFraction: float = Field(ge=0, le=1)
    sessionWindows: list[TradingSession] = Field(min_length=1)
    biasTimeframe: BacktestTimeframe
    entryTimeframe: BacktestTimeframe
    trailingStop: bool
    dateFrom: str
    dateTo: str
    atrPeriod: int = Field(ge=1)
    autoBackfill: bool = True
    #: Strategy evaluation method (P2-1). Defaults to the shipped
    #: ``detector_only`` so runs stored before the selector existed stay valid
    #: and the default is deterministic (no LLM decider). ``multi_agent`` is the
    #: legacy LLM path, selectable but non-default; ``forecaster_only`` requires
    #: a forecast stream; ``fixed_fusion`` runs the deterministic fusion rule
    #: with proxy seats (P2-3 option 1).
    method: StrategyMethod = "detector_only"


class BlockedWindowInput(BaseModel):
    """One explicit no-trade window (the Phase 4 news seam, manual for now)."""

    start: datetime
    end: datetime
    reason: str = Field(min_length=1)


def default_gold_spec() -> SymbolSpec:
    """Fallback XAUUSD-VIP contract metadata when the caller passes no spec.

    ESTIMATES for backtest plumbing (contract size is the broker fact that
    matters: 1.0 lot = 100 oz). Live parity must pass the real spec read from
    the broker; the runner never calls MT5 itself.
    """
    return SymbolSpec(
        symbol=DEFAULT_SYMBOL,
        digits=2,
        point=0.01,
        contract_size=100.0,
        tick_value=1.0,
        volume_min=0.01,
        volume_step=0.01,
        visible=True,
    )


def _now_ms() -> int:
    return int(datetime.now(tz=UTC).timestamp() * 1000)


def _parse_iso(value: str, *, end_of_day: bool) -> int:
    """Parse an ISO date/datetime string to UTC epoch seconds.

    Date-only values mean UTC midnight (plus 23:59:59 when ``end_of_day``);
    naive datetimes are assumed UTC; aware ones are converted.
    """
    text = value.strip()
    if not text:
        raise BacktestValidationError("date must not be empty")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BacktestValidationError(f"invalid ISO date: {value!r}") from exc
    parsed = parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    epoch = int(parsed.timestamp())
    if end_of_day and len(text) == 10 and "T" not in text:
        epoch += 86399
    return epoch


def _parse_range(date_from: str, date_to: str) -> tuple[int, int]:
    """Validate the run window; raises :class:`BacktestValidationError`."""
    start = _parse_iso(date_from, end_of_day=False)
    end = _parse_iso(date_to, end_of_day=True)
    if start > end:
        raise BacktestValidationError(f"dateFrom {date_from!r} is after dateTo {date_to!r}")
    return start, end


#: Fixed (frozen) out-of-sample holdout window, UTC epoch seconds. This is ONE
#: canonical calendar range — never a fraction of the requested run window — so
#: shrinking ``dateTo`` can no longer relocate or hide the holdout and repeated
#: peeking is impossible (roadmap §0.3). The window must not be moved once runs
#: have been judged against it; the developer never tunes on it.
HOLDOUT_START_UTC = int(datetime(2026, 7, 1, tzinfo=UTC).timestamp())
HOLDOUT_END_UTC = int(datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC).timestamp())
#: Reason string reported when the run window never reaches the fixed holdout.
HOLDOUT_EXCLUDED_REASON = "run window excludes the fixed holdout"


def _config_hash(
    params: BacktestParams,
    costs: CostConfig,
    strategy_params: StrategyParams,
) -> str:
    """Stable hash of the canonical run inputs (dates+params+method+costs+strategy).

    The full ``StrategyParams`` is hashed via ``dataclasses.asdict`` so a sweep
    that varies ANY behaviour-affecting knob (round_step, break_even_at_r,
    partial_tp_*, session_rsi_bands, exhaustion gates, ...) is never mis-marked
    as a duplicate of the default config.
    """
    canonical = {
        "params": params.model_dump(by_alias=True, mode="json"),
        "costs": {
            "spreadUsd": costs.spread_usd,
            "slippageUsdPerSide": costs.slippage_usd_per_side,
            "commissionUsdPerSide": costs.commission_usd_per_side,
        },
        "strategyParams": asdict(strategy_params),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _partition_stats(
    trades: list[dict[str, Any]],
    equity_values: list[float],
    times_s: list[int],
    boundary_s: int,
    *,
    costs: CostConfig,
) -> tuple[dict[str, Any], dict[str, Any], list[float]]:
    """Split the single run into in-sample and holdout contract stats.

    Each trade is labelled by its *entry* bar (``openedAt``); the equity
    sub-series is the matching contiguous slice (the holdout is the tail at or
    after ``boundary_s``). Returns ``(in_sample, out_of_sample,
    holdout_equity)``: the full-run stats stay on the existing code path,
    unchanged — these are additive.
    """

    def _stats(subset: list[dict[str, Any]], values: list[float]) -> dict[str, Any]:
        ref_lots = float(median([t["lots"] for t in subset])) if subset else 1.0
        thresholds = [round_trip_usd_cost(t["lots"], costs) for t in subset]
        return compute_stats(
            values,
            [t["pnl"] for t in subset],
            round_trip_usd_cost(ref_lots, costs),
            breakeven_thresholds=thresholds,
        ).to_contract_dict()

    in_trades = [t for t in trades if (t["openedAt"] // 1000) < boundary_s]
    oos_trades = [t for t in trades if (t["openedAt"] // 1000) >= boundary_s]
    split = next((i for i, t in enumerate(times_s) if t >= boundary_s), len(times_s))
    return (
        _stats(in_trades, equity_values[:split]),
        _stats(oos_trades, equity_values[split:]),
        equity_values[split:],
    )


#: FALLBACK holdout fraction, used ONLY when the run window is degenerate (no
#: positive time range) and therefore cannot intersect the fixed window. It is
#: reported with ``"fallback": true`` so no result is ever silently mislabelled.
HOLDOUT_FRACTION = 0.10


def _fixed_holdout_window(start_s: int, date_to_s: int) -> tuple[int, int] | None:
    """Intersection of the run window with the FIXED holdout calendar range.

    Returns ``(lo, hi)`` (epoch seconds, ``lo < hi``) when the fixed window
    ``[HOLDOUT_START_UTC, HOLDOUT_END_UTC]`` overlaps the run window, else
    ``None`` — the caller then reports ``holdout = {"available": false, ...}``
    instead of inventing a different split. A degenerate (zero/negative) run
    range also returns ``None``.
    """
    if date_to_s <= start_s:
        return None
    lo = max(HOLDOUT_START_UTC, start_s)
    hi = min(HOLDOUT_END_UTC, date_to_s)
    return (lo, hi) if lo < hi else None


def _fallback_holdout_boundary(start_s: int, date_to_s: int) -> int:
    """Documented fallback split for a degenerate window (labelled at the caller).

    The most recent ``HOLDOUT_FRACTION`` of the range, clamped into it so a
    split always exists; only reached when :func:`_fixed_holdout_window` returns
    ``None`` and the range is still positive.
    """
    span = date_to_s - start_s
    if span <= 0:
        return date_to_s
    return min(max(date_to_s - int(round(span * HOLDOUT_FRACTION)), start_s), date_to_s)


def _flat_hhmm(value: Any) -> str:
    """Extract ``HH:MM`` from ``weekendFlatTimeGMT`` (``"20:30"`` or ``"20:30 Friday"``)."""
    token = str(value).split()[0] if str(value).split() else ""
    try:
        hours, minutes = token.split(":")
        hour, minute = int(hours), int(minutes)
    except (ValueError, AttributeError) as exc:
        raise BacktestValidationError(f"invalid weekendFlatTimeGMT: {value!r}") from exc
    if len(token.split(":")) != 2 or not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise BacktestValidationError(f"invalid weekendFlatTimeGMT: {value!r}")
    return f"{hour:02d}:{minute:02d}"


@dataclass(slots=True)
class _OpenSim:
    """One open simulated position in the runner's ledger walk."""

    direction: Direction
    lots: float
    entry_mid: float
    sl_dist: float
    entry_ms: int
    kelly_pct: float | None = None
    #: Lots still running after any scaled-out leg (``None`` = ``lots``).
    remaining_lots: float | None = None
    partial_taken: bool = False
    #: Net USD already banked by scaled-out legs of this position.
    banked_partial_pnl: float = 0.0

    @property
    def open_lots(self) -> float:
        """Lots still running (``lots`` until a partial scales out)."""
        return self.lots if self.remaining_lots is None else self.remaining_lots


def _as_direction(value: str | None) -> Direction | None:
    """Narrow a decision's setup direction to the cost-model ``Direction``."""
    if value == "long":
        return "long"
    if value == "short":
        return "short"
    return None


@dataclass(slots=True)
class _RunRequest:
    """Immutable worker inputs resolved once by :meth:`BacktestRunner.start`."""

    run_id: str
    symbol: str
    equity: float
    spec: SymbolSpec
    costs: CostConfig
    strategy_params: StrategyParams
    risk_config: dict[str, Any]
    blocked: tuple[BlockedWindow, ...] = ()
    flat_time: str = "20:30"
    bar_delay_s: float = 0.0
    method: str = "multi_agent"
    #: Canonical input hash + the run's date window and duplicate pointer, set
    #: once by :meth:`BacktestRunner.start` and stamped into provenance.
    config_hash: str = ""
    duplicate_of: str | None = None
    params_date_from: str = ""
    params_date_to: str = ""
    #: Forecast stream keyed by anchor bar-open second (``ForecastResult.max_bar_time``):
    #: the terminal point-path direction ("long"/"short"/None) the P2-2 decision
    #: core reads per setup. Empty means "no forecast stream supplied": then
    #: ``fixed_fusion`` proxies every bar with ``flat`` (non-contradiction holds)
    #: and ``forecaster_only`` is refused earlier by :meth:`start`.
    forecast_by_anchor: dict[int, str | None] = field(default_factory=dict)


@dataclass(slots=True)
class _SyncResult:
    """What the Cerebro thread hands back: sizing decisions + bars consumed."""

    decisions: list[DecisionRecord]
    consumed: int


class _ThreadHook:
    """Thread-safe progress/cancel bridge between the analyzer and the worker.

    Called once per consumed bar from the Backtrader thread: persists progress
    (throttled to whole-percent changes) via ``run_coroutine_threadsafe`` and
    raises :class:`_CancelRun` once :meth:`BacktestRunner.cancel` flags the run.
    """

    def __init__(
        self,
        *,
        total: int,
        loop: asyncio.AbstractEventLoop,
        repo: BacktestRunRepository,
        run_id: str,
        flags: dict[str, bool],
        bar_delay_s: float,
    ) -> None:
        self._total = max(1, total)
        self._loop = loop
        self._repo = repo
        self._run_id = run_id
        self._flags = flags
        self._bar_delay_s = bar_delay_s
        self.count = 0
        self._last_pct = -1
        self._pending: list[Any] = []

    def __call__(self) -> None:
        if self._bar_delay_s > 0:
            time.sleep(self._bar_delay_s)
        self.count += 1
        frac = self.count / self._total
        pct = int(frac * 100)
        if pct > self._last_pct:
            self._last_pct = pct
            future = asyncio.run_coroutine_threadsafe(
                self._repo.update_progress(self._run_id, frac), self._loop
            )
            self._pending.append(future)
        if self._flags.get(self._run_id):
            raise _CancelRun(f"run {self._run_id} cancelled at bar {self.count}")

    async def drain(self) -> None:
        """Await the outstanding progress writes, swallowing their errors."""
        for future in self._pending:
            with contextlib.suppress(Exception):
                await asyncio.wrap_future(future)
        self._pending.clear()


def _forecast_stream_by_anchor(
    stream: Sequence[ForecastResult] | None,
    *,
    threshold_pct: float = 0.0,
) -> dict[int, str | None]:
    """Index a supplied forecast stream by anchor second -> terminal direction.

    Only successful results with a point path and anchor time are indexed.
    ``threshold_pct`` is the move threshold applied to the terminal move:
    ``forecaster_only`` passes :data:`DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT`
    (below-threshold -> ``None``), ``fixed_fusion`` passes 0.0 (sign only, for
    non-contradiction). Duplicate anchors keep the last result.
    """
    if not stream:
        return {}
    indexed: dict[int, str | None] = {}
    for result in stream:
        if not result.success or result.point is None:
            continue
        anchor = int(result.max_bar_time)
        if anchor <= 0:
            continue
        indexed[anchor] = forecaster_direction(
            forecaster_move_pct(result), threshold_pct=threshold_pct
        )
    return indexed


def _forecast_direction_at(forecast_by_anchor: Mapping[int, str | None], bar: Bar) -> str | None:
    """Forecast proxy direction for one M15 bar (lookahead-safe).

    The stream is keyed by anchor bar-open second. The forecast that anchors on
    bar ``t`` (``max_bar_time == t``) is only known at that bar's close, so it is
    applied from the *next* bar (``t + 900``) onward; a bar with no earlier
    anchor resolves to ``None`` (no contradiction). ``None`` here means
    "non-contradicting" for ``fixed_fusion`` and "no trade" for
    ``forecaster_only`` — the caller's rule decides.
    """
    if not forecast_by_anchor:
        return None
    candidates = [anchor for anchor in forecast_by_anchor if anchor < bar.time]
    if not candidates:
        return None
    return forecast_by_anchor[max(candidates)]


def _execute_cerebro(
    req: _RunRequest,
    m15: list[Bar],
    h1: list[Bar],
    h4: list[Bar],
    hook: _ThreadHook | None,
    forecast_directions: tuple[str | None, ...] = (),
) -> _SyncResult:
    """Run Cerebro synchronously (always called inside ``asyncio.to_thread``).

    Record-only mode: the strategy steps the shared detector + risk engine
    and records sizing decisions; the runner derives the books from those
    decisions (see :func:`_simulate`) instead of broker fills. The engine
    itself is driven by :func:`app.backtest.adapter.run_cerebro` — this
    module holds no Backtrader reference. ``forecast_directions`` is the
    index-aligned forecast proxy for the P2-2 decision core.
    """
    decisions = run_cerebro(
        m15,
        h1,
        h4,
        strategy_params=req.strategy_params,
        risk_config=req.risk_config,
        spec=req.spec,
        equity=req.equity,
        blocked_windows=req.blocked,
        flat_time=req.flat_time,
        trailing_enabled=bool(req.risk_config.get("trailingStopEnabled", False)),
        atr_trail_multiplier=float(req.risk_config.get("atrTrailMultiplier", 2.0)),
        break_even_buffer_points=float(req.risk_config.get("breakEvenBufferPoints", 10.0)),
        trade_enabled=False,
        method=req.method,
        forecast_directions=forecast_directions,
        hook=hook,
    )
    consumed = hook.count if hook is not None else len(m15)
    return _SyncResult(decisions=decisions, consumed=consumed)


def _forecast_proxy_directions(req: _RunRequest, m15: list[Bar]) -> tuple[str | None, ...]:
    """Index-aligned forecast directions for ``m15`` (P2-3).

    With a supplied ``forecast_by_anchor`` stream the direction is resolved per
    bar. Without one the proxy is ``None`` for every bar — the plan's "else
    neutral (non-contradiction then trivially holds)" — so the deterministic
    fusion rule is backtested for its consensus/contradiction behaviour without
    a non-reproducible (and slow) real-TimesFM-per-anchor run. ``forecaster_only``
    never reaches here without a stream (refused by :meth:`start`).
    """
    if req.forecast_by_anchor:
        return tuple(_forecast_direction_at(req.forecast_by_anchor, bar) for bar in m15)
    return ()


def _atr_at(entry_s: int, m15: list[Bar], sparams: StrategyParams) -> float:
    """Recompute the detector's ATR-at-trigger for the entry bar (exact).

    Same function, same window (bars at or before the entry bar), same
    ``atr_period`` — so this equals the ATR the strategy sized on.
    """
    window = [b for b in m15 if b.time <= entry_s]
    if len(window) < sparams.atr_period:
        return 0.0
    return indicators.atr(window, sparams.atr_period)[-1]


def _simulate(
    decisions: list[DecisionRecord],
    m15: list[Bar],
    sparams: StrategyParams,
    risk_config: dict[str, Any],
    costs: CostConfig,
    equity: float,
    spec: SymbolSpec,
) -> tuple[list[dict[str, Any]], list[float]]:
    """Walk sizing decisions into contract trades + per-bar equity values.

    Mirrors the strategy's open/close pairing by construction (one ``opened``
    per flat stretch, one ``sl``/``tp``/``time``/``flatten-close`` per close): entries
    at the trigger close, exits at the stop/target level (bar close for
    weekend-flatten and the time stop), both worsened by the cost model. Equity marks open
    positions at each bar close; a position still open at the last bar stays
    out of the trade list while its unrealized value flows into the curve.
    """
    by_time = {d.bar_time: d for d in decisions}
    kelly_fraction = float(risk_config.get("kellyFraction", 0.25))
    commission = costs.commission_usd_per_side
    trades: list[dict[str, Any]] = []
    equity_values: list[float] = []
    realized = 0.0
    open_pos: _OpenSim | None = None
    for bar in m15:
        decision = by_time.get(bar.time)
        if open_pos is not None and decision is not None and decision.partial_lots > 0.0:
            # Scaled-out leg booked by the strategy on this bar. One exit
            # commission; the entry side is charged once by the final leg.
            partial_mid = decision.partial_exit_mid
            if partial_mid is None:
                at_r = sparams.partial_tp_at_r if sparams.partial_tp_at_r is not None else 1.0
                partial_mid = (
                    open_pos.entry_mid + open_pos.sl_dist * at_r
                    if open_pos.direction == "long"
                    else open_pos.entry_mid - open_pos.sl_dist * at_r
                )
            partial_pnl = sim_close_pnl(
                open_pos.direction,
                decision.partial_lots,
                open_pos.entry_mid,
                partial_mid,
                costs,
                spec,
                commission_sides=1.0,
            )
            realized += partial_pnl
            open_pos.banked_partial_pnl += partial_pnl
            open_pos.remaining_lots = open_pos.open_lots - decision.partial_lots
            open_pos.partial_taken = True
        if (
            open_pos is not None
            and decision is not None
            and decision.sim_event in ("sl", "tp", "time", "flatten-close")
        ):
            # Book exits at the strategy-recorded level: the rolled
            # (trailing-aware) stop on "sl" — which differs from the original
            # SL once the trail ratcheted — the target on "tp", bar close on
            # flatten. The recompute below is a fallback for decisions that
            # predate exit_mid recording and must stay exact for them.
            if decision.sim_event == "sl":
                exit_mid = decision.exit_mid
                if exit_mid is None:
                    exit_mid = (
                        open_pos.entry_mid - open_pos.sl_dist
                        if open_pos.direction == "long"
                        else open_pos.entry_mid + open_pos.sl_dist
                    )
            elif decision.sim_event == "tp":
                exit_mid = decision.exit_mid
                if exit_mid is None:
                    tp_dist = tp_distance(open_pos.sl_dist, risk_config)
                    exit_mid = (
                        open_pos.entry_mid + tp_dist
                        if open_pos.direction == "long"
                        else open_pos.entry_mid - tp_dist
                    )
            else:
                exit_mid = decision.exit_mid if decision.exit_mid is not None else bar.close
            entry_fill = entry_fill_price(open_pos.entry_mid, open_pos.direction, costs)
            exit_fill = exit_fill_price(exit_mid, open_pos.direction, costs)
            if open_pos.direction == "long":
                stop = open_pos.entry_mid - open_pos.sl_dist
                target = open_pos.entry_mid + tp_distance(open_pos.sl_dist, risk_config)
            else:
                stop = open_pos.entry_mid + open_pos.sl_dist
                target = open_pos.entry_mid - tp_distance(open_pos.sl_dist, risk_config)
            final_lots = open_pos.open_lots
            final_notional = final_lots * spec.contract_size
            # MFE/MAE stay on the ORIGINAL entry size over the full
            # entry→final-exit window (unchanged semantics; a partial does not
            # rescale the reported excursion).
            excursion_notional = open_pos.lots * spec.contract_size
            gross = exit_fill - entry_fill
            if open_pos.direction == "short":
                gross = -gross
            # The final leg carries entry + exit commission (2 sides); any
            # banked partial leg already paid its own exit side.
            pnl_net = gross * final_notional - 2 * commission
            total_pnl = pnl_net + open_pos.banked_partial_pnl
            # rMultiple/direction/lots are always on the ORIGINAL risk basis
            # (full entry size and stop distance), so a partial never rescales R.
            risk_usd = open_pos.lots * open_pos.sl_dist * spec.contract_size
            window = [b for b in m15 if open_pos.entry_ms // 1000 <= b.time <= bar.time]
            if window:
                if open_pos.direction == "long":
                    mfe = max(0.0, max(b.high for b in window) - open_pos.entry_mid)
                    mae = max(0.0, open_pos.entry_mid - min(b.low for b in window))
                else:
                    mfe = max(0.0, open_pos.entry_mid - min(b.low for b in window))
                    mae = max(0.0, max(b.high for b in window) - open_pos.entry_mid)
                mfe, mae = mfe * excursion_notional, mae * excursion_notional
            else:
                mfe, mae = 0.0, 0.0
            trades.append(
                {
                    "id": uuid4().hex,
                    "direction": open_pos.direction,
                    "lots": open_pos.lots,
                    "entry": entry_fill,
                    "exit": exit_fill,
                    "sl": stop,
                    "tp": target,
                    "openedAt": open_pos.entry_ms,
                    "closedAt": bar.time * 1000,
                    "pnl": total_pnl,
                    "rMultiple": total_pnl / risk_usd if risk_usd > 0 else 0.0,
                    "outcome": classify_trade(total_pnl, round_trip_usd_cost(open_pos.lots, costs)),
                    "session": session_for_timestamp(open_pos.entry_ms),
                    "mfe": mfe,
                    "mae": mae,
                    "riskInputs": {
                        "equityAtEntry": equity,
                        "atr": _atr_at(open_pos.entry_ms // 1000, m15, sparams),
                        "slDistance": open_pos.sl_dist,
                        "lots": open_pos.lots,
                        "kellyFraction": kelly_fraction,
                        "kellyPctApplied": open_pos.kelly_pct,
                    },
                }
            )
            realized += pnl_net
            open_pos = None
        direction = _as_direction(decision.setup_direction) if decision is not None else None
        if (
            open_pos is None
            and decision is not None
            and decision.sim_event == "opened"
            and direction is not None
            and decision.lots > 0
        ):
            open_pos = _OpenSim(
                direction=direction,
                lots=decision.lots,
                entry_mid=bar.close,
                sl_dist=sl_distance_from_atr(_atr_at(bar.time, m15, sparams), risk_config),
                entry_ms=bar.time * 1000,
                kelly_pct=decision.kelly_pct,
            )
        unreal = 0.0
        if open_pos is not None and spec.contract_size > 0:
            diff = bar.close - open_pos.entry_mid
            if open_pos.direction == "short":
                diff = -diff
            unreal = diff * open_pos.open_lots * spec.contract_size
        equity_values.append(equity + realized + unreal)
    return trades, equity_values


def _build_curves(
    times_s: list[int], values: list[float], max_points: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build equity + drawdown curves; both share the downsampled time grid."""
    points: list[dict[str, Any]] = []
    peak = 0.0
    for stamp, value in zip(times_s, values, strict=True):
        peak = max(peak, value)
        drawdown = (peak - value) / peak * 100.0 if peak > 0 else 0.0
        points.append({"t": stamp, "equity": value, "drawdownPct": drawdown})
    downsampled = downsample_curve(points, max_points)
    return downsampled, [dict(point) for point in downsampled]


def _shape_full(doc: BacktestRunDoc) -> dict[str, Any]:
    """Render a stored run as the contract ``BacktestRun`` (+ additive ``error``)."""
    return doc.model_dump(by_alias=True)


def _shape_summary(doc: BacktestRunDoc) -> dict[str, Any]:
    """Render a list-view run: stats + params, curves/trades omitted for weight."""
    payload = _shape_full(doc)
    payload.pop("equityCurve", None)
    payload.pop("drawdownCurve", None)
    payload.pop("trades", None)
    return payload


def _is_duplicate_run(run: Mapping[str, Any]) -> bool:
    """Whether a stored run is a re-run duplicate (``provenance.duplicate_of`` set).

    Accepts either a full contract-shaped dict (``run["provenance"]``) or a bare
    provenance dict, so it works off both :meth:`BacktestRunner.get` output and a
    raw repository row.
    """
    provenance = run.get("provenance") if "provenance" in run else run
    if not isinstance(provenance, Mapping):
        return False
    return bool(provenance.get("duplicate_of"))


def deduplicated_corpus(runs: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Corpus counts with duplicate configs excluded from the unique tally.

    ``duplicate_of`` is stamped at start from the canonical ``config_hash``
    (see :meth:`BacktestRunner.start`); this is the consumer that stops re-runs
    from inflating the corpus. Returns ``{"total", "unique", "duplicates"}``
    where ``total`` is every run supplied and ``unique`` excludes any run whose
    ``provenance.duplicate_of`` is set. Pure; no IO.
    """
    duplicates = sum(1 for run in runs if _is_duplicate_run(run))
    total = len(runs)
    return {"total": total, "unique": total - duplicates, "duplicates": duplicates}


def _backfill_payload(report: BackfillReport | None) -> dict[str, Any] | None:
    """Serialize a backfill report for provenance (JSON/BSON-safe).

    None when auto-backfill was disabled for the run; otherwise carries
    ``perTf``/``truncated``/``errors`` plus the warm-up-adjusted ``fetchFrom``.
    """
    if report is None:
        return None
    return {
        "perTf": {
            tf: {
                "fetched": entry.get("fetched", 0),
                "reused": entry.get("reused", 0),
                "missingIntervals": [list(iv) for iv in entry.get("missing_intervals", [])],
            }
            for tf, entry in report.per_tf.items()
        },
        "fetchFrom": dict(report.fetch_from),
        "truncated": report.truncated,
        "errors": list(report.errors),
    }


@dataclass(slots=True)
class _SeededBars:
    m15: list[Bar] = field(default_factory=list)
    h1: list[Bar] = field(default_factory=list)
    h4: list[Bar] = field(default_factory=list)


class BacktestRunner:
    """In-process backtest job runner (plan §9). See the module docstring."""

    def __init__(
        self,
        db: MongoDatabase,
        max_points: int = DEFAULT_MAX_POINTS,
        *,
        broker: RangeBroker | None = None,
        backfill_factory: (
            Callable[[OhlcRepository, RangeBroker | None], HistoryBackfillService] | None
        ) = None,
    ) -> None:
        """Build the runner; ``broker`` enables auto-backfill.

        ``Mt5Client`` satisfies the ``RangeBroker`` protocol structurally.
        ``max_points`` stays positional-or-keyword so existing
        ``BacktestRunner(db)`` / ``BacktestRunner(db, max_points=...)`` calls
        keep working. ``backfill_factory`` overrides how the coverage service
        is built (tests); otherwise it is constructed lazily per run as
        ``HistoryBackfillService(ohlc_repo, broker)`` (cache-only when
        ``broker`` is None).
        """
        if max_points < 2:
            raise ValueError("max_points must be at least 2")
        self._db = db
        self._ohlc = OhlcRepository(db)
        self._runs = BacktestRunRepository(db)
        self._max_points = max_points
        self._broker = broker
        self._backfill_factory = backfill_factory
        self._lock = asyncio.Lock()
        self._cancel_flags: dict[str, bool] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def start(
        self,
        params: BacktestParams | dict[str, Any],
        *,
        symbol: str = DEFAULT_SYMBOL,
        equity: float = DEFAULT_EQUITY,
        spec: SymbolSpec | None = None,
        costs: CostConfig | None = None,
        blocked_windows: list[BlockedWindowInput] | None = None,
        risk_overrides: dict[str, Any] | None = None,
        strategy_params: StrategyParams | None = None,
        bar_delay_s: float = 0.0,
        forecast_stream: Sequence[ForecastResult] | None = None,
    ) -> str:
        """Validate, persist the ``queued`` run, and launch its worker. Returns the run id.

        ``BacktestParams`` fields are the contract verbatim; ``atrPeriod``
        flows into the ``StrategyParams`` sidecar unless ``strategy_params``
        is passed explicitly. ``bar_delay_s`` paces the run per bar (a
        cooperative-cancellation and test aid). ``forecast_stream`` supplies
        the TimesFM forecasts the P2-2 decision core reads for
        ``forecaster_only`` (required) and ``fixed_fusion`` (optional proxy);
        without one ``fixed_fusion`` proxies every bar as neutral (the plan's
        P2-3 fallback) and ``forecaster_only`` is refused.
        """
        if isinstance(params, BacktestParams):
            validated = params
        else:
            validated = BacktestParams.model_validate(params)
        _parse_range(validated.dateFrom, validated.dateTo)
        # Timeframes are honoured verbatim per the contract — and the detector
        # pipeline is fixed to H4-bias / H1-level / M15-confirm (plan §6), so
        # any other combo is rejected loudly instead of silently reinterpreted
        # (plan §3). H1 context is always loaded alongside the pair.
        if validated.biasTimeframe != "H4" or validated.entryTimeframe != "M15":
            raise BacktestValidationError(
                "unsupported timeframe combo "
                f"(biasTimeframe={validated.biasTimeframe!r}, "
                f"entryTimeframe={validated.entryTimeframe!r}): "
                "only biasTimeframe='H4' with entryTimeframe='M15' is supported"
            )
        # P2-2: every method now has an engine branch. ``multi_agent`` and
        # ``detector_only`` are the legacy engine (detector direction IS the
        # trade; parity baseline). ``fixed_fusion`` runs the deterministic fusion
        # rule with proxy seats; ``forecaster_only`` drives the direction from a
        # forecast stream. Genuinely unknown values are still refused loudly.
        if validated.method not in (
            "multi_agent",
            "detector_only",
            "forecaster_only",
            "fixed_fusion",
        ):
            raise BacktestValidationError(
                f"unknown strategy method {validated.method!r}; supported methods: "
                "'multi_agent', 'detector_only', 'forecaster_only', 'fixed_fusion'"
            )
        forecast_by_anchor = _forecast_stream_by_anchor(
            forecast_stream,
            threshold_pct=(
                DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT
                if validated.method == "forecaster_only"
                else 0.0
            ),
        )
        if validated.method == "forecaster_only" and not forecast_by_anchor:
            # Method B's engine branch only exists with a forecast stream. The
            # P1-1 harness (``scripts/evaluate_forecast.py``) is the honest tool
            # for a real Method B backtest; faking the stream here would be
            # dishonest, and running TimesFM per bar in this engine is not wired.
            raise BacktestValidationError(
                "forecaster_only backtests require a forecast stream; use "
                "scripts/evaluate_forecast.py"
            )
        if equity <= 0:
            raise BacktestValidationError(f"equity must be > 0, got {equity}")
        if bar_delay_s < 0:
            raise BacktestValidationError(f"bar_delay_s must be >= 0, got {bar_delay_s}")
        resolved_spec = spec if spec is not None else default_gold_spec()
        resolved_costs = costs if costs is not None else CostConfig()
        if validated.atrPeriod != StrategyParams().atr_period and strategy_params is None:
            resolved_sparams = StrategyParams(atr_period=validated.atrPeriod)
        else:
            resolved_sparams = strategy_params if strategy_params is not None else StrategyParams()
        risk_config: dict[str, Any] = dict(RISK_DEFAULTS)
        risk_config.update(
            {
                "riskPerTradePct": validated.riskPct,
                "kellyFraction": validated.kellyFraction,
                "trailingStopEnabled": validated.trailingStop,
                "atrPeriod": validated.atrPeriod,
                # Strategy-side run inputs (read defensively by bt_strategy;
                # ignored by the engine): the session allowlist and the fill
                # costs backing the simulated net-PnL Kelly legs.
                "sessionWindows": list(validated.sessionWindows),
                "costSpreadUsd": resolved_costs.spread_usd,
                "costSlippageUsdPerSide": resolved_costs.slippage_usd_per_side,
                "costCommissionUsdPerSide": resolved_costs.commission_usd_per_side,
            }
        )
        if risk_overrides:
            risk_config.update(risk_overrides)
        flat_time = _flat_hhmm(risk_config.get("weekendFlatTimeGMT", "20:30"))
        blocked_inputs = blocked_windows or []
        blocked: list[BlockedWindow] = []
        persisted_windows: list[dict[str, Any]] = []
        for window in blocked_inputs:
            start = window.start if window.start.tzinfo else window.start.replace(tzinfo=UTC)
            end = window.end if window.end.tzinfo else window.end.replace(tzinfo=UTC)
            start_utc = start.astimezone(UTC)
            end_utc = end.astimezone(UTC)
            if start_utc > end_utc:
                raise BacktestValidationError(
                    f"blocked window {window.reason!r} starts after it ends"
                )
            blocked.append(BlockedWindow(start=start_utc, end=end_utc, reason=window.reason))
            persisted_windows.append(
                {
                    "start": start_utc.isoformat(),
                    "end": end_utc.isoformat(),
                    "reason": window.reason,
                }
            )
        config_hash = _config_hash(validated, resolved_costs, resolved_sparams)
        # O(1)-ish duplicate guard: one equality query on the canonical hash
        # over *complete* runs only. A match marks the new run as a duplicate
        # (excluded from corpus counts) but never changes its result.
        prior = await self._db[BACKTEST_RUNS].find_one(
            {"status": "complete", "provenance.config_hash": config_hash},
            {"_id": 1},
        )
        duplicate_of = str(prior["_id"]) if prior is not None else None
        run_id = uuid4().hex
        doc = BacktestRunDoc(
            id=run_id,
            params=validated.model_dump(by_alias=True),
            strategyParams={
                "version": resolved_sparams.version,
                "emaFast": resolved_sparams.ema_fast,
                "emaSlow": resolved_sparams.ema_slow,
                "emaMinSeparationAtr": resolved_sparams.ema_min_separation_atr,
                "rsiPeriod": resolved_sparams.rsi_period,
                "rsiLongMin": resolved_sparams.rsi_long_min,
                "rsiLongMax": resolved_sparams.rsi_long_max,
                "rsiShortMin": resolved_sparams.rsi_short_min,
                "rsiShortMax": resolved_sparams.rsi_short_max,
                "levelLookback": resolved_sparams.level_lookback,
                "roundStep": resolved_sparams.round_step,
                "levelTouchAtr": resolved_sparams.level_touch_atr,
                "wickFraction": resolved_sparams.wick_fraction,
                "atrPeriod": resolved_sparams.atr_period,
                "atrSlMultiplier": resolved_sparams.atr_sl_multiplier,
                "riskReward": resolved_sparams.risk_reward,
                "breakEvenAtR": resolved_sparams.break_even_at_r,
                "partialTpFraction": resolved_sparams.partial_tp_fraction,
                "partialTpAtR": resolved_sparams.partial_tp_at_r,
                "timeStopBars": resolved_sparams.time_stop_bars,
                # P3-3 long-book / session-honesty knobs (additive provenance;
                # defaults are behaviour-preserving).
                "allowLongs": resolved_sparams.allow_longs,
                "blockedHoursUtc": list(resolved_sparams.blocked_hours_utc),
                "sessionRsiBands": [
                    {
                        "session": band.session,
                        "side": band.side,
                        "min": band.min,
                        "max": band.max,
                    }
                    for band in resolved_sparams.session_rsi_bands
                ],
                # Detector switch exposed in Settings: records this run's value
                # (always the default for API-launched runs, which resolve
                # StrategyParams(atr_period=...)) and does not mirror the live
                # RiskConfig.
                "counterTrendEnabled": resolved_sparams.counter_trend_enabled,
            },
            costs={
                "spreadUsd": resolved_costs.spread_usd,
                "slippageUsdPerSide": resolved_costs.slippage_usd_per_side,
                "commissionUsdPerSide": resolved_costs.commission_usd_per_side,
            },
            blockedWindows=persisted_windows,
            provenance={},
            status="queued",
            progress=0.0,
            startedAt=_now_ms(),
        )
        async with self._lock:
            if await self._runs.has_active():
                raise ConcurrencyBusy("another backtest run is already queued or running")
            await self._runs.insert_queued(doc)
        req = _RunRequest(
            run_id=run_id,
            symbol=symbol,
            equity=equity,
            spec=resolved_spec,
            costs=resolved_costs,
            strategy_params=resolved_sparams,
            risk_config=risk_config,
            blocked=tuple(blocked),
            flat_time=flat_time,
            bar_delay_s=bar_delay_s,
            method=validated.method,
            config_hash=config_hash,
            duplicate_of=duplicate_of,
            params_date_from=validated.dateFrom,
            params_date_to=validated.dateTo,
            forecast_by_anchor=forecast_by_anchor,
        )
        self._tasks[run_id] = asyncio.create_task(self._execute(req, validated))
        return run_id

    async def _record_provenance(
        self,
        req: _RunRequest,
        provenance: dict[str, Any],
    ) -> None:
        """Stamp the run's method + decision-core provenance (P2-1/P2-2).

        Every provenance write funnels through here so the method (and the
        fixed-fusion proxy semantics) survive partial-progress overwrites (the
        backfill phase writes a partial provenance dict before the final one).
        """
        if req.method == "fixed_fusion":
            forecast_proxy = "stream" if req.forecast_by_anchor else "none"
            provenance = {
                "decision_core": "fixed_fusion",
                "fusion_proxies": {
                    "technical": "detector-bias",
                    "macro": "calendar-gate",
                    "forecast": forecast_proxy,
                },
                **provenance,
            }
        await self._runs.set_provenance(req.run_id, {"method": req.method, **provenance})

    async def get(self, run_id: str) -> dict[str, Any]:
        """Return the full contract-shaped run; raises :class:`BacktestNotFoundError`."""
        doc = await self._runs.get(run_id)
        if doc is None:
            raise BacktestNotFoundError(f"unknown backtest run: {run_id!r}")
        return _shape_full(doc)

    async def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return newest-first run summaries (curves/trades omitted)."""
        return [_shape_summary(doc) for doc in await self._runs.list_recent(limit)]

    async def cancel(self, run_id: str) -> dict[str, Any]:
        """Cancel a queued/running run; terminal runs raise :class:`BacktestStateError`."""
        doc = await self._runs.get(run_id)
        if doc is None:
            raise BacktestNotFoundError(f"unknown backtest run: {run_id!r}")
        if doc.status in ("complete", "failed", "cancelled"):
            raise BacktestStateError(f"run {run_id!r} is {doc.status}, immutable")
        self._cancel_flags[run_id] = True
        if doc.status == "queued":
            await self._runs.set_cancelled(
                run_id,
                finished_at_ms=_now_ms(),
                progress=doc.progress,
                equity_curve=[],
                drawdown_curve=[],
                trades=[],
            )
        return await self.get(run_id)

    async def wait_for(self, run_id: str, timeout_s: float = 60.0) -> dict[str, Any]:
        """Poll until the run reaches a terminal status; raises ``TimeoutError``."""
        deadline = time.monotonic() + timeout_s
        while True:
            payload = await self.get(run_id)
            if payload["status"] in ("complete", "failed", "cancelled"):
                return payload
            if time.monotonic() >= deadline:
                raise TimeoutError(f"run {run_id!r} did not finish within {timeout_s}s")
            await asyncio.sleep(0.05)

    async def _load_bars(
        self,
        symbol: str,
        start_s: int,
        end_s: int,
        strategy_params: StrategyParams | None = None,
    ) -> _SeededBars:
        """Read the H4/H1/M15 windows from ``ticks_ohlc`` (never MT5).

        Hardwired to the one supported combo (H4 bias + M15 entry with H1
        context); :meth:`start` rejects anything else with a 422 instead of
        reinterpreting it. The fetch window is extended backwards per
        timeframe via :func:`app.backtest.warmup.required_fetch_start` so the
        indicators are warm at the first evaluated bar — callers evaluate
        only M15 bars at or after ``start_s``.
        """
        fetch_start = required_fetch_start(start_s, strategy_params)
        return _SeededBars(
            m15=await self._ohlc.get_range(
                symbol, "M15", fetch_start["M15"], end_s, limit=LOAD_LIMIT
            ),
            h1=await self._ohlc.get_range(symbol, "H1", fetch_start["H1"], end_s, limit=LOAD_LIMIT),
            h4=await self._ohlc.get_range(symbol, "H4", fetch_start["H4"], end_s, limit=LOAD_LIMIT),
        )

    @staticmethod
    def _provenance(
        symbol: str,
        bars: _SeededBars,
        *,
        fetch_from: dict[str, int] | None = None,
        backfill: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Bar counts + max bar time per timeframe + history date range.

        ``fetchFrom`` is the warm-up-extended window start per timeframe and
        ``backfill`` the serialized :class:`BackfillReport` (None when
        auto-backfill was disabled for the run).
        """
        stamps = [b.time for b in (*bars.m15, *bars.h1, *bars.h4)]

        def _frame(series: list[Bar]) -> dict[str, Any]:
            return {
                "count": len(series),
                "maxTime": max((b.time for b in series), default=None),
            }

        return {
            "symbol": symbol,
            "timeframes": {"M15": _frame(bars.m15), "H1": _frame(bars.h1), "H4": _frame(bars.h4)},
            "historyFrom": min(stamps) if stamps else None,
            "historyTo": max(stamps) if stamps else None,
            "fetchFrom": fetch_from,
            "backfill": backfill,
        }

    def _backfill_service(self) -> HistoryBackfillService:
        """Build the coverage service (broker-backed, or cache-only without one)."""
        if self._backfill_factory is not None:
            return self._backfill_factory(self._ohlc, self._broker)
        return HistoryBackfillService(self._ohlc, self._broker)

    async def _ensure_backfill(
        self,
        req: _RunRequest,
        start_s: int,
        end_s: int,
        progress: dict[str, float],
    ) -> BackfillReport:
        """Fill warm-up-aware history gaps before loading bars.

        Progress is scaled into 0.0–0.15 (the Cerebro hook owns the rest) and
        a ``{"phase": "backfill", ...}`` partial provenance is recorded along
        the way; the full provenance replaces it after the load. Cancellation
        surfaces as ``asyncio.CancelledError`` via ``cancel_check``.
        """
        order = ("H4", "H1", "M15")

        async def _on_progress(tf: str, done: int, total: int) -> None:
            try:
                index = order.index(tf)
            except ValueError:
                index = 0
            frac = (index + done / max(1, total)) / len(order)
            scaled = 0.15 * min(1.0, max(0.0, frac))
            progress["value"] = scaled
            await self._runs.update_progress(req.run_id, scaled)
            await self._record_provenance(
                req,
                {"phase": "backfill", "timeframe": tf, "done": done, "total": total},
            )

        return await self._backfill_service().ensure_coverage(
            req.symbol,
            start_s,
            end_s,
            req.strategy_params,
            cancel_check=lambda: self._cancel_flags.get(req.run_id, False),
            on_progress=_on_progress,
        )

    async def _execute(self, req: _RunRequest, params: BacktestParams) -> None:
        """Worker: backfill → load bars → run Cerebro in a thread → persist the outcome."""
        try:
            if not await self._runs.mark_running(req.run_id):
                return  # cancelled while queued
            start_s, end_s = _parse_range(params.dateFrom, params.dateTo)
            backfill_report: BackfillReport | None = None
            if params.autoBackfill:
                backfill_progress = {"value": 0.0}
                try:
                    backfill_report = await self._ensure_backfill(
                        req, start_s, end_s, backfill_progress
                    )
                except asyncio.CancelledError:
                    await self._runs.set_cancelled(
                        req.run_id,
                        finished_at_ms=_now_ms(),
                        progress=backfill_progress["value"],
                        equity_curve=[],
                        drawdown_curve=[],
                        trades=[],
                    )
                    return
            fetch_from = required_fetch_start(start_s, req.strategy_params)
            bars = await self._load_bars(req.symbol, start_s, end_s, req.strategy_params)
            await self._record_provenance(
                req,
                self._provenance(
                    req.symbol,
                    bars,
                    fetch_from=fetch_from,
                    backfill=_backfill_payload(backfill_report),
                ),
            )
            # The load window carries warm-up prefix bars; only M15 bars at or
            # after the run start are evaluated (H4/H1 stay whole for context).
            eval_m15 = [b for b in bars.m15 if b.time >= start_s]
            if not eval_m15:
                raise _RunFailed("NO_BARS", f"no M15 bars for {req.symbol} in range")
            if not bars.h1 or not bars.h4:
                raise _RunFailed(
                    "INSUFFICIENT_HISTORY",
                    f"need H1+H4 context for {req.symbol} in range "
                    f"(H1={len(bars.h1)}, H4={len(bars.h4)})",
                )
            if (
                self._broker is None or (backfill_report is not None and backfill_report.truncated)
            ) and len(bars.h4) < 51:
                detail = (
                    "; ".join(backfill_report.errors)
                    if backfill_report is not None and backfill_report.errors
                    else "no backfill errors recorded"
                )
                raise _RunFailed(
                    "INSUFFICIENT_HISTORY",
                    f"insufficient H4 history for {req.symbol}: "
                    f"have {len(bars.h4)}, need 51 (backfill truncated: {detail})",
                )
            eval_bars = _SeededBars(m15=eval_m15, h1=bars.h1, h4=bars.h4)
            loop = asyncio.get_running_loop()
            hook = _ThreadHook(
                total=len(eval_bars.m15),
                loop=loop,
                repo=self._runs,
                run_id=req.run_id,
                flags=self._cancel_flags,
                bar_delay_s=req.bar_delay_s,
            )
            try:
                forecast_directions = await asyncio.to_thread(
                    _forecast_proxy_directions, req, eval_bars.m15
                )
                result = await asyncio.to_thread(
                    _execute_cerebro,
                    req,
                    eval_bars.m15,
                    eval_bars.h1,
                    eval_bars.h4,
                    hook,
                    forecast_directions,
                )
            except _CancelRun:
                await hook.drain()
                await self._persist_cancelled(req, hook.count, eval_bars)
                return
            await hook.drain()
            await self._persist_complete(req, result, eval_bars)
        except _RunFailed as exc:
            await self._runs.set_failed(
                req.run_id, finished_at_ms=_now_ms(), code=exc.code, message=exc.message
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # worker must never die silently: persist + keep serving
            await self._runs.set_failed(
                req.run_id,
                finished_at_ms=_now_ms(),
                code="INTERNAL",
                message=f"{type(exc).__name__}: {exc}",
            )
        finally:
            self._tasks.pop(req.run_id, None)
            self._cancel_flags.pop(req.run_id, None)

    async def _persist_complete(
        self, req: _RunRequest, result: _SyncResult, bars: _SeededBars
    ) -> None:
        """Shape the Cerebro outcome into the contract run and persist it."""
        trades, equity_values = _simulate(
            result.decisions,
            bars.m15,
            req.strategy_params,
            req.risk_config,
            req.costs,
            req.equity,
            req.spec,
        )
        times_s = [b.time for b in bars.m15[: len(equity_values)]]
        equity_curve, drawdown_curve = _build_curves(times_s, equity_values, self._max_points)
        ref_lots = float(median([t["lots"] for t in trades])) if trades else 1.0
        # One breakeven basis: per-trade round-trip costs, so each trade's
        # stats bucket matches its own "outcome" label (plan §9). The scalar
        # stays as the fallback for the empty-trades path.
        thresholds = [round_trip_usd_cost(t["lots"], req.costs) for t in trades]
        stats = compute_stats(
            equity_values,
            [t["pnl"] for t in trades],
            round_trip_usd_cost(ref_lots, req.costs),
            breakeven_thresholds=thresholds,
        ).to_contract_dict()
        start_s, date_to_s = _parse_range(req.params_date_from, req.params_date_to)
        fixed = _fixed_holdout_window(start_s, date_to_s)
        holdout_equity: list[float] = []
        if fixed is not None:
            boundary_s = fixed[0]
            in_sample, holdout, holdout_equity = _partition_stats(
                trades,
                equity_values,
                times_s,
                boundary_s,
                costs=req.costs,
            )
            holdout_report: dict[str, Any] = {
                "available": True,
                "fixed": True,
                "holdoutStartMs": fixed[0] * 1000,
                "holdoutEndMs": fixed[1] * 1000,
                "boundary_ms": boundary_s * 1000,
                "in_sample": in_sample,
                "out_of_sample": holdout,
            }
        else:
            # The run never reaches the fixed window: report it explicitly and
            # do not pretend a different split is the fixed holdout (roadmap
            # §0.3). A degenerate (non-positive) range keeps a clearly-labelled
            # fallback fraction so a report shape still exists.
            fallback = date_to_s > start_s
            holdout_report = {
                "available": False,
                "fixed": False,
                "reason": HOLDOUT_EXCLUDED_REASON,
                "fallback": fallback,
            }
            if fallback:
                boundary_s = _fallback_holdout_boundary(start_s, date_to_s)
                _, holdout, holdout_equity = _partition_stats(
                    trades,
                    equity_values,
                    times_s,
                    boundary_s,
                    costs=req.costs,
                )
                holdout_report["boundary_ms"] = boundary_s * 1000
                holdout_report["out_of_sample"] = holdout
        report = {
            "holdout": holdout_report,
            "oos": oos_distribution_summary([holdout_equity]),
            "config_hash": req.config_hash,
        }
        if req.duplicate_of is not None:
            report["duplicate_of"] = req.duplicate_of
        # Merge onto the bar provenance recorded earlier (symbol/timeframes/
        # history) rather than replacing it: the new fields are additive.
        existing = await self._runs.get(req.run_id)
        merged: dict[str, Any] = dict(existing.provenance) if existing is not None else {}
        merged.update(report)
        await self._record_provenance(req, merged)
        await self._runs.set_complete(
            req.run_id,
            finished_at_ms=_now_ms(),
            stats={k: v for k, v in stats.items()},
            equity_curve=equity_curve,
            drawdown_curve=drawdown_curve,
            trades=trades,
        )

    async def _persist_cancelled(self, req: _RunRequest, consumed: int, bars: _SeededBars) -> None:
        """Persist a cancelled run with partial progress, curves, and trades.

        Re-runs the consumed prefix through the same code path (no cancel
        flag, no pacing) so partials stay exact; an empty or context-free
        prefix persists empty outputs with the partial progress.
        """
        clamped = min(max(0, consumed), len(bars.m15))
        trades: list[dict[str, Any]] = []
        equity_values: list[float] = []
        if clamped > 0:
            prefix_m15 = bars.m15[:clamped]
            cutoff = prefix_m15[-1].time
            prefix_h1 = [b for b in bars.h1 if b.time <= cutoff]
            prefix_h4 = [b for b in bars.h4 if b.time <= cutoff]
            if prefix_h1 and prefix_h4:
                forecast_directions = await asyncio.to_thread(
                    _forecast_proxy_directions, req, prefix_m15
                )
                partial = await asyncio.to_thread(
                    _execute_cerebro,
                    req,
                    prefix_m15,
                    prefix_h1,
                    prefix_h4,
                    None,
                    forecast_directions,
                )
                trades, equity_values = _simulate(
                    partial.decisions,
                    prefix_m15,
                    req.strategy_params,
                    req.risk_config,
                    req.costs,
                    req.equity,
                    req.spec,
                )
        times_s = [b.time for b in bars.m15[: len(equity_values)]]
        equity_curve, drawdown_curve = _build_curves(times_s, equity_values, self._max_points)
        await self._runs.set_cancelled(
            req.run_id,
            finished_at_ms=_now_ms(),
            progress=clamped / max(1, len(bars.m15)),
            equity_curve=equity_curve,
            drawdown_curve=drawdown_curve,
            trades=trades,
        )


__all__ = [
    "DEFAULT_EQUITY",
    "DEFAULT_MAX_POINTS",
    "DEFAULT_SYMBOL",
    "HOLDOUT_END_UTC",
    "HOLDOUT_START_UTC",
    "LOAD_LIMIT",
    "RISK_DEFAULTS",
    "BacktestNotFoundError",
    "BacktestParams",
    "BacktestRunner",
    "BacktestStateError",
    "BacktestValidationError",
    "BlockedWindowInput",
    "ConcurrencyBusy",
    "deduplicated_corpus",
    "default_gold_spec",
    "session_for_timestamp",
]
