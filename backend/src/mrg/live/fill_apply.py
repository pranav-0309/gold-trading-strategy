"""Apply a FILLED live_order to positions/trades."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from mrg.models import LiveOrder, Position, RegimeState, Trade


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _current_regime(db: Session) -> str:
    row = db.query(RegimeState).order_by(RegimeState.date.desc()).first()
    return row.state if row else "UNKNOWN"


def apply_filled_order(db: Session, lo: LiveOrder) -> None:
    if lo.status != "FILLED":
        return

    fill_price = lo.actual_fill_price or 0.0
    fill_ts = lo.fill_ts or _now_iso()

    if lo.type == "ENTRY":
        pos = Position(
            id=str(uuid.uuid4()),
            opened_at=fill_ts, closed_at=None,
            side=lo.side,
            original_units=lo.units, remaining_units=lo.units,
            entry_price=fill_price, exit_price=None,
            initial_stop=fill_price - 50.0, current_stop=fill_price - 50.0,
            trim_count=0, realized_pnl=None,
            regime_at_entry=_current_regime(db),
            regime_at_exit=None, run_id=None,
            mode="live", oanda_order_id=lo.oanda_trade_id,
        )
        db.add(pos)
        return

    pos = (
        db.query(Position)
        .filter(Position.closed_at.is_(None), Position.mode == "live")
        .first()
    )
    if pos is None:
        return

    units_to_close = min(lo.units, pos.remaining_units)
    if pos.side == "LONG":
        pnl = (fill_price - pos.entry_price) * units_to_close
    else:
        pnl = (pos.entry_price - fill_price) * units_to_close

    trade = Trade(
        id=str(uuid.uuid4()),
        position_id=pos.id,
        opened_at=pos.opened_at, closed_at=fill_ts,
        side=pos.side, units=units_to_close,
        entry_price=pos.entry_price, exit_price=fill_price,
        pnl=pnl, fees=0.0,
        r_multiple=pnl / max(1.0, (pos.entry_price - pos.initial_stop) * units_to_close),
        regime_at_entry=pos.regime_at_entry, regime_at_exit=_current_regime(db),
        exit_reason=lo.type, run_id=None, mode="live",
    )
    db.add(trade)
    pos.remaining_units -= units_to_close

    if lo.type in ("STOP", "TIME_EXIT", "REGIME_EXIT") or pos.remaining_units == 0:
        pos.closed_at = fill_ts
        pos.exit_price = fill_price
        pos.regime_at_exit = _current_regime(db)
