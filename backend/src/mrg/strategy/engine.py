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

import dataclasses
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


TIME_STOP_CANDLES = 80


def update_position(
    position: Position,
    candle: Candle,
    regime: RegimeEvaluation | None,
    mode: Mode = "full",
    atr_current: float | None = None,
) -> tuple[Position, Signal | None]:
    """Per-candle position state machine (STRATEGY.md §6/§8/§11).

    Full mode: trim 1 at +1× ATR, trim 2 at +2× ATR, trailing ⅓ with 2× ATR
    chandelier, stop on close-triggered basis, time stop at 80 candles,
    regime exit on BEAR flip.

    Small-account mode: no trim states, full close at +1× ATR, stop on
    0.1× ATR, time stop at 80 candles.
    """
    params = params_for_mode(mode, 0.0)
    atr_used = atr_current if atr_current is not None else position.atr_at_entry

    candles_since_entry = max(
        0,
        int((candle.timestamp - position.entry_time).total_seconds() // (4 * 3600)),
    )
    age_exceeded = candles_since_entry >= TIME_STOP_CANDLES

    if regime is not None and regime.state == "BEAR" and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.REGIME_EXIT,
            side=position.side,
            timestamp=candle.timestamp,
            price=candle.close,
            units=position.remaining_units,
            reason="regime_bear",
            context={"candles_since_entry": candles_since_entry},
        )
        return _close_position(position), sig

    if mode == "small_account":
        return _update_small_account(position, candle, params, age_exceeded)

    return _update_full_spec(position, candle, atr_used, age_exceeded)


def _update_full_spec(
    position: Position, candle: Candle, atr_current: float, age_exceeded: bool
) -> tuple[Position, Signal | None]:
    entry = position.entry_price
    trim1_level = entry + 1 * position.atr_at_entry
    trim2_level = entry + 2 * position.atr_at_entry

    if candle.close <= position.current_stop and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.STOP, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="stop_close_trigger",
            context={"current_stop": position.current_stop, "candle_low": candle.low},
        )
        return _close_position(position), sig

    if (
        position.trim_count == 0
        and position.remaining_units > 0
        and candle.high >= trim1_level
    ):
        trim_units = position.original_units // 3
        if trim_units <= 0:
            sig = Signal(
                type=SignalType.TRIM_1, side=position.side,
                timestamp=candle.timestamp, price=candle.close,
                units=position.remaining_units,
                reason="trim1_close_all_small_units", context={},
            )
            return _close_position(position), sig
        new_pos = _replace(
            position,
            remaining_units=position.remaining_units - trim_units,
            trim_count=1, current_stop=entry,
        )
        sig = Signal(
            type=SignalType.TRIM_1, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=trim_units, reason="trim_1_at_plus_1_atr",
            context={"trim1_level": trim1_level, "candle_high": candle.high},
        )
        return new_pos, sig

    if (
        position.trim_count == 1
        and position.remaining_units > 0
        and candle.high >= trim2_level
    ):
        trim_units = position.remaining_units // 2
        if trim_units > 0:
            new_pos = _replace(
                position,
                remaining_units=position.remaining_units - trim_units,
                trim_count=2, current_stop=entry + 1 * position.atr_at_entry,
            )
            sig = Signal(
                type=SignalType.TRIM_2, side=position.side,
                timestamp=candle.timestamp, price=candle.close,
                units=trim_units, reason="trim_2_at_plus_2_atr",
                context={"trim2_level": trim2_level},
            )
            return new_pos, sig

    if position.trim_count == 2 and position.remaining_units > 0:
        new_trailing_high = max(position.trailing_high, candle.high)
        new_stop = new_trailing_high - 2 * atr_current
        if new_stop > position.current_stop:
            new_pos = _replace(
                position, current_stop=new_stop,
                trailing_high=new_trailing_high, current_atr=atr_current,
            )
            if candle.close <= new_stop:
                sig = Signal(
                    type=SignalType.STOP, side=position.side,
                    timestamp=candle.timestamp, price=candle.close,
                    units=position.remaining_units,
                    reason="trailing_stop_close_trigger",
                    context={"trailing_high": new_trailing_high, "new_stop": new_stop},
                )
                return _close_position(new_pos), sig
            return new_pos, None

    if age_exceeded and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.TIME_EXIT, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="time_stop_80_candles",
            context={"candles_since_entry": 80},
        )
        return _close_position(position), sig

    return position, None


def _update_small_account(
    position: Position, candle: Candle, params: SizingParams, age_exceeded: bool
) -> tuple[Position, Signal | None]:
    entry = position.entry_price
    assert params.take_profit_atr_mult is not None
    tp_level = entry + params.take_profit_atr_mult * position.atr_at_entry
    if candle.close <= position.current_stop and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.STOP, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="small_account_stop", context={},
        )
        return _close_position(position), sig
    if candle.high >= tp_level and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.TIME_EXIT, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="small_account_tp_1x_atr",
            context={"tp_level": tp_level},
        )
        return _close_position(position), sig
    if age_exceeded and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.TIME_EXIT, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="time_stop_80_candles", context={},
        )
        return _close_position(position), sig
    return position, None


def _close_position(position: Position) -> Position:
    return _replace(position, remaining_units=0)


def _replace(position: Position, **changes) -> Position:
    return dataclasses.replace(position, **changes)
