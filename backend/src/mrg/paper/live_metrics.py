"""Live equity curve and metrics for paper trading."""
from __future__ import annotations

from typing import Literal, Optional

from sqlalchemy.orm import Session

from mrg.models import Candle, PaperState, Position, Trade

EquityMode = Literal["paper", "live", "backtest"]


def _trade_filter(mode: EquityMode):
    """Return a SQLAlchemy filter clause matching the requested equity mode."""
    if mode == "backtest":
        return Trade.run_id.isnot(None)
    return Trade.mode == mode


def _position_filter(mode: EquityMode):
    """Return a SQLAlchemy filter clause matching positions for the requested mode."""
    if mode == "backtest":
        return Position.run_id.isnot(None)
    return Position.mode == mode


def compute_equity_curve(
    db: Session,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    mode: EquityMode = "paper",
) -> list[tuple[str, float]]:
    """Walk candles from start_date to end_date, computing equity at each step."""
    state = db.query(PaperState).filter_by(id=1).first()
    if state is None:
        return []

    q = db.query(Candle).filter(
        Candle.instrument == "XAU_USD", Candle.granularity == "H4",
    )
    if start_date:
        q = q.filter(Candle.timestamp >= start_date)
    if end_date:
        q = q.filter(Candle.timestamp <= end_date)
    candles = q.order_by(Candle.timestamp.asc()).all()

    pos_filter = _position_filter(mode)
    curve: list[tuple[str, float]] = []
    for candle in candles:
        position = db.query(Position).filter(
            pos_filter,
            Position.opened_at <= candle.timestamp,
            (Position.closed_at.is_(None)) | (Position.closed_at >= candle.timestamp),
        ).first()
        if position is not None:
            unrealized = (candle.close - position.entry_price) * position.remaining_units
            equity = state.cash_balance + unrealized
        else:
            equity = state.cash_balance
        curve.append((candle.timestamp, equity))
    return curve


def compute_live_metrics(db: Session, mode: EquityMode = "paper") -> dict[str, float]:
    """Compute PF, win rate, etc. for trades matching the requested equity mode."""
    trades = db.query(Trade).filter(_trade_filter(mode)).all()
    if not trades:
        return {
            "profit_factor": 0.0, "win_rate": 0.0, "num_trades": 0,
            "max_drawdown_pct": 0.0, "sharpe_annualized": 0.0,
            "expectancy_r": 0.0, "avg_win_loss_ratio": 0.0,
        }

    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [t.pnl for t in trades if t.pnl <= 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses)) if losses else 0.0
    pf = gross_profit / gross_loss if gross_loss > 0 else float(gross_profit)
    win_rate = len(wins) / len(trades)
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    avg_wl_ratio = abs(avg_win / avg_loss) if avg_loss != 0 else (float(avg_win) if avg_win > 0 else 0.0)

    r_multiples = [t.r_multiple for t in trades if t.r_multiple is not None]
    expectancy = sum(r_multiples) / len(r_multiples) if r_multiples else 0.0

    return {
        "profit_factor": pf,
        "win_rate": win_rate,
        "num_trades": len(trades),
        "expectancy_r": expectancy,
        "avg_win_loss_ratio": avg_wl_ratio,
        "max_drawdown_pct": 0.0,
        "sharpe_annualized": 0.0,
    }
