"""Tests for Phase 3 step 2: ``strategy/params.py`` + ``strategy/detector.py``.

Detector contract (plan §6): pure evaluation over aligned closed-bar arrays
(H4, H1, M15) returning either a setup (bias, direction, trigger price,
ATR-at-trigger, reason codes) or "no setup" with machine-readable reasons.
The M15 trigger bar must be closed — forming bars are always rejected.
"""

from __future__ import annotations

import pathlib

import pytest

from app.broker.base import Bar


def _bar(idx: int, o: float, h: float, lo: float, c: float) -> Bar:
    return Bar(time=idx, open=o, high=h, low=lo, close=c, volume=1)


def _trend(n: int, start: float, step: float, rng: float) -> list[Bar]:
    """Monotonic bar series: close = start + i * step, range ``rng``."""
    bars: list[Bar] = []
    prev = start - step
    for i in range(n):
        c = start + i * step
        bars.append(_bar(i, prev, max(prev, c) + rng / 2, min(prev, c) - rng / 2, c))
        prev = c
    return bars


def _h1_span(n: int = 65, lo: float = 1995.0, hi: float = 2005.0) -> list[Bar]:
    """Sawtooth H1 series spanning [lo, hi] (period 20), range 2."""
    bars: list[Bar] = []
    prev = lo
    for i in range(n):
        frac = abs(((i % 20) - 10) / 10)
        c = lo + (hi - lo) * frac
        bars.append(_bar(i, prev, max(prev, c) + 1.0, min(prev, c) - 1.0, c))
        prev = c
    return bars


def _m15_alt(start: float, n_bars: int = 15, step: float = 1.0, rng: float = 2.0) -> list[Bar]:
    """Alternating M15 series (+step, -step, ...); RSI-14 over it is exactly 50."""
    bars: list[Bar] = []
    prev = start
    for i in range(n_bars):
        c = prev + (step if i % 2 == 0 else -step)
        bars.append(_bar(i, prev, max(prev, c) + rng / 2, min(prev, c) - rng / 2, c))
        prev = c
    return bars


def _h4_long() -> list[Bar]:
    return _trend(60, 2000.0, 2.0, 3.0)


def _h4_short() -> list[Bar]:
    return _trend(60, 2050.0, -2.0, 3.0)


def _trigger_long(prev_close: float = 2000.0) -> Bar:
    # Range 3, lower wick 1.8 (>= 40%), close in top half, +0.2 up.
    return _bar(15, prev_close - 0.2, prev_close + 1.0, prev_close - 2.0, prev_close + 0.2)


def _trigger_short(prev_close: float = 2000.0) -> Bar:
    # Range 3, upper wick 1.8 (>= 40%), close in bottom half, -0.2 down.
    return _bar(15, prev_close + 0.2, prev_close + 2.0, prev_close - 1.0, prev_close - 0.2)


# ---------------------------------------------------------------------------
# StrategyParams
# ---------------------------------------------------------------------------


class TestStrategyParams:
    def test_defaults_match_plan(self) -> None:
        from app.strategy.params import StrategyParams

        p = StrategyParams()
        assert p.version == "1"
        assert (p.ema_fast, p.ema_slow) == (20, 50)
        assert p.ema_min_separation_atr == pytest.approx(0.05)
        assert p.rsi_period == 14
        assert (p.rsi_long_min, p.rsi_long_max) == pytest.approx((45.0, 70.0))
        assert (p.rsi_short_min, p.rsi_short_max) == pytest.approx((30.0, 55.0))
        assert p.level_lookback == 60
        assert p.round_step == pytest.approx(10.0)
        assert p.level_touch_atr == pytest.approx(0.25)
        assert p.wick_fraction == pytest.approx(0.40)
        assert p.atr_period == 14
        assert p.atr_sl_multiplier == pytest.approx(1.5)
        assert p.risk_reward == pytest.approx(2.0)

    def test_invalid_params_raise(self) -> None:
        from app.strategy.params import StrategyParams

        with pytest.raises(ValueError):
            StrategyParams(version="")
        with pytest.raises(ValueError):
            StrategyParams(ema_fast=50, ema_slow=50)
        with pytest.raises(ValueError):
            StrategyParams(ema_fast=0, ema_slow=50)
        with pytest.raises(ValueError):
            StrategyParams(rsi_period=0)
        with pytest.raises(ValueError):
            StrategyParams(rsi_long_min=70.0, rsi_long_max=45.0)
        with pytest.raises(ValueError):
            StrategyParams(rsi_short_min=-1.0, rsi_short_max=55.0)
        with pytest.raises(ValueError):
            StrategyParams(rsi_long_min=45.0, rsi_long_max=101.0)
        with pytest.raises(ValueError):
            StrategyParams(level_lookback=0)
        with pytest.raises(ValueError):
            StrategyParams(round_step=0.0)
        with pytest.raises(ValueError):
            StrategyParams(level_touch_atr=-0.1)
        with pytest.raises(ValueError):
            StrategyParams(wick_fraction=0.0)
        with pytest.raises(ValueError):
            StrategyParams(wick_fraction=1.5)
        with pytest.raises(ValueError):
            StrategyParams(atr_period=0)
        with pytest.raises(ValueError):
            StrategyParams(atr_sl_multiplier=0.0)
        with pytest.raises(ValueError):
            StrategyParams(risk_reward=-1.0)


# ---------------------------------------------------------------------------
# Accept cases
# ---------------------------------------------------------------------------


class TestAccept:
    def test_long_setup(self) -> None:
        from app.strategy.detector import evaluate

        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(_h4_long(), _h1_span(), m15)
        assert res.bias == "long"
        assert res.setup is not None
        assert res.setup.direction == "long"
        assert res.setup.bias == "long"
        assert res.setup.trigger_price == pytest.approx(2000.2)
        assert res.setup.atr_at_trigger == pytest.approx(3.0)
        assert res.reasons == ("setup-ok",)
        assert res.setup.reasons == ("setup-ok",)

    def test_short_setup(self) -> None:
        from app.strategy.detector import evaluate

        m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        res = evaluate(_h4_short(), _h1_span(), m15)
        assert res.bias == "short"
        assert res.setup is not None
        assert res.setup.direction == "short"
        assert res.setup.trigger_price == pytest.approx(1999.8)
        assert res.setup.atr_at_trigger == pytest.approx(3.0)
        assert res.reasons == ("setup-ok",)


# ---------------------------------------------------------------------------
# H4 bias rejections
# ---------------------------------------------------------------------------


class TestBias:
    def test_flat_trend_is_neutral_separation(self) -> None:
        from app.strategy.detector import evaluate

        h4 = _trend(60, 2000.0, 0.005, 3.0)
        res = evaluate(h4, _h1_span(), [*_m15_alt(2000.0), _trigger_long(2000.0)])
        assert res.bias == "neutral"
        assert res.setup is None
        assert res.reasons == ("neutral-bias", "ema-separation")

    def test_huge_min_separation_vetoes_biased_market(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(_h4_long(), _h1_span(), m15)
        assert res.setup is not None
        vetoed = evaluate(
            _h4_long(), _h1_span(), m15, StrategyParams(ema_min_separation_atr=100.0)
        )
        assert vetoed.setup is None
        assert vetoed.reasons == ("neutral-bias", "ema-separation")

    def test_zero_min_separation_allows_gentle_trend(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        h4 = _trend(60, 2000.0, 0.005, 3.0)
        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(h4, _h1_span(), m15, StrategyParams(ema_min_separation_atr=0.0))
        assert res.bias == "long"
        assert res.setup is not None

    def test_ema_cross_is_neutral(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # fast(2)/slow(3): prev diff +0.333, last diff -0.389 -> cross.
        closes = [10.0, 11.0, 12.0, 13.0, 14.0, 13.0, 10.0]
        h4 = [
            _bar(i, (closes[i - 1] if i else c) - 0.2, c + 0.5, c - 0.5, c)
            for i, c in enumerate(closes)
        ]
        params = StrategyParams(ema_fast=2, ema_slow=3, atr_period=2, rsi_period=2)
        h1 = [_bar(0, 9.0, 11.0, 8.0, 10.0), _bar(1, 10.0, 11.0, 8.0, 10.0)]
        m15 = [
            _bar(0, 10.0, 10.5, 9.5, 10.0),
            _bar(1, 10.0, 11.5, 9.8, 11.0),
            _bar(2, 11.0, 11.5, 9.8, 10.0),
            _bar(3, 10.5, 11.2, 9.0, 11.0),
        ]
        res = evaluate(h4, h1, m15, params)
        assert res.bias == "neutral"
        assert res.setup is None
        assert res.reasons == ("neutral-bias", "ema-cross")

    def test_price_below_emas_is_neutral(self) -> None:
        from app.strategy.detector import evaluate

        # 59 rising bars then one plunging close below both EMAs (ordering kept).
        h4 = _trend(59, 2000.0, 2.0, 3.0)
        h4.append(_bar(59, 2116.0, 2117.0, 2078.0, 2080.0))
        res = evaluate(h4, _h1_span(), [*_m15_alt(2000.0), _trigger_long(2000.0)])
        assert res.bias == "neutral"
        assert res.setup is None
        assert res.reasons == ("neutral-bias", "price-vs-ema-fail")

    def test_wrong_bias(self) -> None:
        from app.strategy.detector import evaluate

        # Long H4 bias but the M15 bar confirms short only.
        m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        res = evaluate(_h4_long(), _h1_span(), m15)
        assert res.bias == "long"
        assert res.setup is None
        assert res.reasons == ("wrong-bias",)


# ---------------------------------------------------------------------------
# H1 level rejections (+ touch boundary)
# ---------------------------------------------------------------------------


class TestLevels:
    def test_no_level_touch(self) -> None:
        from app.strategy.detector import evaluate

        # Trigger at 2005.2 while H1 tops out at 2000 (nearest level ~2001).
        m15 = [*_m15_alt(2005.0), _trigger_long(2005.0)]
        m15[-1] = _bar(15, 2004.8, 2006.0, 2003.0, 2005.2)
        res = evaluate(_h4_long(), _h1_span(65, 1990.0, 2000.0), m15)
        assert res.setup is None
        assert res.reasons == ("no-level-touch",)

    def test_level_touch_boundary_inclusive(self) -> None:
        from app.strategy.detector import evaluate

        # ATR is exactly 4.0 -> tolerance 1.0; trigger exactly 1.0 from 2000.
        h1 = [_bar(0, 1999.0, 2002.0, 1998.0, 2000.0)]
        base = _m15_alt(2000.0, n_bars=15, step=0.5, rng=3.5)
        trigger = _bar(15, 2000.0, 2002.0, 1998.0, 2001.0)
        res = evaluate(_h4_long(), h1, [*base, trigger])
        assert res.setup is not None
        assert res.setup.direction == "long"

    def test_level_touch_just_outside(self) -> None:
        from app.strategy.detector import evaluate

        # Shift every M15 bar +0.02: RSI/rejection/ATR identical, distance 1.02.
        h1 = [_bar(0, 1999.0, 2002.0, 1998.0, 2000.0)]
        base = _m15_alt(2000.0, n_bars=15, step=0.5, rng=3.5)
        shifted = [
            _bar(b.time, b.open + 0.02, b.high + 0.02, b.low + 0.02, b.close + 0.02)
            for b in base
        ]
        trigger = _bar(15, 2000.02, 2002.02, 1998.02, 2001.02)
        res = evaluate(_h4_long(), h1, [*shifted, trigger])
        assert res.setup is None
        assert res.reasons == ("no-level-touch",)


# ---------------------------------------------------------------------------
# M15 confirmation rejections (+ RSI/wick boundaries)
# ---------------------------------------------------------------------------


class TestConfirmation:
    def test_rsi_zone_fail(self) -> None:
        from app.strategy.detector import evaluate

        # 15 straight +1 gains -> RSI 100, outside the 45-70 long zone.
        m15 = _trend(15, 1996.0, 1.0, 2.0)
        m15.append(_bar(15, 2009.8, 2011.0, 2008.0, 2010.2))
        res = evaluate(_h4_long(), _h1_span(65, 2005.0, 2015.0), m15)
        assert res.setup is None
        assert res.reasons == ("rsi-zone-fail",)

    def test_rsi_upper_edge_inclusive(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # closes [10,11,10,11], period 2 -> RSI exactly 75 on the trigger bar.
        h4 = _trend(8, 8.0, 0.5, 1.0)
        h1 = _trend(6, 8.0, 0.4, 1.0)
        m15 = [
            _bar(0, 10.0, 10.5, 9.5, 10.0),
            _bar(1, 10.0, 11.5, 9.8, 11.0),
            _bar(2, 11.0, 11.5, 9.8, 10.0),
            _bar(3, 10.5, 11.2, 9.0, 11.0),
        ]
        ok = StrategyParams(
            ema_fast=3, ema_slow=5, atr_period=2, rsi_period=2,
            rsi_long_min=50.0, rsi_long_max=75.0, level_touch_atr=5.0,
        )
        assert evaluate(h4, h1, m15, ok).setup is not None
        narrow = StrategyParams(
            ema_fast=3, ema_slow=5, atr_period=2, rsi_period=2,
            rsi_long_min=50.0, rsi_long_max=74.99, level_touch_atr=5.0,
        )
        res = evaluate(h4, h1, m15, narrow)
        assert res.setup is None
        assert res.reasons == ("rsi-zone-fail",)

    def test_rsi_lower_edge_inclusive(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # closes [10,9,10,9], period 2 -> RSI exactly 25 on the trigger bar.
        h4 = _trend(8, 8.0, 0.5, 1.0)
        h1 = _trend(6, 8.0, 0.4, 1.0)
        m15 = [
            _bar(0, 10.0, 10.5, 9.5, 10.0),
            _bar(1, 10.0, 10.5, 8.5, 9.0),
            _bar(2, 9.0, 10.5, 8.5, 10.0),
            _bar(3, 9.5, 10.0, 8.0, 9.0),
        ]
        params = StrategyParams(
            ema_fast=3, ema_slow=5, atr_period=2, rsi_period=2,
            rsi_long_min=25.0, rsi_long_max=70.0, level_touch_atr=5.0,
        )
        assert evaluate(h4, h1, m15, params).setup is not None

    def test_no_rejection(self) -> None:
        from app.strategy.detector import evaluate

        # RSI ~52 (in zone) but the trigger has a 0.3 wick on a 2.5 range.
        m15 = [*_m15_alt(2000.0), _bar(15, 1999.3, 2001.5, 1999.0, 2000.5)]
        res = evaluate(_h4_long(), _h1_span(), m15)
        assert res.setup is None
        assert res.reasons == ("no-rejection",)

    def test_wick_boundary(self) -> None:
        from app.strategy.detector import evaluate

        highs = [100.0, 102.0, 101.0, 109.0, 103.0, 102.0, 101.0]
        lows = [99.0, 98.0, 97.0, 96.0, 95.0, 94.0, 93.0]
        h1 = [
            _bar(i, 100.0, h, lo, 102.0)
            for i, (h, lo) in enumerate(zip(highs, lows, strict=True))
        ]
        base = _m15_alt(105.0)
        # Lower wick exactly 4.0 on a 10.0 range (40%) -> rejection holds.
        ok_trigger = _bar(15, 104.0, 110.0, 100.0, 109.0)
        assert evaluate(_h4_long(), h1, [*base, ok_trigger]).setup is not None
        # Lower wick 3.9 (39%) -> no rejection.
        bad_trigger = _bar(15, 103.9, 110.0, 100.0, 109.0)
        res = evaluate(_h4_long(), h1, [*base, bad_trigger])
        assert res.setup is None
        assert res.reasons == ("no-rejection",)


# ---------------------------------------------------------------------------
# Forming bars + insufficient data + purity
# ---------------------------------------------------------------------------


class TestGuards:
    def test_forming_bar_rejected(self) -> None:
        from app.strategy.detector import evaluate

        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(_h4_long(), _h1_span(), m15, m15_forming=True)
        assert res.setup is None
        assert res.bias == "neutral"
        assert res.reasons == ("forming-bar",)

    def test_insufficient_data(self) -> None:
        from app.strategy.detector import evaluate

        full_h1 = _h1_span()
        full_m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        assert evaluate([], full_h1, full_m15).reasons == ("insufficient-data",)
        assert evaluate(_h4_long(), [], full_m15).reasons == ("insufficient-data",)
        assert evaluate(_h4_long()[:10], full_h1, full_m15).reasons == ("insufficient-data",)
        assert evaluate(_h4_long(), full_h1, full_m15[:5]).reasons == ("insufficient-data",)
        res = evaluate([], [], [])
        assert res.setup is None
        assert res.bias == "neutral"

    def test_pure_modules_have_no_forbidden_imports(self) -> None:
        backend = pathlib.Path(__file__).resolve().parent.parent
        pure_files = [
            backend / "app" / "strategy" / "params.py",
            backend / "app" / "strategy" / "detector.py",
        ]
        forbidden = ("MetaTrader5", "pymongo", "motor", "fastapi", "backtrader")
        for path in pure_files:
            src = path.read_text(encoding="utf-8")
            for lib in forbidden:
                assert lib not in src, f"{path.name} must not reference {lib}"
