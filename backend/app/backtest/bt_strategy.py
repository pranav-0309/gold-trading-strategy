"""Thin Backtrader strategy delegating to the shared detector + risk engine.

On each M15 bar close the strategy assembles the trailing H4/H1/M15 windows
(bars with open time at or before the current M15 close), then calls outward —
never reimplemented here:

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
``costSpreadUsd`` / ``costSlippageUsdPerSide`` / ``costCommissionUsdPerSide``
(the :mod:`app.backtest.costs` defaults — used for the simulated net-PnL
legs that feed the Kelly window, with the same math as the runner's books).
Each close records ``DecisionRecord.exit_mid`` (rolled stop / target / bar
close) so the runner books exits at the trailed stop, and
``DecisionRecord.kelly_pct`` (the Kelly pct applied to that bar's sizing).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import backtrader as bt  # type: ignore[import-untyped]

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
from app.strategy.detector import Direction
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


def _rcfg(config: Any, name: str, default: Any) -> Any:
    """Read a risk-config value whether ``config`` is a dict or an object."""
    if isinstance(config, Mapping):
        return config.get(name, default)
    return getattr(config, name, default)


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


def _sim_net_pnl(
    direction: Direction,
    lots: float,
    entry_mid: float,
    exit_mid: float,
    costs: CostConfig,
    spec: SymbolSpec,
) -> float:
    """Net USD outcome of one closed simulated trade (same math as the runner)."""
    entry_fill = entry_fill_price(entry_mid, direction, costs)
    exit_fill = exit_fill_price(exit_mid, direction, costs)
    gross = exit_fill - entry_fill
    if direction == "short":
        gross = -gross
    return gross * lots * spec.contract_size - 2 * costs.commission_usd_per_side


def roll_sim_position(
    pos: SimPosition,
    bar: Bar,
    *,
    trailing_enabled: bool,
    atr_trail_multiplier: float,
    break_even_buffer_points: float,
    point: float,
) -> tuple[SimPosition | None, str | None, float | None]:
    """Roll ``pos`` over one closed ``bar``.

    Returns ``(updated-or-None, event, exit_mid)`` where ``event`` is ``"sl``
    / ``"tp"`` when the bar's extreme took the stop/target, else None.
    ``exit_mid`` is the mid exit level for closes — the rolled (trailing-aware)
    stop on ``"sl"``, the target on ``"tp"`` — else None. Excursion and the
    ATR trail come from :func:`app.risk.trailing.compute_trailing_stop` with
    the position's original risk distance (1R never drifts with the stop).
    """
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
        )
        stop = candidate if candidate is not None else pos.sl
        updated = replace(pos, excursion=excursion, sl=stop)
        if bar.low <= stop:
            return None, "sl", stop
        if bar.high >= pos.tp:
            return None, "tp", pos.tp
        return updated, None, None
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
    )
    stop = candidate if candidate is not None else pos.sl
    updated = replace(pos, excursion=excursion, sl=stop)
    if bar.high >= stop:
        return None, "sl", stop
    if bar.low <= pos.tp:
        return None, "tp", pos.tp
    return updated, None, None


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
        ("flat_time", "21:45"),
        ("trailing_enabled", False),
        ("atr_trail_multiplier", 2.0),
        ("break_even_buffer_points", 10.0),
        ("trade_enabled", True),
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

    def _on_bar(self) -> None:
        if self._cursor >= len(self._m15):
            return
        bar = self._m15[self._cursor]
        if self._last_time is not None and bar.time <= self._last_time:
            return
        self._last_time = bar.time
        self._cursor += 1
        while self._h1_end < len(self._h1) and self._h1[self._h1_end].time <= bar.time:
            self._h1_end += 1
        while self._h4_end < len(self._h4) and self._h4[self._h4_end].time <= bar.time:
            self._h4_end += 1
        ts = datetime.fromtimestamp(bar.time, tz=UTC)
        outcome = detector.evaluate(
            self._h4[: self._h4_end],
            self._h1[: self._h1_end],
            self._m15[: self._cursor],
            self._sparams,
        )
        # Simulated equity as of this bar close (realized net + open mark).
        # Matches the runner's equity curve: realized legs carry fill costs,
        # the open mark is gross (costs land on the closing leg).
        unreal = 0.0
        if self._sim is not None:
            diff = bar.close - self._sim.entry
            if self._sim.direction == "short":
                diff = -diff
            unreal = diff * self._sim.lots * self._spec.contract_size
        equity_now = self._base_equity + self._realized + unreal
        day_key = ts.date()
        if self._day_key is None:
            self._day_key = day_key
            self._day_baseline = self._base_equity
        elif day_key != self._day_key:
            self._day_key = day_key
            self._day_baseline = self._prev_equity
        self._peak = max(self._peak, equity_now)
        # Session allowlist (contract ``sessionWindows``): off-session bars
        # record a session veto instead of sizing — entries halt, the open
        # sim still rolls and flattens below.
        session_allowed = self._allowed_sessions is None or (
            _session_for_timestamp_ms(bar.time * 1000) in self._allowed_sessions
        )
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
                    volume=self._sim.lots,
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
            if not session_allowed:
                veto_gate = "session"
            else:
                sizing = engine.evaluate(
                    engine.TradeIdea(
                        sl_distance=sl_dist, price=entry_price, direction=direction
                    ),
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
                    if veto_gate == "drawdown" and isinstance(
                        sizing.veto.observed, (int, float)
                    ):
                        cooldown_h = float(
                            _rcfg(self._risk_config, "coolingOffHours", 24)
                        )
                        self._dd_cooldown_until = ts + timedelta(hours=cooldown_h)
        elif not session_allowed and setup is not None:
            veto_gate = "session"
        flatten = should_flatten(ts, flat_time=self._flat_time)

        event: str | None = None
        exit_mid: float | None = None
        if self._sim is not None:
            rolled, event, exit_mid = roll_sim_position(
                self._sim,
                bar,
                trailing_enabled=self._trailing_enabled,
                atr_trail_multiplier=self._trail_mult,
                break_even_buffer_points=self._be_buffer,
                point=self._spec.point,
            )
            if event in ("sl", "tp") and self._sim is not None and exit_mid is not None:
                closed = self._sim
                pnl = _sim_net_pnl(
                    closed.direction,
                    closed.lots,
                    closed.entry,
                    exit_mid,
                    self._costs,
                    self._spec,
                )
                self._realized += pnl
                self._closed.append(KellyTrade(pnl=pnl, closed_at_ms=bar.time * 1000))
                self._next_ticket += 1
            self._sim = rolled
        if flatten and self._sim is not None and event is None:
            closed = self._sim
            exit_mid = bar.close
            pnl = _sim_net_pnl(
                closed.direction, closed.lots, closed.entry, exit_mid,
                self._costs, self._spec,
            )
            self._realized += pnl
            self._closed.append(KellyTrade(pnl=pnl, closed_at_ms=bar.time * 1000))
            self._next_ticket += 1
            self._sim = None
            event = "flatten-close"
        if (
            self._sim is None
            and event is None
            and not flatten
            and session_allowed
            and entry_price is not None
            and direction is not None
            and atr_value is not None
            and veto_gate is None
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
            if flatten or event in ("sl", "tp", "flatten-close"):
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
            post_unreal = post_diff * self._sim.lots * self._spec.contract_size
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
                kelly_pct=kelly_pct,
            )
        )


__all__ = ["DecisionRecord", "GoldStrategy", "SimPosition", "roll_sim_position"]
