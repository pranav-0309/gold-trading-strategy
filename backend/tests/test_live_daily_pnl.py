"""Tests for live daily/week/month P&L and trailing 30-day drawdown."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from mrg.live.daily_pnl import (
    check_shadow_cap,
    compute_daily_pnl,
    compute_month_pnl,
    compute_trailing_30d_dd,
    compute_week_pnl,
)
from mrg.models import Trade
from mrg.settings import set_setting


def _make_trade(db_session, *, closed_at: str, pnl: float, mode: str = "live") -> None:
    db_session.add(Trade(
        id=f"trade-{closed_at}-{pnl}", position_id="p1",
        opened_at=closed_at, closed_at=closed_at, side="LONG", units=1,
        entry_price=2000.0, exit_price=2000.0 + pnl, pnl=pnl, fees=0.0,
        regime_at_entry="BULL", regime_at_exit="BULL", exit_reason="STOP",
        mode=mode,
    ))
    db_session.commit()


def test_compute_daily_pnl_sums_live_trades_only(db_session) -> None:
    today = datetime.now(UTC).date().isoformat()
    _make_trade(db_session, closed_at=f"{today}T10:00:00+00:00", pnl=100.0, mode="live")
    _make_trade(db_session, closed_at=f"{today}T11:00:00+00:00", pnl=-50.0, mode="paper")

    assert compute_daily_pnl(db_session, today=datetime.now(UTC).date()) == 100.0


def test_compute_week_pnl_7_day_window(db_session) -> None:
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=200.0)
    old = (now - timedelta(days=10)).isoformat()
    _make_trade(db_session, closed_at=old, pnl=-999.0)

    assert compute_week_pnl(db_session, today=now.date()) == 200.0


def test_compute_month_pnl_30_day_window(db_session) -> None:
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=300.0)
    assert compute_month_pnl(db_session, today=now.date()) == 300.0


def test_compute_trailing_30d_dd_returns_zero_when_no_losses(db_session) -> None:
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=100.0)
    assert compute_trailing_30d_dd(db_session, today=now.date()) == 0.0


def test_check_shadow_cap_below_threshold_returns_cap_hit(db_session) -> None:
    set_setting(db_session, "shadow_mode", "true")
    set_setting(db_session, "shadow_daily_loss_cap_usd", "5.0")
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=-6.0)

    result = check_shadow_cap(db_session, today=now.date())

    assert result.ok is False
    assert result.reason == "shadow_cap_hit"


def test_check_shadow_cap_disabled_when_shadow_mode_false(db_session) -> None:
    set_setting(db_session, "shadow_mode", "false")
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=-100.0)

    result = check_shadow_cap(db_session, today=now.date())

    assert result.ok is True
