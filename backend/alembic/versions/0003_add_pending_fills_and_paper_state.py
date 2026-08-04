"""add pending_fills and paper_state

Phase 2 paper trading: pending_fills tracks fills scheduled at next-candle-open.
paper_state tracks cash balance and lifecycle for the paper account.

Revision ID: 0003_paper_state
Revises: 0002_run_id
Create Date: 2026-08-04
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0003_paper_state"
down_revision: Union[str, None] = "0002_run_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pending_fills",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("schedule_ts", sa.Text(), nullable=False),
        sa.Column("candle_id", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("expected_fill_price", sa.Float(), nullable=True),
        sa.Column("parent_position_id", sa.Text(), nullable=True),
        sa.Column("parent_signal_id", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("fired_at", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["parent_position_id"], ["positions.id"]),
        sa.ForeignKeyConstraint(["parent_signal_id"], ["signals.id"]),
    )
    op.create_index("idx_pending_fills_schedule", "pending_fills", ["schedule_ts", "fired_at"])

    op.create_table(
        "paper_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.CheckConstraint("id = 1", name="ck_paper_state_singleton"),
        sa.Column("cash_balance", sa.Float(), nullable=False),
        sa.Column("initial_capital", sa.Float(), nullable=False),
        sa.Column("start_date", sa.Text(), nullable=False),
        sa.Column("last_eval_at", sa.Text(), nullable=False),
        sa.Column("last_updated_at", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("paper_state")
    op.drop_index("idx_pending_fills_schedule", table_name="pending_fills")
    op.drop_table("pending_fills")
