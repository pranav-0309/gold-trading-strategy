"""Fixture tests for Phase 3 Wave 1 pure modules.

Covers ``strategy/indicators.py`` (EMA/ATR-Wilder/RSI-14), ``strategy/candles.py``
(rejection predicates), ``strategy/levels.py`` (fractal-2 swings + round numbers +
touch predicate) and ``risk/types.py`` (dataclass shapes).

All numeric expectations are hand-computed (see comments); no reference
implementation is used inside the tests.
"""

from __future__ import annotations

import pathlib

import pytest

from app.broker.base import Bar


def _bar(
    idx: int,
    open_: float,
    high: float,
    low: float,
    close: float,
    volume: int = 1,
) -> Bar:
    return Bar(time=idx, open=open_, high=high, low=low, close=close, volume=volume)


# ---------------------------------------------------------------------------
# EMA
# ---------------------------------------------------------------------------


class TestEma:
    def test_hand_computed_period3(self) -> None:
        from app.strategy.indicators import ema

        # k = 2/(3+1) = 0.5; seed = SMA(10,11,12) = 11.0
        # e1 = 13*0.5 + 11*0.5 = 12.0; e2 = 14*0.5 + 12*0.5 = 13.0
        assert ema([10.0, 11.0, 12.0, 13.0, 14.0], 3) == pytest.approx(
            [11.0, 12.0, 13.0]
        )

    def test_hand_computed_period2(self) -> None:
        from app.strategy.indicators import ema

        # k = 2/3; seed = SMA(1,2) = 1.5
        # e1 = 3*(2/3) + 1.5*(1/3) = 2.5; e2 = 4*(2/3) + 2.5*(1/3) = 3.5
        assert ema([1.0, 2.0, 3.0, 4.0], 2) == pytest.approx([1.5, 2.5, 3.5])

    def test_exact_length_returns_single_seed(self) -> None:
        from app.strategy.indicators import ema

        assert ema([5.0, 7.0, 9.0], 3) == pytest.approx([7.0])

    def test_empty_raises(self) -> None:
        from app.strategy.indicators import ema

        with pytest.raises(ValueError):
            ema([], 3)

    def test_short_series_raises(self) -> None:
        from app.strategy.indicators import ema

        with pytest.raises(ValueError):
            ema([1.0, 2.0], 3)

    def test_bad_period_raises(self) -> None:
        from app.strategy.indicators import ema

        with pytest.raises(ValueError):
            ema([1.0, 2.0, 3.0], 0)


# ---------------------------------------------------------------------------
# ATR (Wilder)
# ---------------------------------------------------------------------------


class TestAtr:
    @staticmethod
    def _bars() -> list[Bar]:
        # TR0 = 102-98 = 4
        # TR1 = max(103-99=4, |103-100|=3, |99-100|=1) = 4
        # TR2 = max(110-102=8, |110-102|=8, |102-102|=0) = 8
        # TR3 = max(109-105=4, |109-108|=1, |105-108|=3) = 4
        # period=2: ATR0 = (4+4)/2 = 4; ATR1 = (4*1+8)/2 = 6; ATR2 = (6*1+4)/2 = 5
        return [
            _bar(0, 100.0, 102.0, 98.0, 100.0),
            _bar(1, 100.0, 103.0, 99.0, 102.0),
            _bar(2, 102.0, 110.0, 102.0, 108.0),
            _bar(3, 108.0, 109.0, 105.0, 106.0),
        ]

    def test_wilder_smoothing_pinned(self) -> None:
        from app.strategy.indicators import atr

        assert atr(self._bars(), 2) == pytest.approx([4.0, 6.0, 5.0])

    def test_flat_tr_series(self) -> None:
        from app.strategy.indicators import atr

        bars = [
            _bar(0, 100.0, 102.0, 99.0, 101.0),
            _bar(1, 101.0, 103.0, 100.0, 102.0),
            _bar(2, 102.0, 104.0, 101.0, 103.0),
        ]
        # Every TR = 3 -> ATR flat at 3.
        assert atr(bars, 2) == pytest.approx([3.0, 3.0])

    def test_empty_raises(self) -> None:
        from app.strategy.indicators import atr

        with pytest.raises(ValueError):
            atr([], 14)

    def test_short_series_raises(self) -> None:
        from app.strategy.indicators import atr

        with pytest.raises(ValueError):
            atr(self._bars()[:1], 2)

    def test_bad_period_raises(self) -> None:
        from app.strategy.indicators import atr

        with pytest.raises(ValueError):
            atr(self._bars(), 0)


# ---------------------------------------------------------------------------
# RSI-14 (Wilder, default period parameterized in tests)
# ---------------------------------------------------------------------------


class TestRsi:
    def test_mixed_hand_computed(self) -> None:
        from app.strategy.indicators import rsi

        # closes [10,11,10,11], period 2: changes +1,-1,+1
        # first window gains [1,0] -> avg_g 0.5; losses [0,1] -> avg_l 0.5
        # RS=1 -> RSI=50. Next: avg_g=(0.5+1)/2=0.75, avg_l=(0.5+0)/2=0.25
        # RS=3 -> RSI=75.
        assert rsi([10.0, 11.0, 10.0, 11.0], 2) == pytest.approx([50.0, 75.0])

    def test_all_gains_is_100(self) -> None:
        from app.strategy.indicators import rsi

        assert rsi([44.0, 45.0, 46.0, 47.0], 2) == pytest.approx([100.0, 100.0])

    def test_all_losses_is_0(self) -> None:
        from app.strategy.indicators import rsi

        assert rsi([47.0, 46.0, 45.0, 44.0], 2) == pytest.approx([0.0, 0.0])

    def test_flat_is_50(self) -> None:
        from app.strategy.indicators import rsi

        assert rsi([10.0, 10.0, 10.0, 10.0], 2) == pytest.approx([50.0, 50.0])

    def test_empty_raises(self) -> None:
        from app.strategy.indicators import rsi

        with pytest.raises(ValueError):
            rsi([], 14)

    def test_short_series_raises(self) -> None:
        from app.strategy.indicators import rsi

        with pytest.raises(ValueError):
            rsi([10.0, 11.0], 14)

    def test_bad_period_raises(self) -> None:
        from app.strategy.indicators import rsi

        with pytest.raises(ValueError):
            rsi([10.0, 11.0, 12.0], 0)


# ---------------------------------------------------------------------------
# Candles
# ---------------------------------------------------------------------------


class TestRejectionCandles:
    def test_bullish_rejection(self) -> None:
        from app.strategy.candles import is_bearish_rejection, is_bullish_rejection

        # range=10, lower wick = min(102,108)-100 = 2 -> 20% -> not rejection
        assert is_bullish_rejection(102.0, 110.0, 100.0, 108.0) is False
        # lower wick = min(105,108)-100 = 5 -> 50% and close top half -> True
        assert is_bullish_rejection(105.0, 110.0, 100.0, 108.0) is True
        assert is_bearish_rejection(105.0, 110.0, 100.0, 108.0) is False

    def test_bearish_rejection(self) -> None:
        from app.strategy.candles import is_bearish_rejection, is_bullish_rejection

        # upper wick = 110-max(105,102) = 5 -> 50%, close bottom half -> True
        assert is_bearish_rejection(105.0, 110.0, 100.0, 102.0) is True
        assert is_bullish_rejection(105.0, 110.0, 100.0, 102.0) is False

    def test_boundary_wick_exactly_40pct(self) -> None:
        from app.strategy.candles import is_bearish_rejection, is_bullish_rejection

        # range = 10; lower wick exactly 4.0 (40%), close in top half.
        assert is_bullish_rejection(104.0, 110.0, 100.0, 109.0) is True
        # upper wick exactly 4.0 (40%), close in bottom half.
        assert is_bearish_rejection(106.0, 110.0, 100.0, 101.0) is True
        # just under 40%: lower wick 3.9 -> False
        assert is_bullish_rejection(103.9, 110.0, 100.0, 109.0) is False

    def test_close_must_be_in_right_half(self) -> None:
        from app.strategy.candles import is_bearish_rejection, is_bullish_rejection

        # Big lower wick but close in bottom half -> not bullish.
        assert is_bullish_rejection(101.0, 110.0, 100.0, 102.0) is False
        # Big upper wick but close in top half -> not bearish.
        assert is_bearish_rejection(109.0, 110.0, 100.0, 108.0) is False

    def test_zero_range_safe(self) -> None:
        from app.strategy.candles import is_bearish_rejection, is_bullish_rejection

        assert is_bullish_rejection(100.0, 100.0, 100.0, 100.0) is False
        assert is_bearish_rejection(100.0, 100.0, 100.0, 100.0) is False


# ---------------------------------------------------------------------------
# Levels
# ---------------------------------------------------------------------------


class TestLevels:
    @staticmethod
    def _swing_bars() -> list[Bar]:
        highs = [100.0, 102.0, 101.0, 105.0, 103.0, 102.0, 101.0]
        lows = [90.0, 89.0, 88.0, 85.0, 87.0, 88.0, 89.0]
        return [
            _bar(i, 90.0, h, low, 92.0)
            for i, (h, low) in enumerate(zip(highs, lows, strict=True))
        ]

    def test_swing_high_fractal2(self) -> None:
        from app.strategy.levels import find_swing_highs

        assert find_swing_highs(self._swing_bars()) == pytest.approx([105.0])

    def test_swing_low_fractal2(self) -> None:
        from app.strategy.levels import find_swing_lows

        assert find_swing_lows(self._swing_bars()) == pytest.approx([85.0])

    def test_no_swing_on_short_series(self) -> None:
        from app.strategy.levels import find_swing_highs, find_swing_lows

        short = self._swing_bars()[:4]
        assert find_swing_highs(short) == []
        assert find_swing_lows(short) == []

    def test_round_number_levels_every_10(self) -> None:
        from app.strategy.levels import find_levels

        bars = [_bar(0, 1996.0, 2012.0, 1995.0, 2005.0)]
        levels = find_levels(bars, lookback=60, round_step=10.0)
        assert 2000.0 in levels
        assert 2010.0 in levels
        assert 1995.0 not in levels  # non-multiples are never synthesized

    def test_find_levels_empty(self) -> None:
        from app.strategy.levels import find_levels

        assert find_levels([]) == []

    def test_is_near_level_boundary(self) -> None:
        from app.strategy.levels import is_near_level

        atr = 4.0
        # tolerance = 0.25 * 4 = 1.0; distance exactly 1.0 -> touch.
        assert is_near_level(2001.0, [2000.0], atr) is True
        assert is_near_level(2000.0, [2000.0], atr) is True
        # distance 1.01 -> outside.
        assert is_near_level(2001.01, [2000.0], atr) is False
        assert is_near_level(1998.99, [2000.0], atr) is False

    def test_is_near_level_empty_or_bad_atr(self) -> None:
        from app.strategy.levels import is_near_level

        assert is_near_level(2000.0, [], 4.0) is False
        with pytest.raises(ValueError):
            is_near_level(2000.0, [2000.0], 0.0)
        with pytest.raises(ValueError):
            is_near_level(2000.0, [2000.0], -1.0)


# ---------------------------------------------------------------------------
# risk/types.py shapes
# ---------------------------------------------------------------------------


class TestRiskTypes:
    def test_violation_shape(self) -> None:
        from app.risk.types import Violation

        v = Violation(gate="daily_loss", observed=4.01, threshold=4.0, action="halt")
        assert v.gate == "daily_loss"
        assert v.observed == pytest.approx(4.01)
        assert v.threshold == pytest.approx(4.0)
        assert v.action == "halt"

    def test_sizing_result_veto_optional(self) -> None:
        from app.risk.types import SizingResult, Violation

        ok = SizingResult(lots=0.12, risk_usd=100.0, sl_distance=8.33, veto=None)
        assert ok.veto is None
        vetoed = SizingResult(
            lots=0.0,
            risk_usd=0.0,
            sl_distance=8.33,
            veto=Violation(
                gate="open_risk", observed=3.5, threshold=3.0, action="veto"
            ),
        )
        assert vetoed.veto is not None
        assert vetoed.veto.gate == "open_risk"

    def test_bar_sequence_alias_compatible_with_broker_bar(self) -> None:
        from app.risk.types import BarSeries

        bars: BarSeries = [_bar(0, 1.0, 2.0, 0.5, 1.5)]
        assert bars[0].close == pytest.approx(1.5)


# ---------------------------------------------------------------------------
# Purity: no forbidden imports in risk/strategy pure modules
# ---------------------------------------------------------------------------


def test_pure_modules_have_no_forbidden_imports() -> None:
    backend = pathlib.Path(__file__).resolve().parent.parent
    pure_files = [
        backend / "app" / "risk" / "types.py",
        backend / "app" / "strategy" / "indicators.py",
        backend / "app" / "strategy" / "candles.py",
        backend / "app" / "strategy" / "levels.py",
        backend / "app" / "strategy" / "regime.py",
    ]
    forbidden = ("MetaTrader5", "pymongo", "motor", "fastapi", "backtrader")
    for path in pure_files:
        src = path.read_text(encoding="utf-8")
        for lib in forbidden:
            assert lib not in src, f"{path.name} must not reference {lib}"


# ---------------------------------------------------------------------------
# ADX (Wilder) — appended, hand-computed
# ---------------------------------------------------------------------------


class TestAdx:
    @staticmethod
    def _bars() -> list[Bar]:
        # period=2; DM/TR per bar (i=1..4):
        # +DM=[2,1,0,0], -DM=[0,0,2,1], TR=[3,2,3,2]
        # seed sums (i=1,2): tr=5, +dm=3, -dm=0 -> DX0=100
        # i=2: tr=5-2.5+3=5.5, +dm=3-1.5+0=1.5, -dm=0+2=2
        #      -> DX=14.285714; i=3: tr=4.75, +dm=0.75, -dm=2 -> DX=45.454545
        # ADX0 = mean(100, 14.285714) = 57.142857
        # ADX1 = (57.142857 + 45.454545)/2 = 51.298701
        return [
            _bar(0, 10.0, 11.0, 9.0, 10.0),
            _bar(1, 10.0, 13.0, 11.0, 12.0),
            _bar(2, 12.0, 14.0, 12.0, 13.0),
            _bar(3, 13.0, 12.0, 10.0, 11.0),
            _bar(4, 11.0, 11.0, 9.0, 10.0),
        ]

    def test_wilder_hand_computed(self) -> None:
        from app.strategy.indicators import adx

        assert adx(self._bars(), 2) == pytest.approx(
            [57.142857, 51.298701], abs=1e-4
        )

    def test_flat_series_is_zero(self) -> None:
        from app.strategy.indicators import adx

        bars = [_bar(i, 10.0, 11.0, 9.0, 10.0) for i in range(5)]
        assert adx(bars, 2) == pytest.approx([0.0, 0.0])

    def test_empty_raises(self) -> None:
        from app.strategy.indicators import adx

        with pytest.raises(ValueError):
            adx([], 14)

    def test_short_series_raises(self) -> None:
        from app.strategy.indicators import adx

        with pytest.raises(ValueError):
            adx(self._bars()[:3], 2)

    def test_bad_period_raises(self) -> None:
        from app.strategy.indicators import adx

        with pytest.raises(ValueError):
            adx(self._bars(), 0)
