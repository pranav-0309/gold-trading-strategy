"""API tests for /api/trades, /api/signals, /api/regime, /api/equity."""
from __future__ import annotations

import csv
import io
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from mrg.api.auth import router as auth_router
from mrg.api.trades import router as trades_router
from mrg.config import get_settings
settings = get_settings()
from mrg import db as db_module
from mrg.models import Base, Trade


def _make_app():
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(trades_router)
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
