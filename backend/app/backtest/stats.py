"""Pure backtest statistics (no IO).

Conventions (per ``docs/plans/phase-3-risk-backtest.md`` §9):

* Sharpe/Sortino are annualised on the M15 bar clock with a 0% risk-free rate.
  ``M15_BARS_PER_YEAR`` assumes 252 24-hour trading days (24/5 market
  approximation: 96 M15 bars/day * 252). Standard deviation is the population
  (``N``) variant over the bars supplied; Sortino's downside deviation is
  ``sqrt(mean(min(0, r)^2))`` over all bars.
* Max drawdown is measured from the simulated equity peak, in percent.
* Win-rate/payoff/profit-factor come from closed-trade USD PnLs. A trade whose
  PnL is within ±``breakeven_threshold`` (one round-trip spread-cost in USD,
  from :mod:`app.backtest.costs`) is counted as breakeven — never forced into
  win/loss. Win-rate divides by *all* closed trades (breakeven included);
  payoff averages and profit-factor totals exclude breakeven trades.
* Empty or degenerate inputs yield 0.0 (never NaN); all-wins yields an
  infinite profit-factor/payoff.
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from app.backtest.validation import oos_distribution, per_window_table

#: M15 bars per year for annualisation: 96 bars/day * 252 trading days.
M15_BARS_PER_YEAR = 24192
#: Default cap for equity/drawdown curves served to the UI (mirrors the
#: planned ``BACKTEST_MAX_POINTS`` setting; kept here so this module stays pure).
BACKTEST_MAX_POINTS = 2000

TradeOutcome = Literal["win", "loss", "breakeven"]


@dataclass(frozen=True)
class BacktestStats:
    """Run statistics. Field names map onto the frontend ``BacktestStats``
    contract via :meth:`to_contract_dict` (camelCase keys)."""

    sharpe: float
    sortino: float
    max_drawdown_pct: float
    win_rate: float
    payoff_ratio: float
    total_trades: int
    net_pnl: float
    profit_factor: float

    def to_contract_dict(self) -> dict[str, float | int]:
        """Return the ``BacktestStats`` contract shape (camelCase keys)."""
        return {
            "sharpe": self.sharpe,
            "sortino": self.sortino,
            "maxDrawdownPct": self.max_drawdown_pct,
            "winRate": self.win_rate,
            "payoffRatio": self.payoff_ratio,
            "totalTrades": self.total_trades,
            "netPnl": self.net_pnl,
            "profitFactor": self.profit_factor,
        }


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def sharpe_ratio(
    bar_returns: Sequence[float], bars_per_year: int = M15_BARS_PER_YEAR
) -> float:
    """Annualised Sharpe ratio at a 0% risk-free rate (population std)."""
    if len(bar_returns) < 2:
        return 0.0
    mean = _mean(bar_returns)
    variance = sum((r - mean) ** 2 for r in bar_returns) / len(bar_returns)
    if variance <= 0:
        return 0.0
    return mean / math.sqrt(variance) * math.sqrt(bars_per_year)


def sortino_ratio(
    bar_returns: Sequence[float], bars_per_year: int = M15_BARS_PER_YEAR
) -> float:
    """Annualised Sortino ratio at a 0% target (downside deviation over all bars)."""
    if len(bar_returns) < 2:
        return 0.0
    mean = _mean(bar_returns)
    downside = math.sqrt(sum(min(0.0, r) ** 2 for r in bar_returns) / len(bar_returns))
    if downside <= 0:
        return 0.0
    return mean / downside * math.sqrt(bars_per_year)


def max_drawdown_pct(equity_curve: Sequence[float]) -> float:
    """Max peak-to-trough drawdown as a percent of the peak (0 when rising)."""
    peak = 0.0
    worst = 0.0
    for equity in equity_curve:
        if equity > peak:
            peak = equity
        if peak > 0:
            worst = min(worst, (equity - peak) / peak)
    return abs(worst) * 100


def classify_trade(pnl_usd: float, breakeven_threshold: float) -> TradeOutcome:
    """Classify one closed trade; ``|pnl| <= threshold`` is breakeven (inclusive)."""
    if abs(pnl_usd) <= breakeven_threshold:
        return "breakeven"
    return "win" if pnl_usd > 0 else "loss"


def _equity_bar_returns(equity_curve: Sequence[float]) -> list[float]:
    """Per-bar simple returns from an equity series (skips zero bases)."""
    returns: list[float] = []
    for previous, current in zip(equity_curve, equity_curve[1:], strict=False):
        if previous != 0:
            returns.append((current - previous) / abs(previous))
    return returns


def compute_stats(
    equity_curve: Sequence[float],
    trade_pnls: Sequence[float],
    breakeven_threshold: float,
    bars_per_year: int = M15_BARS_PER_YEAR,
    breakeven_thresholds: Sequence[float] | None = None,
) -> BacktestStats:
    """Build the full stats record from an equity series and closed-trade PnLs.

    ``breakeven_thresholds`` optionally gives one threshold per trade (e.g.
    each trade's own round-trip cost) so every trade lands in the same bucket
    as its individually classified outcome label; when omitted every trade
    uses the scalar ``breakeven_threshold``. Still pure: no IO, no state.
    """
    if breakeven_threshold < 0:
        raise ValueError("breakeven_threshold must be non-negative")
    if breakeven_thresholds is not None:
        if len(breakeven_thresholds) != len(trade_pnls):
            raise ValueError("breakeven_thresholds must match trade_pnls one-for-one")
        if any(t < 0 for t in breakeven_thresholds):
            raise ValueError("breakeven_thresholds must be non-negative")
        outcomes = [
            classify_trade(pnl, threshold)
            for pnl, threshold in zip(trade_pnls, breakeven_thresholds, strict=True)
        ]
    else:
        outcomes = [classify_trade(pnl, breakeven_threshold) for pnl in trade_pnls]
    bar_returns = _equity_bar_returns(equity_curve)
    wins = [p for p, o in zip(trade_pnls, outcomes, strict=True) if o == "win"]
    losses = [p for p, o in zip(trade_pnls, outcomes, strict=True) if o == "loss"]

    total = len(trade_pnls)
    win_rate = len(wins) / total if total else 0.0
    if wins and losses:
        payoff_ratio = (sum(wins) / len(wins)) / (abs(sum(losses)) / len(losses))
    else:
        payoff_ratio = math.inf if wins else 0.0
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else (
        math.inf if gross_profit > 0 else 0.0
    )

    return BacktestStats(
        sharpe=sharpe_ratio(bar_returns, bars_per_year),
        sortino=sortino_ratio(bar_returns, bars_per_year),
        max_drawdown_pct=max_drawdown_pct(equity_curve),
        win_rate=win_rate,
        payoff_ratio=payoff_ratio,
        total_trades=total,
        net_pnl=sum(trade_pnls),
        profit_factor=profit_factor,
    )


def oos_distribution_summary(paths: Sequence[Sequence[float]]) -> dict[str, object]:
    """OOS equity-path summary, delegating to :func:`validation.oos_distribution`.

    Thin re-export so the runner/report layer builds the OOS report without
    duplicating the drawdown/percentile math; empty input is safe.
    """
    if len(paths) == 0:
        return oos_distribution(np.empty((0, 1)))
    return oos_distribution(paths)


def backtest_window_table(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Normalise raw window rows, delegating to :func:`validation.per_window_table`."""
    return per_window_table(rows)


def downsample_curve[T](points: Sequence[T], max_points: int = BACKTEST_MAX_POINTS) -> list[T]:
    """Downsample a curve to at most ``max_points`` entries (even stride).

    Short curves are returned unchanged (as a list copy); long curves keep the
    first and last points so the rendered range never shifts.
    """
    if max_points < 2:
        raise ValueError("max_points must be at least 2")
    n = len(points)
    if n <= max_points:
        return list(points)
    step = (n - 1) / (max_points - 1)
    return [points[round(i * step)] for i in range(max_points)]


__all__ = [
    "BACKTEST_MAX_POINTS",
    "M15_BARS_PER_YEAR",
    "BacktestStats",
    "TradeOutcome",
    "backtest_window_table",
    "classify_trade",
    "compute_stats",
    "downsample_curve",
    "oos_distribution_summary",
    "max_drawdown_pct",
    "sharpe_ratio",
    "sortino_ratio",
]
