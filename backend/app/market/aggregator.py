"""Tick-to-bar aggregation for the market data pipeline.

The aggregator turns a stream of :class:`~app.broker.base.TickData` quotes into
closed OHLC bars. It is pure: no MetaTrader5, no pymongo, no IO, no clock. The
caller owns the tick source and the persistence of emitted bars.

Semantics
---------
* **Price series.** Every bar is built from ``tick.bid``; ``tick.ask`` is ignored.
* **Volume.** Volume is a tick count: each accepted tick adds exactly ``1`` to the
  forming M1 bar, and higher timeframes sum the volumes of their M1 bars.
* **Base and derived timeframes.** M1 is the only bar built directly from ticks.
  M5/M15/H1/H4 are aggregated upward from *completed* M1 bars (open = first M1
  open, high = max, low = min, close = last M1 close, volume = sum). Higher
  timeframes never read ticks.
* **Boundaries.** A bar closes only when a bucket boundary is crossed. Closing M1
  cascades to close every higher timeframe whose boundary was crossed, and the
  returned list is ordered M1, M5, M15, H1, H4.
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
_HIGHER_TIMEFRAMES: tuple[Timeframe, ...] = ("M5", "M15", "H1", "H4")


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
    """Aggregate ticks into M1 bars and derive M5/M15/H1/H4 from completed M1 bars.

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

        The first tick for a symbol opens its forming M1 bar and returns an empty
        list. A tick in the current bucket updates high/low/close and volume. A
        tick in a newer bucket closes the forming M1 bar, cascades the closure to
        any higher timeframe whose boundary was crossed, and opens the new M1
        bucket. A tick in an older bucket is discarded and counted.
        """
        symbol = tick.symbol
        bucket = _bucket(tick.epoch_ms // 1000, _BASE_TIMEFRAME)
        forming = self._forming.setdefault(symbol, {})
        current = forming.get(_BASE_TIMEFRAME)
        if current is None:
            forming[_BASE_TIMEFRAME] = _open_bar(bucket, tick.bid)
            return []
        if bucket < current.time:
            self._discarded_ticks += 1
            return []
        if bucket == current.time:
            forming[_BASE_TIMEFRAME] = _update_bar(current, tick.bid)
            return []
        completed: list[CompletedBar] = [CompletedBar(symbol, _BASE_TIMEFRAME, current)]
        self._last_completed.setdefault(symbol, {})[_BASE_TIMEFRAME] = current
        del forming[_BASE_TIMEFRAME]
        for timeframe in _HIGHER_TIMEFRAMES:
            self._advance_higher(symbol, timeframe, current, completed)
        forming[_BASE_TIMEFRAME] = _open_bar(bucket, tick.bid)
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

    def _advance_higher(
        self,
        symbol: str,
        timeframe: Timeframe,
        m1: Bar,
        completed: list[CompletedBar],
    ) -> None:
        """Fold a completed M1 bar into ``timeframe``, closing it when its bucket ends."""
        seconds = TIMEFRAME_SECONDS[timeframe]
        bucket = _bucket(m1.time, timeframe)
        forming = self._forming[symbol]
        current = forming.get(timeframe)
        if current is not None and current.time + seconds <= bucket:
            completed.append(CompletedBar(symbol, timeframe, current))
            self._last_completed.setdefault(symbol, {})[timeframe] = current
            current = None
        if current is None:
            forming[timeframe] = Bar(
                time=bucket,
                open=m1.open,
                high=m1.high,
                low=m1.low,
                close=m1.close,
                volume=m1.volume,
            )
        else:
            forming[timeframe] = Bar(
                time=current.time,
                open=current.open,
                high=max(current.high, m1.high),
                low=min(current.low, m1.low),
                close=m1.close,
                volume=current.volume + m1.volume,
            )


__all__ = ["BarAggregator", "CompletedBar"]
