"""Indicator warm-up bars for history fetches (pure, no IO).

Each backtest/seed run must fetch extra bars before ``start_s`` so the
EMA/RSI/ATR/level detectors are already stable at the first evaluated bar:

* ``H4`` needs ``max(ema_slow + 1, regime's ``_h4_sufficient`` floor)`` bars:
  the slow EMA dominates the trend filter, while the Phase 2 regime gate needs
  its own floor (ADX + both EMAs + ATR + range width, each requiring
  ``period + trend_confirm_bars - 1``).
* ``H1`` needs ``level_lookback`` bars (swing-high/low + round-number scan).
* ``M15`` needs ``max(rsi_period, atr_period) + 1`` bars (Wilder RSI + ATR seed).

A fixed 4-day weekend slack is subtracted on top so a ``start_s`` that falls
on a Monday still covers the warm-up bars in wall-clock time even though
Saturday/Sunday contribute no bars.
"""

from __future__ import annotations

from app.strategy.params import StrategyParams
from app.strategy.regime import RegimeParams
from app.timeframes import TIMEFRAME_SECONDS

#: Extra wall-clock slack covering a long weekend plus margin (4 days).
WEEKEND_SLACK_SECONDS = 4 * 86400

_DEFAULT_PARAMS = StrategyParams()
_DEFAULT_REGIME = RegimeParams()


def _h4_warmup(ema_slow: int, regime: RegimeParams) -> int:
    """H4 warm-up: the slow EMA, or regime's ``_h4_sufficient`` floor.

    The regime classifier needs ``max(2*adx_period, ema_slow, atr_period,
    range_width_bars - trend_confirm_bars + 1) + trend_confirm_bars - 1`` bars
    (its ``_h4_sufficient``); the detector still needs ``ema_slow + 1`` for the
    bias. Take the larger, so the first evaluated bar always clears regime.
    """
    confirm = regime.trend_confirm_bars
    sufficient = (
        max(
            2 * regime.adx_period,
            regime.ema_slow,
            regime.atr_period,
            regime.range_width_bars - confirm + 1,
        )
        + confirm
        - 1
    )
    return max(ema_slow + 1, sufficient)


#: Warm-up bars per timeframe derived from the default ``StrategyParams``.
WARMUP_BARS: dict[str, int] = {
    "H4": _h4_warmup(_DEFAULT_PARAMS.ema_slow, _DEFAULT_REGIME),
    "H1": _DEFAULT_PARAMS.level_lookback,
    "M15": max(_DEFAULT_PARAMS.rsi_period, _DEFAULT_PARAMS.atr_period) + 1,
}


def _warmup_bars_for(params: StrategyParams) -> dict[str, int]:
    """Return warm-up bars per timeframe derived from ``params``."""
    return {
        "H4": _h4_warmup(params.ema_slow, _DEFAULT_REGIME),
        "H1": params.level_lookback,
        "M15": max(params.rsi_period, params.atr_period) + 1,
    }


def required_fetch_start(
    start_s: int, strategy_params: StrategyParams | None = None
) -> dict[str, int]:
    """Return the earliest fetch second per timeframe covering warm-up.

    ``fetch_start[tf] = start_s - warmup_bars[tf] * tf_seconds
    - WEEKEND_SLACK_SECONDS``. ``strategy_params`` overrides the defaults
    used for ``WARMUP_BARS``; ``None`` uses :class:`StrategyParams` defaults.
    """
    params = strategy_params if strategy_params is not None else _DEFAULT_PARAMS
    bars = _warmup_bars_for(params)
    return {
        tf: start_s - bars[tf] * TIMEFRAME_SECONDS[tf] - WEEKEND_SLACK_SECONDS  # type: ignore[index]
        for tf in bars
    }


__all__ = ["WARMUP_BARS", "WEEKEND_SLACK_SECONDS", "required_fetch_start"]
