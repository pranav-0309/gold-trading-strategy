"""Live P&L helpers and shadow-mode cap check."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from mrg.models import Candle, Position, Trade
from mrg.settings import get_setting

INSTRUMENT = "XAU_USD"
GRANULARITY = "H4"


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def compute_daily_pnl(db: Session, *, today: date) -> float:
    """Sum of live trades' realized P&L closed today (UTC date)."""
    today_iso = today.isoformat()
    rows = db.query(Trade).filter(Trade.mode == "live", Trade.closed_at.isnot(None)).all()
    return sum(
        t.pnl for t in rows
        if _parse_iso(t.closed_at).date().isoformat() == today_iso
    )


def compute_week_pnl(db: Session, *, today: date) -> float:
    cutoff = datetime.combine(today, datetime.min.time(), tzinfo=UTC) - timedelta(days=7)
    rows = db.query(Trade).filter(Trade.mode == "live", Trade.closed_at.isnot(None)).all()
    return sum(t.pnl for t in rows if _parse_iso(t.closed_at) >= cutoff)


def compute_month_pnl(db: Session, *, today: date) -> float:
    cutoff = datetime.combine(today, datetime.min.time(), tzinfo=UTC) - timedelta(days=30)
    rows = db.query(Trade).filter(Trade.mode == "live", Trade.closed_at.isnot(None)).all()
    return sum(t.pnl for t in rows if _parse_iso(t.closed_at) >= cutoff)


def compute_trailing_30d_dd(db: Session, *, today: date) -> float:
    """Trailing 30-day max drawdown (positive number = drawdown depth)."""
    cutoff = datetime.combine(today, datetime.min.time(), tzinfo=UTC) - timedelta(days=30)
    rows = (
        db.query(Trade)
        .filter(Trade.mode == "live", Trade.closed_at.isnot(None))
        .order_by(Trade.closed_at.asc())
        .all()
    )
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in rows:
        if _parse_iso(t.closed_at) < cutoff:
            continue
        cum += t.pnl
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
    return max_dd


@dataclass
class ShadowCapResult:
    ok: bool
    reason: Optional[str] = None
    total: float = 0.0
    cap: float = 5.0


def check_shadow_cap(db: Session, *, today: date) -> ShadowCapResult:
    """If shadow_mode is on and today's P&L breaches the cap, return ok=False."""
    if get_setting(db, "shadow_mode", default="false") != "true":
        return ShadowCapResult(ok=True)
    cap = float(get_setting(db, "shadow_daily_loss_cap_usd", default="5.0"))
    today_realized = compute_daily_pnl(db, today=today)
    open_unrealized = _sum_open_unrealized(db)
    total = today_realized + open_unrealized
    if total <= -cap:
        return ShadowCapResult(ok=False, reason="shadow_cap_hit", total=total, cap=cap)
    return ShadowCapResult(ok=True, total=total, cap=cap)


def _sum_open_unrealized(db: Session) -> float:
    """Sum of unrealized P&L for open live positions at the last H4 close."""
    positions = db.query(Position).filter(
        Position.closed_at.is_(None), Position.mode == "live",
    ).all()
    total = 0.0
    for p in positions:
        last = (
            db.query(Candle)
            .filter(Candle.instrument == INSTRUMENT, Candle.granularity == GRANULARITY)
            .order_by(Candle.timestamp.desc())
            .first()
        )
        if last is None:
            continue
        if p.side == "LONG":
            total += (last.close - p.entry_price) * p.remaining_units
        else:
            total += (p.entry_price - last.close) * p.remaining_units
    return total
