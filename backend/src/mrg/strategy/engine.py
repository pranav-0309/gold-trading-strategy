"""Strategy engine — single source of truth for trading logic.

Phase 0 ships:
- `compute_position_size(equity, atr, regime, mode=...)` — pure function with
  small-account-mode parameters coded but not yet exercised by any caller.
- `evaluate_regime` re-exported from `regime.py` for convenience.

Phase 1+ will add: `evaluate_signal`, `update_position`, position state
machine (FLAT -> LONG -> TRIM1 -> TRIM2 -> TRAILING -> FLAT) and small-account
mode alternative path (FLAT -> LONG -> TP at +1xATR -> FLAT).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from mrg.strategy.indicators import donchian_high
from mrg.strategy.regime import RegimeEvaluation


class Side(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


class SignalType(StrEnum):
    ENTRY = "ENTRY"
    TRIM_1 = "TRIM_1"
    TRIM_2 = "TRIM_2"
    STOP = "STOP"
    TIME_EXIT = "TIME_EXIT"
    REGIME_EXIT = "REGIME_EXIT"


class PositionState(StrEnum):
    FLAT = "FLAT"
    LONG_TRIM_0 = "LONG_TRIM_0"
    LONG_TRIM_1 = "LONG_TRIM_1"
    LONG_TRIM_2 = "LONG_TRIM_2"
    LONG_TRAILING = "LONG_TRAILING"


@dataclass(frozen=True)
class Candle:
    timestamp: datetime  # UTC
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class Event:
    timestamp: datetime  # UTC
    type: str
    name: str


@dataclass
class Position:
    id: str
    side: Side
    original_units: int
    remaining_units: int
    entry_price: float
    entry_time: datetime
    initial_stop: float
    current_stop: float
    trim_count: int
    unrealized_pnl: float
    atr_at_entry: float
    current_atr: float
    trailing_high: float


@dataclass(frozen=True)
class Signal:
    type: SignalType
    side: Side
    timestamp: datetime
    price: float
    units: int | None
    reason: str
    context: dict[str, object]


@dataclass(frozen=True)
class Trade:
    id: str
    position_id: str
    opened_at: datetime
    closed_at: datetime
    side: Side
    units: int
    entry_price: float
    exit_price: float
    pnl: float
    fees: float
    r_multiple: float
    regime_at_entry: str
    regime_at_exit: str
    exit_reason: SignalType


Mode = Literal["full", "small_account"]


@dataclass(frozen=True)
class SizingParams:
    risk_pct: float
    atr_mult_stop: float
    max_open_risk_pct: float
    max_units_cap: int
    take_profit_atr_mult: float | None  # None in full spec; +1 in small-account mode
    per_trade_risk_cap_pct: float  # hard floor for the trade (full=1.5%, small=2%)


FULL_SPEC_PARAMS = SizingParams(
    risk_pct=0.01,
    atr_mult_stop=1.5,
    max_open_risk_pct=0.015,
    max_units_cap=500,
    take_profit_atr_mult=None,
    per_trade_risk_cap_pct=0.015,
)

SMALL_ACCOUNT_PARAMS = SizingParams(
    risk_pct=0.01,
    atr_mult_stop=0.1,  # 0.1x ATR stop in small-account mode (STRATEGY.md §7)
    max_open_risk_pct=0.02,
    max_units_cap=50,  # for ~$4K accounts (STRATEGY.md §7 small-account table)
    take_profit_atr_mult=1.0,  # single TP at +1x ATR
    per_trade_risk_cap_pct=0.02,  # 2% cap relaxed for small accounts
)


def params_for_mode(mode: Mode, equity: float) -> SizingParams:
    """Pick sizing params based on the mode. Auto-switches to small-account
    mode when equity < $4,000, per STRATEGY.md §7."""
    if mode == "small_account" or equity < 4000.0:
        return SMALL_ACCOUNT_PARAMS
    return FULL_SPEC_PARAMS


def compute_position_size(
    account_equity: float,
    atr: float,
    regime: str | None = None,
    mode: Mode = "full",
    risk_pct: float | None = None,
) -> int:
    """Compute position size in OANDA units (1 unit = 1 troy oz).

    Formula: units = risk_dollars / stop_distance, floored at 1, capped at
    max_units_cap. Rejects the trade if the resulting per-trade risk exceeds
    the hard floor (per_trade_risk_cap_pct).

    `risk_pct=None` uses the mode's default. Pass an override
    (e.g. 0.005 for MIXED regime) to halve sizing.
    """
    if atr <= 0 or account_equity <= 0:
        return 0
    if risk_pct is not None and risk_pct <= 0:
        return 0
    p = params_for_mode(mode, account_equity)
    effective_risk_pct = p.risk_pct if risk_pct is None else risk_pct
    risk_dollars = account_equity * effective_risk_pct
    stop_distance = atr * p.atr_mult_stop
    if stop_distance <= 0:
        return 0
    units = risk_dollars / stop_distance
    units = max(int(units), 1)  # OANDA 1-unit minimum
    units = min(units, p.max_units_cap)
    # Hard floor: reject if rounded position would risk more than the cap.
    actual_risk_pct = (units * stop_distance) / account_equity
    if actual_risk_pct > p.per_trade_risk_cap_pct:
        return 0
    return units


def in_event_window(
    candle_ts: datetime, upcoming_events: list[Event], hours_before: int = 24
) -> bool:
    """True if the candle falls within `hours_before` of any event.

    Per STRATEGY.md §10: block entries in the 24h before FOMC / CPI / NFP /
    PCE / ECB. Returns True if any event timestamp is in the half-open
    window (candle_ts, candle_ts + hours_before].
    """
    if not upcoming_events:
        return False
    window_end = candle_ts.timestamp() + hours_before * 3600
    for ev in upcoming_events:
        ev_ts = ev.timestamp.timestamp()
        if candle_ts.timestamp() < ev_ts <= window_end:
            return True
    return False


def evaluate_signal(
    candle: Candle,
    candle_history: list[Candle],
    regime: RegimeEvaluation | None,
    upcoming_events: list[Event],
    mode: Mode = "full",
) -> Signal | None:
    """Entry conditions when no position is open (STRATEGY.md §6).

    Returns a Signal(type=ENTRY) iff all of:
    1. regime is BULL or MIXED (BEAR blocks)
    2. Donchian 50 breakout: candle.close > max(high of previous 50)
    3. Not within 24h of an event

    `units=None` is a placeholder; the driver fills it via
    `compute_position_size` (after MIXED halving).
    """
    if regime is None or regime.state == "BEAR":
        return None
    if in_event_window(candle.timestamp, upcoming_events, hours_before=24):
        return None

    donchian_level = donchian_high(candle_history, period=50, include_current=False)
    if donchian_level is None or candle.close <= donchian_level:
        return None

    context = {
        "regime_state": regime.state,
        "regime_persistent_days": regime.persistent_days,
        "donchian_level": donchian_level,
        "candle_close": candle.close,
        "mode": mode,
    }
    return Signal(
        type=SignalType.ENTRY,
        side=Side.LONG,
        timestamp=candle.timestamp,
        price=candle.close,
        units=None,
        reason="donchian_breakout",
        context=context,
    )
