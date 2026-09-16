"""Fractional-Kelly calculator tests (plan §5.2, §12 Kelly row)."""

from __future__ import annotations

import pytest

from app.risk.kelly import KellyTrade, kelly_risk_pct

DAY_MS = 86_400_000
NOW = 1_800_000_000_000  # fixed reference "now" in ms


def _wins(n: int, pnl: float = 200.0, start_ms: int = NOW - 10 * DAY_MS) -> list[KellyTrade]:
    return [KellyTrade(pnl=pnl, closed_at_ms=start_ms + i * DAY_MS) for i in range(n)]


def _losses(n: int, pnl: float = -100.0, start_ms: int = NOW - 10 * DAY_MS) -> list[KellyTrade]:
    return [KellyTrade(pnl=pnl, closed_at_ms=start_ms + i * DAY_MS) for i in range(n)]


def test_fewer_than_20_trades_falls_back_to_cap() -> None:
    trades = _wins(10) + _losses(9)
    assert kelly_risk_pct(trades, kelly_fraction=0.25, risk_cap_pct=1.0, now_ms=NOW) == 1.0


def test_empty_history_falls_back_to_cap() -> None:
    assert kelly_risk_pct([], kelly_fraction=0.25, risk_cap_pct=1.0, now_ms=NOW) == 1.0


def test_window_exact_fraction_20_trades() -> None:
    # 12 wins of +200, 8 losses of -100 → p=0.6, b=2.0 → f=0.4 → 0.25*0.4=0.1 → 10%? No:
    # f as equity fraction 0.1 → 10.0 pct, capped by risk_cap_pct=1.0 → 1.0.
    # Use a weak edge so the fraction lands below the cap: 11 wins +100, 9 losses -100
    # → p=0.55, b=1.0 → f=0.1 → quarter → 0.025 → 2.5 pct → capped to 1.0.
    # Uncapped check instead: cap 100 → expect 2.5.
    trades = _wins(11, pnl=100.0) + _losses(9, pnl=-100.0)
    got = kelly_risk_pct(trades, kelly_fraction=0.25, risk_cap_pct=100.0, now_ms=NOW)
    assert got == pytest.approx(2.5)


def test_kelly_capped_by_risk_cap() -> None:
    trades = _wins(11, pnl=100.0) + _losses(9, pnl=-100.0)
    got = kelly_risk_pct(trades, kelly_fraction=0.25, risk_cap_pct=1.0, now_ms=NOW)
    assert got == 1.0


def test_sliding_window_uses_last_50() -> None:
    old = _losses(50, pnl=-100.0, start_ms=NOW - 100 * DAY_MS)
    new = _wins(30, pnl=100.0, start_ms=NOW - 50 * DAY_MS) + _losses(
        20, pnl=-100.0, start_ms=NOW - 20 * DAY_MS
    )
    # Last 50 by closed_at are the 50 new trades; the 50 old losses fall out.
    # p=0.6, b=1 → f=0.2 → quarter → 5.0.
    got = kelly_risk_pct(old + new, kelly_fraction=0.25, risk_cap_pct=100.0, now_ms=NOW)
    assert got == pytest.approx(5.0)


def test_all_wins_falls_back_to_cap_never_infinite() -> None:
    trades = _wins(30)
    assert kelly_risk_pct(trades, kelly_fraction=0.25, risk_cap_pct=1.0, now_ms=NOW) == 1.0


def test_all_losses_returns_zero() -> None:
    trades = _losses(30)
    assert kelly_risk_pct(trades, kelly_fraction=0.25, risk_cap_pct=1.0, now_ms=NOW) == 0.0


def test_breakeven_excluded_from_rate_but_counts_toward_minimum() -> None:
    # 19 real trades (10W/9L) + 1 breakeven = 20 → Kelly computed on 19.
    trades = (
        _wins(10, pnl=100.0)
        + _losses(9, pnl=-100.0)
        + [KellyTrade(pnl=0.0, closed_at_ms=NOW - DAY_MS)]
    )
    got = kelly_risk_pct(trades, kelly_fraction=1.0, risk_cap_pct=100.0, now_ms=NOW)
    # p = 10/19, b = 1 → f = 10/19 - 9/19 = 1/19 → 5.263... pct
    assert got == pytest.approx(1 / 19 * 100)


def test_only_breakevens_returns_zero() -> None:
    trades = [KellyTrade(pnl=0.0, closed_at_ms=NOW - i * DAY_MS) for i in range(20)]
    assert kelly_risk_pct(trades, kelly_fraction=0.25, risk_cap_pct=1.0, now_ms=NOW) == 0.0


def test_trades_older_than_12_months_ignored() -> None:
    stale = _wins(30, start_ms=NOW - 400 * DAY_MS)
    assert kelly_risk_pct(stale, kelly_fraction=0.25, risk_cap_pct=1.0, now_ms=NOW) == 1.0


def test_stale_trades_excluded_from_window() -> None:
    stale = _losses(40, pnl=-100.0, start_ms=NOW - 450 * DAY_MS)
    fresh = _wins(11, pnl=100.0, start_ms=NOW - 11 * DAY_MS) + _losses(
        9, pnl=-100.0, start_ms=NOW - 2 * DAY_MS
    )
    got = kelly_risk_pct(stale + fresh, kelly_fraction=1.0, risk_cap_pct=100.0, now_ms=NOW)
    assert got == pytest.approx(10.0)  # full Kelly f=0.1 → 10 pct


def test_negative_kelly_floored_at_zero() -> None:
    # 8 wins +100, 12 losses -100 → p=0.4, b=1 → f=-0.2 → 0.
    trades = _wins(8, pnl=100.0) + _losses(12, pnl=-100.0)
    assert kelly_risk_pct(trades, kelly_fraction=0.25, risk_cap_pct=1.0, now_ms=NOW) == 0.0
