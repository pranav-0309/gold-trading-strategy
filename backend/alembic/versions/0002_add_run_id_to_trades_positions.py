"""add run_id to positions and trades

Phase 1 backtest: positions and trades rows produced by a backtest are
tagged with backtest_runs.id so the same tables can hold both live/paper
rows (run_id NULL) and backtest rows (run_id set).

Revision ID: 0002_run_id
Revises: 0001_initial
Create Date: 2026-08-02
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0002_run_id"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("positions") as batch:
        batch.add_column(sa.Column("run_id", sa.Text(), nullable=True))
        batch.create_index("idx_positions_run_id", ["run_id"])
    with op.batch_alter_table("trades") as batch:
        batch.add_column(sa.Column("run_id", sa.Text(), nullable=True))
        batch.create_index("idx_trades_run_id", ["run_id"])


def downgrade() -> None:
    with op.batch_alter_table("trades") as batch:
        batch.drop_index("idx_trades_run_id")
        batch.drop_column("run_id")
    with op.batch_alter_table("positions") as batch:
        batch.drop_index("idx_positions_run_id")
        batch.drop_column("run_id")
