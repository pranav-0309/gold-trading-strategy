"""On-restart bounded replay (≤24h gap)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy.orm import Session

from mrg.events.bus import EventBus
from mrg.models import Candle, PaperState
from mrg.paper.runner import evaluate_latest_candle

log = structlog.get_logger()


def replay_missed_candles(db: Session, max_gap_hours: int = 24) -> int:
    """Replay missed 4H candles sequentially."""
    state_row = db.query(PaperState).filter_by(id=1).first()
    if state_row is None:
        log.info("replay_skipped_no_paper_state")
        return 0

    last_eval = datetime.fromisoformat(state_row.last_eval_at.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    gap = now - last_eval
    if gap < timedelta(hours=4):
        log.info("replay_skipped_no_gap", gap_seconds=gap.total_seconds())
        return 0

    if gap > timedelta(hours=max_gap_hours):
        log.warning(
            "replay_truncated_gap_too_large",
            gap_hours=gap.total_seconds() / 3600,
            max_gap_hours=max_gap_hours,
        )
        replay_start = now - timedelta(hours=max_gap_hours, seconds=1)
    else:
        replay_start = last_eval

    replay_start_timestamp = replay_start.isoformat()
    candles = (
        db.query(Candle)
        .filter(
            Candle.instrument == "XAU_USD",
            Candle.granularity == "H4",
            Candle.timestamp >= replay_start_timestamp,
        )
        .order_by(Candle.timestamp.asc())
        .all()
    )

    bus = EventBus()
    count = 0
    for candle in candles:
        evaluate_latest_candle(db, bus=bus, forced_candle=candle)
        count += 1
        log.info("eval_signal_replay", candle_ts=candle.timestamp)

    log.info("replay_completed", count=count)
    return count
