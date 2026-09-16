"""Tests for the single MT5→UTC normalization point."""

from datetime import UTC, datetime, timedelta, timezone

from app.timeutil import (
    as_utc,
    broker_epoch_to_utc,
    epoch_ms_to_utc,
    now_utc,
    utc_day_key,
    utc_to_epoch_ms,
    utc_to_epoch_seconds,
    verify_broker_time_base,
)

EPOCH_2024 = 1_700_000_000
EPOCH_2024_MS = 1_700_000_000_000


def test_broker_epoch_to_utc_is_timezone_aware() -> None:
    moment = broker_epoch_to_utc(EPOCH_2024)
    assert moment.tzinfo is UTC
    assert moment == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)


def test_epoch_seconds_round_trip() -> None:
    moment = broker_epoch_to_utc(EPOCH_2024)
    assert utc_to_epoch_seconds(moment) == EPOCH_2024


def test_epoch_ms_round_trip() -> None:
    moment = epoch_ms_to_utc(EPOCH_2024_MS)
    assert moment == broker_epoch_to_utc(EPOCH_2024)
    assert utc_to_epoch_ms(moment) == EPOCH_2024_MS


def test_epoch_ms_round_trip_is_exact_for_sub_second_values() -> None:
    """Float-based conversion truncates 1 ms low for a fraction of timestamps."""
    for ms in (EPOCH_2024_MS + 1, EPOCH_2024_MS + 123, EPOCH_2024_MS + 999):
        assert utc_to_epoch_ms(epoch_ms_to_utc(ms)) == ms
    assert epoch_ms_to_utc(EPOCH_2024_MS + 123) == datetime(
        2023, 11, 14, 22, 13, 20, 123_000, tzinfo=UTC
    )


def test_utc_to_epoch_seconds_truncates_sub_second_precision() -> None:
    moment = datetime(2024, 1, 1, 0, 0, 0, 500_000, tzinfo=UTC)
    assert utc_to_epoch_seconds(moment) == utc_to_epoch_seconds(moment.replace(microsecond=0))


def test_naive_datetimes_are_treated_as_utc() -> None:
    naive = datetime(2024, 1, 1, 12, 0, 0)
    assert utc_to_epoch_seconds(naive) == utc_to_epoch_seconds(
        datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    )
    assert as_utc(naive).tzinfo is UTC


def test_non_utc_aware_datetimes_are_converted() -> None:
    plus_four = datetime(2024, 1, 1, 16, 0, 0, tzinfo=timezone(timedelta(hours=4)))
    assert utc_to_epoch_seconds(plus_four) == utc_to_epoch_seconds(
        datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    )


def test_now_utc_is_aware_utc() -> None:
    assert now_utc().tzinfo is UTC


def test_utc_day_key_format() -> None:
    assert utc_day_key(broker_epoch_to_utc(EPOCH_2024)) == "2023-11-14"
    assert utc_day_key(datetime(2024, 3, 9, 23, 59, 59)) == "2024-03-09"


def test_utc_day_key_normalizes_non_utc_input() -> None:
    plus_four = datetime(2024, 1, 2, 2, 0, 0, tzinfo=timezone(timedelta(hours=4)))
    assert utc_day_key(plus_four) == "2024-01-01"


def test_verify_broker_time_base_accepts_matching_epochs() -> None:
    wall_clock = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    bar_epoch = utc_to_epoch_seconds(wall_clock - timedelta(hours=4))
    tick_epoch = utc_to_epoch_seconds(wall_clock - timedelta(seconds=1))
    ok, diagnostic = verify_broker_time_base(bar_epoch, tick_epoch, wall_clock)
    assert ok is True
    assert "ok=True" in diagnostic
    assert "bar_offset" in diagnostic and "tick_offset" in diagnostic


def test_verify_broker_time_base_accepts_tick_without_tick_epoch() -> None:
    wall_clock = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    ok, diagnostic = verify_broker_time_base(utc_to_epoch_seconds(wall_clock), None, wall_clock)
    assert ok is True
    assert "tick_offset" not in diagnostic


def test_verify_broker_time_base_rejects_wildly_off_stamp() -> None:
    wall_clock = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    bar_epoch = utc_to_epoch_seconds(wall_clock - timedelta(days=400))
    ok, diagnostic = verify_broker_time_base(bar_epoch, None, wall_clock)
    assert ok is False
    assert "ok=False" in diagnostic


def test_verify_broker_time_base_is_pure_and_uses_the_given_wall_clock() -> None:
    wall_clock = datetime(2030, 6, 1, 0, 0, 0, tzinfo=UTC)
    ok, _ = verify_broker_time_base(utc_to_epoch_seconds(wall_clock), None, wall_clock)
    assert ok is True


def test_verify_broker_time_base_rejects_when_tick_is_off() -> None:
    wall_clock = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    good_bar = utc_to_epoch_seconds(wall_clock)
    bad_tick = utc_to_epoch_seconds(wall_clock - timedelta(days=30))
    ok, diagnostic = verify_broker_time_base(good_bar, bad_tick, wall_clock)
    assert ok is False
    assert "tick_offset" in diagnostic
