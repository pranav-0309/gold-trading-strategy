"""Causal market-regime classifier: trend / range / high-vol event (plan §1.2).

Pure module: stdlib + :mod:`app.broker.base` value types +
:mod:`app.strategy.indicators` only. No MT5/Mongo/FastAPI/Backtrader imports and
no IO, so the backtest and the live detector share one implementation.

The classifier is CAUSAL: it reads only closed bars and an explicit ``now_s``
(never ``datetime.now``), so backtest and live give identical results for the
same inputs. Degenerate/insufficient input never raises; it returns
``Regime.RANGE`` with detail ``insufficient-data``.

Precedence is HIGH_VOL_EVENT > TREND > RANGE.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from app.risk.types import BarSeries
from app.strategy import indicators

_EPS = 1e-9


class Regime(str, Enum):  # noqa: UP042 - (str, Enum) is the pinned public shape
    """The three causal market regimes."""

    TREND = "trend"
    RANGE = "range"
    HIGH_VOL_EVENT = "high_vol_event"


@dataclass(frozen=True, slots=True)
class RegimeParams:
    """Regime thresholds; every field defaulted and validated in ``__post_init__``.

    ``adx_period`` / ``ema_fast`` / ``ema_slow`` / ``atr_period`` — indicator
    periods (H4 for ADX/EMA/ATR; M15 ATR uses ``atr_period``).
    ``trend_adx_min`` — H4 ADX at/above this plus separation marks a trend.
    ``trend_ema_sep_min`` — min ``|EMA-fast - EMA-slow| / ATR_H4`` for a trend.
    ``trend_confirm_bars`` — the last N closed H4 bars must all pass.
    ``range_adx_max`` — ADX below this reads as range/chop.
    ``range_width_bars`` / ``range_width_atr`` — a tight N-bar H4 range
    (high-low) at/below this multiple of ATR_H4 reads as range.
    ``event_guard_minutes`` — half-width of the calendar-event guard window.
    ``event_atr_percentile`` — ATR percentile at/above this is an event.
    ``atr_lookback`` — trailing M15 ATR bars used for the percentile.
    """

    adx_period: int = 14
    ema_fast: int = 20
    ema_slow: int = 50
    atr_period: int = 14
    trend_adx_min: float = 25.0
    trend_ema_sep_min: float = 0.5
    trend_confirm_bars: int = 3
    range_adx_max: float = 20.0
    range_width_bars: int = 20
    range_width_atr: float = 1.0
    event_guard_minutes: float = 60.0
    event_atr_percentile: float = 0.90
    atr_lookback: int = 100

    def __post_init__(self) -> None:
        for name in ("adx_period", "ema_fast", "ema_slow", "atr_period", "atr_lookback"):
            value = getattr(self, name)
            if value < 1:
                raise ValueError(f"{name} must be >= 1, got {value}")
        if self.ema_slow <= self.ema_fast:
            raise ValueError(
                f"ema_slow must exceed ema_fast, got {self.ema_slow} <= {self.ema_fast}"
            )
        if self.trend_confirm_bars < 1:
            raise ValueError(f"trend_confirm_bars must be >= 1, got {self.trend_confirm_bars}")
        if self.range_width_bars < 1:
            raise ValueError(f"range_width_bars must be >= 1, got {self.range_width_bars}")
        for name in ("trend_adx_min", "range_adx_max"):
            value = getattr(self, name)
            if not 0.0 <= value <= 100.0:
                raise ValueError(f"{name} must be within [0, 100], got {value}")
        if self.trend_ema_sep_min < 0.0:
            raise ValueError(f"trend_ema_sep_min must be >= 0, got {self.trend_ema_sep_min}")
        if self.range_width_atr < 0.0:
            raise ValueError(f"range_width_atr must be >= 0, got {self.range_width_atr}")
        if self.event_guard_minutes < 0.0:
            raise ValueError(f"event_guard_minutes must be >= 0, got {self.event_guard_minutes}")
        if not 0.0 < self.event_atr_percentile <= 1.0:
            raise ValueError(
                f"event_atr_percentile must be within (0, 1], got {self.event_atr_percentile}"
            )


@dataclass(frozen=True, slots=True)
class RegimeResult:
    """Outcome of one :func:`classify_regime` call; all fields typed.

    ``regime`` — the classified regime.
    ``detail`` — short machine-readable reason (e.g. ``adx-and-separation``,
      ``event-window``, ``atr-spike``, ``adx-below-range-max``, ``tight-range``,
      ``default``, ``insufficient-data``).
    ``adx`` — last closed H4 ADX(14), or ``None`` when unavailable.
    ``atr_percentile`` — fraction of the trailing M15 ATR window at/below the
      current ATR, or ``None`` when unavailable.
    ``ema_separation_atr`` — ``(EMA-fast - EMA-slow) / ATR_H4`` on the last
      closed H4 bar, or ``None`` when unavailable.
    ``minutes_to_event`` — minutes from ``now_s`` to the nearest calendar-event
      window edge (``0.0`` when inside a window), or ``None`` when there are no
      windows / no ``now_s``.
    """

    regime: Regime
    detail: str
    adx: float | None
    atr_percentile: float | None
    ema_separation_atr: float | None
    minutes_to_event: float | None


def _last_adx(h4: BarSeries, period: int) -> float | None:
    """Last closed H4 ADX(period), or ``None`` when the series is too short."""
    try:
        return indicators.adx(h4, period)[-1]
    except ValueError:
        return None


def _last_ema_separation_atr(h4: BarSeries, params: RegimeParams) -> float | None:
    """``(EMA-fast - EMA-slow) / ATR_H4`` on the last closed H4 bar, or None."""
    try:
        closes = [b.close for b in h4]
        fast = indicators.ema(closes, params.ema_fast)[-1]
        slow = indicators.ema(closes, params.ema_slow)[-1]
        atr_h4 = indicators.atr(h4, params.atr_period)[-1]
    except ValueError:
        return None
    if atr_h4 <= 0.0:
        return 0.0
    return (fast - slow) / atr_h4


def _atr_percentile(m15: BarSeries, params: RegimeParams) -> float | None:
    """Fraction of the trailing M15 ATR window at/below the current ATR."""
    try:
        atr_vals = indicators.atr(m15, params.atr_period)
    except ValueError:
        return None
    window = atr_vals[-params.atr_lookback :]
    if not window:
        return None
    # A perfectly flat ATR window is no volatility event (percentile is
    # undefined there); report 0.0 rather than the misleading 1.0 that the
    # raw ``<=`` rank would give when every value equals the current one.
    if max(window) - min(window) <= _EPS:
        return 0.0
    current = window[-1]
    return sum(1 for v in window if v <= current + _EPS) / len(window)


def _minutes_to_event(now_s: int | None, event_windows: Sequence[tuple[int, int]]) -> float | None:
    """Minutes from ``now_s`` to the nearest event-window edge (0 when inside)."""
    if now_s is None or not event_windows:
        return None
    best: float | None = None
    for start_s, end_s in event_windows:
        if start_s <= now_s <= end_s:
            return 0.0
        delta = start_s - now_s if now_s < start_s else now_s - end_s
        minutes = delta / 60.0
        if best is None or minutes < best:
            best = minutes
    return best


def _in_event_window(
    now_s: int | None, event_windows: Sequence[tuple[int, int]], guard_minutes: float
) -> bool:
    """True when ``now_s`` is inside a window or within its guard band."""
    if now_s is None:
        return False
    guard_s = guard_minutes * 60.0
    return any(start_s - guard_s <= now_s <= end_s + guard_s for start_s, end_s in event_windows)


def _h4_sufficient(h4: BarSeries, params: RegimeParams) -> bool:
    """True when ``h4`` can supply every indicator ``_trend_check`` reads.

    ``_trend_check`` needs ``trend_confirm_bars`` values of ADX, of both EMAs,
    and of ATR; each indicator returns ``len - period + 1`` values, so the
    series must hold ``period + trend_confirm_bars - 1`` bars for every period.
    Requiring only ``ema_slow`` bars (as before) let a 50/51-bar window reach
    the range branch and report ``default`` instead of ``insufficient-data``.
    """
    need_h4 = max(
        2 * params.adx_period + params.trend_confirm_bars - 1,
        params.ema_slow + params.trend_confirm_bars - 1,
        params.atr_period + params.trend_confirm_bars - 1,
        params.range_width_bars,
    )
    return len(h4) >= need_h4


def _trend_check(h4: BarSeries, params: RegimeParams) -> tuple[bool, str]:
    """Trend when ADX and EMA separation pass on the last N closed H4 bars."""
    try:
        adx_vals = indicators.adx(h4, params.adx_period)
        closes = [b.close for b in h4]
        fast = indicators.ema(closes, params.ema_fast)
        slow = indicators.ema(closes, params.ema_slow)
        atr_h4 = indicators.atr(h4, params.atr_period)
    except ValueError:
        return (False, "insufficient-trend-bars")
    bars = params.trend_confirm_bars
    if min(len(adx_vals), len(fast), len(slow), len(atr_h4)) < bars:
        return (False, "insufficient-trend-bars")
    for k in range(1, bars + 1):
        sep = abs(fast[-k] - slow[-k]) / atr_h4[-k] if atr_h4[-k] > 0.0 else 0.0
        if adx_vals[-k] < params.trend_adx_min - _EPS or sep < params.trend_ema_sep_min - _EPS:
            return (False, "trend-not-sustained")
    return (True, "adx-and-separation")


def _tight_range(h4: BarSeries, params: RegimeParams) -> bool:
    """True when the last N H4 bars' high-low width is <= multiple of ATR_H4."""
    try:
        atr_h4 = indicators.atr(h4, params.atr_period)[-1]
    except ValueError:
        return False
    window = h4[-params.range_width_bars :]
    if not window:
        return False
    width = max(b.high for b in window) - min(b.low for b in window)
    return width <= params.range_width_atr * atr_h4 + _EPS


def classify_regime(
    h4: BarSeries,
    h1: BarSeries,
    m15: BarSeries,
    *,
    now_s: int | None = None,
    event_windows: Sequence[tuple[int, int]] = (),
    params: RegimeParams | None = None,
) -> RegimeResult:
    """Classify the regime for the current closed-bar window; see module docstring.

    CAUSAL and total: reads only closed bars (the last element of each series)
    plus ``now_s``; never looks ahead and never raises. Precedence is
    HIGH_VOL_EVENT > TREND > RANGE; insufficient/degenerate input returns
    ``Regime.RANGE`` with detail ``insufficient-data``.
    """
    resolved = params if params is not None else RegimeParams()
    adx_val = _last_adx(h4, resolved.adx_period)
    ema_sep = _last_ema_separation_atr(h4, resolved)
    atr_pct = _atr_percentile(m15, resolved)
    minutes_to_event = _minutes_to_event(now_s, event_windows)
    if not _h4_sufficient(h4, resolved) or len(m15) < resolved.atr_period:
        return RegimeResult(
            regime=Regime.RANGE,
            detail="insufficient-data",
            adx=adx_val,
            atr_percentile=atr_pct,
            ema_separation_atr=ema_sep,
            minutes_to_event=minutes_to_event,
        )
    if _in_event_window(now_s, event_windows, resolved.event_guard_minutes):
        return RegimeResult(
            regime=Regime.HIGH_VOL_EVENT,
            detail="event-window",
            adx=adx_val,
            atr_percentile=atr_pct,
            ema_separation_atr=ema_sep,
            minutes_to_event=minutes_to_event,
        )
    if atr_pct is not None and atr_pct >= resolved.event_atr_percentile - _EPS:
        return RegimeResult(
            regime=Regime.HIGH_VOL_EVENT,
            detail="atr-spike",
            adx=adx_val,
            atr_percentile=atr_pct,
            ema_separation_atr=ema_sep,
            minutes_to_event=minutes_to_event,
        )
    trend, trend_detail = _trend_check(h4, resolved)
    if trend:
        return RegimeResult(
            regime=Regime.TREND,
            detail=trend_detail,
            adx=adx_val,
            atr_percentile=atr_pct,
            ema_separation_atr=ema_sep,
            minutes_to_event=minutes_to_event,
        )
    if adx_val is not None and adx_val < resolved.range_adx_max - _EPS:
        range_detail = "adx-below-range-max"
    elif _tight_range(h4, resolved):
        range_detail = "tight-range"
    else:
        range_detail = "default"
    return RegimeResult(
        regime=Regime.RANGE,
        detail=range_detail,
        adx=adx_val,
        atr_percentile=atr_pct,
        ema_separation_atr=ema_sep,
        minutes_to_event=minutes_to_event,
    )


__all__ = ["Regime", "RegimeParams", "RegimeResult", "classify_regime"]
