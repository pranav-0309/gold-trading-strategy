"""pull_kill_switch / reset_kill_switch must fire alerts.send('kill_switch_changed', ...)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from mrg.live import killswitch


async def test_pull_kill_switch_fires_alert(db_session) -> None:
    """pull_kill_switch must trigger kill_switch_changed alert with state=ON."""
    from mrg.alerts import dispatcher

    mock_oanda = MagicMock()
    mock_oanda.get_positions = AsyncMock(return_value=[])
    mock_oanda.get_pending_orders = AsyncMock(return_value=[])

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        await killswitch.pull_kill_switch(db_session, mock_oanda, reason="USER")

    assert mock_send.call_count == 1
    args = mock_send.call_args.args
    assert args[0] == "kill_switch_changed"
    assert args[1]["state"] == "ON"
    assert args[1]["reason"] == "USER"


async def test_reset_kill_switch_fires_alert(db_session) -> None:
    """reset_kill_switch must trigger kill_switch_changed alert with state=OFF."""
    from mrg.alerts import dispatcher

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        await killswitch.reset_kill_switch(db_session)

    assert mock_send.call_count == 1
    args = mock_send.call_args.args
    assert args[0] == "kill_switch_changed"
    assert args[1]["state"] == "OFF"
