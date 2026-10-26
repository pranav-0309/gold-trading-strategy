"""Tests for history gap detection and fetch warm-up (both pure, no IO)."""

from app.backtest.warmup import WARMUP_BARS, WEEKEND_SLACK_SECONDS, required_fetch_start
from app.market.history_gaps import find_missing_intervals, find_overlaps
from app.strategy.params import StrategyParams
from app.timeframes import TIMEFRAME_SECONDS

TF = 3600  # H1


def _hourly_range(start: int, count: int) -> list[int]:
    """Build ``count`` consecutive hourly bar times starting at ``start``."""
    return [start + index * TF for index in range(count)]


# ---------------------------------------------------------------------------
# history_gaps.py
# ---------------------------------------------------------------------------


def test_empty_existing_returns_full_interval() -> None:
    assert find_missing_intervals([], 1000, 2000, TF) == [(1000, 2000)]


def test_full_coverage_returns_empty() -> None:
    existing = _hourly_range(0, 5)
    assert find_missing_intervals(existing, 0, 4 * TF, TF) == []


def test_two_of_three_weeks_present_returns_prefix_only() -> None:
    fetch_start = 0
    end_s = 3 * 7 * 24 * TF
    # Only the last two weeks are cached; the first week must be fetched.
    existing = _hourly_range(7 * 24 * TF, 2 * 7 * 24)
    end_s = existing[-1]
    missing = find_missing_intervals(existing, fetch_start, end_s, TF)
    assert missing == [(fetch_start, existing[0] - 1)]
    assert len(missing) == 1


def test_hole_detection_returns_middle_gap() -> None:
    existing = [0, TF, 2 * TF, 10 * TF, 11 * TF]
    assert find_missing_intervals(existing, 0, 11 * TF, TF) == [(2 * TF + 1, 10 * TF - 1)]


def test_single_bar_jitter_within_tolerance_is_not_a_hole() -> None:
    existing = [0, TF, 2 * TF]
    assert find_missing_intervals(existing, 0, 2 * TF, TF) == []


def test_suffix_gap_returns_tail_interval() -> None:
    existing = [0, TF, 2 * TF]
    assert find_missing_intervals(existing, 0, 5 * TF, TF) == [(2 * TF + 1, 5 * TF)]


def test_overlaps_empty_on_a_clean_single_grid() -> None:
    assert find_overlaps(_hourly_range(0, 5), TF) == []
    assert find_overlaps([], TF) == []


def test_overlaps_flag_interleaved_broker_and_aggregator_grids() -> None:
    """Two H4 writers on different anchors interleave 3h/1h-spaced bars."""
    h4 = TIMEFRAME_SECONDS["H4"]
    broker_grid = [1_700_000_000 + index * h4 for index in range(3)]
    # The UTC-epoch aggregator grid sits 3h after the broker's server-anchored one.
    aggregator_grid = [time + 3 * 3600 for time in broker_grid]
    interleaved = sorted(broker_grid + aggregator_grid)

    overlaps = find_overlaps(interleaved, h4)

    assert overlaps == list(zip(interleaved, interleaved[1:], strict=False))
    assert len(overlaps) == len(interleaved) - 1


def test_overlaps_ignore_duplicate_timestamps() -> None:
    """A repeated timestamp is not a second grid (the unique index forbids it)."""
    assert find_overlaps([0, TF, TF, 2 * TF], TF) == []


# ---------------------------------------------------------------------------
# warmup.py
# ---------------------------------------------------------------------------


def test_warmup_bars_match_strategy_param_derivation() -> None:
    from app.strategy.regime import RegimeParams

    params = StrategyParams()
    regime = RegimeParams()
    assert WARMUP_BARS == {"H4": 52, "H1": 60, "M15": 15}
    # H4 = max(ema_slow + 1, regime's _h4_sufficient floor) = max(51, 52).
    sufficient = (
        max(
            2 * regime.adx_period,
            regime.ema_slow,
            regime.atr_period,
            regime.range_width_bars - regime.trend_confirm_bars + 1,
        )
        + regime.trend_confirm_bars
        - 1
    )
    assert WARMUP_BARS["H4"] == max(params.ema_slow + 1, sufficient)
    assert WARMUP_BARS["H1"] == params.level_lookback
    assert WARMUP_BARS["M15"] == params.rsi_period + 1


def test_h4_warmup_clears_regime_sufficient_floor() -> None:
    # The regime classifier's ``_h4_sufficient`` floor must be cleared by the
    # first evaluated bar, for both the default and a custom (ema_slow=30) set.
    from app.strategy.regime import RegimeParams

    regime = RegimeParams()
    sufficient = (
        max(
            2 * regime.adx_period,
            regime.ema_slow,
            regime.atr_period,
            regime.range_width_bars - regime.trend_confirm_bars + 1,
        )
        + regime.trend_confirm_bars
        - 1
    )
    assert sufficient == 52
    assert WARMUP_BARS["H4"] >= sufficient
    assert WARMUP_BARS["H4"] >= 2 * regime.adx_period + regime.trend_confirm_bars - 1
    custom = StrategyParams(ema_slow=30)
    fetch = required_fetch_start(1_000_000, custom)
    assert fetch["H4"] <= 1_000_000 - sufficient * TIMEFRAME_SECONDS["H4"] - WEEKEND_SLACK_SECONDS


def test_required_fetch_start_is_before_start_with_weekend_slack() -> None:
    start_s = 1_700_000_000
    assert WEEKEND_SLACK_SECONDS == 4 * 86400
    fetch = required_fetch_start(start_s)
    for tf, bars in WARMUP_BARS.items():
        expected = start_s - bars * TIMEFRAME_SECONDS[tf] - WEEKEND_SLACK_SECONDS
        assert fetch[tf] == expected
        assert fetch[tf] < start_s


def test_required_fetch_start_respects_custom_params() -> None:
    params = StrategyParams(ema_slow=30, level_lookback=20, rsi_period=7, atr_period=7)
    fetch = required_fetch_start(1_000_000, params)
    # H4 is floored by the regime-sufficient bar count (52), not ema_slow + 1.
    assert fetch["H4"] == 1_000_000 - 52 * TIMEFRAME_SECONDS["H4"] - WEEKEND_SLACK_SECONDS
    assert fetch["H1"] == 1_000_000 - 20 * TIMEFRAME_SECONDS["H1"] - WEEKEND_SLACK_SECONDS
    assert fetch["M15"] == 1_000_000 - 8 * TIMEFRAME_SECONDS["M15"] - WEEKEND_SLACK_SECONDS
