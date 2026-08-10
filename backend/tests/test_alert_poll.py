"""alert_poll APScheduler job: discover chat_id once, then auto-disable."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from mrg.jobs import alert_poll
from mrg.models import Setting


async def test_alert_poll_discovers_and_persists(db_session) -> None:
    from mrg.alerts import dispatcher
    updates = [{"update_id": 100, "message": {"chat": {"id": 12345}, "text": "hi"}}]
    with patch.object(dispatcher, "_get_bot") as mock_get_bot:
        mock_bot = MagicMock()
        mock_bot.get_updates = AsyncMock(return_value=updates)
        mock_get_bot.return_value = mock_bot
        await alert_poll.run_alert_poll(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one()
    assert row.value == "12345"


async def test_alert_poll_noop_when_already_configured(db_session) -> None:
    from mrg.alerts import dispatcher
    from mrg.settings import set_setting_no_audit
    set_setting_no_audit(db_session, "telegram_chat_id", "existing")
    db_session.commit()

    with patch.object(dispatcher, "_get_bot") as mock_get_bot:
        mock_bot = MagicMock()
        mock_bot.get_updates = AsyncMock(side_effect=AssertionError("should not be called"))
        mock_get_bot.return_value = mock_bot
        await alert_poll.run_alert_poll(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one()
    assert row.value == "existing"


async def test_alert_poll_noop_when_no_bot(db_session) -> None:
    """When bot token is empty (no bot available), alert_poll is a no-op."""
    from mrg.alerts import dispatcher
    with patch.object(dispatcher, "_get_bot", return_value=None):
        # should not raise
        await alert_poll.run_alert_poll(db_session)
