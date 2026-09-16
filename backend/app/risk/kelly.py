"""Fractional-Kelly calculator over a rolling window of closed trades.

Plan §5.2 (fixed): last 50 closed trades, minimum 20, 12-month staleness
guard, ``kellyFraction`` (default 0.25) times full Kelly from window
win-rate and payoff ratio, expressed as a risk-pct and capped by
``riskPerTradePct`` by the caller (see :mod:`app.risk.engine`).

Edge cases (pinned): zero losses → fall back to the cap (never infinite);
zero wins → 0; breakeven trades excluded from win-rate/payoff averaging but
counted toward the 20-trade minimum. Negative full Kelly floors at 0.

Pure module: stdlib only. No MT5/Mongo/FastAPI/Backtrader imports.
"""

from __future__ import annotations

from dataclasses import dataclass

DAY_MS = 86_400_000
YEAR_MS = 365 * DAY_MS


@dataclass(frozen=True, slots=True)
class KellyTrade:
    """Minimal closed-trade view the calculator needs."""

    pnl: float
    closed_at_ms: int


def kelly_risk_pct(
    trades: list[KellyTrade] | tuple[KellyTrade, ...],
    *,
    kelly_fraction: float = 0.25,
    risk_cap_pct: float = 1.0,
    now_ms: int | None = None,
    min_trades: int = 20,
    window: int = 50,
    max_age_ms: int = YEAR_MS,
) -> float:
    """Return the fractional-Kelly risk_pct for the window, capped by ``risk_cap_pct``.

    ``trades`` may be in any order; they are sorted by ``closed_at_ms`` and the
    last ``window`` non-stale trades (relative to ``now_ms``, defaulting to the
    latest close) form the window. Fewer than ``min_trades`` → ``risk_cap_pct``.
    """
    if not trades:
        return risk_cap_pct
    ref = now_ms if now_ms is not None else max(t.closed_at_ms for t in trades)
    fresh = sorted(
        (t for t in trades if ref - t.closed_at_ms <= max_age_ms),
        key=lambda t: t.closed_at_ms,
    )[-window:]
    if len(fresh) < min_trades:
        return risk_cap_pct
    wins = [t.pnl for t in fresh if t.pnl > 0.0]
    losses = [-t.pnl for t in fresh if t.pnl < 0.0]
    if not wins:
        return 0.0
    if not losses:
        return risk_cap_pct
    win_rate = len(wins) / (len(wins) + len(losses))
    payoff = (sum(wins) / len(wins)) / (sum(losses) / len(losses))
    full_kelly = win_rate - (1.0 - win_rate) / payoff
    if full_kelly <= 0.0:
        return 0.0
    return min(kelly_fraction * full_kelly * 100.0, risk_cap_pct)


__all__ = ["DAY_MS", "KellyTrade", "YEAR_MS", "kelly_risk_pct"]
