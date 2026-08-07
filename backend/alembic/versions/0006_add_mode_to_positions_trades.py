"""add mode column to positions and trades

Phase 3 live trading: distinguishes paper-mode rows from live-mode rows
so /api/equity?mode=live and /api/trades?mode=live can filter correctly.
Defaults to 'paper' so all existing rows are correctly classified.

Revision ID: 0006_mode_column
Revises: 0005_live_orders
Create Date: 2026-08-07
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0006_mode_column"
down_revision: Union[str, None] = "0005_live_orders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("positions") as batch:
        batch.add_column(sa.Column("mode", sa.Text, nullable=False, server_default="paper"))
    op.create_index("idx_positions_mode_closed_at", "positions", ["mode", "closed_at"])

    with op.batch_alter_table("trades") as batch:
        batch.add_column(sa.Column("mode", sa.Text, nullable=False, server_default="paper"))
    op.create_index("idx_trades_mode", "trades", ["mode"])


def downgrade() -> None:
    op.drop_index("idx_trades_mode", "trades")
    with op.batch_alter_table("trades") as batch:
        batch.drop_column("mode")
    op.drop_index("idx_positions_mode_closed_at", "positions")
    with op.batch_alter_table("positions") as batch:
        batch.drop_column("mode")
