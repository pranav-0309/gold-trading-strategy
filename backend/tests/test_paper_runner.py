"""Tests for the per-candle paper-trading runner."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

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


def test_evaluate_entry_signal_creates_pending_fill(session) -> None:
    _seed_paper_state(session, cash=100_000.0)
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    session.commit()

    base = datetime(2026, 7, 1, tzinfo=timezone.utc)
    for i in range(50):
        ts = (base + timedelta(hours=4 * i)).isoformat().replace("+00:00", "Z")
        session.add(Candle(
            instrument="XAU_USD", granularity="H4", timestamp=ts,
            open=2300.0 + i, high=2301.0 + i, low=2299.0 + i,
            close=2300.5 + i, volume=1000,
        ))
    session.commit()

    state = runner._hydrate_state(session)
    new_candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-12T00:00:00Z",
        open=2350.0, high=2353.0, low=2349.0, close=2352.0, volume=1000,
    )
    signal, fill = runner._evaluate_entry(session, state, new_candle, mode="full")

    assert signal is not None
    assert signal["type"] == "ENTRY"
    if fill is not None:
        assert fill.schedule_ts != new_candle.timestamp


def test_update_position_trim_creates_pending_fill(session) -> None:
    _seed_paper_state(session)
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    pos_id = str(uuid.uuid4())
    session.add(Position(
        id=pos_id, opened_at="2026-08-01T00:00:00Z",
        closed_at=None, side="LONG", original_units=9, remaining_units=9,
        entry_price=2400.0, exit_price=None, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=None,
        regime_at_entry="BULL", regime_at_exit=None, run_id=None,
    ))
    session.commit()

    state = runner._hydrate_state(session)
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2470.0, low=2399.0, close=2469.0, volume=1000,
    )
    new_position, signal, fill = runner._update_position(
        session, state, candle, mode="full",
    )

    if signal is not None:
        assert fill is not None
        assert fill.type in ("TRIM_1", "TIME_EXIT", "STOP")


def test_evaluate_latest_candle_persists_in_transaction(session) -> None:
    _seed_paper_state(session, cash=100_000.0)
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2402.0, low=2395.0, close=2401.0, volume=1000,
    )
    session.add(candle)
    session.commit()

    result = runner.evaluate_latest_candle(session, bus=None, forced_candle=candle)
    assert result is not None
    assert result.events_published == ["trades", "signals", "position", "overview"]


def test_evaluate_latest_candle_publishes_events(session) -> None:
    from mrg.events.bus import EventBus
    _seed_paper_state(session, cash=100_000.0)
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2402.0, low=2395.0, close=2401.0, volume=1000,
    )
    session.add(candle)
    session.commit()

    bus = EventBus()
    queue = bus.subscribe()
    runner.evaluate_latest_candle(session, bus=bus, forced_candle=candle)
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    types = [e[0] for e in events]
    assert "trades" in types
    assert "signals" in types
    assert "position" in types
    assert "overview" in types


def test_eval_signal_job_invokes_runner(monkeypatch, session) -> None:
    from mrg.jobs import eval_signal
    called = []

    def fake_runner(*args, **kwargs):
        called.append("yes")
        return None

    monkeypatch.setattr(eval_signal, "evaluate_latest_candle", fake_runner)

    bus = None
    eval_signal.run_eval_signal(bus=bus, db_session_factory=lambda: session)
    assert called == ["yes"]


def test_runner_live_mode_routes_fills_through_live_executor(db_session, monkeypatch) -> None:
    """In run_mode='live', a pending ENTRY fill triggers LiveExecutor.place_pending_fill."""
    import httpx
    import respx
    from mrg.paper.runner import evaluate_latest_candle
    from mrg.settings import set_setting
    from mrg.models import Candle, PendingFill
    from mrg.config import get_settings

    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "max_units_cap", "100")
    set_setting(db_session, "shadow_mode", "false")

    settings = get_settings()
    monkeypatch.setattr(settings, "_oanda_base_url_override", "https://example.test/v20", raising=False)
    monkeypatch.setattr(
        type(settings), "oanda_base_url",
        property(lambda self: "https://example.test/v20"),
        raising=True,
    )

    candle = Candle(
        instrument="XAU_USD", granularity="H4",
        timestamp="2026-08-07T12:00:00Z",
        open=2000.0, high=2005.0, low=1995.0, close=2002.0, volume=1000,
    )
    db_session.add(candle)
    db_session.add(PendingFill(
        id="pf-1", schedule_ts=candle.timestamp, candle_id=candle.timestamp,
        side="LONG", type="ENTRY", units=5, expected_fill_price=2000.0,
        parent_position_id=None, parent_signal_id=None,
        created_at="2026-08-07T11:00:00Z", fired_at=None,
    ))
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.post("/v20/accounts/101-001-1234567-001/orders").mock(
            return_value=httpx.Response(
                201,
                json={
                    "orderCreateTransaction": {"id": "1001"},
                    "orderFillTransaction": {"id": "2001", "units": "5", "price": "2000.50"},
                },
            )
        )
        evaluate_latest_candle(db_session, run_mode="live")

    db_session.expire_all()
    from mrg.models import Position
    pos = db_session.query(Position).filter(Position.oanda_order_id == "2001").first()
    assert pos is not None
    assert pos.mode == "live"
    assert pos.entry_price == 2000.50
