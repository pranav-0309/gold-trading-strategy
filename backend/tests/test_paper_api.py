"""API tests for /api/trades, /api/signals, /api/regime, /api/equity, /api/overview, /api/health."""
from __future__ import annotations

import csv
import io
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from mrg.api.auth import router as auth_router
from mrg.api.equity import router as equity_router
from mrg.api.health import router as health_router
from mrg.api.overview import router as overview_router
from mrg.api.regime import router as regime_router
from mrg.api.signals import router as signals_router
from mrg.api.trades import router as trades_router
from mrg.config import get_settings
settings = get_settings()
from mrg import db as db_module
from mrg.models import Base, Signal, Trade


def _make_app():
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(trades_router)
    app.include_router(signals_router)
    app.include_router(regime_router)
    app.include_router(equity_router)
    app.include_router(health_router, prefix="/api")
    app.include_router(overview_router, prefix="/api")
    return app


@pytest.fixture
def client():
    Base.metadata.create_all(db_module.engine)
    app = _make_app()
    yield TestClient(app)
    Base.metadata.drop_all(db_module.engine)


def _seed_trade(session, **kwargs):
    defaults = {
        "id": str(uuid.uuid4()),
        "position_id": str(uuid.uuid4()),
        "opened_at": "2026-08-01T00:00:00Z",
        "closed_at": "2026-08-02T00:00:00Z",
        "side": "LONG",
        "units": 10,
        "entry_price": 2400.0,
        "exit_price": 2420.0,
        "pnl": 200.0,
        "fees": 0.0,
        "r_multiple": 1.0,
        "regime_at_entry": "BULL",
        "regime_at_exit": "BULL",
        "exit_reason": "STOP",
        "run_id": None,
    }
    defaults.update(kwargs)
    session.add(Trade(**defaults))
    session.commit()


def test_trades_returns_list(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    _seed_trade(session)
    r = client.get("/api/trades", auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    data = r.json()
    assert data["total_count"] == 1


def test_trades_filter_by_regime(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    _seed_trade(session, regime_at_entry="BULL", regime_at_exit="BULL")
    _seed_trade(session, regime_at_entry="BEAR", regime_at_exit="BEAR")
    r = client.get("/api/trades?regime=BULL", auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    assert r.json()["total_count"] == 1


def test_trades_csv_export(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    _seed_trade(session)
    r = client.get("/api/trades?format=csv", auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    reader = csv.reader(io.StringIO(r.text))
    rows = list(reader)
    assert len(rows) == 2  # header + 1 data row


def test_signals_returns_list(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(Signal(
        id=str(uuid.uuid4()), timestamp="2026-08-04T12:00:00Z",
        type="ENTRY", side="LONG", fired=1, reason="donchian_breakout",
        context_json='{"units": 10}', position_id=None,
    ))
    session.commit()

    r = client.get("/api/signals",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    assert r.json()["total_count"] == 1


def test_signals_filter_by_fired(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(Signal(
        id=str(uuid.uuid4()), timestamp="2026-08-04T12:00:00Z",
        type="ENTRY", side="LONG", fired=1, reason="donchian_breakout",
        context_json="{}", position_id=None,
    ))
    session.add(Signal(
        id=str(uuid.uuid4()), timestamp="2026-08-04T12:00:00Z",
        type="ENTRY", side="LONG", fired=0, reason="sizing_rejected_hard_floor",
        context_json="{}", position_id=None,
    ))
    session.commit()

    r = client.get("/api/signals?fired=0",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    assert r.json()["total_count"] == 1


def test_regime_returns_timeline_and_indicators(client):
    from mrg.models import DailyIndicator, RegimeState
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    session.add(DailyIndicator(
        indicator="TIPS10Y", date="2026-08-04", value=0.5,
        extra_json='{"20d_change": -0.1}', stale_since=None,
    ))
    session.commit()

    r = client.get("/api/regime",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    data = r.json()
    assert len(data["timeline"]) == 1
    assert data["timeline"][0]["state"] == "BULL"
    assert "TIPS10Y" in data["indicators"]


def test_equity_returns_curve_and_metrics(client):
    from mrg.models import Candle, PaperState
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01",
        last_eval_at="2026-08-04T00:00:00Z",
        last_updated_at="2026-08-04T00:00:00Z",
    ))
    session.add(Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2402.0, low=2398.0, close=2401.0, volume=1000,
    ))
    session.commit()

    r = client.get("/api/equity?mode=paper",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    data = r.json()
    assert "equity_curve" in data
    assert "metrics" in data


def test_overview_returns_pnl_and_open_positions(client):
    from mrg.models import Candle, PaperState, Position, RegimeState

    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01",
        last_eval_at="2026-08-04T00:00:00Z",
        last_updated_at="2026-08-04T00:00:00Z",
    ))
    session.add(Position(
        id=str(uuid.uuid4()), opened_at="2026-08-04T00:00:00Z",
        closed_at=None, side="LONG", original_units=10, remaining_units=10,
        entry_price=2400.0, exit_price=None, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=None,
        regime_at_entry="BULL", regime_at_exit=None, run_id=None,
    ))
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    session.add(Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2402.0, low=2398.0, close=2410.0, volume=1000,
    ))
    session.commit()

    r = client.get("/api/overview",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    data = r.json()
    assert "pnl_today" in data
    assert "open_positions" in data
    assert len(data["open_positions"]) == 1


def test_health_includes_last_eval_at(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert "last_eval_at" in r.json()
