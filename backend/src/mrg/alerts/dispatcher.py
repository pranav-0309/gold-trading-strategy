"""Single async entry point for sending alerts.

Mirrors `mrg/audit.py`'s shape: `alerts.send(event_type, context)` is called
from every event source. The dispatcher reads settings, formats the message,
calls Telegram, and writes a matching audit_log row. Never raises — a Telegram
outage must never crash a strategy job.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from mrg.alerts.errors import (
    TelegramAuthError,
    TelegramChatNotFoundError,
    TelegramServerError,
)
from mrg.alerts.telegram import TelegramBot
from mrg.config import get_settings
from mrg.events.bus import bus as event_bus
from mrg.models import AuditLog
from mrg.settings import get_setting, set_setting_no_audit
from mrg.utils import iso_utc


AlertEventType = Literal[
    "regime_change",
    "signal_fired",
    "order_rejected",
    "reconciliation_mismatch",
    "kill_switch_changed",
]


@dataclass(frozen=True)
class AlertSendResult:
    status: Literal["OK", "DEDUPED", "DISABLED", "NO_CHAT_ID", "CHAT_NOT_FOUND",
                    "AUTH_ERROR", "SERVER_ERROR", "INTERNAL_ERROR"]
    message_id: int | None = None
    error: str | None = None


# Module-level cache; tests monkeypatch this
_bot: TelegramBot | None = None


def _alerts_enabled() -> bool:
    """Override hook for tests. Production reads from settings on every call."""
    return get_settings().alerts_enabled


def _get_bot() -> TelegramBot | None:
    """Lazily create a bot from settings. Returns None if no token."""
    global _bot
    if _bot is not None:
        return _bot
    settings = get_settings()
    if not settings.telegram_bot_token:
        return None
    _bot = TelegramBot(settings.telegram_bot_token)
    return _bot


def _reset_bot() -> None:
    """Reset the cached bot (used when env vars change in tests)."""
    global _bot
    _bot = None


def _format_message(event_type: AlertEventType, context: dict[str, Any]) -> str:
    """Render the alert body. Truncates long context to top 3 keys."""
    if event_type == "regime_change":
        return (
            f"🔴 *Regime change: {context.get('from_state', '?')} → {context.get('to_state', '?')}*\n"
            f"TIPS: {context.get('tips_value', '?')} · "
            f"DXY: {context.get('dxy_value', '?')} · "
            f"VIX: {context.get('vix_value', '?')}\n"
            f"{context.get('date', '')}"
        )
    if event_type == "signal_fired":
        return (
            f"🎯 *Signal fired: {context.get('type', '?')} {context.get('side', '?')}*\n"
            f"{context.get('units', '?')} units · "
            f"{context.get('price', '?')}\n"
            f"Regime: {context.get('regime', '?')} · ATR: {context.get('atr', '?')}"
        )
    if event_type == "order_rejected":
        return (
            f"❌ *Order REJECTED*\n"
            f"{context.get('type', '?')} · {context.get('units', '?')} units\n"
            f"Error: {context.get('error_message', '?')}"
        )
    if event_type == "reconciliation_mismatch":
        mismatches = context.get("mismatches", [])
        sample = ""
        if mismatches:
            m = mismatches[0]
            sample = f"\n[{m.get('type', '?')}: {m.get('instrument', '?')}]"
        return (
            f"⚠️ *Reconciliation mismatch*\n"
            f"status: {context.get('status', '?')} · "
            f"{context.get('mismatch_count', '?')} mismatch{sample}"
        )
    if event_type == "kill_switch_changed":
        return (
            f"🚨 *Kill switch {context.get('state', '?')}*\n"
            f"Reason: {context.get('reason', '?')}\n"
            f"Closed {context.get('closed_positions', 0)} positions"
        )
    return f"[MRG] {event_type}: {list(context.keys())[:3]}…"


def _should_dedup(db, event_type: AlertEventType) -> bool:
    """Dedup regime_change and kill_switch_changed within a 60s window."""
    if event_type not in ("regime_change", "kill_switch_changed"):
        return False
    last_event_type = get_setting(db, "last_alert_event_type")
    last_at_str = get_setting(db, "last_alert_at")
    if last_event_type != event_type or not last_at_str:
        return False
    try:
        last_at = datetime.fromisoformat(last_at_str.replace("Z", "+00:00"))
    except ValueError:
        return False
    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    return (now - last_at).total_seconds() < 60


def _record_telemetry(db, *, event_type: AlertEventType, status: str) -> None:
    """Update last_alert_* settings. No-op if status indicates we never attempted."""
    if status in ("DISABLED", "NO_CHAT_ID", "DEDUPED"):
        return
    set_setting_no_audit(db, "last_alert_at", iso_utc(datetime.now(timezone.utc)))
    set_setting_no_audit(db, "last_alert_event_type", event_type)
    set_setting_no_audit(db, "last_alert_status", "OK" if status == "OK" else "FAIL")
    db.commit()


def _write_audit(db, *, event_type: AlertEventType, level: str, message: str, context: dict[str, Any]) -> None:
    db.add(AuditLog(
        timestamp=iso_utc(datetime.now(timezone.utc)),
        component="ALERTS",
        level=level,
        message=message,
        context_json=json.dumps(context, default=str),
    ))
    db.commit()


async def send(event_type: AlertEventType, context: dict[str, Any]) -> AlertSendResult:
    """Single entry point. All 5 event sources call this. Never raises."""
    from mrg import db as db_module

    db = db_module.SessionLocal()
    try:
        return await _send_in_session(db, event_type, context)
    except Exception as e:
        # Belt-and-suspenders: must NEVER raise
        try:
            _write_audit(db, event_type=event_type, level="ERROR",
                         message="alert_failed:internal_error",
                         context={"event_type": event_type, "error": str(e)})
        except Exception:
            pass
        return AlertSendResult(status="INTERNAL_ERROR", error=str(e))
    finally:
        db.close()


async def _send_in_session(db, event_type: AlertEventType, context: dict[str, Any]) -> AlertSendResult:
    if not _alerts_enabled():
        return AlertSendResult(status="DISABLED")

    chat_id = get_setting(db, "telegram_chat_id", default="")
    if not chat_id:
        _write_audit(db, event_type=event_type, level="WARNING",
                     message="alert_skipped:no_chat_id",
                     context={"event_type": event_type, **context})
        return AlertSendResult(status="NO_CHAT_ID")

    if _should_dedup(db, event_type):
        return AlertSendResult(status="DEDUPED")

    bot = _get_bot()
    if bot is None:
        _write_audit(db, event_type=event_type, level="ERROR",
                     message="alert_failed:no_bot_token",
                     context={"event_type": event_type})
        return AlertSendResult(status="INTERNAL_ERROR", error="no_bot_token")

    text = _format_message(event_type, context)

    try:
        result = await bot.send_message(chat_id=chat_id, text=text)
    except TelegramChatNotFoundError as e:
        _write_audit(db, event_type=event_type, level="ERROR",
                     message="alert_failed:chat_not_found",
                     context={"chat_id": chat_id, "event_type": event_type,
                              "error_message": e.description})
        _record_telemetry(db, event_type=event_type, status="CHAT_NOT_FOUND")
        event_bus.publish("alerts", {"event_type": event_type, "status": "CHAT_NOT_FOUND"})
        return AlertSendResult(status="CHAT_NOT_FOUND", error=e.description)
    except TelegramAuthError as e:
        _write_audit(db, event_type=event_type, level="CRITICAL",
                     message="alert_failed:auth_error",
                     context={"chat_id": chat_id, "event_type": event_type,
                              "error_message": e.description})
        _record_telemetry(db, event_type=event_type, status="AUTH_ERROR")
        event_bus.publish("alerts", {"event_type": event_type, "status": "AUTH_ERROR"})
        return AlertSendResult(status="AUTH_ERROR", error=e.description)
    except TelegramServerError as e:
        _write_audit(db, event_type=event_type, level="ERROR",
                     message="alert_failed:server_error",
                     context={"chat_id": chat_id, "event_type": event_type,
                              "error_message": e.description})
        _record_telemetry(db, event_type=event_type, status="SERVER_ERROR")
        event_bus.publish("alerts", {"event_type": event_type, "status": "SERVER_ERROR"})
        return AlertSendResult(status="SERVER_ERROR", error=e.description)

    # Success
    _write_audit(db, event_type=event_type, level="INFO",
                 message=f"alert_sent:{event_type}",
                 context={"chat_id": chat_id, "event_type": event_type,
                          "message_id": result.message_id, **context})
    _record_telemetry(db, event_type=event_type, status="OK")
    event_bus.publish("alerts", {"event_type": event_type, "status": "OK",
                                 "message_id": result.message_id, "context": context})
    return AlertSendResult(status="OK", message_id=result.message_id)


async def discover_chat_id(bot: TelegramBot | None = None) -> str | None:
    """Poll getUpdates once, return the latest chat_id (or None). Used by API + CLI."""
    b = bot or _get_bot()
    if b is None:
        return None
    updates = await b.get_updates()
    if not updates:
        return None
    latest = updates[-1]
    return str(latest["message"]["chat"]["id"])


async def test_send(bot: TelegramBot | None = None) -> AlertSendResult:
    """Send a '✅ MRG connected' test message. Used by the dashboard."""
    b = bot or _get_bot()
    if b is None:
        return AlertSendResult(status="INTERNAL_ERROR", error="no_bot_token")
    from mrg import db as db_module
    db = db_module.SessionLocal()
    try:
        chat_id = get_setting(db, "telegram_chat_id", default="")
        if not chat_id:
            return AlertSendResult(status="NO_CHAT_ID")
        try:
            result = await b.send_message(chat_id=chat_id, text="✅ MRG connected. You'll receive alerts here.")
        except TelegramChatNotFoundError as e:
            return AlertSendResult(status="CHAT_NOT_FOUND", error=e.description)
        except TelegramAuthError as e:
            return AlertSendResult(status="AUTH_ERROR", error=e.description)
        except TelegramServerError as e:
            return AlertSendResult(status="SERVER_ERROR", error=e.description)
        return AlertSendResult(status="OK", message_id=result.message_id)
    finally:
        db.close()
