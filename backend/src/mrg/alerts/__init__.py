"""Telegram alerts package."""
from mrg.alerts.dispatcher import (
    AlertEventType,
    AlertSendResult,
    discover_chat_id,
    send,
    test_send,
)

__all__ = [
    "AlertEventType",
    "AlertSendResult",
    "discover_chat_id",
    "send",
    "test_send",
]
