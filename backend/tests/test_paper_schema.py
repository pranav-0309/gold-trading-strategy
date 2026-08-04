"""Tests for paper trading schema (pending_fills, paper_state)."""
from __future__ import annotations

from sqlalchemy import inspect

from mrg import db as db_module
from mrg.models import PaperState, PendingFill, UserSession  # noqa: F401  register tables


def test_pending_fills_table_exists() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("pending_fills")}
    expected = {
        "id", "schedule_ts", "candle_id", "side", "type", "units",
        "expected_fill_price", "parent_position_id", "parent_signal_id",
        "created_at", "fired_at",
    }
    assert expected.issubset(cols)


def test_paper_state_table_exists() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("paper_state")}
    expected = {
        "id", "cash_balance", "initial_capital", "start_date",
        "last_eval_at", "last_updated_at",
    }
    assert expected.issubset(cols)


def test_user_sessions_table_exists() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("user_sessions")}
    expected = {"id", "username", "expires_at", "created_at", "last_seen_at"}
    assert expected.issubset(cols)
