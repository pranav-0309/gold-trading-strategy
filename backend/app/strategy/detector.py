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
   (boundary inclusive). With ``reject_near_level_entries=True`` only tested
   swings (≥2 touches) qualify — bare round numbers are dropped (see
   :mod:`app.strategy.levels`, post-mortem F8).
3. M15 confirmation on the closed trigger bar: RSI in the directional zone
   (inclusive bounds) AND a rejection candle (``wick_fraction`` via
   :mod:`app.strategy.candles`). A bar confirming only the counter-bias
   direction reports ``wrong-bias``.
4. Counter-trend structure-break path (Phase 2, §1.3; roadmap 2.5), evaluated on
   a counter-bias confirmation **before** the ``wrong-bias`` veto and inert
   unless ``counter_trend_enabled`` is set. When on, a counter-bias bar that
   would otherwise report ``wrong-bias`` may fire instead if the trend
   direction's own extreme has stopped extending (``_no_new_extreme`` on the
   bias side) — the §1.3 failed-low/failed-high structure break — and the fade
   is not too close to the extreme when ``min_distance_from_extreme_atr`` is
   set. It emits a setup whose ``direction`` is opposite to ``bias`` with reason
   ``counter-trend-structure``. With the knob off this stage is skipped and the
   output is byte-identical to the pre-Phase-2 detector.

5. Exhaustion/reversal gates (post-mortem RC-1, remediation F6), appended
   after the existing bias/level checks and after the counter-bias veto, so a
   counter-trend bar still reports ``wrong-bias`` rather than hiding behind a
   trend-aligned gate. Each is inert unless its ``StrategyParams`` knob is set.
   They are evaluated **bias-first**, so the most explanatory reason wins:

   a. ``min_distance_from_extreme_atr`` (X) → ``too-close-to-extreme``: block a
      short whose trigger close is within ``X × ATR`` of the low of the prior
      ``atr_period`` bars (shorting into the low after a rejection off it);
      mirrored for longs vs the window high. The trigger bar itself is excluded
      from the window so the gate reads the *pre-trigger* extreme, not the bar
      being judged. Blocks when ``close - low <= X × ATR`` (boundary inclusive:
      exactly X × ATR counts as too close).
   b. ``require_new_low_bars`` (M) → ``no-new-extreme``: a short is allowed
      when the trigger bar is the lowest of the last ``M + 1`` bars (it made a
      new M-bar low), **or** when some bar within the last ``M`` undercut its
      own prior-``M`` lows (a recent new low — the move is still extending).
      It is blocked when the trigger is not the window minimum and no recent
      bar made a new low: the down-move has stopped extending, i.e. it is
      exhausted (Sep-24: four shorts after the 4244 bottom, none after a new
      low). Mirrored via ``require_new_high_bars`` for longs.
   c. ``max_consecutive_higher_lows`` (K) → ``structure-reversal``: block a
      short when the last K+1 M15 bars print consecutively higher lows (the
      bounce structure); mirrored via ``max_consecutive_lower_highs``.

   The gates apply **symmetrically** — the same rules run for the aligned
   direction whichever side the bias is on (mirroring ``wrong-bias``).

6. Regime gate (Phase 2, target-architecture §1.2), the *last* gate before a
   setup is emitted and inert unless ``regime_gate_enabled`` is set. It
   classifies the causal regime on the same closed-bar window (with the
   optional ``event_windows``): a ``range`` regime blocks a trend/breakout
   entry (``regime-range``); a ``high_vol_event`` regime blocks every new entry
   (``regime-event``). A ``range`` verdict whose ``detail`` is
   ``insufficient-data`` is a too-short H4 window rather than genuine chop, so
   it is INERT (the setup is still emitted, byte-identical to the knob-off
   path); ``high_vol_event`` only ever arises from an event window or an ATR
   spike, so it always blocks. Because it runs after the exhaustion gates, a
   counter-trend bar still reports ``wrong-bias`` and the exhaustion reasons
   still win. With the knob off the classifier is never called, so the output
   is byte-identical to the pre-Phase-2 detector.

Reason vocabulary: ``forming-bar``, ``insufficient-data``, ``neutral-bias``
(plus ``ema-cross`` | ``ema-separation`` | ``price-vs-ema-fail``),
``no-level-touch``, ``long-disabled``, ``rsi-zone-fail``, ``no-rejection``,
``wrong-bias``, ``too-close-to-extreme``, ``no-new-extreme``,
``structure-reversal``, ``regime-range``, ``regime-event``,
``counter-trend-structure``, ``setup-ok``.

Long-book / session knobs (post-mortem §4.4, remediation P3-3), all inert at
their defaults:

* ``allow_longs=False`` blocks long-bias *setups* with ``long-disabled``; short
  bias is untouched, and a counter-trend short taken off a long bias is not a
  long-bias setup so it still fires. Placed after the level check so
  ``no-level-touch`` stays the more specific reason, and after the counter-trend
  branch so the fade is decided first.
* ``session_rsi_bands`` replaces a ``(session, side)`` RSI zone for the
  trigger bar's session (classified with the same UTC-hour classifier the
  backtest/live session gate uses). Only the confirmation zone is affected.

Pure module: :mod:`app.broker.base` / :mod:`app.risk` value types + Wave 1
strategy modules only. No MT5/Mongo/FastAPI/Backtrader imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.risk.session import session_for_timestamp
from app.risk.types import BarSeries
from app.strategy import candles, indicators, levels, regime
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
    #: Trigger-bar RSI read-out for the audit log (setup_decisions.rsi); None
    #: on paths that return before the confirmation stage computes it.
    rsi: float | None = None


def _rsi_zones(
    trigger_time_s: int, params: StrategyParams
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Resolve the ``(long_zone, short_zone)`` RSI bounds for this trigger bar.

    Global bounds by default; a :class:`~app.strategy.params.SessionRsiBand`
    whose session matches the trigger bar replaces the matching side's zone.
    """
    long_zone = (params.rsi_long_min, params.rsi_long_max)
    short_zone = (params.rsi_short_min, params.rsi_short_max)
    if not params.session_rsi_bands:
        return long_zone, short_zone
    session = session_for_timestamp(trigger_time_s * 1000)
    for band in params.session_rsi_bands:
        if band.session != session:
            continue
        if band.side == "long":
            long_zone = (band.min, band.max)
        else:
            short_zone = (band.min, band.max)
    return long_zone, short_zone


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


def _touched_level(price: float, h1: BarSeries, atr: float, params: StrategyParams) -> float | None:
    """Nearest H1 level within ``level_touch_atr`` × ATR (inclusive), if any."""
    candidate_levels = levels.find_levels(
        h1,
        lookback=params.level_lookback,
        round_step=params.round_step,
        require_tested=params.reject_near_level_entries,
        touch_atr=params.level_touch_atr,
        atr=atr,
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


def _window_high_low(m15: BarSeries, trigger_idx: int, lookback: int) -> tuple[float, float]:
    """High/low of the bars *before* ``trigger_idx`` over at most ``lookback`` bars."""
    start = max(0, trigger_idx - lookback)
    window = m15[start:trigger_idx]
    if not window:
        return (m15[trigger_idx].high, m15[trigger_idx].low)
    return (max(b.high for b in window), min(b.low for b in window))


def _made_new_extreme(direction: Direction, m15: BarSeries, j: int, bars: int) -> bool:
    """True when bar ``j`` undercut the prior ``bars`` lows (mirror: overshot highs)."""
    start = max(0, j - bars)
    if start == j:
        return False
    if direction == "short":
        return m15[j].low < min(m15[k].low for k in range(start, j))
    return m15[j].high > max(m15[k].high for k in range(start, j))


def _too_close_to_extreme(
    direction: Direction, m15: BarSeries, trigger_idx: int, atr: float, params: StrategyParams
) -> bool:
    """Block a setup whose close sits within X × ATR of the pre-trigger extreme."""
    mult = params.min_distance_from_extreme_atr
    if mult is None:
        return False
    close = m15[trigger_idx].close
    high, low = _window_high_low(m15, trigger_idx, params.atr_period)
    distance = close - low if direction == "short" else high - close
    return distance <= mult * atr + _EPS


def _no_new_extreme_bars(direction: Direction, m15: BarSeries, trigger_idx: int, bars: int) -> bool:
    """Block a setup when the extreme stopped extending over ``bars`` bars.

    A short is allowed while the newest of the last ``bars + 1`` bars is the
    lowest (the trigger undercut its M predecessors); otherwise it is allowed
    only when the most recent new low is *not* stale, i.e. some bar within the
    last ``bars`` undercut its own prior-``bars`` lows. When neither holds the
    move has stopped making lows → blocked.
    """
    if trigger_idx <= bars:
        # Too few bars behind the trigger to prove exhaustion: no evidence.
        return False
    extreme_idx = (
        min(range(max(0, trigger_idx - bars), trigger_idx + 1), key=lambda i: m15[i].low)
        if direction == "short"
        else max(range(max(0, trigger_idx - bars), trigger_idx + 1), key=lambda i: m15[i].high)
    )
    if extreme_idx == trigger_idx:
        return False
    return not any(
        _made_new_extreme(direction, m15, j, bars)
        for j in range(max(bars, trigger_idx - bars), trigger_idx)
    )


def _no_new_extreme(
    direction: Direction, m15: BarSeries, trigger_idx: int, params: StrategyParams
) -> bool:
    """Block a setup when the extreme stopped extending (failed-low/high rule)."""
    bars = params.require_new_low_bars if direction == "short" else params.require_new_high_bars
    if bars is None:
        return False
    return _no_new_extreme_bars(direction, m15, trigger_idx, bars)


def _structure_reversal(
    direction: Direction, m15: BarSeries, trigger_idx: int, params: StrategyParams
) -> bool:
    """Block a setup preceded by K consecutively higher lows / lower highs."""
    k = (
        params.max_consecutive_higher_lows
        if direction == "short"
        else params.max_consecutive_lower_highs
    )
    if k is None:
        return False
    start = trigger_idx - k
    if start < 0:
        return False
    return all(
        m15[i].low > m15[i - 1].low if direction == "short" else m15[i].high < m15[i - 1].high
        for i in range(start + 1, trigger_idx + 1)
    )


def _counter_trend_structure(
    bias: Direction, m15: BarSeries, trigger_idx: int, params: StrategyParams
) -> bool:
    """True when the trend's own extreme has stopped extending (exhaustion confirmed).

    ``bias`` is the trend side being faded; §1.3's "failed-low for longs /
    failed-high for shorts" is the trend-direction exhaustion confirmation, so
    this delegates to the existing failed-extreme rule ``_no_new_extreme`` on
    ``bias``: a long bias is exhausted when its high stopped making new highs; a
    short bias when its low stopped making new lows. An unset
    ``require_new_low_bars`` / ``require_new_high_bars`` window falls back to
    ``atr_period`` so the switch is functional on the default knob set. The §1.3
    regime / ``>=X×ATR`` clauses are handled elsewhere: the regime gate is a
    separate detector stage and the tighter stop is a risk-layer concern the
    pure detector does not own.
    """
    bars = params.require_new_low_bars if bias == "short" else params.require_new_high_bars
    if bars is None:
        bars = params.atr_period
    return _no_new_extreme_bars(bias, m15, trigger_idx, bars)


def evaluate(
    h4: BarSeries,
    h1: BarSeries,
    m15: BarSeries,
    params: StrategyParams | None = None,
    *,
    m15_forming: bool = False,
    event_windows: Sequence[tuple[int, int]] = (),
) -> DetectorResult:
    """Evaluate one aligned (H4, H1, M15) window; see the module docstring.

    ``event_windows`` are optional ``(start_s, end_s)`` UTC calendar-event
    windows handed to the regime gate; the default ``()`` keeps every existing
    caller (backtest, live) byte-identical. They only matter when
    ``regime_gate_enabled`` is set.
    """
    resolved = params if params is not None else StrategyParams()
    if m15_forming:
        return DetectorResult(bias="neutral", setup=None, reasons=("forming-bar",), atr=None)
    need_h4 = max(resolved.ema_slow + 1, resolved.atr_period)
    need_m15 = max(resolved.rsi_period + 1, resolved.atr_period)
    if len(h4) < need_h4 or len(h1) < 1 or len(m15) < need_m15:
        return DetectorResult(bias="neutral", setup=None, reasons=("insufficient-data",), atr=None)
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
        return DetectorResult(bias=bias, setup=None, reasons=("no-level-touch",), atr=atr_trigger)
    long_zone, short_zone = _rsi_zones(trigger.time, resolved)
    long_min, long_max = long_zone
    short_min, short_max = short_zone
    rsi_last = indicators.rsi([b.close for b in m15], resolved.rsi_period)[-1]
    long_rsi = long_min <= rsi_last <= long_max
    short_rsi = short_min <= rsi_last <= short_max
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
        # Optional counter-trend / structure-break path (Phase 2, §1.3; roadmap
        # 2.5), placed BEFORE the ``wrong-bias`` gate as the plan requires.
        # Inert unless ``counter_trend_enabled`` is set, so the default path
        # returns ``wrong-bias`` byte-identically to the pre-Phase-2 detector.
        if resolved.counter_trend_enabled:
            trigger_idx = len(m15) - 1
            counter_direction: Direction = "short" if bias == "long" else "long"
            structure_break = _counter_trend_structure(bias, m15, trigger_idx, resolved)
            # §1.3's ``>= X × ATR from the extreme`` clause: skip only when the
            # distance gate (if set) says the fade is too close to the extreme.
            far_enough = not _too_close_to_extreme(
                counter_direction, m15, trigger_idx, atr_trigger, resolved
            )
            if structure_break and far_enough:
                setup = Setup(
                    direction=counter_direction,
                    bias=bias,
                    trigger_price=price,
                    atr_at_trigger=atr_trigger,
                    reasons=("counter-trend-structure",),
                    touched_level=touched,
                )
                return DetectorResult(
                    bias=bias,
                    setup=setup,
                    reasons=("counter-trend-structure",),
                    atr=atr_trigger,
                    rsi=rsi_last,
                )
        return DetectorResult(
            bias=bias, setup=None, reasons=("wrong-bias",), atr=atr_trigger, rsi=rsi_last
        )
    if bias == "long" and not resolved.allow_longs:
        # Long book gated off (post-mortem §4.4): block the long-bias setup
        # itself, after the counter-trend branch so a fade (a short, not a long
        # setup) is unaffected, and report the specific reason rather than
        # falling through to a misleading RSI/rejection failure.
        return DetectorResult(
            bias=bias, setup=None, reasons=("long-disabled",), atr=atr_trigger, rsi=rsi_last
        )
    if aligned_ok:
        trigger_idx = len(m15) - 1
        # Exhaustion/reversal gates: only reachable for a trend-aligned bar
        # that would otherwise fire, so they refine a candidate rather than
        # mask a counter-trend (``wrong-bias``) or confirmation failure.
        if _too_close_to_extreme(bias, m15, trigger_idx, atr_trigger, resolved):
            return DetectorResult(
                bias=bias,
                setup=None,
                reasons=("too-close-to-extreme",),
                atr=atr_trigger,
                rsi=rsi_last,
            )
        if _no_new_extreme(bias, m15, trigger_idx, resolved):
            return DetectorResult(
                bias=bias, setup=None, reasons=("no-new-extreme",), atr=atr_trigger, rsi=rsi_last
            )
        if _structure_reversal(bias, m15, trigger_idx, resolved):
            return DetectorResult(
                bias=bias,
                setup=None,
                reasons=("structure-reversal",),
                atr=atr_trigger,
                rsi=rsi_last,
            )
        # Regime gate (Phase 2): LAST gate before emitting a setup, so a
        # counter-trend bar still reports ``wrong-bias`` and the exhaustion
        # reasons stay the most specific. Inert unless the knob is set, so the
        # default path never calls the classifier (byte-identical parity).
        if resolved.regime_gate_enabled:
            regime_result = regime.classify_regime(
                h4, h1, m15, now_s=trigger.time, event_windows=event_windows
            )
            if regime_result.regime is regime.Regime.HIGH_VOL_EVENT:
                return DetectorResult(
                    bias=bias, setup=None, reasons=("regime-event",), atr=atr_trigger, rsi=rsi_last
                )
            # A RANGE carrying ``insufficient-data`` is a too-short H4 window,
            # not chop: it must be INERT (fall through to emit the setup), so
            # the knob-on path stays byte-identical to the knob-off path there.
            # HIGH_VOL_EVENT never comes from insufficient data (event-window /
            # atr-spike only), so its block stays unconditional.
            if (
                regime_result.regime is regime.Regime.RANGE
                and regime_result.detail != "insufficient-data"
            ):
                return DetectorResult(
                    bias=bias, setup=None, reasons=("regime-range",), atr=atr_trigger, rsi=rsi_last
                )
        setup = Setup(
            direction=bias,
            bias=bias,
            trigger_price=price,
            atr_at_trigger=atr_trigger,
            reasons=("setup-ok",),
            touched_level=touched,
        )
        return DetectorResult(
            bias=bias, setup=setup, reasons=("setup-ok",), atr=atr_trigger, rsi=rsi_last
        )
    failures: list[str] = []
    aligned_rsi, aligned_rej = (long_rsi, long_rej) if bias == "long" else (short_rsi, short_rej)
    if not aligned_rsi:
        failures.append("rsi-zone-fail")
    if not aligned_rej:
        failures.append("no-rejection")
    return DetectorResult(
        bias=bias, setup=None, reasons=tuple(failures), atr=atr_trigger, rsi=rsi_last
    )


__all__ = ["Bias", "DetectorResult", "Direction", "Setup", "evaluate"]
