"""Regression: the backtest must not feed still-forming H4/H1 bars to the detector.

The live loop promotes a higher-TF bar only once it has closed; in the backtest
the trigger close is the M15 bar's open + 900 s, so a bar with
``open + timeframe > trigger close`` is still forming and its unclosed close is
future price. :class:`app.backtest.bt_strategy.GoldStrategy` assembles its H4/H1
windows through :func:`app.backtest.bt_strategy._closed_upto`; these tests pin
that rule (exclusion, boundary, monotonic resume) and prove the detector's bias
through the strategy window equals its bias on the closed bars only.
"""

from __future__ import annotations

from app.backtest.bt_strategy import _closed_upto
from app.broker.base import Bar
from app.strategy.detector import evaluate
from app.strategy.params import StrategyParams

# Seconds per H1/H4 bar (values used by ``GoldStrategy._on_bar``, from
# ``app.timeframes.TIMEFRAME_SECONDS``); M15 = 900 s.
H1_SECONDS = 3600
H4_SECONDS = 14400
# Epoch second on the H4/H1/M15 grid (a multiple of 14400): higher-TF bar opens
# phase-align with the M15 clock, which is what makes the phasing below exact.
T0 = 4 * H4_SECONDS


def _bar(t: int, c: float) -> Bar:
    return Bar(time=t, open=c - 1.0, high=c + 1.0, low=c - 2.0, close=c, volume=1)


def _h4_rising_closed(end: int, n: int = 60) -> list[Bar]:
    """``n`` rising H4 bars whose LAST one opens at ``end`` (closes at end+H4)."""
    return [_bar(end - (n - 1 - i) * H4_SECONDS, 2000.0 + i * 2.0) for i in range(n)]


def _h1_span(end: int, n: int = 65) -> list[Bar]:
    """``n`` H1 sawtooth bars ending at ``end`` (level-set fodder, as in parity)."""
    bars: list[Bar] = []
    for i in range(n):
        close = 1995.0 + 10.0 * abs(((i % 20) - 10) / 10)
        bars.append(_bar(end - (n - 1 - i) * H1_SECONDS, close))
    return bars


def _m15_up_to(t: int, n: int = 16) -> list[Bar]:
    """``n`` alt M15 bars whose LAST bar opens at ``t`` (trigger close t+900)."""
    return [_bar(t - (n - 1 - i) * 900, 2000.0 + (1.0 if i % 2 == 0 else -1.0)) for i in range(n)]


def test_still_forming_bar_excluded_until_closed():
    closed = _h4_rising_closed(T0 - H4_SECONDS)
    forming = _bar(T0 - 3600, 1905.0)  # closes at T0 + 10800 > trigger close T0 + 900
    series = closed + [forming]
    # Strategy wiring: trigger close = M15 open + 900.
    end = _closed_upto(series, H4_SECONDS, T0 + 900, 0)
    assert series[:end] == closed  # forming bar invisible to the detector
    # The pre-fix rule (`open <= trigger open`) leaked exactly that bar:
    bars_with_open_at_or_before_trigger = [b for b in series if b.time <= T0]
    assert bars_with_open_at_or_before_trigger == series
    # Same rule holds for H1:
    h1_closed = _h1_span(T0 - H1_SECONDS)
    h1 = h1_closed + [_bar(T0, 2000.0)]  # last opens T0, closes T0+3600 = still forming
    assert h1[: _closed_upto(h1, H1_SECONDS, T0 + 900, 0)] == h1_closed


def test_bar_closing_exactly_at_trigger_close_is_included():
    """Equality is closed: the live loop promotes a bar whose close == trigger close."""
    bars = _h4_rising_closed(T0 - H4_SECONDS)
    closing_now = _bar(T0 - 3600, 1905.0)  # closes at exactly T0 + 900
    series = bars + [closing_now]
    assert _closed_upto(series, H4_SECONDS, (T0 - 3600) + H4_SECONDS, 0) == len(series)


def test_window_end_only_grows_as_trigger_close_advances():
    """The strategy resumes from its cursor; the count never shrinks or jumps."""

    forming = _bar(T0 - 3600, 1905.0)  # closes at T0 + 10800
    series = _h4_rising_closed(T0 - H4_SECONDS) + [forming]
    end0 = _closed_upto(series, H4_SECONDS, T0 + 900, 0)
    # Two M15 closes later (trigger close T0 + 2500): still not closed.
    assert _closed_upto(series, H4_SECONDS, T0 + 2500, end0) == end0
    # At T0 + 10800 the bar has closed and is promoted exactly once.
    promoted = _closed_upto(series, H4_SECONDS, T0 + 10800, end0)
    assert promoted == end0 + 1
    assert _closed_upto(series, H4_SECONDS, T0 + 10800, promoted) == promoted


def test_detector_bias_through_strategy_window_equals_closed_bars_only():
    """The strategy's assembled window yields the detector's closed-bars-only bias.

    With the forming H4 crash bar leaked in (the pre-fix rule included it), the
    last two H4 closes read [2118, 1905] and the bias flips to neutral — so
    this test is sensitive to the exact off-by-one the fix removes.
    """
    h4 = _h4_rising_closed(T0 - H4_SECONDS) + [_bar(T0 - 3600, 1905.0)]
    h1 = _h1_span(T0 - H1_SECONDS)
    m15 = _m15_up_to(T0)
    end = _closed_upto(h4, H4_SECONDS, T0 + 900, 0)
    params = StrategyParams()
    via_strategy = evaluate(h4[:end], h1, m15, params)
    closed_only = evaluate(h4[:-1], h1, m15, params)
    assert via_strategy == closed_only
    assert via_strategy.bias == "long"  # grounded: the closed prefix is rising
    # The leak (full series) would have seen the forming close and disagreed:
    leaked = evaluate(h4, h1, m15, params)
    assert leaked != via_strategy
    assert leaked.bias == "neutral"
