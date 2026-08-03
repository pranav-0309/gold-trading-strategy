"""initial schema

Matches docs/ARCHITECTURE.md §3 (canonical DDL). Creates the full v1 table set
even though Phase 0 only writes to a subset (candles, daily_indicators, events,
regime_state, audit_log). Keeping the full schema lets the dashboard query
empty tables cleanly and avoids schema-drift later.

Revision ID: 0001_initial
Revises:
Create Date: 2026-08-02 00:00:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "candles",
        sa.Column("instrument", sa.Text(), nullable=False),
        sa.Column("granularity", sa.Text(), nullable=False),
        sa.Column("timestamp", sa.Text(), nullable=False),
        sa.Column("open", sa.Float(), nullable=False),
        sa.Column("high", sa.Float(), nullable=False),
        sa.Column("low", sa.Float(), nullable=False),
        sa.Column("close", sa.Float(), nullable=False),
        sa.Column("volume", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("instrument", "granularity", "timestamp"),
    )
    op.create_index("idx_candles_ts", "candles", ["instrument", "granularity", "timestamp"])

    op.create_table(
        "daily_indicators",
        sa.Column("indicator", sa.Text(), nullable=False),
        sa.Column("date", sa.Text(), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("extra_json", sa.Text(), nullable=True),
        sa.Column("stale_since", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("indicator", "date"),
    )

    op.create_table(
        "events",
        sa.Column("date", sa.Text(), nullable=False),
        sa.Column("time_uae", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("fetched_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("date", "type"),
    )

    op.create_table(
        "regime_state",
        sa.Column("date", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("tips_bullish", sa.Integer(), nullable=False),
        sa.Column("dxy_bullish", sa.Integer(), nullable=False),
        sa.Column("vix_bullish", sa.Integer(), nullable=False),
        sa.Column("persistent_days", sa.Integer(), nullable=False),
        sa.Column("tips_value", sa.Float(), nullable=False),
        sa.Column("dxy_value", sa.Float(), nullable=False),
        sa.Column("dxy_sma", sa.Float(), nullable=False),
        sa.Column("vix_value", sa.Float(), nullable=False),
        sa.Column("vix_5d_change", sa.Float(), nullable=False),
        sa.Column("tips_20d_change", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("date"),
    )

    op.create_table(
        "signals",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("timestamp", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("fired", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("context_json", sa.Text(), nullable=False),
        sa.Column("position_id", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "positions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("opened_at", sa.Text(), nullable=False),
        sa.Column("closed_at", sa.Text(), nullable=True),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("original_units", sa.Integer(), nullable=False),
        sa.Column("remaining_units", sa.Integer(), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("exit_price", sa.Float(), nullable=True),
        sa.Column("initial_stop", sa.Float(), nullable=False),
        sa.Column("current_stop", sa.Float(), nullable=False),
        sa.Column("trim_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("realized_pnl", sa.Float(), nullable=True),
        sa.Column("regime_at_entry", sa.Text(), nullable=False),
        sa.Column("regime_at_exit", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "trades",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("position_id", sa.Text(), nullable=False),
        sa.Column("opened_at", sa.Text(), nullable=False),
        sa.Column("closed_at", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("exit_price", sa.Float(), nullable=False),
        sa.Column("pnl", sa.Float(), nullable=False),
        sa.Column("fees", sa.Float(), nullable=False, server_default="0"),
        sa.Column("r_multiple", sa.Float(), nullable=True),
        sa.Column("regime_at_entry", sa.Text(), nullable=False),
        sa.Column("regime_at_exit", sa.Text(), nullable=False),
        sa.Column("exit_reason", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["position_id"], ["positions.id"], name="fk_trades_position"),
    )
    op.create_index("idx_trades_closed_at", "trades", ["closed_at"])

    op.create_table(
        "backtest_runs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("started_at", sa.Text(), nullable=False),
        sa.Column("completed_at", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("config_json", sa.Text(), nullable=False),
        sa.Column("metrics_json", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("timestamp", sa.Text(), nullable=False),
        sa.Column("component", sa.Text(), nullable=False),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("context_json", sa.Text(), nullable=True),
    )
    op.create_index("idx_audit_ts", "audit_log", ["timestamp"])

    op.create_table(
        "settings",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    op.drop_table("settings")
    op.drop_index("idx_audit_ts", table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_table("backtest_runs")
    op.drop_index("idx_trades_closed_at", table_name="trades")
    op.drop_table("trades")
    op.drop_table("positions")
    op.drop_table("signals")
    op.drop_table("regime_state")
    op.drop_table("events")
    op.drop_table("daily_indicators")
    op.drop_index("idx_candles_ts", table_name="candles")
    op.drop_table("candles")
