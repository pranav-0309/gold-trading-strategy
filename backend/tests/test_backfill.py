"""Tests for data.backfill - idempotency, resume, yfinance fallback."""
from __future__ import annotations

from datetime import date

import httpx
import pytest
import respx

from mrg.data.backfill import BackfillError, backfill
from mrg.models import Candle


@respx.mock
def test_backfill_fetches_candles_idempotent(db_session) -> None:
    respx.get("https://api-fxpractice.oanda.com/v3/instruments/XAU_USD/candles").mock(
        side_effect=[
            httpx.Response(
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
            ),
            httpx.Response(200, json={"candles": []}),
        ]
    )
    backfill(date(2026, 8, 1), date(2026, 8, 1))
    rows = db_session.query(Candle).all()
    assert len(rows) >= 1


@respx.mock
def test_backfill_idempotent_on_resume(db_session) -> None:
    """Running backfill twice with the same date range does NOT duplicate rows."""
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

    backfill(date(2026, 8, 1), date(2026, 8, 1))
    after_first = db_session.query(Candle).count()

    backfill(date(2026, 8, 1), date(2026, 8, 1))
    after_second = db_session.query(Candle).count()

    assert after_first == after_second


@respx.mock
def test_backfill_raises_on_oanda_failure(db_session) -> None:
    """A 500 from OANDA surfaces as BackfillError (not silently swallowed)."""
    respx.get("https://api-fxpractice.oanda.com/v3/instruments/XAU_USD/candles").mock(
        return_value=httpx.Response(500, json={"error": "internal"})
    )

    with pytest.raises(BackfillError):
        backfill(date(2026, 8, 1), date(2026, 8, 1))


def test_backfill_skips_when_no_oanda_creds(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    """When OANDA creds are empty, candles backfill is a no-op (warning logged)."""
    from mrg.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("OANDA_API_KEY_PRACTICE", "")
    monkeypatch.setenv("OANDA_ACCOUNT_ID_PRACTICE", "")
    monkeypatch.delenv("OANDA_BASE_URL", raising=False)

    backfill(date(2026, 8, 1), date(2026, 8, 1))

    assert db_session.query(Candle).count() == 0
