"""Test the startup-sync that bridges TELEGRAM_CHAT_ID env var → settings table.

Used by the CLI bootstrap path: `python -m mrg.cli.telegram_discover` writes
to .env, then the next backend startup copies the value into the runtime
settings table.
"""
from __future__ import annotations

import os
from importlib import reload

import pytest

from mrg import main as main_module
from mrg.config import get_settings
from mrg.models import Setting


@pytest.fixture
def fresh_main(monkeypatch):
    """Reset get_settings cache and main module so lifespan re-reads env vars."""
    get_settings.cache_clear()
    reload(main_module)
    yield main_module


def test_startup_sync_copies_env_to_settings(db_session, monkeypatch, fresh_main):
    """When TELEGRAM_CHAT_ID is set in env and settings table is empty, sync."""
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123456789")

    # Re-evaluate settings to pick up the new env var
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.telegram_chat_id == "123456789"

    # Simulate what the lifespan would do
    fresh_main._sync_telegram_chat_id_from_env(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one()
    assert row.value == "123456789"

    discovered_at = db_session.query(Setting).filter(
        Setting.key == "telegram_chat_id_discovered_at"
    ).one()
    assert discovered_at.value != ""


def test_startup_sync_does_not_overwrite_existing(db_session, monkeypatch, fresh_main):
    """If settings table already has a chat_id, env var must NOT overwrite."""
    from mrg.settings import set_setting_no_audit
    set_setting_no_audit(db_session, "telegram_chat_id", "existing_chat_id")
    db_session.commit()

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "new_env_chat_id")
    get_settings.cache_clear()

    fresh_main._sync_telegram_chat_id_from_env(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one()
    assert row.value == "existing_chat_id"


def test_startup_sync_skips_when_env_empty(db_session, monkeypatch, fresh_main):
    """If env var is empty, do nothing."""
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    get_settings.cache_clear()

    fresh_main._sync_telegram_chat_id_from_env(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one_or_none()
    assert row is None
