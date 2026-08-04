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

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from mrg.models import (
    Candle, DailyIndicator, PaperState, PendingFill, Position, RegimeState,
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
