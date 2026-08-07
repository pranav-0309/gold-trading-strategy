"""Schema tests for the live_orders table and new positions columns."""
from __future__ import annotations

from sqlalchemy import inspect

from mrg import db as db_module
from mrg.models import LiveOrder, Position  # noqa: F401  register tables


def test_live_orders_table_exists() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("live_orders")}
    expected = {"id", "pending_fill_id", "instrument", "side", "type", "units",
                "expected_fill_price", "actual_fill_price", "oanda_order_id",
                "oanda_trade_id", "status", "placed_at", "fill_ts",
                "error_message", "created_at"}
    assert expected.issubset(cols)


def test_positions_has_oanda_order_id_column() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("positions")}
    assert "oanda_order_id" in cols
