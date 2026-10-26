"""Gap-aware history backfill: fetch only the missing bars before a backtest.

``HistoryBackfillService`` sits between the pure helpers
(``required_fetch_start`` + ``find_missing_intervals``) and the IO layers
(``OhlcRepository`` for the cache, any ``rates_in_range`` broker for MT5):

1. Per timeframe, extend the desired ``[start_s, end_s]`` window backwards to
   cover indicator warm-up via ``required_fetch_start``.
2. Ask the repository which bar open-times are already stored in that window.
3. Compute the missing inclusive-second intervals and fetch *only* those from
   the broker, upserting what comes back (idempotent on re-runs).

The service never imports ``BacktestRunner``: it is a pure coverage utility the
runner (or a seed script) calls before loading bars. A missing broker or a
per-interval broker failure degrades to ``truncated=True`` plus an entry in
``errors`` instead of aborting the remaining timeframes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.backtest.warmup import required_fetch_start
from app.broker.base import Bar
from app.market.history_gaps import find_missing_intervals, find_overlaps
from app.strategy.params import StrategyParams
from app.timeframes import TIMEFRAME_SECONDS, Timeframe

logger = logging.getLogger(__name__)

#: Default timeframes covered when the caller does not narrow the set.
DEFAULT_BACKFILL_TIMEFRAMES: tuple[Timeframe, ...] = ("H4", "H1", "M15")


class OhlcCache(Protocol):
    """Narrow cache surface ``HistoryBackfillService`` needs (subset of ``OhlcRepository``)."""

    async def get_times(
        self, symbol: str, timeframe: Timeframe, start_epoch: int, end_epoch: int
    ) -> list[int]: ...
    async def upsert_bars(
        self, symbol: str, timeframe: Timeframe, bars: Sequence[Bar]
    ) -> int: ...


class RangeBroker(Protocol):
    """Narrow broker surface: range fetch with the symbol passed explicitly."""

    async def rates_in_range(
        self,
        timeframe: Timeframe,
        utc_from_s: int,
        utc_to_s: int,
        symbol: str | None = None,
    ) -> list[Bar]: ...


@dataclass(slots=True)
class BackfillReport:
    """Outcome of one ``ensure_coverage`` call.

    ``per_tf[tf]`` holds ``{"fetched": int, "reused": int,
    "missing_intervals": list[tuple[int, int]]}``. ``fetch_from[tf]`` is the
    warm-up-adjusted window start per timeframe. ``truncated`` is True when any
    timeframe could not be fully covered (no broker, broker error, bar cap, or
    a broker shortfall); ``errors`` carries one human-readable line per cause.
    """

    per_tf: dict[str, dict[str, Any]] = field(default_factory=dict)
    fetch_from: dict[str, int] = field(default_factory=dict)
    truncated: bool = False
    errors: list[str] = field(default_factory=list)


class HistoryBackfillService:
    """Fetch only the missing history intervals for a backtest window.

    ``ohlc_repo`` is the bar cache (``OhlcRepository`` or a test stub);
    ``broker`` supplies ``rates_in_range`` (``Mt5Client``, ``FakeBroker`` with
    the method, or ``None`` for cache-only mode). ``max_bars_per_tf`` caps how
    many bars are upserted per timeframe; the excess is skipped and reported.
    """

    def __init__(
        self,
        ohlc_repo: OhlcCache,
        broker: RangeBroker | None = None,
        max_bars_per_tf: int = 200000,
    ) -> None:
        self._ohlc = ohlc_repo
        self._broker = broker
        self._max_bars_per_tf = max_bars_per_tf

    async def ensure_coverage(
        self,
        symbol: str,
        start_s: int,
        end_s: int,
        strategy_params: StrategyParams | None = None,
        timeframes: Sequence[Timeframe] = DEFAULT_BACKFILL_TIMEFRAMES,
        cancel_check: Callable[[], bool] | None = None,
        on_progress: Callable[[str, int, int], Any] | None = None,
    ) -> BackfillReport:
        """Guarantee cached coverage of ``[fetch_start, end_s]`` per timeframe.

        ``fetch_start`` comes from ``required_fetch_start`` (warm-up aware).
        Only missing intervals hit the broker; everything already stored is
        counted as ``reused``. Broker failures mark the report truncated and
        continue with the next timeframe. ``cancel_check`` aborts promptly by
        raising ``asyncio.CancelledError``.
        """
        report = BackfillReport()
        fetch_map = required_fetch_start(start_s, strategy_params)
        for tf in timeframes:
            fetch_start = fetch_map.get(tf, start_s)
            report.fetch_from[tf] = fetch_start
            existing = await self._ohlc.get_times(symbol, tf, fetch_start, end_s)
            reused = len(existing)
            overlaps = find_overlaps(existing, TIMEFRAME_SECONDS[tf])
            if overlaps:
                logger.warning(
                    "Stored history has overlapping bars (multiple grid anchors)",
                    extra={
                        "symbol": symbol,
                        "timeframe": tf,
                        "count": len(overlaps),
                        "first": overlaps[0],
                    },
                )
            missing = find_missing_intervals(
                existing, fetch_start, end_s, TIMEFRAME_SECONDS[tf]
            )
            entry: dict[str, Any] = {
                "fetched": 0,
                "reused": reused,
                "missing_intervals": list(missing),
            }
            report.per_tf[tf] = entry
            if not missing:
                continue
            if self._broker is None:
                report.truncated = True
                report.errors.append(
                    f"{tf}: no broker available, {len(missing)} interval(s) missing"
                )
                continue
            fetched = 0
            total = len(missing)
            for index, (m_from, m_to) in enumerate(missing):
                if cancel_check is not None and cancel_check():
                    raise asyncio.CancelledError(f"backfill cancelled at {tf} interval {index}")
                remaining = self._max_bars_per_tf - fetched
                if remaining <= 0:
                    report.truncated = True
                    report.errors.append(f"{tf}: max_bars_per_tf={self._max_bars_per_tf} reached")
                    break
                try:
                    bars = await self._broker.rates_in_range(tf, m_from, m_to, symbol)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - broker faults degrade, never abort
                    report.truncated = True
                    report.errors.append(f"{tf} [{m_from},{m_to}]: {exc}")
                    logger.warning("Backfill fetch failed", extra={"tf": tf, "error": str(exc)})
                    await self._report_progress(on_progress, tf, index + 1, total)
                    continue
                if len(bars) > remaining:
                    bars = bars[:remaining]
                    report.truncated = True
                    report.errors.append(
                        f"{tf}: max_bars_per_tf={self._max_bars_per_tf} reached"
                    )
                await self._ohlc.upsert_bars(symbol, tf, bars)
                fetched += len(bars)
                await self._report_progress(on_progress, tf, index + 1, total)
            entry["fetched"] = fetched
        return report

    @staticmethod
    async def _report_progress(
        on_progress: Callable[[str, int, int], Any] | None,
        tf: str,
        done: int,
        total: int,
    ) -> None:
        """Invoke ``on_progress`` sync-or-async, awaiting it when async.

        Awaiting (rather than fire-and-forget ``create_task``) orders progress
        writes before the caller's final write: a late progress callback must
        never overwrite the run's finished provenance (a real race — the
        backfill writes a partial ``{"phase": "backfill"}`` provenance per
        interval and the runner replaces it once after the load).
        """
        if on_progress is None:
            return
        result = on_progress(tf, done, total)
        if isinstance(result, Awaitable):
            await _await_progress(result)


async def _await_progress(awaitable: Awaitable[Any]) -> None:
    """Drain an async ``on_progress`` callback, logging instead of raising."""
    try:
        await awaitable
    except Exception as exc:  # noqa: BLE001 - progress must never fail backfill
        logger.warning("Backfill on_progress failed", extra={"error": str(exc)})


__all__ = [
    "DEFAULT_BACKFILL_TIMEFRAMES",
    "BackfillReport",
    "HistoryBackfillService",
]
