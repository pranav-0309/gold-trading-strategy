"""eval_regime must fire alerts.send('regime_change', ...) when state changes."""
from __future__ import annotations

import asyncio
from datetime import date
from unittest.mock import AsyncMock, patch

from mrg.jobs import eval_regime
from mrg.models import RegimeState


def _seed_state(db, d: date, state: str) -> None:
    db.add(RegimeState(
        date=d.isoformat(),
        state=state,
        tips_bullish=1, dxy_bullish=1, vix_bullish=1,
        persistent_days=1,
        tips_value=1.5, dxy_value=104.0, dxy_sma=103.0,
        vix_value=18.0, vix_5d_change=0.0, tips_20d_change=0.0,
    ))
    db.commit()


async def test_eval_regime_fires_alert_on_transition(db_session) -> None:
    from mrg.alerts import dispatcher
    _seed_state(db_session, date(2026, 8, 8), "BEAR")

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        eval_regime.run(target_date=date(2026, 8, 9), forced_state="BULL")

    assert mock_send.call_count == 1
    args, kwargs = mock_send.call_args
    assert args[0] == "regime_change"
    assert args[1]["from_state"] == "BEAR"
    assert args[1]["to_state"] == "BULL"


async def test_eval_regime_no_alert_on_same_state(db_session) -> None:
    from mrg.alerts import dispatcher
    _seed_state(db_session, date(2026, 8, 8), "BULL")

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        eval_regime.run(target_date=date(2026, 8, 9), forced_state="BULL")

    assert mock_send.call_count == 0
