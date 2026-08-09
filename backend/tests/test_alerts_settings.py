"""Tests for set_setting_no_audit — telemetry writes that shouldn't pollute audit_log."""
from __future__ import annotations

from mrg.models import AuditLog, Setting
from mrg.settings import get_setting, set_setting, set_setting_no_audit


def test_set_setting_writes_audit_log(db_session) -> None:
    """Sanity: the existing set_setting writes an AuditLog row per call."""
    set_setting(db_session, "test_key", "test_value")
    db_session.commit()
    rows = db_session.query(AuditLog).filter(AuditLog.message.like("settings.write test_key%")).all()
    assert len(rows) == 1


def test_set_setting_no_audit_does_not_write_audit_log(db_session) -> None:
    """set_setting_no_audit must upsert the setting but NOT write an AuditLog row."""
    set_setting_no_audit(db_session, "last_alert_at", "2026-08-09T12:00:00Z")
    db_session.commit()
    row = db_session.query(Setting).filter(Setting.key == "last_alert_at").one()
    assert row.value == "2026-08-09T12:00:00Z"
    rows = db_session.query(AuditLog).filter(AuditLog.message.like("settings.write last_alert_at%")).all()
    assert len(rows) == 0


def test_set_setting_no_audit_upserts_existing(db_session) -> None:
    """Calling twice updates the value, doesn't create duplicates."""
    set_setting_no_audit(db_session, "k", "v1")
    db_session.commit()
    set_setting_no_audit(db_session, "k", "v2")
    db_session.commit()
    row = db_session.query(Setting).filter(Setting.key == "k").one()
    assert row.value == "v2"
    assert db_session.query(Setting).filter(Setting.key == "k").count() == 1


def test_get_setting_with_default(db_session) -> None:
    assert get_setting(db_session, "missing", default="x") == "x"
    set_setting_no_audit(db_session, "present", "y")
    db_session.commit()
    assert get_setting(db_session, "present") == "y"
