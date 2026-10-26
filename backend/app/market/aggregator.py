"""Tick-to-bar aggregation for the market data pipeline.

The aggregator turns a stream of :class:`~app.broker.base.TickData` quotes into
closed OHLC bars. It is pure: no MetaTrader5, no pymongo, no IO, no clock. The
caller owns the tick source and the persistence of emitted bars.

Semantics
---------
* **Price series.** Every bar is built from ``tick.bid``; ``tick.ask`` is ignored.
* **Volume.** Volume is a tick count: each accepted tick adds exactly ``1`` to the
  forming M1 bar, and higher timeframes sum the volumes of their M1 bars.
* **Base and derived timeframes.** Every timeframe folds the tick directly
  (open = first tick in the bucket, high = max, low = min, close = last tick,
  volume = tick count). Folding M5/M15/H1 from the same ticks that build M1
  yields exactly the values that aggregating completed M1 bars would, but the
  forming bar tracks the live quote between M1 closes instead of jumping once
  a minute - which is what the chart's live candle needs.
* **H4 is broker-owned.** MT5 anchors H4 to *server* midnight, which after the
  UTC conversion is a different grid; the aggregator does not produce H4 at
  all, so the ``ticks_ohlc`` H4 series has exactly one writer.
* **Boundaries.** A bar closes the moment a tick lands in a newer bucket for
  that timeframe. Buckets nest, so one tick can close several at once, and the
  returned list is ordered M1, M5, M15, H1.
* **Gaps.** On a weekend or data gap the aggregator closes only the forming bars
  whose bucket has ended and then opens the new bucket. Empty buckets are skipped:
  the aggregator never synthesises a zero-volume bar for a period with no ticks.
* **Out-of-order ticks.** A tick whose bucket is strictly older than the current
  forming M1 bucket is discarded: nothing is emitted, no volume changes, no
  exception is raised, and :attr:`BarAggregator.discarded_ticks` is incremented.
  An already-emitted bar is never altered.
* **Memory.** State is bounded: one forming bar per timeframe plus the last
  completed bar per timeframe, per symbol.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.broker.base import Bar, TickData
from app.timeframes import TIMEFRAME_SECONDS, Timeframe

_BASE_TIMEFRAME: Timeframe = "M1"
# No "H4": MT5 is the single H4 writer, on its server-anchored grid. Aggregating
# a UTC-epoch bucket here would interleave a second, incompatible H4 series.
_ALL_TIMEFRAMES: tuple[Timeframe, ...] = ("M1", "M5", "M15", "H1")


@dataclass(frozen=True, slots=True)
class CompletedBar:
    """A bar that just closed, tagged with the symbol and timeframe it belongs to."""

    symbol: str
    timeframe: Timeframe
    bar: Bar


def _bucket(ts: int, timeframe: Timeframe) -> int:
    """Return the open time of the ``timeframe`` bucket containing ``ts``."""
    seconds = TIMEFRAME_SECONDS[timeframe]
    return (ts // seconds) * seconds


def _open_bar(bucket: int, price: float) -> Bar:
    """Open a fresh one-tick bar at ``bucket``."""
    return Bar(time=bucket, open=price, high=price, low=price, close=price, volume=1)


def _update_bar(bar: Bar, price: float) -> Bar:
    """Fold one more tick into ``bar`` without touching its open time or open price."""
    return Bar(
        time=bar.time,
        open=bar.open,
        high=max(bar.high, price),
        low=min(bar.low, price),
        close=price,
        volume=bar.volume + 1,
    )


class BarAggregator:
    """Aggregate ticks into M1 bars and derive M5/M15/H1 from completed M1 bars.

    State is independent per symbol and bounded to one forming bar plus the last
    completed bar per timeframe. The class is not thread-safe; callers serialise
    access.
    """

    def __init__(self) -> None:
        self._forming: dict[str, dict[Timeframe, Bar]] = {}
        self._last_completed: dict[str, dict[Timeframe, Bar]] = {}
        self._discarded_ticks = 0

    def add_tick(self, tick: TickData) -> list[CompletedBar]:
        """Fold ``tick`` into the symbol's forming bars and return any closures.

        The first tick for a symbol opens a forming bar for every timeframe and
        returns an empty list. A tick in the current bucket of a timeframe
        updates its high/low/close and volume; a tick in a newer bucket closes
        that forming bar and opens the new one. Buckets nest, so one tick can
        close M1/M5/M15/H1 together - the returned list is ordered
        M1, M5, M15, H1. A tick in an older bucket than M1 is discarded and
        counted; every other timeframe advances with the same tick.
        """
        symbol = tick.symbol
        ts = tick.epoch_ms // 1000
        price = tick.bid
        m1_bucket = _bucket(ts, _BASE_TIMEFRAME)
        forming = self._forming.setdefault(symbol, {})
        m1_current = forming.get(_BASE_TIMEFRAME)
        if m1_current is not None and m1_bucket < m1_current.time:
            # Strictly older than the running M1 bucket: nothing may advance.
            self._discarded_ticks += 1
            return []

        completed: list[CompletedBar] = []
        for timeframe in _ALL_TIMEFRAMES:
            bucket = _bucket(ts, timeframe)
            current = forming.get(timeframe)
            if current is None:
                forming[timeframe] = _open_bar(bucket, price)
                continue
            if bucket == current.time:
                forming[timeframe] = _update_bar(current, price)
                continue
            if bucket > current.time:
                completed.append(CompletedBar(symbol, timeframe, current))
                self._last_completed.setdefault(symbol, {})[timeframe] = current
                forming[timeframe] = _open_bar(bucket, price)
        return completed

    def forming(self, symbol: str, timeframe: Timeframe) -> Bar | None:
        """Return the bar currently being built, or None when none is open."""
        return self._forming.get(symbol, {}).get(timeframe)

    def last_completed(self, symbol: str, timeframe: Timeframe) -> Bar | None:
        """Return the most recent completed bar, or None when none is known."""
        return self._last_completed.get(symbol, {}).get(timeframe)

    def seed_completed(self, symbol: str, timeframe: Timeframe, bars: Sequence[Bar]) -> None:
        """Seed the last-completed bar from history.

        ``bars`` may arrive in any order; only the newest (largest ``time``) is
        kept. An empty sequence leaves the existing value untouched.
        """
        store = self._last_completed.setdefault(symbol, {})
        for bar in bars:
            existing = store.get(timeframe)
            if existing is None or bar.time > existing.time:
                store[timeframe] = bar

    def seed_forming(self, symbol: str, timeframe: Timeframe, bar: Bar) -> bool:
        """Install ``bar`` as the forming bar for ``timeframe`` unless it is stale.

        Three cases:

        * No forming bar exists for that symbol/timeframe (the state right after a
          restart) — ``bar`` is installed and True is returned.
        * A forming bar exists whose bucket is strictly newer than ``bar``'s bucket
          — the seed is stale, nothing changes and False is returned.
        * A forming bar exists whose bucket is equal to or older than ``bar``'s
          bucket — ``bar`` replaces/advances it and True is returned.
        """
        current = self._forming.get(symbol, {}).get(timeframe)
        if current is not None and _bucket(bar.time, timeframe) < current.time:
            return False
        self._forming.setdefault(symbol, {})[timeframe] = bar
        return True

    def symbols(self) -> set[str]:
        """Return every symbol the aggregator holds state for."""
        return set(self._forming) | set(self._last_completed)

    @property
    def discarded_ticks(self) -> int:
        """Number of out-of-order or duplicate ticks discarded so far."""
        return self._discarded_ticks


__all__ = ["BarAggregator", "CompletedBar"]
