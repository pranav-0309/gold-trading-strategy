"""add live_orders table + oanda_order_id on positions

Phase 3 live trading: live_orders tracks every real OANDA order. id is
the idempotency key sent in clientExtensions. oanda_order_id on positions
links a position to its OANDA trade for stop-loss modifications.

Revision ID: 0005_live_orders
Revises: 0004_user_sessions
Create Date: 2026-08-07
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0005_live_orders"
down_revision: Union[str, None] = "0004_user_sessions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "live_orders",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("pending_fill_id", sa.Text, nullable=True),
        sa.Column("instrument", sa.Text, nullable=False),
        sa.Column("side", sa.Text, nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("units", sa.Integer, nullable=False),
        sa.Column("expected_fill_price", sa.Float, nullable=True),
        sa.Column("actual_fill_price", sa.Float, nullable=True),
        sa.Column("oanda_order_id", sa.Text, nullable=True),
        sa.Column("oanda_trade_id", sa.Text, nullable=True),
        sa.Column("status", sa.Text, nullable=False, server_default="PENDING"),
        sa.Column("placed_at", sa.Text, nullable=True),
        sa.Column("fill_ts", sa.Text, nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.ForeignKeyConstraint(["pending_fill_id"], ["pending_fills.id"]),
    )
    op.create_index("idx_live_orders_status", "live_orders", ["status", "created_at"])
    op.create_index("idx_live_orders_oanda_order_id", "live_orders", ["oanda_order_id"])

    with op.batch_alter_table("positions") as batch:
        batch.add_column(sa.Column("oanda_order_id", sa.Text, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("positions") as batch:
        batch.drop_column("oanda_order_id")
    op.drop_index("idx_live_orders_oanda_order_id", "live_orders")
    op.drop_index("idx_live_orders_status", "live_orders")
    op.drop_table("live_orders")
