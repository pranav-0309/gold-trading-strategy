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


def test_process_pending_entry_creates_position(session) -> None:
    _seed_paper_state(session, cash=100_000.0)
    fill_id = str(uuid.uuid4())
    session.add(PendingFill(
        id=fill_id, schedule_ts="2026-08-04T12:00:00Z",
        candle_id="2026-08-04T12:00:00Z", side="LONG", type="ENTRY",
        units=10, expected_fill_price=None,
        parent_position_id=None, parent_signal_id=None,
        created_at="2026-08-04T08:00:00Z", fired_at=None,
    ))
    session.commit()

    state = runner._hydrate_state(session)
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2402.0, low=2398.0, close=2401.0, volume=1000,
    )
    new_position, new_trades, updated_state = runner._process_pending_fills(
        session, state, candle, slippage_dollars=0.50,
    )

    assert new_position is not None
    assert new_position.remaining_units == 10
    assert new_position.entry_price == 2400.5  # 2400.0 + 0.50 slippage
    assert updated_state.cash_balance == 100_000.0 - 10 * 2400.5


def test_process_pending_trim_creates_trade_row(session) -> None:
    _seed_paper_state(session)
    pos_id = str(uuid.uuid4())
    session.add(Position(
        id=pos_id, opened_at="2026-08-01T00:00:00Z",
        closed_at=None, side="LONG", original_units=10, remaining_units=10,
        entry_price=2400.0, exit_price=None, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=None,
        regime_at_entry="BULL", regime_at_exit=None, run_id=None,
    ))
    fill_id = str(uuid.uuid4())
    session.add(PendingFill(
        id=fill_id, schedule_ts="2026-08-04T12:00:00Z",
        candle_id="2026-08-04T12:00:00Z",
        side="LONG", type="TRIM_1", units=3,
        expected_fill_price=None, parent_position_id=pos_id,
        parent_signal_id=None, created_at="2026-08-04T08:00:00Z",
        fired_at=None,
    ))
    session.commit()

    state = runner._hydrate_state(session)
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2410.0, high=2412.0, low=2408.0, close=2411.0, volume=1000,
    )
    new_position, new_trades, updated_state = runner._process_pending_fills(
        session, state, candle, slippage_dollars=0.50,
    )

    assert new_position.remaining_units == 7
    assert len(new_trades) == 1
    assert new_trades[0].units == 3
    assert new_trades[0].exit_price == 2409.5  # 2410.0 - 0.50 slippage
