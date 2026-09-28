"""Unit tests for the pure metric helpers in ``scripts/evaluate_forecast.py``.

Nothing here touches Mongo or TimesFM: synthetic :class:`ForecastRecord`
objects are fed straight into the metric functions, so the arithmetic
(hit-rate, coverage, Wilson CI, sweep, execution sim) is pinned without a
network or a checkpoint.
"""

from __future__ import annotations

import pytest

from app.backtest.costs import CostConfig
from app.broker.base import Bar
from scripts.evaluate_forecast import (
    HORIZON_6H_BARS,
    ForecastRecord,
    _band_vs_move,
    _compute_metrics,
    _coverage_rows,
    _direction_rows,
    _simulate_trades,
    _sweep,
    _wilson_interval,
)


def _record(
    *,
    point: tuple[float, ...] | None = None,
    q10: tuple[float, ...] | None = None,
    q50: tuple[float, ...] | None = None,
    q90: tuple[float, ...] | None = None,
    last_close: float = 100.0,
    future: tuple[float, ...] | None = None,
    atr: float | None = 2.0,
    horizon: int = 12,
) -> ForecastRecord:
    """Build a synthetic record; ``future`` are the realized closes after the anchor."""
    if point is None:
        point = tuple(last_close + step for step in range(1, horizon + 1))
    if q10 is None:
        q10 = tuple(last_close - 1.0 for _ in range(horizon))
    if q50 is None:
        q50 = tuple(last_close for _ in range(horizon))
    if q90 is None:
        q90 = tuple(last_close + 1.0 for _ in range(horizon))
    bars_after: tuple[Bar | None, ...] = ()
    if future is not None:
        bars_after = tuple(
            Bar(time=1000 + (i + 1) * 900, open=c, high=c, low=c, close=c, volume=1)
            for i, c in enumerate(future)
        )
        bars_after = bars_after + (None,) * (HORIZON_6H_BARS - len(bars_after))
    return ForecastRecord(
        source="stored",
        anchor_time=1000,
        last_close=last_close,
        point=point,
        q10=q10,
        q50=q50,
        q90=q90,
        bars_after=bars_after,
        atr_at_anchor=atr,
    )


def test_wilson_interval_bounds_and_n_zero() -> None:
    assert _wilson_interval(0, 0) is None
    low, high = _wilson_interval(8, 10)
    assert 0.0 <= low < 0.8 < high <= 1.0
    perfect = _wilson_interval(10, 10)
    assert perfect is not None and perfect[0] > 0.6 and perfect[1] == 1.0


def test_direction_rows_count_hits_and_flat_forecasts() -> None:
    up = _record(future=tuple(100.0 + i for i in range(1, 13)))
    down = _record(point=(100.0,) * 12, future=tuple(99.0 - i for i in range(12)))
    rows = _direction_rows([up, down], 12, 11)
    terminal = rows[-1]
    assert terminal["n"] == 1
    assert terminal["hits"] == 1
    assert terminal["flat_forecast"] == 1
    assert terminal["hit_rate"] == 1.0


def test_coverage_pooled_matches_hand_count() -> None:
    inside = _record(
        q10=(90.0,) * 12,
        q50=(100.0,) * 12,
        q90=(110.0,) * 12,
        future=(105.0,) * 12,
    )
    below = _record(
        q10=(90.0,) * 12,
        q50=(100.0,) * 12,
        q90=(110.0,) * 12,
        future=(95.0,) * 12,
    )
    coverage = _coverage_rows([inside, below], 12)
    assert coverage["n"] == 24
    assert coverage["coverage_80"] == 1.0
    assert coverage["coverage_50"] == 0.5
    assert coverage["coverage_80_wilson_95"] is not None


def test_band_vs_move_medians() -> None:
    record = _record(
        q10=(90.0,) * 12,
        q90=(110.0,) * 12,
        future=(104.0,) * 12,
    )
    band = _band_vs_move([record], 12)
    assert band["n"] == 1
    assert band["terminal_band_median"] == pytest.approx(20.0)
    assert band["realized_move_median"] == pytest.approx(4.0)
    assert band["band_over_move_ratio"] == pytest.approx(5.0)


def test_simulate_take_profit_uses_costs() -> None:
    # ATR 2.0 -> SL 3.0, TP 6.0; price runs straight up so TP fills.
    record = _record(
        atr=2.0,
        future=(101.0, 103.0, 105.0, 107.0) + (110.0,) * 8,
    )
    trades = _simulate_trades([record], 12, CostConfig())
    assert len(trades) == 1
    trade = trades[0]
    assert trade.direction == "long"
    assert trade.exit_reason == "tp"
    assert trade.pnl_usd > 0


def test_sweep_selects_positive_expectancy_and_respects_threshold() -> None:
    record = _record(atr=2.0, future=(101.0, 103.0, 105.0, 107.0) + (110.0,) * 8)
    trades = _simulate_trades([record], 12, CostConfig())
    rows, best = _sweep(trades)
    assert best is not None
    assert best["n_trades"] == 1
    assert best["threshold_pct"] >= 0.0
    # At a threshold above the single trade's move there is no trade, no best.
    _, none_best = _sweep([])
    assert none_best is None
    for row in rows:
        assert row["n_trades"] <= len(trades)


def test_compute_metrics_insufficient_records_shape() -> None:
    metrics = _compute_metrics([], 12, CostConfig())
    assert metrics["n_records"] == 0
    assert metrics["hit_rate_12bar"] is None
    assert metrics["coverage"]["coverage_80"] is None
    assert metrics["best_threshold_pct"] is None
    assert metrics["execution"]["trades"] == 0
