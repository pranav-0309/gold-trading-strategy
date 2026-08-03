"""Tests for the regime state machine and indicator helpers."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from mrg.strategy.indicators import atr, change_over, dxy_above_50sma, sma
from mrg.strategy.regime import (
    DailyIndicators,
    RegimeStateMachine,
    evaluate_regime,
)


def test_sma_basic() -> None:
    assert sma([1, 2, 3, 4, 5], 5) == 3.0
    assert sma([1, 2, 3], 5) is None
    assert sma([5, 4, 3, 2, 1], 3) == 2.0


def test_change_over() -> None:
    assert change_over([1, 2, 3, 4, 5], 4) == 4.0
    assert change_over([5], 1) is None


def test_dxy_above_50sma() -> None:
    series = [100.0] * 49 + [110.0]
    assert dxy_above_50sma(series) is True
    series2 = [100.0] * 50 + [90.0]
    assert dxy_above_50sma(series2) is False
    assert dxy_above_50sma([100.0] * 10) is None


def test_atr_wilder_smoothing_matches_known_value() -> None:
    # Construct 20 1.0-range candles; Wilder ATR(14) should be 1.0.
    candles = [
        type("C", (), {"open": 0.0, "high": h, "low": l, "close": c})()
        for h, l, c in [(1.0, 0.0, 0.5)] * 20
    ]
    a = atr(candles, period=14)
    assert a is not None
    assert abs(a - 1.0) < 1e-6


def test_evaluate_regime_bull_when_all_three_bullish() -> None:
    d = date(2026, 8, 1)
    # TIPS falling: real yields falling -> gold bullish
    tips_history = [2.0 - 0.04 * i for i in range(25)]
    # DXY below 50-day SMA: gold bullish
    dxy_history = [100.0] * 49 + [95.0]
    # VIX > 25 (and not in the bearish regime): gold bullish
    vix_history = [10.0] * 4 + [30.0, 30.0]
    ind = DailyIndicators(
        date=d,
        tips_value=tips_history[-1],
        tips_history=tips_history,
        dxy_value=dxy_history[-1],
        dxy_history=dxy_history,
        vix_value=vix_history[-1],
        vix_history=vix_history,
    )
    ev = evaluate_regime(ind)
    assert ev.state == "BULL"
    assert ev.tips_bullish is True
    assert ev.dxy_bullish is True
    assert ev.vix_bullish is True


def test_evaluate_regime_bear_when_all_three_bearish() -> None:
    d = date(2026, 8, 1)
    # TIPS rising: real yields rising -> gold bearish
    tips_history = [1.0 + 0.05 * i for i in range(25)]
    # DXY above 50-day SMA: gold bearish
    dxy_history = [90.0] * 49 + [110.0]
    # VIX < 15 AND falling: gold bearish
    vix_history = [18.0] * 4 + [12.0, 11.0]
    ind = DailyIndicators(
        date=d,
        tips_value=tips_history[-1],
        tips_history=tips_history,
        dxy_value=dxy_history[-1],
        dxy_history=dxy_history,
        vix_value=vix_history[-1],
        vix_history=vix_history,
    )
    ev = evaluate_regime(ind)
    assert ev.state == "BEAR"
    assert ev.tips_bullish is False
    assert ev.dxy_bullish is False
    assert ev.vix_bullish is False


def test_evaluate_regime_mixed_when_one_bull_two_bear() -> None:
    d = date(2026, 8, 1)
    tips_history = [1.0 - 0.05 * i for i in range(25)]  # bullish
    dxy_history = [90.0] * 49 + [110.0]  # bearish
    vix_history = [18.0] * 4 + [12.0, 11.0]  # bearish
    ind = DailyIndicators(
        date=d,
        tips_value=tips_history[-1],
        tips_history=tips_history,
        dxy_value=dxy_history[-1],
        dxy_history=dxy_history,
        vix_value=vix_history[-1],
        vix_history=vix_history,
    )
    ev = evaluate_regime(ind)
    assert ev.state == "MIXED"


def test_regime_state_machine_two_day_hysteresis() -> None:
    sm = RegimeStateMachine()
    d1 = date(2026, 8, 1)
    # Construct inputs that are unambiguously BULL and BEAR per the regime rules.
    bull = DailyIndicators(
        date=d1,
        tips_value=1.0,
        tips_history=[2.0 - 0.04 * i for i in range(25)],  # falling -> bull
        dxy_value=95.0,
        dxy_history=[100.0] * 49 + [95.0],  # below SMA -> bull
        vix_value=30.0,
        vix_history=[10.0] * 4 + [30.0, 30.0],  # > 25 -> bull, not bear
    )
    ev1 = sm.step(bull)
    assert ev1.state == "MIXED"  # first call; raw BULL but not yet persistent
    assert ev1.persistent_days == 1

    # Step with bear-input: BULL streak broken; raw is BEAR but machine stays MIXED.
    bear = DailyIndicators(
        date=d1 + timedelta(days=1),
        tips_value=2.0,
        tips_history=[1.0 + 0.05 * i for i in range(25)],  # rising -> bear
        dxy_value=110.0,
        dxy_history=[90.0] * 49 + [110.0],  # above SMA -> bear
        vix_value=12.0,
        vix_history=[18.0] * 4 + [12.0, 11.0],  # < 15 and falling -> bear
    )
    ev2 = sm.step(bear)
    assert ev2.state == "MIXED"
    assert ev2.persistent_days == 1  # new BEAR streak, day 1

    # Step with the same bear input again: BEAR seen twice -> state flips.
    bear2 = DailyIndicators(
        date=d1 + timedelta(days=2),
        tips_value=2.0,
        tips_history=bear.tips_history,
        dxy_value=110.0,
        dxy_history=bear.dxy_history,
        vix_value=12.0,
        vix_history=bear.vix_history,
    )
    ev3 = sm.step(bear2)
    assert ev3.state == "BEAR"
    assert ev3.persistent_days == 2
