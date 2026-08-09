"""Tests for the get_setting/set_setting helpers over the settings table."""
from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from mrg.settings import get_setting, set_setting


def test_get_setting_returns_default_when_missing(db_session) -> None:
    assert get_setting(db_session, "missing_key", default="fallback") == "fallback"


def test_set_setting_then_get_setting_roundtrip(db_session) -> None:
    set_setting(db_session, "kill_switch_state", "ON")
    assert get_setting(db_session, "kill_switch_state") == "ON"


def test_set_setting_overwrites_previous_value(db_session) -> None:
    set_setting(db_session, "kill_switch_state", "ON")
    set_setting(db_session, "kill_switch_state", "OFF")
    assert get_setting(db_session, "kill_switch_state") == "OFF"


def test_set_setting_writes_audit_log_entry(db_session) -> None:
    from mrg.models import AuditLog
    before = db_session.query(AuditLog).count()
    set_setting(db_session, "max_units_cap", "150")
    db_session.commit()
    after = db_session.query(AuditLog).count()
    assert after == before + 1
