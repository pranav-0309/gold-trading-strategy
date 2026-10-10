"""Tests for the pure backtest cost model and stats (Phase 3, step 7).

Both ``app.backtest.costs`` and ``app.backtest.stats`` are pure: no
backtrader / MT5 / Mongo imports. These tests use synthetic series only.
"""

import math

from app.backtest.costs import (
    DEFAULT_SLIPPAGE_USD,
    DEFAULT_SPREAD_USD,
    CostConfig,
    entry_fill_price,
    exit_fill_price,
    round_trip_price_cost,
    round_trip_usd_cost,
)
from app.backtest.stats import (
    BACKTEST_MAX_POINTS,
    classify_trade,
    compute_stats,
    downsample_curve,
    max_drawdown_pct,
    sharpe_ratio,
    sortino_ratio,
)

# ---------------------------------------------------------------------------
# costs.py
# ---------------------------------------------------------------------------


def test_cost_defaults_are_documented_measured_values() -> None:
    # P0.4: spread is MEASURED (0.275 median of live ticks); slippage stays a
    # documented conservative ESTIMATE (0.10) until live-fill measurement.
    assert DEFAULT_SPREAD_USD == 0.275
    assert DEFAULT_SLIPPAGE_USD == 0.10
    assert CostConfig().spread_usd == DEFAULT_SPREAD_USD
    assert CostConfig().slippage_usd_per_side == DEFAULT_SLIPPAGE_USD
    assert CostConfig().commission_usd_per_side == 0.0


def test_round_trip_price_cost_is_spread_plus_both_sides() -> None:
    assert round_trip_price_cost(CostConfig()) == DEFAULT_SPREAD_USD + 2 * DEFAULT_SLIPPAGE_USD


def test_per_run_overrides_are_used() -> None:
    cfg = CostConfig(spread_usd=0.50, slippage_usd_per_side=0.20)
    assert round_trip_price_cost(cfg) == 0.50 + 2 * 0.20
    assert entry_fill_price(2000.0, "long", cfg) == 2000.0 + 0.25 + 0.20
    assert exit_fill_price(2000.0, "long", cfg) == 2000.0 - 0.25 - 0.20


def test_long_entry_pays_ask_and_exit_gets_bid() -> None:
    cfg = CostConfig()
    mid = 2500.0
    per_side = DEFAULT_SPREAD_USD / 2 + DEFAULT_SLIPPAGE_USD
    assert entry_fill_price(mid, "long", cfg) == mid + per_side
    assert exit_fill_price(mid, "long", cfg) == mid - per_side


def test_short_entry_gets_bid_and_exit_pays_ask() -> None:
    cfg = CostConfig()
    mid = 2500.0
    per_side = DEFAULT_SPREAD_USD / 2 + DEFAULT_SLIPPAGE_USD
    assert entry_fill_price(mid, "short", cfg) == mid - per_side
    assert exit_fill_price(mid, "short", cfg) == mid + per_side


def test_zero_cost_run_leaves_mid_untouched() -> None:
    cfg = CostConfig(spread_usd=0.0, slippage_usd_per_side=0.0, commission_usd_per_side=0.0)
    assert round_trip_price_cost(cfg) == 0.0
    assert round_trip_usd_cost(1.0, cfg) == 0.0
    assert entry_fill_price(2000.0, "long", cfg) == 2000.0
    assert exit_fill_price(2000.0, "short", cfg) == 2000.0


def test_round_trip_usd_cost_scales_with_size() -> None:
    cfg = CostConfig()
    one_lot = round_trip_usd_cost(1.0, cfg)
    assert one_lot == (DEFAULT_SPREAD_USD + 2 * DEFAULT_SLIPPAGE_USD) * 100.0
    assert round_trip_usd_cost(2.0, cfg) == 2 * one_lot
    with_commission = CostConfig(commission_usd_per_side=5.0)
    assert round_trip_usd_cost(1.0, with_commission) == one_lot + 2 * 5.0


# ---------------------------------------------------------------------------
# stats.py — Sharpe / Sortino on synthetic series
# ---------------------------------------------------------------------------


def test_sharpe_ratio_known_value() -> None:
    returns = [0.01, 0.02, 0.03]
    mean = 0.02
    var = ((0.01 - mean) ** 2 + 0.0 + (0.03 - mean) ** 2) / 3
    expected = (mean / math.sqrt(var)) * math.sqrt(4)
    assert abs(sharpe_ratio(returns, bars_per_year=4) - expected) < 1e-9


def test_sharpe_ratio_is_zero_for_flat_or_empty_series() -> None:
    assert sharpe_ratio([]) == 0.0
    assert sharpe_ratio([0.0, 0.0, 0.0]) == 0.0
    assert sharpe_ratio([0.005, 0.005, 0.005]) == 0.0


def test_sortino_ratio_known_value() -> None:
    returns = [0.02, -0.01, 0.03]
    mean = sum(returns) / 3
    downside = math.sqrt((0.01**2) / 3)
    expected = (mean / downside) * math.sqrt(4)
    assert abs(sortino_ratio(returns, bars_per_year=4) - expected) < 1e-9


def test_sortino_ratio_is_zero_without_downside() -> None:
    assert sortino_ratio([]) == 0.0
    assert sortino_ratio([0.01, 0.02, 0.03]) == 0.0


# ---------------------------------------------------------------------------
# stats.py — drawdown / trade summaries / breakeven handling
# ---------------------------------------------------------------------------


def test_max_drawdown_pct_known_value() -> None:
    curve = [100.0, 120.0, 110.0, 130.0, 90.0, 100.0]
    assert abs(max_drawdown_pct(curve) - 40.0 / 130.0 * 100) < 1e-9


def test_max_drawdown_pct_edge_cases() -> None:
    assert max_drawdown_pct([]) == 0.0
    assert max_drawdown_pct([100.0]) == 0.0
    assert max_drawdown_pct([100.0, 110.0, 120.0]) == 0.0


def test_breakeven_boundary_is_inclusive() -> None:
    assert classify_trade(10.0, 10.0) == "breakeven"
    assert classify_trade(-10.0, 10.0) == "breakeven"
    assert classify_trade(0.0, 10.0) == "breakeven"
    assert classify_trade(10.01, 10.0) == "win"
    assert classify_trade(-10.01, 10.0) == "loss"


def test_zero_cost_threshold_only_flags_exact_zero() -> None:
    assert classify_trade(0.0, 0.0) == "breakeven"
    assert classify_trade(0.01, 0.0) == "win"
    assert classify_trade(-0.01, 0.0) == "loss"


def test_compute_stats_trade_breakdown_and_contract_mapping() -> None:
    pnls = [100.0, -50.0, 5.0, -5.0, 200.0, -100.0]
    equity = [10000.0, 10100.0, 10050.0, 10055.0, 10050.0, 10250.0, 10150.0]
    stats = compute_stats(equity, pnls, breakeven_threshold=10.0)
    assert stats.total_trades == 6
    assert stats.net_pnl == 150.0
    assert abs(stats.win_rate - 2 / 6) < 1e-9
    assert abs(stats.payoff_ratio - 150.0 / 75.0) < 1e-9
    assert abs(stats.profit_factor - 300.0 / 150.0) < 1e-9
    assert stats.max_drawdown_pct >= 0.0

    contract = stats.to_contract_dict()
    assert set(contract) == {
        "sharpe",
        "sortino",
        "maxDrawdownPct",
        "winRate",
        "payoffRatio",
        "totalTrades",
        "netPnl",
        "profitFactor",
    }
    assert contract["totalTrades"] == 6
    assert contract["netPnl"] == 150.0


def test_compute_stats_all_breakeven_is_not_win_or_loss() -> None:
    stats = compute_stats([1000.0, 1001.0, 999.0], [1.0, -1.0, 0.0], breakeven_threshold=5.0)
    assert stats.total_trades == 3
    assert stats.win_rate == 0.0
    assert stats.payoff_ratio == 0.0
    assert stats.profit_factor == 0.0


def test_compute_stats_no_losses_gives_infinite_profit_factor() -> None:
    stats = compute_stats([1000.0, 1100.0, 1200.0], [100.0, 200.0], breakeven_threshold=1.0)
    assert stats.win_rate == 1.0
    assert stats.profit_factor == math.inf
    assert stats.payoff_ratio == math.inf


# ---------------------------------------------------------------------------
# stats.py — downsampling
# ---------------------------------------------------------------------------


def test_backtest_max_points_default() -> None:
    assert BACKTEST_MAX_POINTS == 2000


def test_downsample_caps_long_curves_and_keeps_endpoints() -> None:
    curve = [{"t": i, "equity": float(i)} for i in range(5000)]
    down = downsample_curve(curve)
    assert len(down) == 2000
    assert down[0] == curve[0]
    assert down[-1] == curve[-1]


def test_downsample_leaves_short_curves_untouched() -> None:
    curve = [{"t": i, "equity": float(i)} for i in range(100)]
    assert downsample_curve(curve) == curve
