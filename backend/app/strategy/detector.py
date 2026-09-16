"""Shared deterministic setup detector: H4 EMA bias + H1 levels + M15 confirm (plan §6).

Called with aligned bar arrays (H4, H1, M15) where the last M15 bar is the
**closed** trigger bar — never a forming bar (pass ``m15_forming=True`` when
the latest bar is still forming and the evaluation is vetoed). Returns a
:class:`DetectorResult`: either a :class:`Setup` (bias, direction, trigger
price, ATR-at-trigger, reason codes) or "no setup" with machine-readable
reasons. Identical call in backtest and (later) live.

Pipeline (fixed order, first applicable stage decides the reasons):

1. H4 bias from EMA-fast vs EMA-slow on the last two closed H4 bars: price
   above both + fast > slow → long-only (mirrored shorts). Any cross, a
   separation below ``ema_min_separation_atr`` (× H4 ATR), or price on the
   wrong side of the EMAs → neutral. Only the last closed H4 bar's price is
   placed; the two-bar window governs the EMA relationship.
2. H1 levels (fractal-2 swings over ``level_lookback`` bars + round numbers
   every ``round_step`` USD via :mod:`app.strategy.levels`): the M15 trigger
   close must sit within ``level_touch_atr`` × M15 ATR-at-trigger of a level
   (boundary inclusive).
3. M15 confirmation on the closed trigger bar: RSI in the directional zone
   (inclusive bounds) AND a rejection candle (``wick_fraction`` via
   :mod:`app.strategy.candles`). A bar confirming only the counter-bias
   direction reports ``wrong-bias``.

Reason vocabulary: ``forming-bar``, ``insufficient-data``, ``neutral-bias``
(plus ``ema-cross`` | ``ema-separation`` | ``price-vs-ema-fail``),
``no-level-touch``, ``rsi-zone-fail``, ``no-rejection``, ``wrong-bias``,
``setup-ok``.

Pure module: :mod:`app.broker.base` value types + Wave 1 strategy modules
only. No MT5/Mongo/FastAPI/Backtrader imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.risk.types import BarSeries
from app.strategy import candles, indicators, levels
from app.strategy.params import StrategyParams

Bias = Literal["long", "short", "neutral"]
Direction = Literal["long", "short"]

_EPS = 1e-9


@dataclass(frozen=True, slots=True)
class Setup:
    """An accepted setup: what to trade, where it triggered, and why."""

    direction: Direction
    bias: Direction
    trigger_price: float
    atr_at_trigger: float
    reasons: tuple[str, ...]
    touched_level: float | None


@dataclass(frozen=True, slots=True)
class DetectorResult:
    """Outcome of one evaluation; ``setup`` is None when no setup fired."""

    bias: Bias
    setup: Setup | None
    reasons: tuple[str, ...]
    atr: float | None


def _h4_bias(h4: BarSeries, params: StrategyParams) -> tuple[Bias, str | None]:
    """H4 EMA bias; second element is the neutral detail (None when biased)."""
    closes = [b.close for b in h4]
    fast = indicators.ema(closes, params.ema_fast)
    slow = indicators.ema(closes, params.ema_slow)
    f_prev, f_last = fast[-2], fast[-1]
    s_prev, s_last = slow[-2], slow[-1]
    if (f_last - s_last) * (f_prev - s_prev) <= 0.0:
        return ("neutral", "ema-cross")
    atr_h4 = indicators.atr(h4, params.atr_period)[-1]
    if abs(f_last - s_last) < params.ema_min_separation_atr * atr_h4:
        return ("neutral", "ema-separation")
    price = closes[-1]
    if f_last > s_last and price > f_last and price > s_last:
        return ("long", None)
    if f_last < s_last and price < f_last and price < s_last:
        return ("short", None)
    return ("neutral", "price-vs-ema-fail")


def _touched_level(
    price: float, h1: BarSeries, atr: float, params: StrategyParams
) -> float | None:
    """Nearest H1 level within ``level_touch_atr`` × ATR (inclusive), if any."""
    candidate_levels = levels.find_levels(
        h1, lookback=params.level_lookback, round_step=params.round_step
    )
    if not candidate_levels:
        return None
    tolerance = params.level_touch_atr * atr
    best: float | None = None
    best_dist = tolerance + _EPS
    for lvl in candidate_levels:
        dist = abs(price - lvl)
        if dist <= tolerance + _EPS and (best is None or dist < best_dist):
            best, best_dist = lvl, dist
    return best


def evaluate(
    h4: BarSeries,
    h1: BarSeries,
    m15: BarSeries,
    params: StrategyParams | None = None,
    *,
    m15_forming: bool = False,
) -> DetectorResult:
    """Evaluate one aligned (H4, H1, M15) window; see the module docstring."""
    resolved = params if params is not None else StrategyParams()
    if m15_forming:
        return DetectorResult(bias="neutral", setup=None, reasons=("forming-bar",), atr=None)
    need_h4 = max(resolved.ema_slow + 1, resolved.atr_period)
    need_m15 = max(resolved.rsi_period + 1, resolved.atr_period)
    if len(h4) < need_h4 or len(h1) < 1 or len(m15) < need_m15:
        return DetectorResult(
            bias="neutral", setup=None, reasons=("insufficient-data",), atr=None
        )
    bias, bias_detail = _h4_bias(h4, resolved)
    atr_trigger = indicators.atr(m15, resolved.atr_period)[-1]
    trigger = m15[-1]
    price = trigger.close
    if bias == "neutral":
        detail = bias_detail if bias_detail is not None else "ema-cross"
        return DetectorResult(
            bias="neutral", setup=None, reasons=("neutral-bias", detail), atr=atr_trigger
        )
    touched = _touched_level(price, h1, atr_trigger, resolved)
    if touched is None:
        return DetectorResult(
            bias=bias, setup=None, reasons=("no-level-touch",), atr=atr_trigger
        )
    rsi_last = indicators.rsi([b.close for b in m15], resolved.rsi_period)[-1]
    long_rsi = resolved.rsi_long_min <= rsi_last <= resolved.rsi_long_max
    short_rsi = resolved.rsi_short_min <= rsi_last <= resolved.rsi_short_max
    long_rej = candles.is_bullish_rejection(
        trigger.open, trigger.high, trigger.low, trigger.close, resolved.wick_fraction
    )
    short_rej = candles.is_bearish_rejection(
        trigger.open, trigger.high, trigger.low, trigger.close, resolved.wick_fraction
    )
    long_ok = long_rsi and long_rej
    short_ok = short_rsi and short_rej

    if bias == "long":
        aligned_ok, counter_ok = long_ok, short_ok
    else:
        aligned_ok, counter_ok = short_ok, long_ok
    if not aligned_ok and counter_ok:
        return DetectorResult(
            bias=bias, setup=None, reasons=("wrong-bias",), atr=atr_trigger
        )
    if aligned_ok:
        setup = Setup(
            direction=bias,
            bias=bias,
            trigger_price=price,
            atr_at_trigger=atr_trigger,
            reasons=("setup-ok",),
            touched_level=touched,
        )
        return DetectorResult(bias=bias, setup=setup, reasons=("setup-ok",), atr=atr_trigger)
    failures: list[str] = []
    aligned_rsi, aligned_rej = (long_rsi, long_rej) if bias == "long" else (short_rsi, short_rej)
    if not aligned_rsi:
        failures.append("rsi-zone-fail")
    if not aligned_rej:
        failures.append("no-rejection")
    return DetectorResult(bias=bias, setup=None, reasons=tuple(failures), atr=atr_trigger)


__all__ = ["Bias", "DetectorResult", "Direction", "Setup", "evaluate"]
