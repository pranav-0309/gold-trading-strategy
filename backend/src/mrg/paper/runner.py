"""Per-candle paper-trading runner.

The runner is invoked by the APScheduler `eval_signal` job. It:
  1. Hydrates state from DB
  2. Processes pending fills at this candle's open
  3. Evaluates the strategy engine (entry signal or position update)
  4. Persists results in a single transaction
  5. Publishes events on the bus

The function is idempotent given the same DB state and candle.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from mrg.models import (
    Candle, DailyIndicator, PaperState, PendingFill, Position, RegimeState,
    Trade,
)


@dataclass
class HydratedState:
    position: Position | None
    pending_fills: list[PendingFill]
    cash_balance: float
    last_regime: RegimeState | None
    candle_history: list[Candle]
    indicator_history: list[DailyIndicator]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hydrate_state(db: Session) -> HydratedState:
    """Read the current state from the DB. Creates paper_state if missing."""
    open_position = db.query(Position).filter(Position.closed_at.is_(None)).first()
    pending_fills = db.query(PendingFill).filter(PendingFill.fired_at.is_(None)).all()

    state = db.query(PaperState).filter_by(id=1).first()
    if state is None:
        from mrg.config import get_settings

        settings = get_settings()
        now = _now_iso()
        state = PaperState(
            id=1, cash_balance=settings.paper_initial_capital,
            initial_capital=settings.paper_initial_capital,
            start_date=datetime.now(timezone.utc).date().isoformat(),
            last_eval_at=now, last_updated_at=now,
        )
        db.add(state)
        db.commit()

    candle_history = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .limit(200)
        .all()
    )
    candle_history.reverse()

    indicator_history = (
        db.query(DailyIndicator).order_by(DailyIndicator.date.desc()).limit(60).all()
    )
    indicator_history.reverse()

    last_regime = (
        db.query(RegimeState).order_by(RegimeState.date.desc()).first()
    )

    return HydratedState(
        position=open_position,
        pending_fills=pending_fills,
        cash_balance=state.cash_balance,
        last_regime=last_regime,
        candle_history=candle_history,
        indicator_history=indicator_history,
    )


def _process_pending_fills(
    db: Session,
    state: HydratedState,
    candle: Candle,
    slippage_dollars: float = 0.50,
) -> tuple[Position | None, list, HydratedState]:
    """Apply pending fills scheduled at this candle's open."""
    state.pending_fills = [
        f for f in state.pending_fills if f.schedule_ts == candle.timestamp
    ]
    if not state.pending_fills:
        return state.position, [], state

    now = _now_iso()
    new_trades: list[Trade] = []

    for fill in state.pending_fills:
        if fill.type == "ENTRY":
            entry_price = candle.open + slippage_dollars
            assert state.position is None, "ENTRY fill but position already open"
            new_pos = Position(
                id=str(uuid.uuid4()),
                opened_at=candle.timestamp,
                closed_at=None,
                side=fill.side,
                original_units=fill.units,
                remaining_units=fill.units,
                entry_price=entry_price,
                exit_price=None,
                initial_stop=entry_price - 50.0,
                current_stop=entry_price - 50.0,
                trim_count=0,
                realized_pnl=None,
                regime_at_entry=state.last_regime.state if state.last_regime else "UNKNOWN",
                regime_at_exit=None,
                run_id=None,
            )
            db.add(new_pos)
            state.position = new_pos
            state.cash_balance -= entry_price * fill.units
        elif fill.type in ("TRIM_1", "TRIM_2", "STOP", "TIME_EXIT", "REGIME_EXIT"):
            exit_price = candle.open - slippage_dollars
            assert state.position is not None
            units_to_close = min(fill.units, state.position.remaining_units)
            pnl = (exit_price - state.position.entry_price) * units_to_close
            state.cash_balance += exit_price * units_to_close
            trade = Trade(
                id=str(uuid.uuid4()),
                position_id=state.position.id,
                opened_at=state.position.opened_at,
                closed_at=candle.timestamp,
                side=state.position.side,
                units=units_to_close,
                entry_price=state.position.entry_price,
                exit_price=exit_price,
                pnl=pnl,
                fees=0.0,
                r_multiple=pnl / max(1.0, (state.position.entry_price - state.position.initial_stop) * units_to_close),
                regime_at_entry=state.position.regime_at_entry,
                regime_at_exit=state.last_regime.state if state.last_regime else "UNKNOWN",
                exit_reason=fill.type,
                run_id=None,
            )
            db.add(trade)
            new_trades.append(trade)
            state.position.remaining_units -= units_to_close
            if fill.type in ("STOP", "TIME_EXIT", "REGIME_EXIT") or state.position.remaining_units == 0:
                state.position.closed_at = candle.timestamp
                state.position.exit_price = exit_price
                state.position.regime_at_exit = state.last_regime.state if state.last_regime else "UNKNOWN"
                state.position = None
        fill.fired_at = now

    db.commit()
    return state.position, new_trades, state
