"""Rejection-candle predicates for the M15 confirmation leg.

Bullish rejection: lower wick >= ``wick_fraction`` of the range AND close in
the top half of the range. Bearish mirrors it (upper wick + close in the
bottom half). Zero-range bars (``high <= low``) safely return ``False``.
"""

from __future__ import annotations

DEFAULT_WICK_FRACTION = 0.40


def is_bullish_rejection(
    o: float, h: float, l: float, c: float, wick_fraction: float = DEFAULT_WICK_FRACTION  # noqa: E741
) -> bool:
    """Return True for a bullish rejection candle (lower-wick + top-half close)."""
    rng = h - l
    if rng <= 0.0:
        return False
    lower_wick = min(o, c) - l
    return lower_wick >= wick_fraction * rng and c >= l + rng / 2.0


def is_bearish_rejection(
    o: float, h: float, l: float, c: float, wick_fraction: float = DEFAULT_WICK_FRACTION  # noqa: E741
) -> bool:
    """Return True for a bearish rejection candle (upper-wick + bottom-half close)."""
    rng = h - l
    if rng <= 0.0:
        return False
    upper_wick = h - max(o, c)
    return upper_wick >= wick_fraction * rng and c <= l + rng / 2.0


__all__ = [
    "DEFAULT_WICK_FRACTION",
    "is_bearish_rejection",
    "is_bullish_rejection",
]
