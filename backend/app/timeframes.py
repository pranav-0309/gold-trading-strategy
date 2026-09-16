"""Timeframe vocabulary shared by the broker, aggregator, database and API layers.

This module deliberately imports nothing from the rest of the application so every
layer can depend on it without creating an import cycle. The values mirror
``frontend/src/api/contract.ts`` (``Timeframe`` and ``TIMEFRAME_SECONDS``); the
contract is the normative source, so any change here must be mirrored there.
"""

from typing import Literal, get_args

Timeframe = Literal["M1", "M5", "M15", "H1", "H4"]

ALL_TIMEFRAMES: tuple[Timeframe, ...] = ("M1", "M5", "M15", "H1", "H4")

CANDLE_TIMEFRAMES: tuple[Timeframe, ...] = ("M5", "M15", "H1", "H4")

TIMEFRAME_SECONDS: dict[Timeframe, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "H1": 3600,
    "H4": 14400,
}


def is_timeframe(value: str) -> bool:
    """Return True when ``value`` is one of the supported timeframes."""
    return value in get_args(Timeframe)


def timeframe_seconds(tf: Timeframe) -> int:
    """Return the number of seconds covered by one bar of ``tf``."""
    return TIMEFRAME_SECONDS[tf]
