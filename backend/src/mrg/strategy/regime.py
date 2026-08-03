"""Daily regime state machine.

Implements `evaluate_regime` from docs/ARCHITECTURE.md §4. Logic per
docs/STRATEGY.md §5:

- BULL: at least 2 of 3 bullish conditions
- BEAR: at least 2 of 3 bearish conditions
- MIXED: contradictory (1 vs 2)

Conditions:
1. TIPS 20-day change: bullish if negative, bearish if positive
2. DXY vs 50-day SMA: bullish if DXY below SMA, bearish if above
3. VIX: bullish if VIX > 25 OR rising 5-day change;
        bearish if VIX < 15 AND falling 5-day change

Hysteresis: state must persist for 2 consecutive daily evaluations before
switching. Implemented in `RegimeStateMachine` which keeps the last 2
evaluations and only emits a change when both match.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal, Optional

from mrg.strategy.indicators import change_over, dxy_above_50sma, sma

Regime = Literal["BULL", "BEAR", "MIXED"]


@dataclass(frozen=True)
class DailyIndicators:
    """One day's worth of indicator values, used by `evaluate_regime`."""

    date: date
    tips_value: float
    tips_history: list[float]  # last 25 days (for 20-day change); latest last
    dxy_value: float
    dxy_history: list[float]  # last 60 days (for 50-day SMA); latest last
    vix_value: float
    vix_history: list[float]  # last 10 days (for 5-day change); latest last


@dataclass(frozen=True)
class RegimeEvaluation:
    state: Regime
    tips_bullish: bool
    dxy_bullish: bool
    vix_bullish: bool
    persistent_days: int
    tips_20d_change: float
    dxy_50sma: float
    vix_5d_change: float


def evaluate_regime(indicators: DailyIndicators) -> RegimeEvaluation:
    """Compute today's regime state (no hysteresis here; see RegimeStateMachine)."""
    tips_20d = change_over(indicators.tips_history, 20) or 0.0
    dxy_50 = sma(indicators.dxy_history, 50) or 0.0
    vix_5d = change_over(indicators.vix_history, 5) or 0.0

    above = dxy_above_50sma(indicators.dxy_history)
    tips_bullish = tips_20d < 0  # real yields falling -> gold bullish
    dxy_bullish = above is False  # DXY below SMA -> gold bullish
    vix_bullish = (indicators.vix_value > 25.0) or vix_5d > 0
    vix_bearish = (indicators.vix_value < 15.0) and vix_5d < 0

    bullish_count = sum([tips_bullish, dxy_bullish, vix_bullish])
    bearish_count = sum([not tips_bullish, not dxy_bullish, vix_bearish])

    # Per STRATEGY.md §5: BULL = 2+ bullish AND 0 bearish; BEAR = 2+ bearish
    # AND 0 bullish; otherwise MIXED (a 1-vs-2 split is contradictory).
    if bullish_count >= 2 and bearish_count == 0:
        state: Regime = "BULL"
    elif bearish_count >= 2 and bullish_count == 0:
        state = "BEAR"
    else:
        state = "MIXED"

    return RegimeEvaluation(
        state=state,
        tips_bullish=tips_bullish,
        dxy_bullish=dxy_bullish,
        vix_bullish=vix_bullish,
        persistent_days=1,  # overridden by RegimeStateMachine
        tips_20d_change=tips_20d,
        dxy_50sma=dxy_50,
        vix_5d_change=vix_5d,
    )


class RegimeStateMachine:
    """Wraps `evaluate_regime` with 2-day hysteresis.

    A new state is only emitted after it has been the raw evaluation for
    2 consecutive daily calls.
    """

    def __init__(self) -> None:
        self._last: Optional[RegimeEvaluation] = None
        self._current: Regime = "MIXED"
        self._streak: int = 0

    @property
    def current(self) -> Regime:
        return self._current

    def step(self, indicators: DailyIndicators) -> RegimeEvaluation:
        raw = evaluate_regime(indicators)
        if self._last is not None and raw.state == self._last.state:
            self._streak += 1
        else:
            self._streak = 1
        if self._streak >= 2 and raw.state != self._current:
            self._current = raw.state
        self._last = raw
        return RegimeEvaluation(
            state=self._current,
            tips_bullish=raw.tips_bullish,
            dxy_bullish=raw.dxy_bullish,
            vix_bullish=raw.vix_bullish,
            persistent_days=self._streak,
            tips_20d_change=raw.tips_20d_change,
            dxy_50sma=raw.dxy_50sma,
            vix_5d_change=raw.vix_5d_change,
        )
