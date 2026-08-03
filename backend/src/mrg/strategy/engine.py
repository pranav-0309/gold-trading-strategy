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
from typing import Literal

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
) -> int:
    """Compute position size in OANDA units (1 unit = 1 troy oz).

    Formula: units = risk_dollars / stop_distance, floored at 1, capped at
    max_units_cap. Rejects the trade if the resulting per-trade risk exceeds
    the hard floor (per_trade_risk_cap_pct).
    """
    if atr <= 0 or account_equity <= 0:
        return 0
    p = params_for_mode(mode, account_equity)
    risk_dollars = account_equity * p.risk_pct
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
