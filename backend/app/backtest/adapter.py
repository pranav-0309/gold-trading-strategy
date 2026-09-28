"""Backtrader data + broker adapter: the Backtrader isolation boundary (plan §8).

This module and :mod:`app.backtest.bt_strategy` are the ONLY modules that may
import ``backtrader`` (plan §4 hard rule). Detector, risk engine, costs, and
stats stay engine-agnostic so a future engine swap is contained here.

Two responsibilities — and nothing else (no indicator or sizing logic):

* Convert stored :class:`~app.broker.base.Bar` sequences into Backtrader feeds
  (M15 primary + H1/H4 secondary), normalising ``Bar.time`` (Unix seconds at
  bar open, UTC) to aware-UTC datetimes. Implemented as a small in-memory
  :class:`BarFeed` so no pandas dependency is needed.
* Map :class:`~app.backtest.costs.CostConfig` (spread + slippage + commission)
  onto the Backtrader broker as an effective fixed-slippage + fixed-commission
  pair applied to every simulated fill.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import backtrader as bt  # type: ignore[import-untyped]

from app.backtest.bt_strategy import DecisionRecord, GoldStrategy
from app.backtest.costs import CostConfig, per_side_price_cost
from app.broker.base import Bar, SymbolSpec
from app.risk.session import BlockedWindow
from app.strategy.params import StrategyParams


class BarFeed(bt.feed.DataBase):  # type: ignore[misc]
    """In-memory Backtrader feed over a fixed oldest-first :class:`Bar` tuple."""

    lines: Any = ("open", "high", "low", "close", "volume")
    params = (("bars", ()),)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._idx = 0

    def start(self) -> None:
        super().start()
        self._idx = 0

    def _load(self) -> bool:
        """Push the next stored bar; return False at the end of the series."""
        bars = self.p.bars
        if self._idx >= len(bars):
            return False
        bar = bars[self._idx]
        self.lines.datetime[0] = bt.date2num(datetime.fromtimestamp(bar.time, tz=UTC))
        self.lines.open[0] = bar.open
        self.lines.high[0] = bar.high
        self.lines.low[0] = bar.low
        self.lines.close[0] = bar.close
        self.lines.volume[0] = float(bar.volume)
        self._idx += 1
        return True


def make_feed(bars: Sequence[Bar]) -> BarFeed:
    """Build one :class:`BarFeed` from oldest-first ``bars`` (must be non-empty)."""
    materialised = tuple(bars)
    if not materialised:
        raise ValueError("bars must not be empty")
    return BarFeed(bars=materialised)


class FixedPerSideCommission(bt.CommInfoBase):  # type: ignore[misc]
    """Fixed USD commission per fill side (plan §8 cost model).

    Backtrader's stock-like scheme is per-share; gold commission is a flat USD
    amount per side, so this scheme charges ``commission_per_side`` on every
    simulated execution regardless of size or price.
    """

    params = (("commission_per_side", 0.0), ("stocklike", True))

    def _getcommission(self, size: float, price: float, pseudoexec: bool) -> float:
        return abs(float(self.p.commission_per_side))


def apply_costs(cerebro: bt.Cerebro, costs: CostConfig) -> None:
    """Apply ``costs`` to a ``Cerebro`` broker.

    Half-spread + one side of slippage becomes fixed price slippage on every
    fill (entries, exits, stops and limits alike); the USD commission becomes
    the fixed per-side scheme above.
    """
    cerebro.broker.set_slippage_fixed(
        per_side_price_cost(costs),
        slip_open=True,
        slip_limit=True,
        slip_match=True,
        slip_out=False,
    )
    cerebro.broker.addcommissioninfo(
        FixedPerSideCommission(commission_per_side=costs.commission_usd_per_side)
    )


class _RunRecorder(bt.Analyzer):  # type: ignore[misc]
    """Progress/cancel hook driver (record-only run — no broker orders).

    ``prenext``/``nextstart``/``next`` mirror the strategy's exact bar
    coverage: one hook call per M15 close (deduped by primary timestamp, since
    Backtrader ticks analyzers once per data-feed step across all feeds).
    """

    params = (("hook", None),)

    def __init__(self) -> None:
        super().__init__()
        self._last_stamp = float("nan")
        hook = self.p.hook
        self._hook: Callable[[], None] | None = hook if callable(hook) else None

    def _on_bar(self) -> None:
        stamp = float(self.strategy.datas[0].datetime[0])
        if stamp != stamp or stamp == self._last_stamp:  # NaN-safe dedupe
            return
        self._last_stamp = stamp
        if self._hook is not None:
            self._hook()

    def prenext(self) -> None:
        self._on_bar()

    def nextstart(self) -> None:
        self._on_bar()

    def next(self) -> None:
        self._on_bar()


def run_cerebro(
    m15_bars: Sequence[Bar],
    h1_bars: Sequence[Bar],
    h4_bars: Sequence[Bar],
    *,
    strategy_params: StrategyParams,
    risk_config: Mapping[str, Any],
    spec: SymbolSpec,
    equity: float,
    blocked_windows: tuple[BlockedWindow, ...] = (),
    flat_time: str = "21:45",
    trailing_enabled: bool = False,
    atr_trail_multiplier: float = 2.0,
    break_even_buffer_points: float = 10.0,
    trade_enabled: bool = False,
    method: str = "multi_agent",
    forecast_directions: Sequence[str | None] = (),
    hook: Callable[[], None] | None = None,
) -> list[DecisionRecord]:
    """Run Cerebro over stored bars and return the strategy's sizing decisions.

    The single Cerebro-driving helper in the codebase (plan §4 hard rule):
    the runner calls this inside ``asyncio.to_thread`` instead of touching
    Backtrader itself. Record-only mode (``trade_enabled=False``) steps the
    shared detector + risk engine and records sizing decisions without broker
    orders; the caller derives the books from the returned records. ``hook``
    is called once per consumed M15 bar for progress/cancel bridging and may
    raise to abort the run. ``method`` + ``forecast_directions`` carry the
    P2-2 decision core into the strategy (index-aligned to ``m15_bars``).

    Exit-shape knobs (``break_even_at_r``, ``partial_tp_*``) ride on
    ``strategy_params`` (``StrategyParams``); they default to ``None`` there,
    which reproduces the historical exit behaviour exactly.
    """
    cerebro = bt.Cerebro()
    cerebro.adddata(make_feed(m15_bars), name="M15")
    cerebro.adddata(make_feed(h1_bars), name="H1")
    cerebro.adddata(make_feed(h4_bars), name="H4")
    cerebro.addstrategy(
        GoldStrategy,
        m15_bars=list(m15_bars),
        h1_bars=list(h1_bars),
        h4_bars=list(h4_bars),
        strategy_params=strategy_params,
        risk_config=dict(risk_config),
        spec=spec,
        equity=equity,
        blocked_windows=blocked_windows,
        flat_time=flat_time,
        trailing_enabled=trailing_enabled,
        atr_trail_multiplier=atr_trail_multiplier,
        break_even_buffer_points=break_even_buffer_points,
        trade_enabled=trade_enabled,
        method=method,
        forecast_directions=tuple(forecast_directions),
    )
    cerebro.addanalyzer(_RunRecorder, _name="recorder", hook=hook)
    strategies: list[Any] = cerebro.run()
    strat: Any = strategies[0]
    return list(strat.decisions)


__all__ = ["BarFeed", "FixedPerSideCommission", "apply_costs", "make_feed", "run_cerebro"]
