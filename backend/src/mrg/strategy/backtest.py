"""Backtest driver - per-candle phased functions + run_* orchestrators.

Per docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md §4.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

import yaml

from mrg.strategy.engine import Side, Signal, SignalType, Trade


@dataclass(frozen=True)
class BacktestConfig:
    mode: Literal["full", "small_account"] = "full"
    start_date: date = field(default_factory=lambda: date(2010, 1, 1))
    end_date: date = field(default_factory=lambda: date(2026, 7, 31))
    initial_capital: float = 100_000.0
    initial_capital_small: float = 1_000.0
    risk_pct: float = 0.01
    max_units_cap: int | None = None
    slippage_dollars: float = 0.50
    commission_dollars: float = 0.0
    train_months: int = 6
    test_months: int = 1
    roll_months: int = 1
    segments: list[tuple[str, date, date]] | None = None
    rolling_oos_enabled: bool = False
    seed: int = 42

    def initial_capital_for_mode(self) -> float:
        return self.initial_capital_small if self.mode == "small_account" else self.initial_capital

    def max_units_cap_for_mode(self) -> int:
        if self.max_units_cap is not None:
            return self.max_units_cap
        return 50 if self.mode == "small_account" else 500

    @classmethod
    def from_yaml(cls, text: str) -> BacktestConfig:
        data = yaml.safe_load(text) or {}
        segs = None
        if "segments" in data and isinstance(data["segments"], list):
            segs = [
                (s["name"], date.fromisoformat(s["start"]), date.fromisoformat(s["end"]))
                for s in data["segments"]
            ]
        walk = data.get("walk_forward", {}) or {}
        return cls(
            mode=data.get("mode", "full"),
            start_date=date.fromisoformat(data["start_date"]),
            end_date=date.fromisoformat(data["end_date"]),
            initial_capital=data.get("initial_capital", 100_000.0),
            initial_capital_small=data.get("initial_capital_small", 1_000.0),
            risk_pct=data.get("risk_pct", 0.01),
            slippage_dollars=data.get("slippage_dollars", 0.50),
            commission_dollars=data.get("commission_dollars", 0.0),
            train_months=walk.get("train_months", 6),
            test_months=walk.get("test_months", 1),
            roll_months=walk.get("roll_months", 1),
            segments=segs,
            rolling_oos_enabled=data.get("rolling_oos_enabled", False),
        )


@dataclass
class PendingFill:
    type: SignalType
    units: int
    fill_price: float
    side: Side
    sequence_in_position: int
    position_n: int


@dataclass
class BacktestResult:
    config: BacktestConfig
    run_id: str
    metrics: dict
    equity_curve: list[tuple[datetime, float]]
    drawdown_curve: list[tuple[datetime, float]]
    trades: list[Trade]
    signals: list[Signal]
    monthly_returns: list[tuple[str, float]]
    regime_coverage: dict[str, int]
    by_regime_metrics: dict[str, dict[str, float]]
