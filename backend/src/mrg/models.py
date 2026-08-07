"""SQLAlchemy 2.0 ORM models. Schema mirrors docs/ARCHITECTURE.md §3 (canonical DDL)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Index, Integer, String, Text, Float
from sqlalchemy.orm import Mapped, mapped_column

from mrg.db import Base


class Candle(Base):
    __tablename__ = "candles"

    instrument: Mapped[str] = mapped_column(Text, primary_key=True)
    granularity: Mapped[str] = mapped_column(Text, primary_key=True)
    timestamp: Mapped[str] = mapped_column(Text, primary_key=True)  # ISO8601 UTC
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (Index("idx_candles_ts", "instrument", "granularity", "timestamp"),)


class DailyIndicator(Base):
    __tablename__ = "daily_indicators"

    indicator: Mapped[str] = mapped_column(Text, primary_key=True)  # 'DXY' | 'TIPS10Y' | 'VIX'
    date: Mapped[str] = mapped_column(Text, primary_key=True)  # ISO8601 date
    value: Mapped[float] = mapped_column(Float, nullable=False)
    extra_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    stale_since: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class Event(Base):
    __tablename__ = "events"

    date: Mapped[str] = mapped_column(Text, primary_key=True)
    time_uae: Mapped[str] = mapped_column(Text, primary_key=True)  # 'HH:MM'
    type: Mapped[str] = mapped_column(Text, primary_key=True)  # 'FOMC' | 'CPI' | 'NFP' | 'PCE' | 'ECB'
    name: Mapped[str] = mapped_column(Text, nullable=False)
    fetched_at: Mapped[str] = mapped_column(Text, nullable=False)


class RegimeState(Base):
    __tablename__ = "regime_state"

    date: Mapped[str] = mapped_column(Text, primary_key=True)
    state: Mapped[str] = mapped_column(Text, nullable=False)  # 'BULL' | 'BEAR' | 'MIXED'
    tips_bullish: Mapped[int] = mapped_column(Integer, nullable=False)
    dxy_bullish: Mapped[int] = mapped_column(Integer, nullable=False)
    vix_bullish: Mapped[int] = mapped_column(Integer, nullable=False)
    persistent_days: Mapped[int] = mapped_column(Integer, nullable=False)
    tips_value: Mapped[float] = mapped_column(Float, nullable=False)
    dxy_value: Mapped[float] = mapped_column(Float, nullable=False)
    dxy_sma: Mapped[float] = mapped_column(Float, nullable=False)
    vix_value: Mapped[float] = mapped_column(Float, nullable=False)
    vix_5d_change: Mapped[float] = mapped_column(Float, nullable=False)
    tips_20d_change: Mapped[float] = mapped_column(Float, nullable=False)


class Signal(Base):
    __tablename__ = "signals"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    timestamp: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    fired: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    context_json: Mapped[str] = mapped_column(Text, nullable=False)
    position_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class Position(Base):
    __tablename__ = "positions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    opened_at: Mapped[str] = mapped_column(Text, nullable=False)
    closed_at: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    original_units: Mapped[int] = mapped_column(Integer, nullable=False)
    remaining_units: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    exit_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    initial_stop: Mapped[float] = mapped_column(Float, nullable=False)
    current_stop: Mapped[float] = mapped_column(Float, nullable=False)
    trim_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    realized_pnl: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    oanda_order_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="paper")
    regime_at_entry: Mapped[str] = mapped_column(Text, nullable=False)
    regime_at_exit: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    run_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("idx_positions_run_id", "run_id"),)


class Trade(Base):
    __tablename__ = "trades"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    position_id: Mapped[str] = mapped_column(Text, nullable=False)
    opened_at: Mapped[str] = mapped_column(Text, nullable=False)
    closed_at: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    exit_price: Mapped[float] = mapped_column(Float, nullable=False)
    pnl: Mapped[float] = mapped_column(Float, nullable=False)
    fees: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="paper")
    r_multiple: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    regime_at_entry: Mapped[str] = mapped_column(Text, nullable=False)
    regime_at_exit: Mapped[str] = mapped_column(Text, nullable=False)
    exit_reason: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("idx_trades_closed_at", "closed_at"),
        Index("idx_trades_run_id", "run_id"),
    )


class BacktestRun(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    started_at: Mapped[str] = mapped_column(Text, nullable=False)
    completed_at: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    config_json: Mapped[str] = mapped_column(Text, nullable=False)
    metrics_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[str] = mapped_column(Text, nullable=False)
    component: Mapped[str] = mapped_column(Text, nullable=False)
    level: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    context_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("idx_audit_ts", "timestamp"),)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)


class PendingFill(Base):
    """A pending fill scheduled to fire at the next 4H candle's open."""
    __tablename__ = "pending_fills"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    schedule_ts: Mapped[str] = mapped_column(Text, nullable=False)
    candle_id: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_fill_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    parent_position_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    parent_signal_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    fired_at: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("idx_pending_fills_schedule", "schedule_ts", "fired_at"),)


class PaperState(Base):
    """Singleton row tracking paper-trading cash balance and lifecycle."""
    __tablename__ = "paper_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cash_balance: Mapped[float] = mapped_column(Float, nullable=False)
    initial_capital: Mapped[float] = mapped_column(Float, nullable=False)
    start_date: Mapped[str] = mapped_column(Text, nullable=False)
    last_eval_at: Mapped[str] = mapped_column(Text, nullable=False)
    last_updated_at: Mapped[str] = mapped_column(Text, nullable=False)


class UserSession(Base):
    """HTTP cookie session for the dashboard."""
    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    username: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    last_seen_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (Index("idx_user_sessions_expires", "expires_at"),)


class LiveOrder(Base):
    """A real OANDA order placed in live mode. id is the idempotency key."""
    __tablename__ = "live_orders"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # UUIDv4 = idempotency
    pending_fill_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    instrument: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_fill_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    actual_fill_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    oanda_order_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    oanda_trade_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="PENDING")
    placed_at: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    fill_ts: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        Index("idx_live_orders_status", "status", "created_at"),
        Index("idx_live_orders_oanda_order_id", "oanda_order_id"),
    )
