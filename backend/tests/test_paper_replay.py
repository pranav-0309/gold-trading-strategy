"""Tests for the on-restart bounded replay."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from mrg import db as db_module
from mrg.models import Base, Candle, PaperState
from mrg.paper import replay


@pytest.fixture
def session():
    Base.metadata.create_all(db_module.engine)
    Session = sessionmaker(bind=db_module.engine)
    s = Session()
    yield s
    s.close()
    Base.metadata.drop_all(db_module.engine)


def _seed_paper_state(session, last_eval_at: str) -> None:
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01", last_eval_at=last_eval_at,
        last_updated_at=last_eval_at,
    ))
    session.commit()


def _seed_candle(session, ts: str) -> None:
    session.add(Candle(
        instrument="XAU_USD", granularity="H4", timestamp=ts,
        open=2400.0, high=2402.0, low=2398.0, close=2401.0, volume=1000,
    ))
    session.commit()


def test_replay_no_missed_candles(session) -> None:
    now = datetime.now(timezone.utc).isoformat()
    _seed_paper_state(session, last_eval_at=now)
    count = replay.replay_missed_candles(session, max_gap_hours=24)
    assert count == 0


def test_replay_one_missed_candle(session) -> None:
    last_eval = datetime.now(timezone.utc) - timedelta(hours=4)
    _seed_paper_state(session, last_eval_at=last_eval.isoformat())
    _seed_candle(session, last_eval.isoformat())
    count = replay.replay_missed_candles(session, max_gap_hours=24)
    assert count == 1


def test_replay_72h_gap_truncates_to_24h(session) -> None:
    now = datetime.now(timezone.utc)
    last_eval = now - timedelta(hours=72)
    _seed_paper_state(session, last_eval_at=last_eval.isoformat())
    timestamps = [
        (now - timedelta(hours=72) + timedelta(hours=4 * i)).isoformat()
        for i in range(18)
    ]
    for ts in timestamps:
        _seed_candle(session, ts)
    count = replay.replay_missed_candles(session, max_gap_hours=24)
    assert count == 6
