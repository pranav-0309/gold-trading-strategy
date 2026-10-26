"""Tests for Phase 3 step 2: ``strategy/params.py`` + ``strategy/detector.py``.

Detector contract (plan §6): pure evaluation over aligned closed-bar arrays
(H4, H1, M15) returning either a setup (bias, direction, trigger price,
ATR-at-trigger, reason codes) or "no setup" with machine-readable reasons.
The M15 trigger bar must be closed — forming bars are always rejected.
"""

from __future__ import annotations

import pathlib
from dataclasses import astuple
from datetime import UTC, datetime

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


def _m15_with_lows(lows: list[float], high: float = 2002.0) -> list[Bar]:
    """Alternating-close M15 series with per-bar lows; RSI stays in [30, 55]."""
    bars: list[Bar] = []
    prev = 2000.0
    for i, lo in enumerate(lows):
        c = 2001.0 if i % 2 == 0 else 2000.0
        bars.append(_bar(i, prev, high, lo, c))
        prev = c
    return bars


def _m15_with_highs(highs: list[float], low: float = 1998.0) -> list[Bar]:
    """Alternating-close M15 series with per-bar highs; RSI stays in [45, 70]."""
    bars: list[Bar] = []
    prev = 2000.0
    for i, hi in enumerate(highs):
        c = 1999.0 if i % 2 == 0 else 2000.0
        bars.append(_bar(i, prev, hi, low, c))
        prev = c
    return bars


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
        # Exhaustion/level knobs all default off (post-mortem RC-1 / F6 / F8).
        assert p.require_new_low_bars is None
        assert p.require_new_high_bars is None
        assert p.max_consecutive_higher_lows is None
        assert p.max_consecutive_lower_highs is None
        assert p.min_distance_from_extreme_atr is None
        assert p.reject_near_level_entries is False
        assert p.regime_gate_enabled is False
        assert p.counter_trend_enabled is False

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

    def test_invalid_filter_knobs_raise(self) -> None:
        from app.strategy.params import StrategyParams

        with pytest.raises(ValueError):
            StrategyParams(require_new_low_bars=0)
        with pytest.raises(ValueError):
            StrategyParams(require_new_high_bars=-3)
        with pytest.raises(ValueError):
            StrategyParams(max_consecutive_higher_lows=0)
        with pytest.raises(ValueError):
            StrategyParams(max_consecutive_lower_highs=-1)
        with pytest.raises(ValueError):
            StrategyParams(min_distance_from_extreme_atr=-0.1)

    def test_valid_filter_knobs_accepted(self) -> None:
        from app.strategy.params import StrategyParams

        p = StrategyParams(
            require_new_low_bars=6,
            require_new_high_bars=6,
            max_consecutive_higher_lows=3,
            max_consecutive_lower_highs=3,
            min_distance_from_extreme_atr=0.5,
            reject_near_level_entries=True,
        )
        assert p.require_new_low_bars == 6
        assert p.min_distance_from_extreme_atr == pytest.approx(0.5)
        assert p.reject_near_level_entries is True
        # Boundary values that are legal.
        StrategyParams(min_distance_from_extreme_atr=0.0)
        StrategyParams(require_new_low_bars=1)

    def test_long_book_knobs_default_off(self) -> None:
        from app.strategy.params import StrategyParams

        p = StrategyParams()
        assert p.allow_longs is True
        assert p.blocked_hours_utc == ()
        assert p.session_rsi_bands == ()

    def test_blocked_hours_validation(self) -> None:
        from app.strategy.params import StrategyParams

        assert StrategyParams(blocked_hours_utc=(0, 23)).blocked_hours_utc == (0, 23)
        with pytest.raises(ValueError, match="blocked_hours_utc"):
            StrategyParams(blocked_hours_utc=(24,))
        with pytest.raises(ValueError, match="blocked_hours_utc"):
            StrategyParams(blocked_hours_utc=(-1,))
        with pytest.raises(ValueError, match="blocked_hours_utc"):
            StrategyParams(blocked_hours_utc=(7, 7))

    def test_session_rsi_band_validation(self) -> None:
        from app.strategy.params import SessionRsiBand, StrategyParams

        band = SessionRsiBand("asian", "short", 30.0, 50.0)
        assert band.session == "asian" and band.side == "short"
        with pytest.raises(ValueError, match="session"):
            SessionRsiBand("tokyo", "short", 30.0, 50.0)
        with pytest.raises(ValueError, match="side"):
            SessionRsiBand("asian", "both", 30.0, 50.0)
        with pytest.raises(ValueError, match="min"):
            SessionRsiBand("asian", "short", -1.0, 50.0)
        with pytest.raises(ValueError, match="max"):
            SessionRsiBand("asian", "short", 30.0, 101.0)
        with pytest.raises(ValueError, match="min must be < max"):
            SessionRsiBand("asian", "short", 50.0, 30.0)
        # ``StrategyParams`` rejects a duplicate (session, side) override and a
        # non-band entry, so a silent last-wins cannot slip through.
        ok = StrategyParams(session_rsi_bands=(SessionRsiBand("asian", "long", 40.0, 60.0),))
        assert ok.session_rsi_bands[0].min == pytest.approx(40.0)
        with pytest.raises(ValueError, match="duplicate"):
            StrategyParams(
                session_rsi_bands=(
                    SessionRsiBand("asian", "long", 40.0, 60.0),
                    SessionRsiBand("asian", "long", 45.0, 65.0),
                )
            )
        with pytest.raises(ValueError, match="SessionRsiBand"):
            StrategyParams(session_rsi_bands=(("asian", 30.0, 50.0),))  # type: ignore[arg-type]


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
        assert isinstance(res.rsi, float)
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
        assert res.rsi is None

    def test_huge_min_separation_vetoes_biased_market(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(_h4_long(), _h1_span(), m15)
        assert res.setup is not None
        vetoed = evaluate(_h4_long(), _h1_span(), m15, StrategyParams(ema_min_separation_atr=100.0))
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
            _bar(b.time, b.open + 0.02, b.high + 0.02, b.low + 0.02, b.close + 0.02) for b in base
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
            ema_fast=3,
            ema_slow=5,
            atr_period=2,
            rsi_period=2,
            rsi_long_min=50.0,
            rsi_long_max=75.0,
            level_touch_atr=5.0,
        )
        assert evaluate(h4, h1, m15, ok).setup is not None
        narrow = StrategyParams(
            ema_fast=3,
            ema_slow=5,
            atr_period=2,
            rsi_period=2,
            rsi_long_min=50.0,
            rsi_long_max=74.99,
            level_touch_atr=5.0,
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
            ema_fast=3,
            ema_slow=5,
            atr_period=2,
            rsi_period=2,
            rsi_long_min=25.0,
            rsi_long_max=70.0,
            level_touch_atr=5.0,
        )
        assert evaluate(h4, h1, m15, params).setup is not None

    def test_no_rejection(self) -> None:
        from app.strategy.detector import evaluate

        # RSI ~52 (in zone) but the trigger has a 0.3 wick on a 2.5 range.
        m15 = [*_m15_alt(2000.0), _bar(15, 1999.3, 2001.5, 1999.0, 2000.5)]
        res = evaluate(_h4_long(), _h1_span(), m15)
        assert res.setup is None
        assert res.reasons == ("no-rejection",)
        assert isinstance(res.rsi, float)

    def test_wick_boundary(self) -> None:
        from app.strategy.detector import evaluate

        highs = [100.0, 102.0, 101.0, 109.0, 103.0, 102.0, 101.0]
        lows = [99.0, 98.0, 97.0, 96.0, 95.0, 94.0, 93.0]
        h1 = [
            _bar(i, 100.0, h, lo, 102.0) for i, (h, lo) in enumerate(zip(highs, lows, strict=True))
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
# Exhaustion / reversal filters (post-mortem RC-1, remediation F6)
# ---------------------------------------------------------------------------


class TestFailedLowRule:
    def test_short_blocked_when_no_recent_new_low(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # The base already printed its low (bar 5) 10 bars before the trigger,
        # and no bar afterwards undercut its own prior-10 lows -> exhausted.
        base = _m15_alt(2000.0)
        base[5] = _bar(5, base[5].open, base[5].high, 1996.0, base[5].close)
        m15 = [*base, _trigger_short(2000.0)]
        # Default (knob off) still fires: the filter, not the fixture, blocks.
        assert evaluate(_h4_short(), _h1_span(), m15).setup is not None
        res = evaluate(_h4_short(), _h1_span(), m15, StrategyParams(require_new_low_bars=10))
        assert res.setup is None
        assert res.reasons == ("no-new-extreme",)

    def test_short_allowed_on_recent_new_low(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Bars 5..9 each undercut their own prior-10 lows -> the move is still
        # making lows, so the trigger is allowed through.
        base = _m15_alt(2000.0)
        for i in range(5, 11):
            base[i] = _bar(i, base[i].open, base[i].high, 1995.0 - i, base[i].close)
        m15 = [*base, _trigger_short(2000.0)]
        res = evaluate(_h4_short(), _h1_span(), m15, StrategyParams(require_new_low_bars=10))
        assert res.setup is not None
        assert res.reasons == ("setup-ok",)

    def test_long_blocked_when_no_recent_new_high(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(_h4_long(), _h1_span(), m15, StrategyParams(require_new_high_bars=10))
        assert res.setup is None
        assert res.reasons == ("no-new-extreme",)

    def test_long_allowed_on_recent_new_high(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        base = _m15_alt(2000.0)
        for i in range(5, 11):
            base[i] = _bar(i, base[i].open, 2005.0 + i, base[i].low, base[i].close)
        m15 = [*base, _trigger_long(2000.0)]
        res = evaluate(_h4_long(), _h1_span(), m15, StrategyParams(require_new_high_bars=10))
        assert res.setup is not None

    def test_mirrored_knob_does_not_affect_other_side(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Only the short knob set: a long setup must be untouched.
        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(_h4_long(), _h1_span(), m15, StrategyParams(require_new_low_bars=10))
        assert res.setup is not None

    def test_zero_evidence_is_not_exhaustion(self) -> None:
        from app.strategy.detector import _no_new_extreme_bars

        # ``trigger_idx <= bars`` leaves no bars behind the trigger to prove the
        # extreme stopped extending -> not exhausted (the old empty ``any()``
        # would have blocked the setup with zero evidence).
        lows = [
            _bar(0, 10.0, 11.0, 9.0, 10.0),
            _bar(1, 10.0, 11.0, 8.0, 9.0),  # the pre-trigger low
            _bar(2, 9.0, 10.5, 8.5, 10.0),  # trigger, higher low
        ]
        assert _no_new_extreme_bars("short", lows, 2, 2) is False
        highs = [
            _bar(0, 10.0, 11.0, 9.0, 10.0),
            _bar(1, 10.0, 12.0, 9.5, 11.0),  # the pre-trigger high
            _bar(2, 11.0, 11.5, 10.0, 10.5),  # trigger, lower high
        ]
        assert _no_new_extreme_bars("long", highs, 2, 2) is False


class TestStructureCheck:
    def test_short_blocked_by_consecutive_higher_lows(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        lows = [1999.0] * 15
        for i in range(9, 15):
            lows[i] = 1995.0 + (i - 9) * 0.5
        m15 = [*_m15_with_lows(lows), _trigger_short(2000.0)]
        assert evaluate(_h4_short(), _h1_span(), m15).setup is not None
        res = evaluate(_h4_short(), _h1_span(), m15, StrategyParams(max_consecutive_higher_lows=5))
        assert res.setup is None
        assert res.reasons == ("structure-reversal",)

    def test_short_allowed_when_k_exceeds_streak(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        res = evaluate(_h4_short(), _h1_span(), m15, StrategyParams(max_consecutive_higher_lows=3))
        assert res.setup is not None
        assert res.reasons == ("setup-ok",)

    def test_long_blocked_by_consecutive_lower_highs(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        highs = [2001.0] * 15
        for i in range(9, 15):
            highs[i] = 2005.0 - (i - 9) * 0.5
        m15 = [*_m15_with_highs(highs), _trigger_long(2000.0)]
        assert evaluate(_h4_long(), _h1_span(), m15).setup is not None
        res = evaluate(_h4_long(), _h1_span(), m15, StrategyParams(max_consecutive_lower_highs=5))
        assert res.setup is None
        assert res.reasons == ("structure-reversal",)

    def test_long_allowed_when_k_exceeds_streak(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(_h4_long(), _h1_span(), m15, StrategyParams(max_consecutive_lower_highs=3))
        assert res.setup is not None


class TestDistanceFromExtreme:
    def test_short_blocked_when_close_to_window_low(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Base lows 1999.5, trigger close 1999.8 -> distance 0.3 << 1.0 × ATR.
        base = [_bar(b.time, b.open, b.high, 1999.5, b.close) for b in _m15_alt(2000.0)]
        m15 = [*base, _trigger_short(2000.0)]
        assert evaluate(_h4_short(), _h1_span(), m15).setup is not None
        res = evaluate(
            _h4_short(),
            _h1_span(),
            m15,
            StrategyParams(min_distance_from_extreme_atr=1.0),
        )
        assert res.setup is None
        assert res.reasons == ("too-close-to-extreme",)

    def test_short_allowed_with_distance(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        base = [_bar(b.time, b.open, b.high, 1999.5, b.close) for b in _m15_alt(2000.0)]
        m15 = [*base, _trigger_short(2000.0)]
        res = evaluate(
            _h4_short(),
            _h1_span(),
            m15,
            StrategyParams(min_distance_from_extreme_atr=0.05),
        )
        assert res.setup is not None
        assert res.reasons == ("setup-ok",)

    def test_long_blocked_when_close_to_window_high(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Base highs 2000.5, trigger close 1999.8 -> 0.7 from high, < 1.0 × ATR.
        base = [_bar(b.time, b.open, 2000.5, b.low, b.close) for b in _m15_alt(2000.0)]
        m15 = [*base, _trigger_long(2000.0)]
        res = evaluate(
            _h4_long(),
            _h1_span(),
            m15,
            StrategyParams(min_distance_from_extreme_atr=1.0),
        )
        assert res.setup is None
        assert res.reasons == ("too-close-to-extreme",)

    def test_long_allowed_with_distance(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        base = [_bar(b.time, b.open, 2000.5, b.low, b.close) for b in _m15_alt(2000.0)]
        m15 = [*base, _trigger_long(2000.0)]
        res = evaluate(
            _h4_long(),
            _h1_span(),
            m15,
            StrategyParams(min_distance_from_extreme_atr=0.05),
        )
        assert res.setup is not None


class TestLongBookGate:
    def test_allow_longs_false_blocks_long_setup(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        assert evaluate(_h4_long(), _h1_span(), m15).setup is not None
        res = evaluate(
            _h4_long(),
            _h1_span(),
            m15,
            StrategyParams(allow_longs=False, counter_trend_enabled=False),
        )
        assert res.bias == "long"
        assert res.setup is None
        assert res.reasons == ("long-disabled",)

    def test_allow_longs_false_keeps_counter_trend_short(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Long bias with a short-confirming trigger: the long book gated off
        # must not suppress the counter-trend fade (a short, not a long setup).
        m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        res = evaluate(
            _h4_long(),
            _h1_span(),
            m15,
            StrategyParams(allow_longs=False, counter_trend_enabled=True),
        )
        assert res.bias == "long"
        assert res.setup is not None
        assert res.setup.direction == "short"
        assert res.setup.bias == "long"
        assert res.reasons == ("counter-trend-structure",)

    def test_allow_longs_false_leaves_short_untouched(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        res = evaluate(_h4_short(), _h1_span(), m15, StrategyParams(allow_longs=False))
        assert res.setup is not None
        assert res.setup.direction == "short"
        assert res.reasons == ("setup-ok",)

    def test_long_disabled_waits_for_level_touch(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # No level touch is the more specific reason and must win over the gate.
        m15 = [*_m15_alt(2005.0), _trigger_long(2005.0)]
        m15[-1] = _bar(15, 2004.8, 2006.0, 2003.0, 2005.2)
        res = evaluate(
            _h4_long(),
            _h1_span(65, 1990.0, 2000.0),
            m15,
            StrategyParams(allow_longs=False),
        )
        assert res.setup is None
        assert res.reasons == ("no-level-touch",)


class TestSessionRsiBand:
    """RSI=75 boundary (mirrors ``test_rsi_upper_edge_inclusive``) with bands."""

    @staticmethod
    def _m15_at(hour_utc: int) -> list[Bar]:
        # closes [10,11,10,11], period 2 -> RSI exactly 75 on the trigger bar.
        day = int(datetime(2026, 9, 16, hour_utc, 0, tzinfo=UTC).timestamp())
        return [
            _bar(day - 3 * 900, 10.0, 10.5, 9.5, 10.0),
            _bar(day - 2 * 900, 10.0, 11.5, 9.8, 11.0),
            _bar(day - 900, 11.0, 11.5, 9.8, 10.0),
            _bar(day, 10.5, 11.2, 9.0, 11.0),
        ]

    def test_band_tightens_long_zone_in_named_session(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import SessionRsiBand, StrategyParams

        h4 = _trend(8, 8.0, 0.5, 1.0)
        h1 = _trend(6, 8.0, 0.4, 1.0)
        m15 = self._m15_at(22)  # asian hour
        base = StrategyParams(
            ema_fast=3,
            ema_slow=5,
            atr_period=2,
            rsi_period=2,
            rsi_long_min=50.0,
            rsi_long_max=75.0,
            level_touch_atr=5.0,
        )
        assert evaluate(h4, h1, m15, base).setup is not None
        band = SessionRsiBand("asian", "long", 50.0, 74.99)
        res = evaluate(
            h4,
            h1,
            m15,
            StrategyParams(
                ema_fast=3,
                ema_slow=5,
                atr_period=2,
                rsi_period=2,
                rsi_long_min=50.0,
                rsi_long_max=75.0,
                level_touch_atr=5.0,
                session_rsi_bands=(band,),
            ),
        )
        assert res.bias == "long"
        assert res.setup is None
        assert res.reasons == ("rsi-zone-fail",)

    def test_band_for_other_session_is_inert(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import SessionRsiBand, StrategyParams

        h4 = _trend(8, 8.0, 0.5, 1.0)
        h1 = _trend(6, 8.0, 0.4, 1.0)
        m15 = self._m15_at(12)  # london hour
        band = SessionRsiBand("asian", "long", 50.0, 74.99)  # wrong session
        params = StrategyParams(
            ema_fast=3,
            ema_slow=5,
            atr_period=2,
            rsi_period=2,
            rsi_long_min=50.0,
            rsi_long_max=75.0,
            level_touch_atr=5.0,
            session_rsi_bands=(band,),
        )
        assert evaluate(h4, h1, m15, params).setup is not None


class TestGateOrdering:
    def test_wrong_bias_wins_over_exhaustion_gate(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Long bias, counter-bias short bar, every exhaustion knob on: the
        # counter-trend veto must still report ``wrong-bias``.
        base = _m15_alt(2000.0)
        base[5] = _bar(5, base[5].open, base[5].high, 1996.0, base[5].close)
        m15 = [*base, _trigger_short(2000.0)]
        res = evaluate(
            _h4_long(),
            _h1_span(),
            m15,
            StrategyParams(
                require_new_low_bars=10,
                max_consecutive_higher_lows=5,
                min_distance_from_extreme_atr=1.0,
            ),
        )
        assert res.setup is None
        assert res.reasons == ("wrong-bias",)

    def test_distance_gate_wins_over_structure(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        lows = [1999.0] * 15
        for i in range(9, 15):
            lows[i] = 1999.0 + (i - 9) * 0.1
        m15 = [*_m15_with_lows(lows), _trigger_short(2000.0)]
        res = evaluate(
            _h4_short(),
            _h1_span(),
            m15,
            StrategyParams(min_distance_from_extreme_atr=0.3, max_consecutive_higher_lows=5),
        )
        assert res.setup is None
        assert res.reasons == ("too-close-to-extreme",)


class TestDefaultInvariance:
    def test_all_knobs_defaulted_matches_baseline_short(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        explicit = evaluate(
            _h4_short(),
            _h1_span(),
            m15,
            StrategyParams(
                require_new_low_bars=None,
                require_new_high_bars=None,
                max_consecutive_higher_lows=None,
                max_consecutive_lower_highs=None,
                min_distance_from_extreme_atr=None,
                reject_near_level_entries=False,
            ),
        )
        implicit = evaluate(_h4_short(), _h1_span(), m15)
        assert astuple(explicit) == astuple(implicit)
        assert implicit.reasons == ("setup-ok",)

    def test_all_knobs_defaulted_matches_baseline_block(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # No-level-touch path must be identical with the knobs defaulted too.
        m15 = [*_m15_alt(2005.0), _trigger_long(2005.0)]
        m15[-1] = _bar(15, 2004.8, 2006.0, 2003.0, 2005.2)
        h1 = _h1_span(65, 1990.0, 2000.0)
        explicit = evaluate(_h4_long(), h1, m15, StrategyParams())
        implicit = evaluate(_h4_long(), h1, m15)
        assert astuple(explicit) == astuple(implicit)

    def test_long_book_knobs_defaulted_are_byte_identical(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import SessionRsiBand, StrategyParams

        # Every new P3-3 knob spelled out at its default must reproduce the
        # implicit-default result byte-for-byte (long, short, and block paths).
        explicit = StrategyParams(
            allow_longs=True,
            blocked_hours_utc=(),
            session_rsi_bands=(),
        )
        long_m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        short_m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        block_m15 = [*_m15_alt(2005.0), _trigger_long(2005.0)]
        block_m15[-1] = _bar(15, 2004.8, 2006.0, 2003.0, 2005.2)
        cases = [
            (_h4_long(), _h1_span(), long_m15),
            (_h4_short(), _h1_span(), short_m15),
            (_h4_long(), _h1_span(65, 1990.0, 2000.0), block_m15),
        ]
        for h4, h1, m15 in cases:
            assert astuple(evaluate(h4, h1, m15, explicit)) == astuple(evaluate(h4, h1, m15))
        # A band that is never matched (rollover at midnight is never a trigger
        # hour in these fixtures) is also inert.
        bands = (SessionRsiBand("rollover", "long", 0.1, 0.2),)
        res_default = evaluate(_h4_long(), _h1_span(), long_m15, StrategyParams())
        res_band = evaluate(
            _h4_long(), _h1_span(), long_m15, StrategyParams(session_rsi_bands=bands)
        )
        assert astuple(res_default) == astuple(res_band)


class TestLevelGateTightening:
    def test_lone_round_number_rejected_when_tested_only(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # A single H1 bar spanning 1995..2012 synthesizes only round numbers;
        # with ``require_tested`` the swing set is empty -> no level touch.
        h1 = [_bar(0, 1996.0, 2012.0, 1995.0, 2005.0)]
        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        assert evaluate(_h4_long(), h1, m15).setup is not None
        res = evaluate(_h4_long(), h1, m15, StrategyParams(reject_near_level_entries=True))
        assert res.setup is None
        assert res.reasons == ("no-level-touch",)

    def test_swing_must_be_tested_in_levels_module(self) -> None:
        from app.strategy.levels import find_levels

        # Lone spike at 108 (one bar) -> untested; double top at 105 -> tested.
        lone = [
            _bar(i, 100.0, float(h), float(lo), 101.0)
            for i, (h, lo) in enumerate(
                zip(
                    [100, 101, 102, 108, 103, 102, 101, 100, 99, 98, 97],
                    [99, 98, 97, 96, 95, 94, 93, 92, 91, 90, 89],
                    strict=True,
                )
            )
        ]
        assert find_levels(lone, require_tested=True) == []
        double_top = [
            _bar(i, 100.0, float(h), float(lo), 101.0)
            for i, (h, lo) in enumerate(
                zip(
                    [100, 101, 102, 105, 103, 102, 103, 105, 102, 101, 100],
                    [99, 98, 97, 96, 95, 94, 95, 96, 93, 92, 91],
                    strict=True,
                )
            )
        ]
        levels = find_levels(double_top, require_tested=True)
        assert levels == pytest.approx([94.0, 105.0])

    def test_tested_lookback_unchanged_when_off(self) -> None:
        from app.strategy.levels import find_levels

        bars = [_bar(0, 1996.0, 2012.0, 1995.0, 2005.0)]
        # Default call (round numbers on) is untouched by the new keyword.
        levels = find_levels(bars, lookback=60, round_step=10.0)
        assert 2000.0 in levels
        assert 2010.0 in levels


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
        assert res.rsi is None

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


# ---------------------------------------------------------------------------
# Regime gate (Phase 2, roadmap 2.2): default-off invariance + reason codes
# ---------------------------------------------------------------------------


def _chop_h4(n: int = 65, base: float = 2000.0) -> list[Bar]:
    """Choppy H4 that still clears the long EMA bias (ADX stays 100)."""
    bars: list[Bar] = []
    prev = base
    for i in range(n):
        c = base + i * 0.3 + (6.0 if i % 2 == 0 else -6.0)
        bars.append(_bar(i, prev, max(prev, c) + 3.0, min(prev, c) - 3.0, c))
        prev = c
    return bars


class TestRegimeGate:
    def test_default_off_preserves_output(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        h4, h1, m15 = _chop_h4(), _h1_span(), [*_m15_alt(2000.0), _trigger_long(2000.0)]
        implicit = evaluate(h4, h1, m15)
        explicit = evaluate(h4, h1, m15, StrategyParams())
        assert astuple(implicit) == astuple(explicit)
        assert implicit.setup is not None
        assert implicit.reasons == ("setup-ok",)

    def test_range_regime_blocks_trend_entry(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        h4, h1, m15 = _chop_h4(), _h1_span(), [*_m15_alt(2000.0), _trigger_long(2000.0)]
        assert evaluate(h4, h1, m15).setup is not None
        res = evaluate(h4, h1, m15, StrategyParams(regime_gate_enabled=True))
        assert res.setup is None
        assert res.reasons == ("regime-range",)

    def test_high_vol_event_blocks_all_entries(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        params = StrategyParams(regime_gate_enabled=True)
        h4, h1 = _chop_h4(), _h1_span()
        long_m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        short_m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        for h4_side, m15 in ((h4, long_m15), (_h4_short(), short_m15)):
            assert evaluate(h4_side, h1, m15).setup is not None
            res = evaluate(h4_side, h1, m15, params, event_windows=[(0, 1000)])
            assert res.setup is None
            assert res.reasons == ("regime-event",)

    def test_event_windows_ignored_when_gate_off(self) -> None:
        from app.strategy.detector import evaluate

        h4, h1, m15 = _chop_h4(), _h1_span(), [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(h4, h1, m15, event_windows=[(0, 1000)])
        assert res.setup is not None
        assert res.reasons == ("setup-ok",)

    def test_insufficient_h4_window_is_inert_with_gate_on(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # 51 H4 bars clears the detector's need_h4 (= ema_slow + 1) but is one
        # short of regime's ``_h4_sufficient`` floor (2*14 + 3 - 1 = 52), so the
        # classifier returns RANGE/insufficient-data. That must be INERT: the
        # setup is still emitted, byte-identical to the knob-off result.
        h4 = _h4_long()[:51]
        h1, m15 = _h1_span(), [*_m15_alt(2000.0), _trigger_long(2000.0)]
        off = evaluate(h4, h1, m15)
        assert off.setup is not None
        assert off.reasons == ("setup-ok",)
        on = evaluate(h4, h1, m15, StrategyParams(regime_gate_enabled=True))
        assert on.setup is not None
        assert on.reasons == ("setup-ok",)
        assert astuple(on) == astuple(off)

    def test_classifier_not_consulted_when_gate_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.strategy import regime as regime_mod
        from app.strategy.detector import evaluate

        def _boom(*args: object, **kwargs: object) -> object:
            raise AssertionError("classify_regime must not run when the gate is off")

        monkeypatch.setattr(regime_mod, "classify_regime", _boom)
        # A window that WOULD be RANGE/EVENT with the knob on; off it must not
        # touch the classifier at all.
        h4, h1, m15 = _chop_h4(), _h1_span(), [*_m15_alt(2000.0), _trigger_long(2000.0)]
        res = evaluate(h4, h1, m15, event_windows=[(0, 1000)])
        assert res.setup is not None
        assert res.reasons == ("setup-ok",)

    def test_wrong_bias_precedes_regime_gate(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Long bias, counter-trend (short-rejection) trigger bar: the counter
        # veto must win, so the reason is ``wrong-bias`` even with the gate on.
        h4, h1 = _chop_h4(), _h1_span()
        m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        res = evaluate(
            h4, h1, m15, StrategyParams(regime_gate_enabled=True), event_windows=[(0, 1000)]
        )
        assert res.setup is None
        assert res.reasons == ("wrong-bias",)


# ---------------------------------------------------------------------------
# Counter-trend structure-break path (Phase 2, §1.3; roadmap 2.5)
# ---------------------------------------------------------------------------


class TestCounterTrendPath:
    def test_knob_default_off_is_byte_identical(self) -> None:
        from dataclasses import astuple

        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Long bias, counter-bias short bar with the exhaustion window set but
        # the counter-trend knob off: it still reports ``wrong-bias`` and matches
        # the implicit-default evaluation byte-for-byte.
        base = _m15_alt(2000.0)
        base[5] = _bar(5, base[5].open, base[5].high, 1996.0, base[5].close)
        m15 = [*base, _trigger_short(2000.0)]
        implicit = evaluate(_h4_long(), _h1_span(), m15)
        explicit = evaluate(_h4_long(), _h1_span(), m15, StrategyParams(require_new_high_bars=10))
        assert astuple(explicit) == astuple(implicit)
        assert explicit.setup is None
        assert explicit.reasons == ("wrong-bias",)

    def test_fires_on_structure_break_with_knob_on(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Long bias; counter-short bar. The long-side high stopped making new
        # highs for 10 bars (failed-high structure break) and the knob is on
        # -> a counter-trend short fires with the dedicated reason code.
        m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]
        res = evaluate(
            _h4_long(),
            _h1_span(),
            m15,
            StrategyParams(counter_trend_enabled=True, require_new_high_bars=10),
        )
        assert res.bias == "long"
        assert res.setup is not None
        assert res.setup.direction == "short"
        assert res.setup.bias == "long"
        assert res.reasons == ("counter-trend-structure",)
        assert res.setup.reasons == ("counter-trend-structure",)

    def test_fires_with_atr_period_fallback_when_window_unset(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # Knob on with no ``require_new_*_bars`` window: the structure horizon
        # falls back to ``atr_period`` so the UI switch is functional on the
        # default knob set. Off stays ``wrong-bias`` (byte-identical path).
        m15 = [*_m15_alt(2000.0), _trigger_short(2000.0)]

        on = evaluate(_h4_long(), _h1_span(), m15, StrategyParams(counter_trend_enabled=True))
        assert on.setup is not None
        assert on.setup.direction == "short"
        assert on.reasons == ("counter-trend-structure",)

        off = evaluate(_h4_long(), _h1_span(), m15, StrategyParams())
        assert off.setup is None
        assert off.reasons == ("wrong-bias",)

    def test_too_close_to_extreme_blocks_counter_trend(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # The §1.3 ``>= X × ATR`` clause: with a large distance gate the
        # counter-short sits inside X×ATR of the pre-trigger low -> blocked back
        # to the ``wrong-bias`` veto.
        base = [_bar(b.time, b.open, b.high, 1999.5, b.close) for b in _m15_alt(2000.0)]
        m15 = [*base, _trigger_short(2000.0)]
        res = evaluate(
            _h4_long(),
            _h1_span(),
            m15,
            StrategyParams(
                counter_trend_enabled=True,
                require_new_high_bars=10,
                min_distance_from_extreme_atr=1.0,
            ),
        )
        assert res.setup is None
        assert res.reasons == ("wrong-bias",)

    def test_aligned_bar_unaffected_by_knob(self) -> None:
        from app.strategy.detector import evaluate
        from app.strategy.params import StrategyParams

        # A trend-aligned bar never enters the counter-trend branch, so turning
        # the knob on leaves the setup byte-identical.
        m15 = [*_m15_alt(2000.0), _trigger_long(2000.0)]
        off = evaluate(_h4_long(), _h1_span(), m15)
        on = evaluate(_h4_long(), _h1_span(), m15, StrategyParams(counter_trend_enabled=True))
        assert off.setup is not None
        assert on.reasons == ("setup-ok",)
        assert on.setup is not None and on.setup.direction == "long"
