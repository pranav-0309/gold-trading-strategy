"""Tests for the backtest driver (strategy/backtest.py)."""
from __future__ import annotations

from datetime import date

from mrg.strategy.backtest import BacktestConfig


def test_backtest_config_defaults() -> None:
    cfg = BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 6, 1))
    assert cfg.mode == "full"
    assert cfg.initial_capital == 100_000.0
    assert cfg.initial_capital_small == 1_000.0
    assert cfg.risk_pct == 0.01
    assert cfg.slippage_dollars == 0.50
    assert cfg.train_months == 6
    assert cfg.test_months == 1
    assert cfg.roll_months == 1
    assert cfg.rolling_oos_enabled is False
    assert cfg.seed == 42


def test_backtest_config_from_yaml(tmp_path) -> None:
    cfg_path = tmp_path / "backtest.yaml"
    cfg_path.write_text(
        "mode: full\n"
        "start_date: '2026-01-01'\n"
        "end_date: '2026-06-01'\n"
        "initial_capital: 50000\n"
    )
    cfg = BacktestConfig.from_yaml(cfg_path.read_text())
    assert cfg.initial_capital == 50_000
    assert cfg.start_date == date(2026, 1, 1)
