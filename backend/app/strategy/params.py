"""Versioned strategy knobs beyond ``BacktestParams`` (plan §11).

``StrategyParams`` holds the PRD defaults for the setup detector (EMA
lengths, RSI zones, level lookback, wick fraction, ...) plus the SL/TP
construction knobs (``atr_sl_multiplier``, ``risk_reward``). Every backtest
run persists the exact instance used so results are reproducible; the
``version`` field marks the schema for future live use.

Pure module: stdlib only. No MT5/Mongo/FastAPI/Backtrader imports.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class StrategyParams:
    """Extra detector/sizing knobs with PRD defaults (plan §11)."""

    version: str = "1"
    ema_fast: int = 20
    ema_slow: int = 50
    ema_min_separation_atr: float = 0.05
    rsi_period: int = 14
    rsi_long_min: float = 45.0
    rsi_long_max: float = 70.0
    rsi_short_min: float = 30.0
    rsi_short_max: float = 55.0
    level_lookback: int = 60
    round_step: float = 10.0
    level_touch_atr: float = 0.25
    wick_fraction: float = 0.40
    atr_period: int = 14
    atr_sl_multiplier: float = 1.5
    risk_reward: float = 2.0

    def __post_init__(self) -> None:
        if not self.version:
            raise ValueError("version must not be empty")
        if self.ema_fast < 1:
            raise ValueError(f"ema_fast must be >= 1, got {self.ema_fast}")
        if self.ema_slow <= self.ema_fast:
            raise ValueError(
                f"ema_slow must exceed ema_fast, got {self.ema_slow} <= {self.ema_fast}"
            )
        if self.ema_min_separation_atr < 0.0:
            raise ValueError(
                f"ema_min_separation_atr must be >= 0, got {self.ema_min_separation_atr}"
            )
        if self.rsi_period < 1:
            raise ValueError(f"rsi_period must be >= 1, got {self.rsi_period}")
        for name in ("rsi_long_min", "rsi_long_max", "rsi_short_min", "rsi_short_max"):
            value = getattr(self, name)
            if not 0.0 <= value <= 100.0:
                raise ValueError(f"{name} must be within [0, 100], got {value}")
        if self.rsi_long_min >= self.rsi_long_max:
            raise ValueError(
                f"rsi_long_min must be < rsi_long_max, got {self.rsi_long_min}"
                f" >= {self.rsi_long_max}"
            )
        if self.rsi_short_min >= self.rsi_short_max:
            raise ValueError(
                f"rsi_short_min must be < rsi_short_max, got {self.rsi_short_min}"
                f" >= {self.rsi_short_max}"
            )
        if self.level_lookback < 1:
            raise ValueError(f"level_lookback must be >= 1, got {self.level_lookback}")
        if self.round_step <= 0.0:
            raise ValueError(f"round_step must be > 0, got {self.round_step}")
        if self.level_touch_atr < 0.0:
            raise ValueError(f"level_touch_atr must be >= 0, got {self.level_touch_atr}")
        if not 0.0 < self.wick_fraction <= 1.0:
            raise ValueError(f"wick_fraction must be within (0, 1], got {self.wick_fraction}")
        if self.atr_period < 1:
            raise ValueError(f"atr_period must be >= 1, got {self.atr_period}")
        if self.atr_sl_multiplier <= 0.0:
            raise ValueError(f"atr_sl_multiplier must be > 0, got {self.atr_sl_multiplier}")
        if self.risk_reward <= 0.0:
            raise ValueError(f"risk_reward must be > 0, got {self.risk_reward}")


__all__ = ["StrategyParams"]
