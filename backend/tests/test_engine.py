"""Tests for the strategy engine, including small-account mode sizing."""

from __future__ import annotations

from mrg.strategy.engine import (
    FULL_SPEC_PARAMS,
    SMALL_ACCOUNT_PARAMS,
    compute_position_size,
    params_for_mode,
)


def test_params_for_mode_full_above_4k() -> None:
    p = params_for_mode("full", 10_000.0)
    assert p is FULL_SPEC_PARAMS
    assert p.atr_mult_stop == 1.5
    assert p.take_profit_atr_mult is None


def test_params_for_mode_small_account_below_4k() -> None:
    p = params_for_mode("full", 500.0)  # auto-switch
    assert p is SMALL_ACCOUNT_PARAMS
    assert p.atr_mult_stop == 0.1
    assert p.take_profit_atr_mult == 1.0
    assert p.max_units_cap == 50


def test_small_account_mode_explicit() -> None:
    p = params_for_mode("small_account", 100_000.0)
    assert p is SMALL_ACCOUNT_PARAMS


def test_compute_position_size_full_mode() -> None:
    # 1% of 100K = 1000 risk; stop = 1.5 * $40 = $60; 1000/60 = 16
    units = compute_position_size(100_000.0, 40.0, regime="BULL", mode="full")
    assert units == 16


def test_compute_position_size_small_account_mode_uses_01_atr_stop() -> None:
    # 1% of 200 = $2; stop = 0.1 * $40 = $4; 2/4 = 0.5 -> floored to 1 unit
    units = compute_position_size(200.0, 40.0, mode="small_account")
    assert units == 1


def test_compute_position_size_caps_at_max_units() -> None:
    units = compute_position_size(1_000_000.0, 1.0, mode="full")
    assert units == FULL_SPEC_PARAMS.max_units_cap


def test_compute_position_size_returns_zero_when_atr_invalid() -> None:
    assert compute_position_size(100_000.0, 0.0) == 0
    assert compute_position_size(0.0, 40.0) == 0


def test_small_account_hard_floor_rejects_excessive_risk() -> None:
    # At $50 account with $40 ATR, 1 unit = $40 risk = 80% of equity.
    # This violates the 2% per-trade cap and must be rejected.
    units = compute_position_size(50.0, 40.0, mode="small_account")
    assert units == 0
