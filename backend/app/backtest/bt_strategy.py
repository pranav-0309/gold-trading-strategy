"""Thin Backtrader strategy delegating to the shared detector + risk engine.

On each M15 bar close the strategy assembles the trailing H4/H1/M15 windows
(bars with open time at or before the current M15 close), then calls outward —
never reimplemented here:

* :func:`app.strategy.detector.evaluate` for the H4-bias / H1-level /
  M15-confirmation setup decision,
* :func:`app.risk.engine.evaluate` (plus
  :func:`~app.risk.engine.sl_distance_from_atr` /
  :func:`~app.risk.engine.tp_distance`) for sizing and the six gates,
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
the primary clock; ``equity`` is the fixed sizing input (the runner may pass
broker equity); ``trade_enabled=False`` is a record-only mode used by the
parity test — decisions are still recorded, no broker orders are placed.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import backtrader as bt  # type: ignore[import-untyped]

from app.broker.base import Bar, SymbolSpec
from app.risk import engine, trailing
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


def roll_sim_position(
    pos: SimPosition,
    bar: Bar,
    *,
    trailing_enabled: bool,
    atr_trail_multiplier: float,
    break_even_buffer_points: float,
    point: float,
) -> tuple[SimPosition | None, str | None]:
    """Roll ``pos`` over one closed ``bar``.

    Returns ``(updated-or-None, event)`` where ``event`` is ``"sl"`` / ``"tp"``
    when the bar's extreme took the stop/target, else None. Excursion and the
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
            return None, "sl"
        if bar.high >= pos.tp:
            return None, "tp"
        return updated, None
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
        return None, "sl"
    if bar.low <= pos.tp:
        return None, "tp"
    return updated, None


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
            sizing = engine.evaluate(
                engine.TradeIdea(sl_distance=sl_dist, price=entry_price, direction=direction),
                equity=self._equity,
                config=self._risk_config,
                spec=self._spec,
                now=ts,
                blocked_windows=self._blocked,
            )
            if sizing.veto is None:
                lots = sizing.lots
            else:
                veto_gate = sizing.veto.gate
        flatten = should_flatten(ts, flat_time=self._flat_time)

        event: str | None = None
        if self._sim is not None:
            rolled, event = roll_sim_position(
                self._sim,
                bar,
                trailing_enabled=self._trailing_enabled,
                atr_trail_multiplier=self._trail_mult,
                break_even_buffer_points=self._be_buffer,
                point=self._spec.point,
            )
            self._sim = rolled
        if flatten and self._sim is not None and event is None:
            self._sim = None
            event = "flatten-close"
        if (
            self._sim is None
            and event is None
            and not flatten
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
            )
        )


__all__ = ["DecisionRecord", "GoldStrategy", "SimPosition", "roll_sim_position"]
