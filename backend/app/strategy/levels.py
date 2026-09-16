"""H1 level detection: fractal-2 swing highs/lows + round-number levels.

A swing high at index ``i`` (fractal-``k``, default 2) requires
``high[i]`` strictly greater than the ``k`` highs on each side; swing lows
mirror with ``low[i]`` strictly lower. Scans use the last ``lookback``
(default 60) H1 bars. Round-number levels are every ``round_step`` USD
(default 10 for gold) spanning ``[min(low), max(high)]`` of the window.

``is_near_level`` reports a touch when ``|price - level| <= touch_atr * atr``
(boundary inclusive, default ``touch_atr=0.25``).

Pure module: no IO.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from app.broker.base import Bar

DEFAULT_LOOKBACK = 60
DEFAULT_ROUND_STEP = 10.0
DEFAULT_TOUCH_ATR = 0.25
_EPS = 1e-9


def find_swing_highs(bars: Sequence[Bar], k: int = 2) -> list[float]:
    """Swing-high prices with fractal-``k`` (strictly highest of neighbours)."""
    if k < 1:
        raise ValueError(f"k must be >= 1, got {k}")
    out: list[float] = []
    n = len(bars)
    if n < 2 * k + 1:
        return out
    for i in range(k, n - k):
        hi = bars[i].high
        if all(hi > bars[j].high for j in range(i - k, i + k + 1) if j != i):
            out.append(hi)
    return out


def find_swing_lows(bars: Sequence[Bar], k: int = 2) -> list[float]:
    """Swing-low prices with fractal-``k`` (strictly lowest of neighbours)."""
    if k < 1:
        raise ValueError(f"k must be >= 1, got {k}")
    out: list[float] = []
    n = len(bars)
    if n < 2 * k + 1:
        return out
    for i in range(k, n - k):
        lo = bars[i].low
        if all(lo < bars[j].low for j in range(i - k, i + k + 1) if j != i):
            out.append(lo)
    return out


def _round_numbers(lo: float, hi: float, step: float) -> list[float]:
    start = math.ceil(lo / step)
    end = math.floor(hi / step)
    return [float(i * step) for i in range(start, end + 1)]


def find_levels(
    bars: Sequence[Bar],
    lookback: int = DEFAULT_LOOKBACK,
    round_step: float = DEFAULT_ROUND_STEP,
) -> list[float]:
    """Combined swing + round-number levels over the last ``lookback`` bars."""
    if lookback < 1:
        raise ValueError(f"lookback must be >= 1, got {lookback}")
    if round_step <= 0.0:
        raise ValueError(f"round_step must be > 0, got {round_step}")
    if len(bars) == 0:
        return []
    window = list(bars[-lookback:])
    combined: set[float] = set(find_swing_highs(window))
    combined.update(find_swing_lows(window))
    lo = min(b.low for b in window)
    hi = max(b.high for b in window)
    combined.update(_round_numbers(lo, hi, round_step))
    return sorted(combined)


def is_near_level(
    price: float,
    levels: Sequence[float],
    atr: float,
    touch_atr: float = DEFAULT_TOUCH_ATR,
) -> bool:
    """True when ``price`` is within ``touch_atr * atr`` of any level (inclusive)."""
    if atr <= 0.0:
        raise ValueError(f"atr must be > 0, got {atr}")
    if touch_atr < 0.0:
        raise ValueError(f"touch_atr must be >= 0, got {touch_atr}")
    if len(levels) == 0:
        return False
    tolerance = touch_atr * atr
    return any(abs(price - lvl) <= tolerance + _EPS for lvl in levels)


__all__ = [
    "DEFAULT_LOOKBACK",
    "DEFAULT_ROUND_STEP",
    "DEFAULT_TOUCH_ATR",
    "find_levels",
    "find_swing_highs",
    "find_swing_lows",
    "is_near_level",
]
