"""Structured logging built on the standard library only.

One ``StreamHandler`` with a ``StructuredFormatter`` renders a stable, greppable
line: ISO-8601 UTC timestamp, level, logger, message, then any known extra fields
as ``key=value`` pairs. A context variable carries the request id so every record
emitted while handling a request is correlated without threading it through call
sites.
"""

import logging
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

_EXTRA_FIELDS: tuple[str, ...] = ("request_id", "ticket", "symbol", "timeframe")

_RESERVED_RECORD_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", None, None).__dict__.keys())


def set_request_id(value: str | None) -> None:
    """Bind ``value`` as the current request id for this context."""
    request_id_var.set(value)


def get_request_id() -> str | None:
    """Return the current request id, or None outside a request."""
    return request_id_var.get()


def log_extra(**fields: Any) -> dict[str, Any]:
    """Build the ``extra=`` mapping for a log call from arbitrary fields."""
    return dict(fields)


class RequestIdFilter(logging.Filter):
    """Inject the current request id onto every record that lacks one."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "request_id", None) is None:
            record.request_id = get_request_id()
        return True


class StructuredFormatter(logging.Formatter):
    """Render a log record as a single ``key=value``-suffixed line."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=UTC).isoformat()
        parts = [timestamp, record.levelname, record.name, record.getMessage()]
        for key in _EXTRA_FIELDS:
            value = getattr(record, key, None)
            if value is not None:
                parts.append(f"{key}={value}")
        for key, value in sorted(record.__dict__.items()):
            if key in _EXTRA_FIELDS or key in _RESERVED_RECORD_ATTRS:
                continue
            if key.startswith("_"):
                continue
            parts.append(f"{key}={value}")
        if record.exc_info:
            parts.append(self.formatException(record.exc_info))
        return " | ".join(parts)


def configure_logging(level: str) -> None:
    """Install structured logging on the root logger. Idempotent."""
    root = logging.getLogger()
    handler = next(
        (h for h in root.handlers if getattr(h, "_structured", False)),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler()
        handler.setFormatter(StructuredFormatter())
        handler.addFilter(RequestIdFilter())
        handler._structured = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    root.setLevel(level.upper())


__all__ = [
    "RequestIdFilter",
    "StructuredFormatter",
    "configure_logging",
    "get_request_id",
    "log_extra",
    "request_id_var",
    "set_request_id",
]
