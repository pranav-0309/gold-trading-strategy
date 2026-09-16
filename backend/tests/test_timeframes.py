"""Tests for the shared timeframe vocabulary (mirrors contract.ts)."""

from app.timeframes import (
    ALL_TIMEFRAMES,
    CANDLE_TIMEFRAMES,
    TIMEFRAME_SECONDS,
    is_timeframe,
    timeframe_seconds,
)

CONTRACT_TIMEFRAME_SECONDS = {"M5": 300, "M15": 900, "H1": 3600, "H4": 14400}


def test_contract_timeframes_match_exactly() -> None:
    assert CANDLE_TIMEFRAMES == ("M5", "M15", "H1", "H4")
    for timeframe, seconds in CONTRACT_TIMEFRAME_SECONDS.items():
        assert TIMEFRAME_SECONDS[timeframe] == seconds  # type: ignore[index]


def test_m1_is_available_to_the_backend_but_not_the_contract() -> None:
    assert "M1" in ALL_TIMEFRAMES
    assert "M1" not in CANDLE_TIMEFRAMES


def test_all_timeframes_matches_seconds_table() -> None:
    assert set(ALL_TIMEFRAMES) == set(TIMEFRAME_SECONDS)
    assert len(ALL_TIMEFRAMES) == len(TIMEFRAME_SECONDS)


def test_timeframe_seconds_helper() -> None:
    assert timeframe_seconds("M1") == 60
    assert timeframe_seconds("M5") == 300
    assert timeframe_seconds("H4") == 14400


def test_is_timeframe_accepts_supported_values() -> None:
    assert is_timeframe("M5") is True
    assert is_timeframe("M1") is True
    assert is_timeframe("H4") is True


def test_is_timeframe_rejects_unsupported_values() -> None:
    assert is_timeframe("M3") is False
    assert is_timeframe("m5") is False
    assert is_timeframe("H2") is False
    assert is_timeframe("") is False
