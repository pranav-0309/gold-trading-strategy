"""Unit tests for the alerts dispatcher — single entry point for all 5 events."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from mrg.alerts import dispatcher
from mrg.alerts.dispatcher import AlertSendResult, send
from mrg.alerts.errors import (
    TelegramAuthError,
    TelegramChatNotFoundError,
    TelegramServerError,
)
from mrg.alerts.telegram import MessageSentResult
from mrg.models import AuditLog
from mrg.settings import get_setting, set_setting_no_audit


@pytest.fixture
def mock_bot(monkeypatch):
    """Replace the dispatcher's bot with a mock."""
    mock = AsyncMock()
    mock.send_message = AsyncMock(
        return_value=MessageSentResult(message_id=42, chat_id="12345")
    )
    mock.get_updates = AsyncMock(return_value=[])
    monkeypatch.setattr(dispatcher, "_bot", mock)
    return mock


def _enable_alerts(db_session) -> None:
    set_setting_no_audit(db_session, "telegram_chat_id", "12345")
    set_setting_no_audit(db_session, "telegram_chat_id_discovered_at", "2026-08-09T01:00:00Z")
    db_session.commit()


async def test_send_returns_disabled_when_alerts_disabled(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: False)
    result = await send("regime_change", {"from_state": "BEAR", "to_state": "BULL"})
    assert result.status == "DISABLED"
    assert mock_bot.send_message.call_count == 0


async def test_send_returns_no_chat_id_when_unconfigured(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    # No telegram_chat_id in settings
    result = await send("regime_change", {})
    assert result.status == "NO_CHAT_ID"
    assert mock_bot.send_message.call_count == 0
    # Audit row at WARNING
    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_skipped:no_chat_id")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.level == "WARNING"


async def test_send_ok_writes_audit_and_settings(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)

    result = await send("signal_fired", {"type": "ENTRY", "side": "LONG", "units": 5})
    assert result.status == "OK"
    assert result.message_id == 42
    assert mock_bot.send_message.call_count == 1

    # Audit row at INFO
    rows = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_sent:signal_fired")
        .all()
    )
    assert len(rows) >= 1
    assert rows[-1].level == "INFO"

    # Telemetry settings updated
    assert get_setting(db_session, "last_alert_event_type") == "signal_fired"
    assert get_setting(db_session, "last_alert_status") == "OK"
    assert get_setting(db_session, "last_alert_at") is not None


async def test_send_chat_not_found_writes_error_audit(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    mock_bot.send_message = AsyncMock(side_effect=TelegramChatNotFoundError("chat not found"))

    result = await send("order_rejected", {"units": 5})
    assert result.status == "CHAT_NOT_FOUND"

    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_failed:chat_not_found")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.level == "ERROR"
    assert get_setting(db_session, "last_alert_status") == "FAIL"


async def test_send_auth_error_writes_critical_audit(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    mock_bot.send_message = AsyncMock(side_effect=TelegramAuthError("401 unauthorized"))

    result = await send("kill_switch_changed", {"state": "ON"})
    assert result.status == "AUTH_ERROR"

    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_failed:auth_error")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.level == "CRITICAL"


async def test_send_server_error_writes_error_audit(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    mock_bot.send_message = AsyncMock(side_effect=TelegramServerError("500 internal"))

    result = await send("reconciliation_mismatch", {"status": "WARN"})
    assert result.status == "SERVER_ERROR"

    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_failed:server_error")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.level == "ERROR"


async def test_dedupes_repeat_regime_change_within_60s(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)

    # First alert — fires
    r1 = await send("regime_change", {"from_state": "BEAR", "to_state": "BULL"})
    assert r1.status == "OK"

    # Second alert of same type within 60s — skipped
    r2 = await send("regime_change", {"from_state": "BULL", "to_state": "MIXED"})
    assert r2.status == "DEDUPED"
    assert mock_bot.send_message.call_count == 1


async def test_dedup_does_not_apply_to_signal_fired(db_session, mock_bot, monkeypatch) -> None:
    """Other events are one-shot; dedup only applies to regime_change + kill_switch_changed."""
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)

    r1 = await send("signal_fired", {"type": "ENTRY"})
    r2 = await send("signal_fired", {"type": "TRIM_1"})
    assert r1.status == "OK"
    assert r2.status == "OK"
    assert mock_bot.send_message.call_count == 2


async def test_send_publishes_to_event_bus(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    from mrg.events.bus import bus

    from unittest.mock import MagicMock
    mock_publish = MagicMock()
    monkeypatch.setattr(bus, "publish", mock_publish)

    await send("regime_change", {"from_state": "BEAR", "to_state": "BULL"})
    assert mock_publish.called
    args, kwargs = mock_publish.call_args
    assert args[0] == "alerts"


async def test_send_does_not_raise_on_unexpected_error(db_session, mock_bot, monkeypatch) -> None:
    """Belt-and-suspenders: dispatcher must NEVER raise."""
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    mock_bot.send_message = AsyncMock(side_effect=RuntimeError("totally unexpected"))

    result = await send("regime_change", {})
    # The dispatcher swallows the error and writes an audit row at ERROR
    assert result.status == "INTERNAL_ERROR"
