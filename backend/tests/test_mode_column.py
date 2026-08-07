"""Tests for the mode column on positions and trades."""
from __future__ import annotations

from sqlalchemy import inspect

from mrg import db as db_module
from mrg.models import Trade  # noqa: F401  register tables


def test_positions_has_mode_column() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("positions")}
    assert "mode" in cols


def test_trades_has_mode_column() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("trades")}
    assert "mode" in cols


def test_mode_column_has_default_paper() -> None:
    cols = inspect(db_module.engine).get_columns("positions")
    mode_col = next(c for c in cols if c["name"] == "mode")
    assert mode_col["default"].strip("'") == "paper"
