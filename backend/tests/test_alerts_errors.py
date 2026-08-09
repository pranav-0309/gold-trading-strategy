"""Trivial tests that pin the audit Component Literal expansion.

Phase 4 expands the Literal to include ALERTS, RECONCILE, KILLSWITCH so the
new modules can be classified in audit_log rows.
"""
from __future__ import annotations

from mrg import audit
from mrg.models import AuditLog


def test_component_literal_accepts_alerts_reconcile_killswitch() -> None:
    """Verify the new Component values are accepted by mypy/runtime checks."""
    assert set(audit.Component.__args__) >= {"ALERTS", "RECONCILE", "KILLSWITCH"}


def test_audit_write_accepts_new_component_values(db_session) -> None:
    """Verify audit.write(component='ALERTS', ...) doesn't reject the new value."""
    audit.write(
        db_session,
        component="ALERTS",
        level="INFO",
        message="test alert sent",
        context={"event_type": "test"},
    )
    db_session.commit()
    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.component == "ALERTS")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.message == "test alert sent"
