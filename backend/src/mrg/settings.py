"""Typed helpers for reading/writing the settings key-value table.

The `settings` table is a generic key-value store. These helpers read with a
default fallback and write through with an AuditLog entry. Used by the live
trading layer (kill switch, shadow mode, daily P&L caps) and by /api/settings.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from mrg.models import AuditLog, Setting


def get_setting(db: Session, key: str, default: Optional[str] = None) -> Optional[str]:
    """Return the stored value for `key`, or `default` if absent."""
    row = db.query(Setting).filter(Setting.key == key).one_or_none()
    return row.value if row is not None else default


def set_setting(db: Session, key: str, value: str) -> None:
    """Upsert `key=value` into the settings table and append an AuditLog row.

    The `value` is stored as a plain string (TEXT column). Callers are
    responsible for converting to/from int/float/bool. The caller also
    controls the transaction boundary (this function does not commit).
    """
    ts = datetime.now(timezone.utc).isoformat()

    row = db.query(Setting).filter(Setting.key == key).one_or_none()
    if row is None:
        row = Setting(key=key, value=value, updated_at=ts)
        db.add(row)
    else:
        row.value = value
        row.updated_at = ts

    db.add(AuditLog(
        timestamp=ts,
        component="API",
        level="INFO",
        message=f"settings.write {key}={value}",
        context_json=json.dumps({"key": key, "value": value}),
    ))
    db.flush()


def set_setting_no_audit(db: Session, key: str, value: str) -> None:
    """Upsert `key=value` into the settings table WITHOUT writing an AuditLog row.

    Use this for telemetry / system-managed settings (e.g., `last_alert_at`,
    `telegram_chat_id_discovered_at`) where the calling code already writes
    its own audit_log row. For user-mutable settings (kill_switch_state,
    shadow_mode, max_units_cap), use `set_setting()` so the audit trail is
    preserved. The caller controls the transaction boundary.
    """
    ts = datetime.now(timezone.utc).isoformat()

    row = db.query(Setting).filter(Setting.key == key).one_or_none()
    if row is None:
        row = Setting(key=key, value=value, updated_at=ts)
        db.add(row)
    else:
        row.value = value
        row.updated_at = ts

    db.flush()
