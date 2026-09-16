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

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import backtrader as bt  # type: ignore[import-untyped]

from app.backtest.costs import CostConfig, per_side_price_cost
from app.broker.base import Bar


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


__all__ = ["BarFeed", "FixedPerSideCommission", "apply_costs", "make_feed"]
