"""Tests for history gap detection and fetch warm-up (both pure, no IO)."""

from app.backtest.warmup import WARMUP_BARS, WEEKEND_SLACK_SECONDS, required_fetch_start
from app.market.history_gaps import find_missing_intervals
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


# ---------------------------------------------------------------------------
# warmup.py
# ---------------------------------------------------------------------------


def test_warmup_bars_match_strategy_param_derivation() -> None:
    params = StrategyParams()
    assert WARMUP_BARS == {"H4": 51, "H1": 60, "M15": 15}
    assert WARMUP_BARS["H4"] == params.ema_slow + 1
    assert WARMUP_BARS["H1"] == params.level_lookback
    assert WARMUP_BARS["M15"] == params.rsi_period + 1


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
    assert fetch["H4"] == 1_000_000 - 31 * TIMEFRAME_SECONDS["H4"] - WEEKEND_SLACK_SECONDS
    assert fetch["H1"] == 1_000_000 - 20 * TIMEFRAME_SECONDS["H1"] - WEEKEND_SLACK_SECONDS
    assert fetch["M15"] == 1_000_000 - 8 * TIMEFRAME_SECONDS["M15"] - WEEKEND_SLACK_SECONDS
