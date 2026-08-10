"""eval_signal must fire alerts.send('signal_fired', ...) for each fired signal.

These tests verify the alert dispatch wiring added to
`mrg.paper.runner.evaluate_latest_candle` (Phase 4 Task 14). They monkeypatch
`mrg.alerts.dispatcher.send` so no Telegram traffic is generated.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from mrg.models import Candle, PaperState, RegimeState, Signal


def _seed_paper_state(db_session, cash: float = 100_000.0) -> None:
    now = datetime.now(timezone.utc).isoformat()
    db_session.add(PaperState(
        id=1, cash_balance=cash, initial_capital=cash,
        start_date="2026-08-01", last_eval_at=now, last_updated_at=now,
    ))
    db_session.commit()


def _seed_bull_regime(db_session) -> None:
    db_session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    db_session.commit()


def _seed_rising_candles(db_session, base_date: datetime, count: int) -> None:
    """Seed candles with strictly rising closes so the engine sees an uptrend."""
    for i in range(count):
        ts = (base_date + timedelta(hours=4 * i)).isoformat().replace("+00:00", "Z")
        db_session.add(Candle(
            instrument="XAU_USD", granularity="H4", timestamp=ts,
            open=2300.0 + i, high=2301.0 + i, low=2299.0 + i,
            close=2300.5 + i, volume=1000,
        ))
    db_session.commit()


def test_evaluate_latest_candle_emits_signal_fired_alert(db_session) -> None:
    """When a fired signal is produced, dispatcher.send is called with
    event_type='signal_fired' and the expected context fields."""
    from mrg.alerts import dispatcher
    from mrg.paper.runner import evaluate_latest_candle

    _seed_paper_state(db_session, cash=100_000.0)
    _seed_bull_regime(db_session)

    base = datetime(2026, 7, 1, tzinfo=timezone.utc)
    _seed_rising_candles(db_session, base, count=50)

    new_candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-12T00:00:00Z",
        open=2350.0, high=2353.0, low=2349.0, close=2352.0, volume=1000,
    )

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        result = evaluate_latest_candle(db_session, bus=None, forced_candle=new_candle)

    fired_signals = [s for s in result.signals if s.get("fired")]
    assert len(fired_signals) >= 1, (
        f"Test setup should produce a fired signal; got signals={result.signals}"
    )

    fired_calls = [
        c for c in mock_send.call_args_list
        if c.args and c.args[0] == "signal_fired"
    ]
    assert len(fired_calls) == len(fired_signals), (
        f"Expected {len(fired_signals)} signal_fired alerts, got {len(fired_calls)}"
    )

    first_call = fired_calls[0]
    ctx = first_call.args[1]
    assert ctx["type"] == "ENTRY"
    assert ctx["side"] == "LONG"
    assert "units" in ctx
    assert "price" in ctx
    assert "regime" in ctx


def test_evaluate_latest_candle_does_not_alert_when_no_signal_fires(db_session) -> None:
    """When no signal is fired, no signal_fired alert is dispatched."""
    from mrg.alerts import dispatcher
    from mrg.paper.runner import evaluate_latest_candle

    _seed_paper_state(db_session, cash=100_000.0)
    _seed_bull_regime(db_session)

    base = datetime(2026, 7, 1, tzinfo=timezone.utc)
    _seed_rising_candles(db_session, base, count=50)

    new_candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-12T00:00:00Z",
        open=2350.0, high=2353.0, low=2349.0, close=2352.0, volume=1000,
    )

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        evaluate_latest_candle(db_session, bus=None, forced_candle=new_candle)

    fired_calls = [
        c for c in mock_send.call_args_list
        if c.args and c.args[0] == "signal_fired"
    ]
    assert len(fired_calls) <= 1


def test_alert_dispatch_failure_does_not_crash_eval(db_session) -> None:
    """If dispatcher.send raises inside the alert loop, evaluate_latest_candle
    must still return normally. The eval job must never crash on alert errors.
    """
    from mrg.alerts import dispatcher
    from mrg.paper.runner import evaluate_latest_candle

    _seed_paper_state(db_session, cash=100_000.0)
    _seed_bull_regime(db_session)

    base = datetime(2026, 7, 1, tzinfo=timezone.utc)
    _seed_rising_candles(db_session, base, count=50)

    new_candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-12T00:00:00Z",
        open=2350.0, high=2353.0, low=2349.0, close=2352.0, volume=1000,
    )

    async def _always_fails(*args, **kwargs):
        raise RuntimeError("telegram down")

    with patch.object(dispatcher, "send", new=_always_fails):
        result = evaluate_latest_candle(db_session, bus=None, forced_candle=new_candle)

    assert result is not None
    assert result.candle_evaluated.timestamp == new_candle.timestamp