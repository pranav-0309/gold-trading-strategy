"""LiveExecutor REJECTED branch must fire alerts.send('order_rejected', ...)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from mrg.live.executor import LiveExecutor


def _enable_preflight_pass(db_session) -> None:
    """Configure DB settings so pre-flight checks pass."""
    from mrg.settings import set_setting
    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "shadow_mode", "false")


async def test_place_pending_fill_rejected_fires_alert(db_session) -> None:
    """Pre-flight rejection must trigger order_rejected alert."""
    from mrg.alerts import dispatcher
    from mrg.models import PendingFill
    from mrg.settings import set_setting

    db_session.add(PendingFill(
        id="pf-test-1",
        schedule_ts="2026-08-09T01:00:00Z",
        candle_id="c1",
        side="LONG",
        type="ENTRY",
        units=5,
        expected_fill_price=2390.0,
        created_at="2026-08-09T00:55:00Z",
    ))
    db_session.commit()

    _enable_preflight_pass(db_session)
    # max_units_cap=0 makes pre-flight reject for max_units_cap reason.
    set_setting(db_session, "max_units_cap", "0")

    mock_oanda = MagicMock()
    mock_oanda.place_order = AsyncMock()

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        ex = LiveExecutor(db=db_session, oanda=mock_oanda, settings=MagicMock())
        await ex.place_pending_fill(db_session.query(PendingFill).one())

    assert mock_send.call_count == 1
    args = mock_send.call_args.args
    assert args[0] == "order_rejected"
    assert args[1]["type"] == "ENTRY"


async def test_oanda_rejected_fires_alert(db_session) -> None:
    """OANDA rejection must trigger order_rejected alert."""
    from mrg.alerts import dispatcher
    from mrg.data.errors import OandaOrderError
    from mrg.models import PendingFill

    db_session.add(PendingFill(
        id="pf-test-2",
        schedule_ts="2026-08-09T01:00:00Z",
        candle_id="c2",
        side="LONG",
        type="ENTRY",
        units=5,
        expected_fill_price=2390.0,
        created_at="2026-08-09T00:55:00Z",
    ))
    db_session.commit()

    _enable_preflight_pass(db_session)

    mock_oanda = MagicMock()
    mock_oanda.place_order = AsyncMock(
        side_effect=OandaOrderError("insufficient margin")
    )

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        ex = LiveExecutor(db=db_session, oanda=mock_oanda, settings=MagicMock())
        await ex.place_pending_fill(db_session.query(PendingFill).one())

    assert mock_send.call_count == 1
    args = mock_send.call_args.args
    assert args[0] == "order_rejected"
    assert args[1]["type"] == "ENTRY"
