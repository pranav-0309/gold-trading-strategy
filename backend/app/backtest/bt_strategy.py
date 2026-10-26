"""Thin Backtrader strategy delegating to the shared detector + risk engine.

On each M15 bar close the strategy assembles the trailing H4/H1/M15 windows
(H4/H1 bars that have closed by the trigger close — open + timeframe <= M15
open + 900 s; the M15 window ends at the trigger bar itself), then calls
outward — never reimplemented here:

* :func:`app.strategy.detector.evaluate` for the H4-bias / H1-level /
  M15-confirmation setup decision,
* :func:`app.risk.engine.evaluate` (plus
  :func:`~app.risk.engine.sl_distance_from_atr` /
  :func:`~app.risk.engine.tp_distance`) for sizing and the six gates —
  called with the full gate context: simulated-equity day baseline (UTC)
  and running peak, the single open sim position, ``paused=False``
  (gate 1 is structurally N/A in simulation but passed explicitly),
  and the Kelly pct from :func:`app.risk.kelly.kelly_risk_pct` over the
  run's own simulated closed trades (last 50, min 20, 12-month guard),
* :func:`app.risk.trailing.compute_trailing_stop` for the open simulated
  position, via :func:`roll_sim_position`,
* :func:`app.risk.session.should_flatten` for the weekend-flatten predicate,
  which market-closes all simulated positions (and any live Backtrader broker
  positions) when it fires.

Parity by construction: the future live path calls the same four functions on
the same window shapes, so backtest and live can only disagree on plumbing.

Known approximation (plan §8): ATR trailing and SL/TP stops resolve on
closed-bar highs/lows; intrabar excursions within one M15 bar are not
simulated. Direction of bias: mildly optimistic on stop-outs. When one bar
touches both SL and TP, the SL is applied first (conservative tie-break).

Conventions: single simulated position at a time (one instrument,
deterministic strategy — a new setup while flat of the previous close bar is
not opened on the same bar); add the M15 feed to ``Cerebro`` first so it is
the primary clock; ``equity`` is the run's base equity (sizing and gates run
on the live simulated value derived from it — base plus realized net and the
open mark); ``trade_enabled=False`` is a record-only mode used by the
parity test — decisions are still recorded, no broker orders are placed.

Run-scoped inputs the runner forwards inside ``risk_config`` (read
defensively, defaults in parentheses): ``sessionWindows`` (None — all
sessions allowed; otherwise entries only when the bar's session is listed),
``blocked_hours_utc`` rides on ``strategy_params`` instead (default ``()`` —
no hour block; otherwise entries halt at those UTC hours with the ``"hour"``
veto, a distinct reason from the session gate — post-mortem §4.4 / P3-3),
``costSpreadUsd`` / ``costSlippageUsdPerSide`` / ``costCommissionUsdPerSide``
(the :mod:`app.backtest.costs` defaults — used for the simulated net-PnL
legs that feed the Kelly window, with the same math as the runner's books).
Each close records ``DecisionRecord.exit_mid`` (rolled stop / target / bar
close) so the runner books exits at the trailed stop, and
``DecisionRecord.kelly_pct`` (the Kelly pct applied to that bar's sizing).

Strategy method (P2-2/P2-3)
---------------------------
The runner passes ``method`` plus, for ``fixed_fusion`` backtests, a resolved
``forecast_direction`` proxy (see :func:`app.backtest.runner.forecast_direction_at`).
The decision core runs **after** detection/sizing and only ever *replaces the
direction* on an otherwise-valid, risk-cleared setup; no LLM is ever called in
a backtest:

* ``multi_agent`` — the legacy engine: the detector direction IS the trade
  (byte-for-byte unchanged).
* ``detector_only`` — identical to ``multi_agent`` (parity baseline).
* ``fixed_fusion`` — :func:`app.agents.fusion.fuse_votes` with **deterministic
  proxies for the LLM seats** (P2-3 option 1): the detector bias stands in for
  the technical seat (so consensus holds by construction under
  ``FIXED_FUSION_BACKTEST_MIN_AGREEMENT``) and macro is the calendar/session
  gate already applied by the engine (no macro sentiment vote). The forecast
  proxy is the real TimesFM terminal direction when a forecast stream is
  supplied, else ``flat`` (non-contradiction then trivially holds). The rule
  therefore only ever *vetoes* on a forecast contradiction — which is exactly
  the fusion constraint this cheap, deterministic backtest is meant to test.
  The LLM technical/macro *votes* are **not** tested here.
* ``forecaster_only`` — refused by the runner without a forecast stream (honest
  error); with a stream the direction comes from the TimesFM terminal path vs
  the fixed threshold in :mod:`app.agents.fusion`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any

import backtrader as bt  # type: ignore[import-untyped]

from app.agents.fusion import (
    FIXED_FUSION_BACKTEST_MIN_AGREEMENT,
    fuse_votes,
)
from app.backtest.costs import (
    DEFAULT_SLIPPAGE_USD,
    DEFAULT_SPREAD_USD,
    CostConfig,
    entry_fill_price,
    exit_fill_price,
)
from app.broker.base import Bar, PositionData, SymbolSpec
from app.risk import engine, trailing
from app.risk.kelly import KellyTrade, kelly_risk_pct
from app.risk.session import BlockedWindow, should_flatten
from app.strategy import detector
from app.strategy.detector import DetectorResult, Direction
from app.strategy.params import StrategyParams


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    """One bar's setup/sizing/flatten decision — the parity-test comparison unit."""

    bar_time: int
    bias: str
    reasons: tuple[str, ...]
    setup_direction: str | None
    lots: float
    veto_gate: str | None
    flatten: bool
    sim_event: str | None
    sim_open: bool
    trailing_sl: float | None
    exit_mid: float | None = None
    #: Scaled-out leg on this bar (0.0 = none). A partial leaves the position
    #: open, so ``sim_event == "partial"`` carries the leg and ``exit_mid`` is
    #: None; a same-bar partial-then-TP close carries it alongside a ``"tp"``
    #: event. The runner replays the leg into the trade's total P&L.
    partial_lots: float = 0.0
    partial_exit_mid: float | None = None
    kelly_pct: float | None = None


@dataclass(frozen=True, slots=True)
class SimPosition:
    """One open simulated position (closed-bar bookkeeping, not a broker order)."""

    direction: Direction
    lots: float
    entry: float
    sl: float
    tp: float
    entry_atr: float
    risk_distance: float
    excursion: float
    #: Lots still running after any scaled-out leg (``None`` means ``lots``).
    remaining_lots: float | None = None
    partial_taken: bool = False
    #: Net USD already banked by scaled-out legs of this position.
    realized_partial_pnl: float = 0.0
    #: Closed bars this position has been open (time-stop counter, roadmap 3.3).
    bars_held: int = 0
    #: P2-1: the base time stop decided to hold this trade to the extended bar.
    time_stop_extended: bool = False

    @property
    def open_lots(self) -> float:
        """Lots still running (``lots`` until a partial scales out)."""
        return self.lots if self.remaining_lots is None else self.remaining_lots


@dataclass(frozen=True, slots=True)
class SimRoll:
    """Outcome of rolling one position over one bar (see :func:`roll_sim_position])."""

    position: SimPosition | None
    event: str | None
    exit_mid: float | None = None
    partial_lots: float = 0.0
    partial_exit_mid: float | None = None


def _rcfg(config: Any, name: str, default: Any) -> Any:
    """Read a risk-config value whether ``config`` is a dict or an object."""
    if isinstance(config, Mapping):
        return config.get(name, default)
    return getattr(config, name, default)


def _closed_upto(bars: list[Bar], tf_seconds: int, close_time: int, from_index: int) -> int:
    """End index of the ``bars`` prefix that has fully closed by ``close_time``.

    Live parity: the loop promotes a higher-TF bar only once it has closed
    (open + timeframe <= trigger close), so a still-forming bar never leaks
    its unclosed close into the detector.
    """
    index = from_index
    while index < len(bars) and bars[index].time + tf_seconds <= close_time:
        index += 1
    return index


def _session_for_timestamp_ms(epoch_ms: int) -> str:
    """Map a UTC timestamp to its trading session (GMT estimate).

    Byte-for-byte mirror of :func:`app.backtest.runner.session_for_timestamp`
    (kept local to avoid a runner import cycle — the runner imports this
    module for :class:`DecisionRecord`).
    """
    moment = datetime.fromtimestamp(epoch_ms / 1000, tz=UTC)
    mins = moment.hour * 60 + moment.minute
    if 21 * 60 <= mins < 22 * 60:
        return "rollover"
    if mins >= 22 * 60 or mins < 8 * 60:
        return "asian"
    if mins < 13 * 60:
        return "london"
    return "newyork"


def sim_close_pnl(
    direction: Direction,
    lots: float,
    entry_mid: float,
    exit_mid: float,
    costs: CostConfig,
    spec: SymbolSpec,
    *,
    commission_sides: float = 2.0,
) -> float:
    """Net USD of one closed leg, worsened by costs (shared by strategy + runner).

    ``commission_sides`` is how many per-side commissions this leg owes. A
    single all-in trade pays 2 (entry + exit, the historical behaviour); a
    scaled-out leg pays 1 (its own exit) and the final leg keeps paying 2
    (entry + its exit), so a partial adds exactly one side of commission.
    """
    entry_fill = entry_fill_price(entry_mid, direction, costs)
    exit_fill = exit_fill_price(exit_mid, direction, costs)
    gross = exit_fill - entry_fill
    if direction == "short":
        gross = -gross
    return gross * lots * spec.contract_size - commission_sides * costs.commission_usd_per_side


def _maybe_partial(
    pos: SimPosition,
    *,
    reach: float,
    fraction: float | None,
    at_r: float | None,
    enabled: bool,
) -> tuple[SimPosition, float, float] | None:
    """Return ``(position-with-partial-banked, level, lots)`` or None (no partial).

    ``reach`` is the bar's favourable extreme (high for longs, low for shorts);
    the level is one R distance from entry (``entry ± risk * at_r``). The leg's
    lots are the fraction of the still-open lots, so a partial is only ever
    scaled off the remainder. Deciding on the closed bar's extreme keeps the
    convention lookahead-safe (same as the SL/TP checks).
    """
    if not enabled or pos.partial_taken or fraction is None or at_r is None:
        return None
    if pos.direction == "long":
        level = pos.entry + pos.risk_distance * at_r
        reached = reach >= level
    else:
        level = pos.entry - pos.risk_distance * at_r
        reached = reach <= level
    if not reached:
        return None
    lots = pos.open_lots * fraction
    if lots <= 0.0:
        return None
    updated = replace(pos, remaining_lots=pos.open_lots - lots, partial_taken=True)
    return updated, level, lots


def _time_stop_action(
    pos: SimPosition,
    bar: Bar,
    *,
    time_stop_bars: int | None,
    time_stop_hold_min_r: float | None,
    time_stop_extended_bars: int | None,
) -> tuple[bool, bool]:
    """Return ``(timed_out, extended)`` for this bar (P2-1)."""
    if time_stop_bars is None:
        return (False, False)
    if pos.risk_distance <= 0 or not math.isfinite(pos.risk_distance):
        return (True, False)
    bars_held = pos.bars_held + 1
    if pos.time_stop_extended:
        limit = time_stop_extended_bars
        return (limit is not None and bars_held >= limit, True)
    if bars_held < time_stop_bars:
        return (False, False)
    if (
        time_stop_hold_min_r is not None
        and time_stop_extended_bars is not None
        and time_stop_extended_bars > time_stop_bars
    ):
        r_now = (
            (bar.close - pos.entry) / pos.risk_distance
            if pos.direction == "long"
            else (pos.entry - bar.close) / pos.risk_distance
        )
        if r_now >= time_stop_hold_min_r:
            return (False, True)
    return (True, False)


def roll_sim_position(
    pos: SimPosition,
    bar: Bar,
    *,
    trailing_enabled: bool,
    atr_trail_multiplier: float,
    break_even_buffer_points: float,
    point: float,
    break_even_at_r: float | None = None,
    partial_tp_fraction: float | None = None,
    partial_tp_at_r: float | None = None,
    time_stop_bars: int | None = None,
    time_stop_hold_min_r: float | None = None,
    time_stop_extended_bars: int | None = None,
) -> SimRoll:
    """Roll ``pos`` over one closed ``bar``.

    Returns a :class:`SimRoll`: the updated position (``None`` when the bar
    closed it), the event (``"sl"`` / ``"tp"`` / ``"partial"`` / ``"time"`` /
    None), the final-leg ``exit_mid`` on a close, and the scaled-out leg
    (``partial_lots`` + ``partial_exit_mid``) when a partial fired.

    Ordering is conservative and matches the module's SL-before-TP tie-break:
    the rolled (break-even/trailing-aware) stop is checked first, so a bar that
    reaches both the partial level and a stop books the stop on the whole
    position and takes no partial. A partial followed by the final TP on the
    same bar is allowed (both are favourable) and books the partial first. The
    time stop (``time_stop_bars``, roadmap 3.3) is checked last: a bar that
    reaches the stop or TP books that exit, otherwise a position open for
    ``time_stop_bars`` closed bars is closed at the bar close (event ``"time"``).
    Excursion and the ATR trail come from
    :func:`app.risk.trailing.compute_trailing_stop` with the position's original
    risk distance (1R never drifts with the stop); ``break_even_at_r`` and a set
    ``partial_tp_*`` only change behaviour when a sweep explicitly opts in.
    """
    partial_enabled = partial_tp_fraction is not None and partial_tp_at_r is not None
    timed_out, extended = _time_stop_action(
        pos,
        bar,
        time_stop_bars=time_stop_bars,
        time_stop_hold_min_r=time_stop_hold_min_r,
        time_stop_extended_bars=time_stop_extended_bars,
    )
    if pos.direction == "long":
        excursion = max(pos.excursion, bar.high)
        candidate = trailing.compute_trailing_stop(
            entry=pos.entry,
            current=bar.close,
            direction="long",
            entry_atr=pos.entry_atr,
            excursion=excursion,
            enabled=trailing_enabled,
            atr_trail_multiplier=atr_trail_multiplier,
            break_even_buffer_points=break_even_buffer_points,
            point=point,
            sl_distance=pos.risk_distance,
            current_sl=pos.sl,
            break_even_at_r=break_even_at_r,
        )
        stop = candidate if candidate is not None else pos.sl
        updated = replace(
            pos,
            excursion=excursion,
            sl=stop,
            bars_held=pos.bars_held + 1,
            time_stop_extended=extended,
        )
        if bar.low <= stop:
            return SimRoll(None, "sl", stop)
        roll = SimRoll(updated, None, None)
        partial_leg = _maybe_partial(
            updated,
            reach=bar.high,
            fraction=partial_tp_fraction,
            at_r=partial_tp_at_r,
            enabled=partial_enabled,
        )
        if partial_leg is not None:
            updated, partial_mid, partial_lots = partial_leg
            roll = SimRoll(updated, "partial", None, partial_lots, partial_mid)
        if bar.high >= pos.tp:
            return SimRoll(None, "tp", pos.tp, roll.partial_lots, roll.partial_exit_mid)
        if timed_out:
            return SimRoll(None, "time", bar.close, roll.partial_lots, roll.partial_exit_mid)
        return roll
    excursion = min(pos.excursion, bar.low)
    candidate = trailing.compute_trailing_stop(
        entry=pos.entry,
        current=bar.close,
        direction="short",
        entry_atr=pos.entry_atr,
        excursion=excursion,
        enabled=trailing_enabled,
        atr_trail_multiplier=atr_trail_multiplier,
        break_even_buffer_points=break_even_buffer_points,
        point=point,
        sl_distance=pos.risk_distance,
        current_sl=pos.sl,
        break_even_at_r=break_even_at_r,
    )
    stop = candidate if candidate is not None else pos.sl
    updated = replace(
        pos,
        excursion=excursion,
        sl=stop,
        bars_held=pos.bars_held + 1,
        time_stop_extended=extended,
    )
    if bar.high >= stop:
        return SimRoll(None, "sl", stop)
    roll = SimRoll(updated, None, None)
    partial_leg = _maybe_partial(
        updated,
        reach=bar.low,
        fraction=partial_tp_fraction,
        at_r=partial_tp_at_r,
        enabled=partial_enabled,
    )
    if partial_leg is not None:
        updated, partial_mid, partial_lots = partial_leg
        roll = SimRoll(updated, "partial", None, partial_lots, partial_mid)
    if bar.low <= pos.tp:
        return SimRoll(None, "tp", pos.tp, roll.partial_lots, roll.partial_exit_mid)
    if timed_out:
        return SimRoll(None, "time", bar.close, roll.partial_lots, roll.partial_exit_mid)
    return roll


class GoldStrategy(bt.Strategy):  # type: ignore[misc]
    """Delegate every M15 close to the shared detector + risk engine (see above)."""

    params = (
        ("m15_bars", ()),
        ("h1_bars", ()),
        ("h4_bars", ()),
        ("strategy_params", None),
        ("risk_config", None),
        ("spec", None),
        ("equity", 100000.0),
        ("blocked_windows", ()),
        ("flat_time", "20:30"),
        ("trailing_enabled", False),
        ("atr_trail_multiplier", 2.0),
        ("break_even_buffer_points", 10.0),
        ("trade_enabled", True),
        ("method", "multi_agent"),
        ("forecast_directions", ()),
    )

    def __init__(self) -> None:
        super().__init__()
        self._m15: list[Bar] = list(self.p.m15_bars)
        self._h1: list[Bar] = list(self.p.h1_bars)
        self._h4: list[Bar] = list(self.p.h4_bars)
        spec = self.p.spec
        if spec is None:
            raise ValueError("spec (SymbolSpec) must be provided")
        self._spec: SymbolSpec = spec
        sparams = self.p.strategy_params
        self._sparams: StrategyParams = sparams if sparams is not None else StrategyParams()
        self._risk_config: Any = self.p.risk_config
        self._equity: float = float(self.p.equity)
        self._blocked: tuple[BlockedWindow, ...] = tuple(self.p.blocked_windows)
        self._flat_time: str = str(self.p.flat_time)
        self._trailing_enabled: bool = bool(self.p.trailing_enabled)
        self._trail_mult: float = float(self.p.atr_trail_multiplier)
        self._be_buffer: float = float(self.p.break_even_buffer_points)
        self._trade_enabled: bool = bool(self.p.trade_enabled)
        self._method: str = str(self.p.method)
        # Index-aligned forecast proxies over ``p.m15_bars`` (empty = none). Each
        # entry is a setup direction ("long"/"short") or None (no usable
        # forecast). ``fixed_fusion`` reads it as the TimesFM terminal direction;
        # ``forecaster_only`` reads it as the resolved method direction. The
        # runner builds it from a supplied ``ForecastResult`` stream, else from
        # the real TimesFM terminal path per anchor (lazy, one window per setup).
        self._forecast_directions: tuple[str | None, ...] = tuple(self.p.forecast_directions or ())
        self._cursor = 0
        self._h1_end = 0
        self._h4_end = 0
        self._last_time: int | None = None
        self.decisions: list[DecisionRecord] = []
        self._sim: SimPosition | None = None
        # Backtest gate/Kelly ledger (plan §§5.2–5.3): the runner books from
        # these same decisions, so the strategy tracks simulated equity,
        # the UTC-day baseline, the running peak, and closed-trade outcomes.
        self._base_equity: float = float(self.p.equity)
        self._realized: float = 0.0
        self._peak: float = float(self.p.equity)
        self._prev_equity: float = float(self.p.equity)
        self._day_key: date | None = None
        self._day_baseline: float = float(self.p.equity)
        self._dd_cooldown_until: datetime | None = None
        self._closed: list[KellyTrade] = []
        self._next_ticket: int = 1
        allowed = _rcfg(self._risk_config, "sessionWindows", None)
        self._allowed_sessions: tuple[str, ...] | None = (
            tuple(allowed) if allowed is not None else None
        )
        self._cooldown_minutes = int(
            _rcfg(self._risk_config, "sameDirectionLossCooldownMinutes", 20)
        )
        self._last_loss: tuple[str, int] | None = None
        self._costs = CostConfig(
            spread_usd=float(_rcfg(self._risk_config, "costSpreadUsd", DEFAULT_SPREAD_USD)),
            slippage_usd_per_side=float(
                _rcfg(self._risk_config, "costSlippageUsdPerSide", DEFAULT_SLIPPAGE_USD)
            ),
            commission_usd_per_side=float(
                _rcfg(self._risk_config, "costCommissionUsdPerSide", 0.0)
            ),
        )

    # Backtrader calls exactly one of these per new primary (M15) bar; the
    # cursor + timestamp guards make coverage exact regardless of phasing.
    def prenext(self) -> None:
        self._on_bar()

    def nextstart(self) -> None:
        self._on_bar()

    def next(self) -> None:
        self._on_bar()

    def _broker_flat(self) -> None:
        for data in self.datas:
            if self.getposition(data).size != 0:
                self.close(data=data)

    def _method_allows(
        self, outcome: DetectorResult, direction: Direction, *, bar_index: int
    ) -> bool:
        """Apply the P2-2 decision core to an already-valid setup (no LLM).

        ``multi_agent``/``detector_only`` return True unchanged. ``fixed_fusion``
        runs :func:`app.agents.fusion.fuse_votes` with deterministic proxies: the
        detector bias is the technical vote, macro is the engine's calendar gate
        (no sentiment vote, so it abstains), and the forecast proxy is the
        bar-indexed stream entry (``flat`` when unknown). The bias always equals
        the detector direction here, so the rule's only reachable outcome beyond
        pass-through is a forecast-contradiction veto. ``forecaster_only``
        requires the resolved forecast direction to match the detector setup.
        """
        _ = outcome
        if self._method in ("multi_agent", "detector_only"):
            return True
        resolved = self._method_direction(bar_index)
        if self._method == "forecaster_only":
            return resolved is not None and resolved == direction
        if self._method == "fixed_fusion":
            fused = fuse_votes(
                bias=direction,
                technical_vote=direction,
                macro_vote="neutral",
                forecast_direction=resolved or "flat",
                trader_veto=False,
                min_agreement=FIXED_FUSION_BACKTEST_MIN_AGREEMENT,
            )
            return fused.decision == "trade"
        return True

    def _method_direction(self, bar_index: int) -> str | None:
        """Resolved forecast direction for the bar at ``bar_index`` (or None)."""
        if 0 <= bar_index < len(self._forecast_directions):
            return self._forecast_directions[bar_index]
        return None

    def _on_bar(self) -> None:
        if self._cursor >= len(self._m15):
            return
        bar = self._m15[self._cursor]
        if self._last_time is not None and bar.time <= self._last_time:
            return
        self._last_time = bar.time
        self._cursor += 1
        # Trigger close = M15 bar's open + 900 s; mirror the live loop, which
        # promotes H4/H1 bars only after they CLOSE (a still-forming bar would
        # leak its unclosed close — future price — into the detector).
        trigger_close = bar.time + 900
        self._h1_end = _closed_upto(self._h1, 3600, trigger_close, self._h1_end)
        self._h4_end = _closed_upto(self._h4, 14400, trigger_close, self._h4_end)
        ts = datetime.fromtimestamp(bar.time, tz=UTC)
        outcome = detector.evaluate(
            self._h4[: self._h4_end],
            self._h1[: self._h1_end],
            self._m15[: self._cursor],
            self._sparams,
            event_windows=tuple(
                (int(w.start.timestamp()), int(w.end.timestamp())) for w in self._blocked
            ),
        )
        # Simulated equity as of this bar close (realized net + open mark).
        # Matches the runner's equity curve: realized legs carry fill costs,
        # the open mark is gross (costs land on the closing leg).
        unreal = 0.0
        if self._sim is not None:
            diff = bar.close - self._sim.entry
            if self._sim.direction == "short":
                diff = -diff
            unreal = diff * self._sim.open_lots * self._spec.contract_size
        equity_now = self._base_equity + self._realized + unreal
        day_key = ts.date()
        if self._day_key is None:
            self._day_key = day_key
            self._day_baseline = self._base_equity
        elif day_key != self._day_key:
            self._day_key = day_key
            self._day_baseline = self._prev_equity
        # Expire a passed drawdown cooldown BEFORE folding the peak: a frozen
        # peak can never be revisited in a closed system, so the baseline is
        # reset to current equity and the cooldown cleared (fresh 5% fall needed).
        self._peak, self._dd_cooldown_until = engine.resolve_drawdown_state(
            ts, equity_now, self._peak, self._dd_cooldown_until
        )
        self._peak = max(self._peak, equity_now)
        # Session allowlist (contract ``sessionWindows``): off-session bars
        # record a session veto instead of sizing — entries halt, the open
        # sim still rolls and flattens below.
        session_allowed = self._allowed_sessions is None or (
            _session_for_timestamp_ms(bar.time * 1000) in self._allowed_sessions
        )
        # Hour-level entry block (``StrategyParams.blocked_hours_utc``, post-mortem
        # §4.4 / P3-3): a distinct reason from the session veto so the operator can
        # tell which gate fired. Empty by default → no behavioural change.
        hour_blocked = ts.hour in self._sparams.blocked_hours_utc
        entry_allowed = session_allowed and not hour_blocked
        # Kelly window (plan §5.2) from SIMULATED closed trades in this run:
        # last 50, min 20, 12-month guard. Below the minimum kelly_risk_pct
        # returns the fixed cap, i.e. no shrink — identical to skipping Kelly.
        risk_cap = float(_rcfg(self._risk_config, "riskPerTradePct", 1.0))
        kelly_pct = kelly_risk_pct(
            self._closed,
            kelly_fraction=float(_rcfg(self._risk_config, "kellyFraction", 0.25)),
            risk_cap_pct=risk_cap,
            now_ms=bar.time * 1000,
        )
        open_positions: list[PositionData] = []
        if self._sim is not None:
            open_positions.append(
                PositionData(
                    ticket=self._next_ticket,
                    symbol=self._spec.symbol,
                    side=self._sim.direction,
                    volume=self._sim.open_lots,
                    price_open=self._sim.entry,
                    sl=self._sim.sl,
                    tp=self._sim.tp,
                    time_ms=bar.time * 1000,
                    profit=0.0,
                    swap=0.0,
                )
            )
        atr_value = outcome.atr
        direction: Direction | None = None
        entry_price: float | None = None
        sl_dist = 0.0
        lots = 0.0
        veto_gate: str | None = None
        setup = outcome.setup
        if setup is not None and atr_value is not None:
            direction = setup.direction
            entry_price = setup.trigger_price
            sl_dist = engine.sl_distance_from_atr(atr_value, self._risk_config)
            if not entry_allowed:
                veto_gate = "hour" if session_allowed else "session"
            else:
                sizing = engine.evaluate(
                    engine.TradeIdea(sl_distance=sl_dist, price=entry_price, direction=direction),
                    equity=equity_now,
                    config=self._risk_config,
                    spec=self._spec,
                    now=ts,
                    day_baseline=self._day_baseline,
                    peak_equity=self._peak,
                    positions=open_positions,
                    specs={self._spec.symbol: self._spec},
                    # Gate 1 is structurally N/A in simulation (no kill-switch
                    # or manual pause exists in a backtest) but is passed
                    # explicitly rather than omitted so the call mirrors live.
                    paused=False,
                    blocked_windows=self._blocked,
                    kelly_pct=kelly_pct,
                    drawdown_cooldown_until=self._dd_cooldown_until,
                )
                if sizing.veto is None:
                    lots = sizing.lots
                else:
                    veto_gate = sizing.veto.gate
                    # Arm ONLY on a fresh trip: an active-cooldown verdict reports
                    # a string ``observed``, so the numeric guard distinguishes it
                    # from the one-shot fresh trip and never re-arms.
                    if veto_gate == "drawdown" and isinstance(sizing.veto.observed, (int, float)):
                        self._dd_cooldown_until = engine.drawdown_cooldown_until(
                            ts, self._risk_config
                        )
        elif not entry_allowed and setup is not None:
            veto_gate = "hour" if session_allowed else "session"
        # P2-2/P2-3 method decision core: runs after detection/sizing and only
        # ever replaces an already-valid direction. A non-trade method outcome
        # clears the size so the open block below cannot fire.
        if (
            setup is not None
            and direction is not None
            and not self._method_allows(outcome, direction, bar_index=self._cursor - 1)
        ):
            direction = None
            entry_price = None
            lots = 0.0
        flatten = should_flatten(ts, flat_time=self._flat_time)

        event: str | None = None
        exit_mid: float | None = None
        partial_lots = 0.0
        partial_exit_mid: float | None = None
        if self._sim is not None:
            closed = self._sim
            rolled = roll_sim_position(
                closed,
                bar,
                trailing_enabled=self._trailing_enabled,
                atr_trail_multiplier=self._trail_mult,
                break_even_buffer_points=self._be_buffer,
                point=self._spec.point,
                break_even_at_r=self._sparams.break_even_at_r,
                partial_tp_fraction=self._sparams.partial_tp_fraction,
                partial_tp_at_r=self._sparams.partial_tp_at_r,
                time_stop_bars=self._sparams.time_stop_bars,
                time_stop_hold_min_r=self._sparams.time_stop_hold_min_r,
                time_stop_extended_bars=self._sparams.time_stop_extended_bars,
            )
            event, exit_mid = rolled.event, rolled.exit_mid
            partial_lots, partial_exit_mid = rolled.partial_lots, rolled.partial_exit_mid
            # Total P&L banked by scaled-out legs (prior bars + this bar).
            banked = closed.realized_partial_pnl
            if partial_lots > 0.0 and partial_exit_mid is not None:
                # The scaled-out leg pays one exit commission; the entry side is
                # charged once by the final leg, matching an all-in trade's two
                # sides. The remainder keeps running to the original TP/SL.
                leg_pnl = sim_close_pnl(
                    closed.direction,
                    partial_lots,
                    closed.entry,
                    partial_exit_mid,
                    self._costs,
                    self._spec,
                    commission_sides=1.0,
                )
                self._realized += leg_pnl
                banked += leg_pnl
            if event in ("sl", "tp", "time") and exit_mid is not None:
                final_lots = closed.open_lots - partial_lots
                pnl = sim_close_pnl(
                    closed.direction,
                    final_lots,
                    closed.entry,
                    exit_mid,
                    self._costs,
                    self._spec,
                )
                self._realized += pnl
                if pnl + banked < 0:
                    self._last_loss = (closed.direction, bar.time * 1000)
                self._closed.append(KellyTrade(pnl=pnl + banked, closed_at_ms=bar.time * 1000))
                self._next_ticket += 1
            elif event == "partial" and rolled.position is not None:
                rolled = SimRoll(
                    replace(rolled.position, realized_partial_pnl=banked), event, exit_mid
                )
            self._sim = rolled.position
        if flatten and self._sim is not None and event is None:
            closed = self._sim
            exit_mid = bar.close
            pnl = sim_close_pnl(
                closed.direction,
                closed.open_lots,
                closed.entry,
                exit_mid,
                self._costs,
                self._spec,
            )
            self._realized += pnl
            if pnl + closed.realized_partial_pnl < 0:
                self._last_loss = (closed.direction, bar.time * 1000)
            self._closed.append(
                KellyTrade(
                    pnl=pnl + closed.realized_partial_pnl,
                    closed_at_ms=bar.time * 1000,
                )
            )
            self._next_ticket += 1
            self._sim = None
            event = "flatten-close"
        cooldown_blocked = False
        if (
            direction is not None
            and self._last_loss is not None
            and self._last_loss[0] == direction
            and self._cooldown_minutes > 0
        ):
            elapsed_ms = bar.time * 1000 - self._last_loss[1]
            if 0 <= elapsed_ms < self._cooldown_minutes * 60_000:
                cooldown_blocked = True
                if veto_gate is None:
                    veto_gate = "post-loss-cooldown"
        if (
            self._sim is None
            and event is None
            and not flatten
            and entry_allowed
            and entry_price is not None
            and direction is not None
            and atr_value is not None
            and veto_gate is None
            and not cooldown_blocked
            and lots > 0.0
        ):
            tp_dist = engine.tp_distance(sl_dist, self._risk_config)
            if direction == "long":
                stop, target = entry_price - sl_dist, entry_price + tp_dist
            else:
                stop, target = entry_price + sl_dist, entry_price - tp_dist
            self._sim = SimPosition(
                direction=direction,
                lots=lots,
                entry=entry_price,
                sl=stop,
                tp=target,
                entry_atr=atr_value,
                risk_distance=sl_dist,
                excursion=entry_price,
            )
            event = "opened"

        if self._trade_enabled:
            if flatten or event in ("sl", "tp", "time", "flatten-close"):
                self._broker_flat()
            elif event == "opened" and self._sim is not None:
                size = self._sim.lots * self._spec.contract_size
                if self._sim.direction == "long":
                    self.buy(data=self.datas[0], size=size)
                else:
                    self.sell(data=self.datas[0], size=size)

        # Post-bar equity for the day-baseline chain (closes on this bar count
        # toward the next UTC day's baseline); the running peak sees both.
        post_unreal = 0.0
        if self._sim is not None:
            post_diff = bar.close - self._sim.entry
            if self._sim.direction == "short":
                post_diff = -post_diff
            post_unreal = post_diff * self._sim.open_lots * self._spec.contract_size
        self._prev_equity = self._base_equity + self._realized + post_unreal
        self._peak = max(self._peak, self._prev_equity)

        self.decisions.append(
            DecisionRecord(
                bar_time=bar.time,
                bias=outcome.bias,
                reasons=tuple(outcome.reasons),
                setup_direction=direction,
                lots=lots,
                veto_gate=veto_gate,
                flatten=flatten,
                sim_event=event,
                sim_open=self._sim is not None,
                trailing_sl=self._sim.sl if self._sim is not None else None,
                exit_mid=exit_mid,
                partial_lots=partial_lots,
                partial_exit_mid=partial_exit_mid,
                kelly_pct=kelly_pct,
            )
        )


__all__ = [
    "DecisionRecord",
    "GoldStrategy",
    "SimPosition",
    "SimRoll",
    "roll_sim_position",
    "sim_close_pnl",
]
