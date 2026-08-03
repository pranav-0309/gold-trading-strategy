"""Technical indicators used by the strategy engine.

Pure functions. No I/O. Deterministic. Test-friendly.

- SMA(period): simple moving average
- ATR(period, candles): Wilder-smoothed Average True Range on 4H candles
- Wilder smoothing: ATR_t = (period-1)/period * ATR_{t-1} + 1/period * TR_t
- TR (True Range) = max(high - low, |high - close_prev|, |low - close_prev|)
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class OHLCCandle:
    timestamp: object  # opaque; only the order matters
    open: float
    high: float
    low: float
    close: float


def sma(values: Sequence[float], period: int) -> float | None:
    if len(values) < period or period <= 0:
        return None
    return sum(values[-period:]) / period


def true_range(candle: OHLCCandle, prev_close: float | None) -> float:
    if prev_close is None:
        return candle.high - candle.low
    return max(
        candle.high - candle.low,
        abs(candle.high - prev_close),
        abs(candle.low - prev_close),
    )


def atr(candles: Sequence[OHLCCandle], period: int = 14) -> float | None:
    """Wilder-smoothed ATR. Returns None if there aren't enough candles.

    Seeded by simple mean of the first `period` true ranges; subsequent values
    use the Wilder recursion. Matches `STRATEGY.md` §7 definition.
    """
    if len(candles) < period + 1 or period <= 0:
        return None
    trs: list[float] = []
    prev_close: float | None = None
    for c in candles:
        trs.append(true_range(c, prev_close))
        prev_close = c.close
    seed = sum(trs[:period]) / period
    smoothed = seed
    for tr in trs[period:]:
        smoothed = (smoothed * (period - 1) + tr) / period
    return smoothed


def dxy_above_50sma(dxy_series: Sequence[float]) -> bool | None:
    """Returns True if latest DXY > its 50-day SMA. None if insufficient data."""
    sma50 = sma(dxy_series, 50)
    if sma50 is None or not dxy_series:
        return None
    return dxy_series[-1] > sma50


def change_over(series: Sequence[float], lookback: int) -> float | None:
    """Returns series[-1] - series[-(lookback+1)] (i.e. value N periods back).

    `lookback=20` reads 20 days back, returning the 20-period change.
    Returns None if not enough data.
    """
    if len(series) < lookback + 1 or lookback <= 0:
        return None
    return series[-1] - series[-(lookback + 1)]


def date_change_over(series: Sequence[tuple[date, float]], lookback: int) -> float | None:
    if len(series) < lookback + 1:
        return None
    return series[-1][1] - series[-1 - lookback][1]


def donchian_high(
    candles: Sequence[OHLCCandle], period: int, include_current: bool = False
) -> float | None:
    """Return the highest high over the lookback window.

    `include_current=False` (default) excludes the most recent candle so the
    call is safe to use for "current close vs. previous N candles" — no
    look-ahead. Returns None if there aren't enough candles in the window.
    """
    if period <= 0:
        return None
    if include_current:
        window = candles[-period:]
    else:
        window = candles[-period - 1 : -1]
    if len(window) < period:
        return None
    return max(c.high for c in window)
