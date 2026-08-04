"""APScheduler job: call evaluate_latest_candle."""
from __future__ import annotations

from mrg.events.bus import EventBus
from mrg.paper.runner import evaluate_latest_candle


def run_eval_signal(*, bus: EventBus | None = None, db_session_factory=None) -> None:
    """Run one evaluation cycle."""
    if db_session_factory is None:
        from mrg.db import SessionLocal
        db_session_factory = SessionLocal

    db = db_session_factory()
    try:
        evaluate_latest_candle(db, bus=bus)
    finally:
        db.close()