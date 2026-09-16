"""Warm-up seeding of the bar aggregator from broker M1 history.

The M1 series is the single source of truth: higher timeframes are derived by
aggregating it on bucket boundaries, never fetched from the broker separately.
Warm-up is best-effort and never raises; a missing history simply leaves the
aggregator untouched.
"""

import logging
from collections.abc import Sequence

from app.broker.base import Bar, BrokerClient
from app.market.aggregator import BarAggregator
from app.timeframes import TIMEFRAME_SECONDS, Timeframe

logger = logging.getLogger(__name__)

_M1: Timeframe = "M1"


def _aggregate(m1_bars: Sequence[Bar], secs: int) -> list[Bar]:
    """Group consecutive M1 bars into ``secs``-second buckets, preserving order.

    Each returned bar spans one bucket: open from the first M1 bar, high/low from
    the extremes, close from the last, volume summed. Buckets with no M1 bar are
    never synthesised.
    """
    groups: list[Bar] = []
    for bar in m1_bars:
        bucket = (bar.time // secs) * secs
        if groups and groups[-1].time == bucket:
            last = groups[-1]
            groups[-1] = Bar(
                time=bucket,
                open=last.open,
                high=max(last.high, bar.high),
                low=min(last.low, bar.low),
                close=bar.close,
                volume=last.volume + bar.volume,
            )
        else:
            groups.append(
                Bar(
                    time=bucket,
                    open=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=bar.close,
                    volume=bar.volume,
                )
            )
    return groups


async def warm_up(
    aggregator: BarAggregator,
    client: BrokerClient,
    symbol: str,
    *,
    timeframes: Sequence[Timeframe] = ("M1", "M5", "M15", "H1", "H4"),
    m1_lookback: int = 240,
) -> dict[Timeframe, int]:
    """Seed ``aggregator`` from recent M1 history and return completed-bar counts.

    Fetches ``m1_lookback`` M1 bars, seeds all but the last as completed and the
    last as the forming M1 bar, then derives every other requested timeframe by
    aggregating the same M1 series. The returned mapping holds, per requested
    timeframe, the number of completed bars seeded. An empty history logs a
    warning and returns an empty mapping.
    """
    m1_bars = await client.rates_from_pos("M1", m1_lookback)
    if not m1_bars:
        logger.warning("no M1 history available; skipping warm-up", extra={"symbol": symbol})
        return {}

    aggregator.seed_completed(symbol, _M1, m1_bars[:-1])
    if not aggregator.seed_forming(symbol, _M1, m1_bars[-1]):
        logger.warning(
            "last M1 bar is stale relative to the open bucket; not seeded as forming",
            extra={"symbol": symbol, "timeframe": _M1},
        )

    last_m1 = m1_bars[-1]
    counts: dict[Timeframe, int] = {}
    for timeframe in timeframes:
        if timeframe == _M1:
            counts[_M1] = len(m1_bars) - 1
            continue
        secs = TIMEFRAME_SECONDS[timeframe]
        groups = _aggregate(m1_bars, secs)
        if not groups:
            counts[timeframe] = 0
            continue
        final = groups[-1]
        if final.time + secs > last_m1.time + 60:
            aggregator.seed_completed(symbol, timeframe, groups[:-1])
            if not aggregator.seed_forming(symbol, timeframe, final):
                logger.warning(
                    "final aggregate is stale relative to the open bucket; not seeded as forming",
                    extra={"symbol": symbol, "timeframe": timeframe},
                )
            counts[timeframe] = len(groups) - 1
        else:
            aggregator.seed_completed(symbol, timeframe, groups)
            counts[timeframe] = len(groups)
    return counts


__all__ = ["warm_up"]
