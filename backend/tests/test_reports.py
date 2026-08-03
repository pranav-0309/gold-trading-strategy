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


def test_render_charts_creates_pngs(tmp_path) -> None:
    from mrg.strategy.reports import render_charts

    equity = [(datetime(2026, 1, d, tzinfo=timezone.utc), 100_000.0 + d * 100.0)
              for d in range(1, 32)]
    drawdown = [(ts, -0.02) for ts, _ in equity]
    monthly = [("2026-01", 0.05), ("2026-02", -0.02)]
    coverage = {"BULL": 20, "BEAR": 5, "MIXED": 5}
    by_regime = {"BULL": {"profit_factor": 1.5, "win_rate": 0.5, "num_trades": 10},
                 "BEAR": {"profit_factor": 0.8, "win_rate": 0.3, "num_trades": 5},
                 "MIXED": {"profit_factor": 1.1, "win_rate": 0.4, "num_trades": 7}}

    out_dir = tmp_path / "charts"
    paths = render_charts(
        out_dir=out_dir, equity_curve=equity, drawdown_curve=drawdown,
        monthly_returns_=monthly, regime_coverage=coverage,
        by_regime_metrics=by_regime, run_id="test_run",
    )
    assert len(paths) == 5
    for p in paths:
        assert p.exists()
        assert p.suffix == ".png"
        assert p.stat().st_size > 0


def test_render_charts_empty_inputs(tmp_path) -> None:
    """All inputs empty → no charts, no exception."""
    from mrg.strategy.reports import render_charts

    paths = render_charts(
        out_dir=tmp_path / "empty", equity_curve=[], drawdown_curve=[],
        monthly_returns_=[], regime_coverage={}, by_regime_metrics={},
        run_id="empty",
    )
    assert paths == []


def test_render_charts_partial_inputs(tmp_path) -> None:
    """Only equity_curve populated → exactly 1 PNG."""
    from mrg.strategy.reports import render_charts

    equity = [(datetime(2026, 1, d, tzinfo=timezone.utc), 100_000.0 + d * 100.0)
              for d in range(1, 11)]
    paths = render_charts(
        out_dir=tmp_path / "partial", equity_curve=equity, drawdown_curve=[],
        monthly_returns_=[], regime_coverage={}, by_regime_metrics={},
        run_id="partial",
    )
    assert len(paths) == 1
    assert paths[0].name == "equity_partial.png"


def test_render_charts_unknown_regime_uses_fallback(tmp_path) -> None:
    """Unknown regime key doesn't crash; uses fallback color."""
    from mrg.strategy.reports import render_charts

    coverage = {"BULL": 5, "WEIRD_STATE": 3}
    paths = render_charts(
        out_dir=tmp_path / "weird", equity_curve=[], drawdown_curve=[],
        monthly_returns_=[], regime_coverage=coverage, by_regime_metrics={},
        run_id="weird",
    )
    assert len(paths) == 1
    assert paths[0].exists()


def test_render_charts_inf_profit_factor(tmp_path) -> None:
    """by_regime_metrics with profit_factor=inf renders without crashing."""
    from mrg.strategy.reports import render_charts

    by_regime = {"BULL": {"profit_factor": float("inf"), "win_rate": 1.0, "num_trades": 5},
                 "BEAR": {"profit_factor": 0.5, "win_rate": 0.3, "num_trades": 3},
                 "MIXED": {"profit_factor": 1.0, "win_rate": 0.4, "num_trades": 4}}
    paths = render_charts(
        out_dir=tmp_path / "inf", equity_curve=[], drawdown_curve=[],
        monthly_returns_=[], regime_coverage={}, by_regime_metrics=by_regime,
        run_id="inf",
    )
    assert len(paths) == 1


def test_to_json_payload_serializes() -> None:
    from mrg.strategy.reports import to_json_payload

    result = {
        "config": {"start_date": "2026-01-01", "end_date": "2026-02-01"},
        "metrics": {"profit_factor": 1.5, "win_rate": 0.45},
        "equity_curve": [["2026-01-01T00:00:00+00:00", 100_000.0]],
        "drawdown_curve": [["2026-01-01T00:00:00+00:00", 0.0]],
        "trades": [],
        "signals": [],
        "monthly_returns": [["2026-01", 0.05]],
        "regime_coverage": {"BULL": 20},
        "by_regime_metrics": {"BULL": {"profit_factor": 1.5, "win_rate": 0.45}},
    }
    payload = to_json_payload(result)
    assert payload["run_id"] == ""
    assert payload["metrics"]["profit_factor"] == 1.5
    assert payload["equity_curve"][0][1] == 100_000.0
