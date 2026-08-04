"""Tests for the per-candle paper-trading runner."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from mrg import db as db_module
from mrg.models import (
    Base, Candle, DailyIndicator, PendingFill, PaperState, Position,
    RegimeState, Signal,
)
from mrg.paper import runner


@pytest.fixture
def session():
    Base.metadata.create_all(db_module.engine)
    Session = sessionmaker(bind=db_module.engine)
    s = Session()
    yield s
    s.close()
    Base.metadata.drop_all(db_module.engine)


def _seed_paper_state(session, cash: float = 100_000.0) -> None:
    now = datetime.now(timezone.utc).isoformat()
    session.add(PaperState(
        id=1, cash_balance=cash, initial_capital=cash,
        start_date="2026-08-01", last_eval_at=now, last_updated_at=now,
    ))
    session.commit()


def test_hydrate_state_returns_no_position_when_db_empty(session) -> None:
    _seed_paper_state(session)
    state = runner._hydrate_state(session)
    assert state.position is None
    assert state.pending_fills == []
    assert state.cash_balance == 100_000.0


def test_hydrate_state_returns_open_position(session) -> None:
    _seed_paper_state(session)
    pos_id = str(uuid.uuid4())
    session.add(Position(
        id=pos_id, opened_at="2026-08-01T00:00:00Z",
        closed_at=None, side="LONG", original_units=10, remaining_units=10,
        entry_price=2400.0, exit_price=None, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=None,
        regime_at_entry="BULL", regime_at_exit=None, run_id=None,
    ))
    session.commit()

    state = runner._hydrate_state(session)
    assert state.position is not None
    assert state.position.remaining_units == 10


def test_hydrate_state_creates_paper_state_if_missing(session) -> None:
    """First startup: paper_state should be created automatically."""
    state = runner._hydrate_state(session)
    assert state.cash_balance == 100_000.0
    assert state.position is None
