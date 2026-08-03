"""Backtest reports: metrics, regime breakdown, monthly returns, charts.

Per docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md §5.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime


def compute_metrics(
    trades: list, equity_curve: list[tuple[datetime, float]]
) -> dict[str, float]:
    """Compute core backtest metrics (BACKTEST.md §7)."""
    pnls = [t.pnl for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")
    win_rate = (len(wins) / len(trades)) if trades else 0.0

    r_multiples = [t.r_multiple for t in trades]
    expectancy_r = (sum(r_multiples) / len(r_multiples)) if r_multiples else 0.0

    max_dd_pct = 0.0
    peak = -math.inf
    for _, eq in equity_curve:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (eq - peak) / peak
            if dd < max_dd_pct:
                max_dd_pct = dd

    daily_returns = _daily_returns(equity_curve)
    if len(daily_returns) > 1:
        mean_r = sum(daily_returns) / len(daily_returns)
        std_r = _stdev(daily_returns)
        sharpe = (mean_r / std_r * math.sqrt(252)) if std_r > 0 else 0.0
    else:
        sharpe = 0.0

    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (abs(sum(losses)) / len(losses)) if losses else 0.0
    avg_win_loss = (avg_win / avg_loss) if avg_loss > 0 else 0.0

    return {
        "profit_factor": float(profit_factor),
        "win_rate": float(win_rate),
        "max_drawdown_pct": float(abs(max_dd_pct)),
        "expectancy_r": float(expectancy_r),
        "sharpe_annualized": float(sharpe),
        "num_trades": len(trades),
        "avg_win_loss_ratio": float(avg_win_loss),
        "time_in_market_pct": 0.0,
        "avg_holding_candles": 0.0,
        "recovery_time_from_max_dd_days": _recovery_time_from_max_dd(equity_curve),
        "pct_months_positive": _pct_months_positive(equity_curve),
        "best_month_pct": _best_worst_month(equity_curve)[0],
        "worst_month_pct": _best_worst_month(equity_curve)[1],
    }


def _recovery_time_from_max_dd(equity_curve: list[tuple[datetime, float]]) -> float:
    """Days from the max-drawdown trough to the first candle that exceeds
    the prior peak again. Returns 0.0 if not recovered by end of series.
    """
    if not equity_curve:
        return 0.0
    peak = -math.inf
    max_dd = 0.0
    trough_idx = 0
    pre_trough_peak = equity_curve[0][1]
    for i, (_, eq) in enumerate(equity_curve):
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (eq - peak) / peak
            if dd < max_dd:
                max_dd = dd
                trough_idx = i
                pre_trough_peak = peak
    if max_dd == 0.0:
        return 0.0
    target_peak = pre_trough_peak
    for j in range(trough_idx + 1, len(equity_curve)):
        if equity_curve[j][1] >= target_peak:
            dt = (equity_curve[j][0] - equity_curve[trough_idx][0]).total_seconds() / 86400.0
            return dt
    return 0.0


def _pct_months_positive(equity_curve: list[tuple[datetime, float]]) -> float:
    returns = monthly_returns(equity_curve)
    if len(returns) <= 1:
        return 0.0
    pos = sum(1 for _, r in returns[1:] if r > 0)
    return pos / len(returns[1:])


def _best_worst_month(equity_curve: list[tuple[datetime, float]]) -> tuple[float, float]:
    returns = monthly_returns(equity_curve)
    if len(returns) <= 1:
        return 0.0, 0.0
    vals = [r for _, r in returns[1:]]
    return (max(vals), min(vals))


def by_regime_breakdown(trades: list) -> dict[str, dict[str, float]]:
    """Group trades by `regime_at_entry`; compute PF + win rate per group."""
    groups: dict[str, list] = defaultdict(list)
    for t in trades:
        groups[t.regime_at_entry].append(t)
    result: dict[str, dict[str, float]] = {}
    for state in ("BULL", "BEAR", "MIXED"):
        bucket = groups.get(state, [])
        if not bucket:
            result[state] = {"profit_factor": 0.0, "win_rate": 0.0, "num_trades": 0}
            continue
        wins = sum(t.pnl for t in bucket if t.pnl > 0)
        losses = abs(sum(t.pnl for t in bucket if t.pnl < 0))
        pf = (wins / losses) if losses > 0 else float("inf")
        wr = sum(1 for t in bucket if t.pnl > 0) / len(bucket)
        result[state] = {
            "profit_factor": float(pf),
            "win_rate": float(wr),
            "num_trades": len(bucket),
        }
    return result


def monthly_returns(equity_curve: list[tuple[datetime, float]]) -> list[tuple[str, float]]:
    """Resample equity curve to month-end snapshots; compute pct return per month."""
    if not equity_curve:
        return []
    monthly: dict[str, float] = {}
    for ts, eq in equity_curve:
        key = f"{ts.year:04d}-{ts.month:02d}"
        monthly[key] = eq
    sorted_keys = sorted(monthly.keys())
    out: list[tuple[str, float]] = []
    prev = None
    for k in sorted_keys:
        eq = monthly[k]
        if prev is None or prev == 0:
            out.append((k, 0.0))
        else:
            out.append((k, (eq - prev) / prev))
        prev = eq
    return out


def _daily_returns(equity_curve: list[tuple[datetime, float]]) -> list[float]:
    by_day: dict[str, float] = {}
    for ts, eq in equity_curve:
        by_day[ts.date().isoformat()] = eq
    sorted_days = sorted(by_day.keys())
    out: list[float] = []
    prev = None
    for d in sorted_days:
        eq = by_day[d]
        if prev is not None and prev > 0:
            out.append((eq - prev) / prev)
        prev = eq
    return out


def _stdev(xs: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mean = sum(xs) / n
    var = sum((x - mean) ** 2 for x in xs) / (n - 1)
    return math.sqrt(var)
