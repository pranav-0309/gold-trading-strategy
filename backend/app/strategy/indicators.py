"""Pure indicator functions shared by the detector, sizing, and trailing stop.

Variants (pinned by ``tests/test_indicators.py`` hand-computed fixtures):

* EMA: standard exponential moving average with ``k = 2 / (period + 1)``,
  seeded with the SMA of the first ``period`` values.
* ATR: Wilder smoothing. ``TR[i] = max(h-l, |h-prev_close|, |l-prev_close|)``
  with ``TR[0] = h[0]-l[0]``; first ATR is the mean of the first ``period``
  TRs, then ``ATR = (prev * (period-1) + TR) / period``.
* RSI: standard Wilder RSI-14 (period parameterized). First average gain/loss
  is the mean over the first ``period`` changes, then Wilder-smoothed.
  ``avg_loss == 0`` yields 100 (or 50 when ``avg_gain`` is also 0).
* ADX: Wilder direction-movement system (period parameterized). Smoothed
  ``+DM``/``-DM``/``TR`` over ``period`` bars seed the first ``DX``; the first
  ADX is the mean of the first ``period`` ``DX`` values, then Wilder-smoothed.

All functions are pure (no IO) and raise ``ValueError`` on empty input,
short series, or ``period < 1``.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.broker.base import Bar


def ema(values: Sequence[float], period: int) -> list[float]:
    """Exponential moving average, SMA-seeded.

    Returns ``len(values) - period + 1`` entries; entry 0 covers
    ``values[:period]``. Raises ``ValueError`` on empty/short input or
    ``period < 1``.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    n = len(values)
    if n == 0:
        raise ValueError("values must not be empty")
    if n < period:
        raise ValueError(f"need at least {period} values, got {n}")
    out: list[float] = [sum(values[:period]) / period]
    k = 2.0 / (period + 1)
    for v in values[period:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def _true_ranges(bars: Sequence[Bar]) -> list[float]:
    trs: list[float] = []
    prev_close: float | None = None
    for b in bars:
        if prev_close is None:
            trs.append(b.high - b.low)
        else:
            trs.append(
                max(b.high - b.low, abs(b.high - prev_close), abs(b.low - prev_close))
            )
        prev_close = b.close
    return trs


def atr(bars: Sequence[Bar], period: int) -> list[float]:
    """Average true range with Wilder smoothing (see module docstring).

    Returns ``len(bars) - period + 1`` entries. Raises ``ValueError`` on
    empty/short input or ``period < 1``.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    n = len(bars)
    if n == 0:
        raise ValueError("bars must not be empty")
    if n < period:
        raise ValueError(f"need at least {period} bars, got {n}")
    trs = _true_ranges(bars)
    out: list[float] = [sum(trs[:period]) / period]
    for tr in trs[period:]:
        out.append((out[-1] * (period - 1) + tr) / period)
    return out


def adx(bars: Sequence[Bar], period: int) -> list[float]:
    """Average directional index (Wilder-smoothed, see module docstring).

    Directional movement and true range are Wilder-smoothed; ``DX`` is
    ``100 * |DI+ - DI-| / (DI+ + DI-)`` and the first ADX is the mean of the
    first ``period`` DX values, then Wilder-smoothed. Returns
    ``len(bars) - 2 * period + 1`` entries (the first needs ``2 * period``
    bars). Raises ``ValueError`` on empty/short input or ``period < 1``; a
    zero smoothed true range yields ``DX = 0`` rather than a division error.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    n = len(bars)
    if n == 0:
        raise ValueError("bars must not be empty")
    if n < 2 * period:
        raise ValueError(f"need at least {2 * period} bars, got {n}")
    plus_dm: list[float] = []
    minus_dm: list[float] = []
    trs: list[float] = []
    for i in range(1, n):
        prev = bars[i - 1]
        up = bars[i].high - prev.high
        down = prev.low - bars[i].low
        plus_dm.append(up if up > down and up > 0.0 else 0.0)
        minus_dm.append(down if down > up and down > 0.0 else 0.0)
        trs.append(
            max(
                bars[i].high - bars[i].low,
                abs(bars[i].high - prev.close),
                abs(bars[i].low - prev.close),
            )
        )
    tr_s = sum(trs[:period])
    plus_s = sum(plus_dm[:period])
    minus_s = sum(minus_dm[:period])
    dxs: list[float] = [_dx(plus_s, minus_s, tr_s)]
    for i in range(period, n - 1):
        tr_s = tr_s - tr_s / period + trs[i]
        plus_s = plus_s - plus_s / period + plus_dm[i]
        minus_s = minus_s - minus_s / period + minus_dm[i]
        dxs.append(_dx(plus_s, minus_s, tr_s))
    out: list[float] = [sum(dxs[:period]) / period]
    for dx in dxs[period:]:
        out.append((out[-1] * (period - 1) + dx) / period)
    return out


def _dx(plus_s: float, minus_s: float, tr_s: float) -> float:
    if tr_s <= 0.0:
        return 0.0
    di_plus = 100.0 * plus_s / tr_s
    di_minus = 100.0 * minus_s / tr_s
    denom = di_plus + di_minus
    if denom == 0.0:
        return 0.0
    return 100.0 * abs(di_plus - di_minus) / denom


def rsi(closes: Sequence[float], period: int = 14) -> list[float]:
    """Relative strength index with Wilder smoothing (see module docstring).

    Needs at least ``period + 1`` closes (``period`` changes); returns
    ``len(closes) - period`` entries. Raises ``ValueError`` on empty/short
    input or ``period < 1``.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    n = len(closes)
    if n == 0:
        raise ValueError("closes must not be empty")
    if n < period + 1:
        raise ValueError(f"need at least {period + 1} closes, got {n}")
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, n):
        change = closes[i] - closes[i - 1]
        gains.append(change if change > 0 else 0.0)
        losses.append(-change if change < 0 else 0.0)
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out = [_rsi_from_averages(avg_gain, avg_loss)]
    for g, loss in zip(gains[period:], losses[period:], strict=True):
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out.append(_rsi_from_averages(avg_gain, avg_loss))
    return out


def _rsi_from_averages(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0.0:
        return 50.0 if avg_gain == 0.0 else 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


__all__ = ["adx", "atr", "ema", "rsi"]
