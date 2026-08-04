"""Tests for ingestion jobs and the API endpoints."""

from __future__ import annotations

import base64
from datetime import date, timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from mrg.jobs.eval_regime import reset_machine, run as eval_regime_run
from mrg.main import app
from mrg.models import Candle, DailyIndicator, RegimeState


@respx.mock
@pytest.mark.asyncio
async def test_ingest_candles_stores_and_is_idempotent() -> None:
    respx.get("https://api-fxpractice.oanda.com/v3/instruments/XAU_USD/candles").mock(
        return_value=httpx.Response(
            200,
            json={
                "candles": [
                    {
                        "time": "2026-08-01T20:00:00.000000000Z",
                        "volume": 1,
                        "mid": {"o": "1", "h": "1", "l": "1", "c": "1"},
                        "complete": True,
                    }
                ]
            },
        )
    )
    from mrg.jobs import ingest_candles

    await ingest_candles.run(count=1)
    from mrg import db as db_module
    from sqlalchemy.orm import sessionmaker

    SessionLocal = sessionmaker(bind=db_module.engine, autoflush=False, autocommit=False, future=True)
    db = SessionLocal()
    try:
        rows = db.query(Candle).all()
        assert len(rows) == 1
        # Running again must not duplicate the row.
        await ingest_candles.run(count=1)
        rows2 = db.query(Candle).all()
        assert len(rows2) == 1
    finally:
        db.close()


@pytest.mark.asyncio
async def test_ingest_daily_stores_dxy_vix_when_yfinance_returns_rows(monkeypatch) -> None:
    from mrg.data import yfinance_client
    from mrg.jobs.ingest_daily import run as ingest_daily_run

    async def _fake_dxy(lookback_days: int = 60):
        return yfinance_client.YFinanceSeries(indicator="DXY", rows=[(date(2026, 8, 1), 102.5)])

    async def _fake_vix(lookback_days: int = 60):
        return yfinance_client.YFinanceSeries(indicator="VIX", rows=[(date(2026, 8, 1), 18.0)])

    monkeypatch.setattr(yfinance_client, "fetch_dxy", _fake_dxy)
    monkeypatch.setattr(yfinance_client, "fetch_vix", _fake_vix)

    await ingest_daily_run()

    from mrg import db as db_module
    from sqlalchemy.orm import sessionmaker

    SessionLocal = sessionmaker(bind=db_module.engine, autoflush=False, autocommit=False, future=True)
    db = SessionLocal()
    try:
        dxy = db.query(DailyIndicator).filter_by(indicator="DXY").first()
        vix = db.query(DailyIndicator).filter_by(indicator="VIX").first()
        assert dxy is not None and dxy.value == 102.5
        assert vix is not None and vix.value == 18.0
    finally:
        db.close()


@pytest.mark.asyncio
async def test_ingest_events_writes_rows(monkeypatch, tmp_path) -> None:
    from mrg.data import events as events_mod
    from mrg.jobs.ingest_events import run as ingest_events_run

    async def _fake_calendar(api_key, start, end, fallback_path=None):
        return [
            events_mod.CalendarEvent(
                date=date(2026, 8, 15),
                time_uae="22:00",
                type="FOMC",
                name="FOMC Statement",
            )
        ]

    monkeypatch.setattr(events_mod, "fetch_calendar", _fake_calendar)
    monkeypatch.setattr("mrg.jobs.ingest_events.DEFAULT_FALLBACK_PATH", tmp_path / "events.json")

    await ingest_events_run()

    from mrg import db as db_module
    from mrg.models import Event
    from sqlalchemy.orm import sessionmaker

    SessionLocal = sessionmaker(bind=db_module.engine, autoflush=False, autocommit=False, future=True)
    db = SessionLocal()
    try:
        ev = db.query(Event).filter_by(type="FOMC").first()
        assert ev is not None
        assert ev.time_uae == "22:00"
    finally:
        db.close()


def test_eval_regime_writes_state(db_session) -> None:
    today = date(2026, 8, 1)
    start = today - timedelta(days=60)
    for i in range(60):
        d = start + timedelta(days=i)
        dxy_val = 100.0 - i * 0.1  # trending down -> DXY below SMA
        db_session.add(DailyIndicator(indicator="DXY", date=d.isoformat(), value=dxy_val))
        vix_val = 10.0 + (5.0 if i >= 55 else 0.0)  # last 5 days spike
        db_session.add(DailyIndicator(indicator="VIX", date=d.isoformat(), value=vix_val))
    tips_start = today - timedelta(days=25)
    for i in range(25):
        d = tips_start + timedelta(days=i)
        tips_val = 2.0 + 0.05 * i  # rising real yields -> bearish gold
        db_session.add(DailyIndicator(indicator="TIPS10Y", date=d.isoformat(), value=tips_val))
    db_session.commit()

    reset_machine()
    eval_regime_run(today)

    row = db_session.query(RegimeState).filter_by(date=today.isoformat()).first()
    assert row is not None
    assert row.state in ("BULL", "MIXED", "BEAR")


def test_eval_regime_persists_after_two_consecutive_runs(db_session) -> None:
    today = date(2026, 8, 1)
    start = today - timedelta(days=60)
    for i in range(60):
        d = start + timedelta(days=i)
        db_session.add(
            DailyIndicator(indicator="DXY", date=d.isoformat(), value=90.0 + 0.5 * i)
        )
        db_session.add(DailyIndicator(indicator="VIX", date=d.isoformat(), value=10.0))
    tips_start = today - timedelta(days=25)
    for i in range(25):
        d = tips_start + timedelta(days=i)
        db_session.add(
            DailyIndicator(indicator="TIPS10Y", date=d.isoformat(), value=1.0 - 0.05 * i)
        )
    db_session.commit()

    reset_machine()
    eval_regime_run(today)
    eval_regime_run(today + timedelta(days=1))

    rows = db_session.query(RegimeState).order_by(RegimeState.date).all()
    assert len(rows) == 2


def test_health_endpoint_returns_documented_schema() -> None:
    from fastapi.testclient import TestClient

    from mrg.main import app

    client = TestClient(app)
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] in ("ok", "degraded", "error")
    assert "components" in body
    assert body["version"]
    assert body["mode"] in ("paper", "live")


def test_health_endpoint_does_not_require_auth() -> None:
    from fastapi.testclient import TestClient

    from mrg.main import app

    client = TestClient(app)
    # No Authorization header.
    response = client.get("/api/health")
    assert response.status_code == 200


def test_overview_requires_auth() -> None:
    from fastapi.testclient import TestClient

    from mrg.main import app

    client = TestClient(app)
    response = client.get("/api/overview")
    assert response.status_code == 401


def test_overview_returns_regime_and_last_close_with_auth(db_session) -> None:
    from mrg.models import Candle, RegimeState

    # Seed a regime row + a candle row
    db_session.add(
        RegimeState(
            date="2026-08-01",
            state="BULL",
            tips_bullish=1,
            dxy_bullish=1,
            vix_bullish=1,
            persistent_days=2,
            tips_value=1.5,
            dxy_value=95.0,
            dxy_sma=100.0,
            vix_value=30.0,
            vix_5d_change=2.0,
            tips_20d_change=-0.1,
        )
    )
    db_session.add(
        Candle(
            instrument="XAU_USD",
            granularity="H4",
            timestamp="2026-08-01T20:00:00+00:00",
            open=2380.0,
            high=2385.0,
            low=2378.0,
            close=2383.5,
            volume=1234,
        )
    )
    db_session.commit()

    client = TestClient(app)
    auth = base64.b64encode(b"tester:secret123").decode()
    response = client.get("/api/overview", headers={"Authorization": f"Basic {auth}"})
    assert response.status_code == 200
    body = response.json()
    assert body["regime"]["state"] == "BULL"
    assert body["regime"]["date"] == "2026-08-01"
    assert body["last_close"]["close"] == 2383.5
    assert body["last_close"]["instrument"] == "XAU_USD"


def test_login_succeeds_with_correct_creds() -> None:
    from fastapi.testclient import TestClient

    from mrg.main import app

    client = TestClient(app)
    response = client.post(
        "/api/auth/login",
        data={"username": "tester", "password": "secret123"},
    )
    assert response.status_code == 204
    assert "mrg_session" in response.cookies


def test_login_fails_with_wrong_creds() -> None:
    from fastapi.testclient import TestClient

    from mrg.main import app

    client = TestClient(app)
    response = client.post(
        "/api/auth/login",
        data={"username": "tester", "password": "WRONG"},
    )
    assert response.status_code == 401
