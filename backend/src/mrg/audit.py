"""Thin wrapper over the `audit_log` table for jobs and the API layer."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy.orm import Session

from mrg import db as db_module
from mrg.models import AuditLog
from mrg.utils import iso_utc

Level = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
Component = Literal[
    "STRATEGY", "BROKER", "INGEST", "JOB", "API",
    "ALERTS",     # every alerts.send() / dispatch path
    "RECONCILE",  # reconcile job outcomes (OK / WARN / CRITICAL)
    "KILLSWITCH", # kill switch state changes
]


def write(
    db: Session,
    *,
    component: Component,
    level: Level,
    message: str,
    context: dict[str, Any] | None = None,
    timestamp: datetime | None = None,
) -> None:
    ts = timestamp or datetime.now(tz=timezone.utc)
    entry = AuditLog(
        timestamp=iso_utc(ts),
        component=component,
        level=level,
        message=message,
        context_json=json.dumps(context) if context else None,
    )
    db.add(entry)
    db.commit()


def open_session() -> Session:
    """Helper to open a new session from the (possibly monkeypatched) factory."""
    return db_module.SessionLocal()
