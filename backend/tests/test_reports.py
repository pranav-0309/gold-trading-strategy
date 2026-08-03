"""Tests for metrics, regime breakdown, and monthly returns."""
from __future__ import annotations

from datetime import datetime, timezone

from mrg.strategy.engine import Side, SignalType, Trade
from mrg.strategy.reports import (
    by_regime_breakdown,
    compute_metrics,
    monthly_returns,
)


def _t(
    pnl: float, units: int = 10, r: float = 1.0, regime: str = "BULL", reason=SignalType.TRIM_1
) -> Trade:
    return Trade(
        id=f"t{pnl}", position_id="p1",
        opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        closed_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        side=Side.LONG, units=units, entry_price=100.0, exit_price=100.0 + pnl / units,
        pnl=pnl, fees=0.0, r_multiple=r,
        regime_at_entry=regime, regime_at_exit=regime, exit_reason=reason,
    )


def test_compute_metrics_profit_factor() -> None:
    trades = [_t(60.0, r=1.0), _t(-30.0, r=-1.0), _t(40.0, r=1.0)]
    equity = [(datetime(2026, 1, 1, tzinfo=timezone.utc), 100_000.0 + pnl)
              for pnl in [0.0, 60.0, 30.0, 70.0]]
    m = compute_metrics(trades, equity)
    assert abs(m["profit_factor"] - (100.0 / 30.0)) < 1e-6


def test_compute_metrics_win_rate() -> None:
    trades = [_t(10.0), _t(-5.0), _t(20.0), _t(-3.0)]
    equity = [(datetime(2026, 1, 1, tzinfo=timezone.utc), 100_000.0)]
    m = compute_metrics(trades, equity)
    assert abs(m["win_rate"] - 0.5) < 1e-6


def test_compute_metrics_sharpe_annualized_zero_std() -> None:
    equity = [(datetime(2026, 1, d, tzinfo=timezone.utc), 100_000.0) for d in range(1, 11)]
    m = compute_metrics([], equity)
    assert m["sharpe_annualized"] == 0.0


def test_by_regime_breakdown_groups_correctly() -> None:
    trades = [_t(10.0, regime="BULL"), _t(-5.0, regime="BULL"), _t(20.0, regime="MIXED")]
    breakdown = by_regime_breakdown(trades)
    assert abs(breakdown["BULL"]["profit_factor"] - 10.0 / 5.0) < 1e-6
    assert breakdown["BULL"]["num_trades"] == 2
    assert breakdown["MIXED"]["num_trades"] == 1
    assert "BEAR" in breakdown


def test_monthly_returns_resamples_equity_curve() -> None:
    equity = [
        (datetime(2026, 1, 31, tzinfo=timezone.utc), 100_000.0),
        (datetime(2026, 2, 28, tzinfo=timezone.utc), 105_000.0),
        (datetime(2026, 3, 31, tzinfo=timezone.utc), 110_000.0),
    ]
    returns = monthly_returns(equity)
    assert returns[0] == ("2026-01", 0.0)
    assert abs(returns[1][1] - 0.05) < 1e-6
    assert abs(returns[2][1] - (110_000.0 / 105_000.0 - 1.0)) < 1e-6


def test_recovery_time_zero_for_monotonically_rising_curve() -> None:
    equity = [(datetime(2026, 1, d, tzinfo=timezone.utc), 100_000.0 + d * 100.0)
              for d in range(1, 11)]
    m = compute_metrics([], equity)
    assert m["recovery_time_from_max_dd_days"] == 0.0


def test_max_drawdown_pct_is_positive_magnitude() -> None:
    equity = [(datetime(2026, 1, 1, tzinfo=timezone.utc), 100_000.0),
              (datetime(2026, 1, 2, tzinfo=timezone.utc), 80_000.0)]
    m = compute_metrics([], equity)
    assert m["max_drawdown_pct"] == 0.2
