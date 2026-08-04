"""Tests for live equity-curve + metrics computation."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from mrg import db as db_module
from mrg.models import Base, Candle, PaperState, Position, Trade
from mrg.paper import live_metrics


@pytest.fixture
def session():
    Base.metadata.create_all(db_module.engine)
    Session = sessionmaker(bind=db_module.engine)
    s = Session()
    yield s
    s.close()
    Base.metadata.drop_all(db_module.engine)


def test_compute_equity_curve_walks_candles(session) -> None:
    now = datetime.now(timezone.utc).isoformat()
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01", last_eval_at=now, last_updated_at=now,
    ))
    base = datetime(2026, 8, 4, 0, 0, tzinfo=timezone.utc)
    for i in range(5):
        ts = (base + timedelta(hours=4 * i)).isoformat()
        session.add(Candle(
            instrument="XAU_USD", granularity="H4", timestamp=ts,
            open=2400.0, high=2402.0, low=2398.0, close=2401.0, volume=1000,
        ))
    session.commit()

    curve = live_metrics.compute_equity_curve(session, start_date="2026-08-04")
    assert len(curve) == 5
    assert curve[0][1] == 100_000.0


def test_compute_metrics_pf_and_win_rate(session) -> None:
    now = datetime.now(timezone.utc).isoformat()
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01", last_eval_at=now, last_updated_at=now,
    ))
    pos_id = str(uuid.uuid4())
    session.add(Position(
        id=pos_id, opened_at="2026-08-01T00:00:00Z",
        closed_at="2026-08-02T00:00:00Z",
        side="LONG", original_units=10, remaining_units=0,
        entry_price=2400.0, exit_price=2420.0, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=200.0,
        regime_at_entry="BULL", regime_at_exit="BULL", run_id=None,
    ))
    session.add(Trade(
        id=str(uuid.uuid4()), position_id=pos_id,
        opened_at="2026-08-01T00:00:00Z", closed_at="2026-08-02T00:00:00Z",
        side="LONG", units=10, entry_price=2400.0, exit_price=2420.0,
        pnl=200.0, fees=0.0, r_multiple=1.0,
        regime_at_entry="BULL", regime_at_exit="BULL",
        exit_reason="STOP", run_id=None,
    ))
    session.commit()

    metrics = live_metrics.compute_live_metrics(session)
    assert metrics["profit_factor"] == 200.0  # 200 profit / 0 loss = inf-but-200
    assert metrics["num_trades"] == 1
    assert metrics["win_rate"] == 1.0
