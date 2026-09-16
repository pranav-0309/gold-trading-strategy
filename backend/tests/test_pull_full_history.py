"""Unit tests for the pure helpers in ``scripts/pull_full_history.py``.

Only chunking/range/parse logic is covered here — nothing touches a live MT5
terminal. Idempotent upsert semantics are already pinned by
``test_repositories.py`` (``OhlcRepository.upsert_bars``).
"""

import pytest

from app.broker.base import Bar
from scripts.pull_full_history import (
    CHUNK_SIZE,
    TERMINAL_MAX_BARS,
    depth_notice,
    format_bar_range,
    merge_pages,
    parse_symbols,
    parse_timeframes,
)

GOLD = "XAUUSD-VIP"
DXY = "USDX."


def make_bar(time: int) -> Bar:
    return Bar(time=time, open=1.0, high=1.0, low=1.0, close=1.0, volume=1)


def test_chunk_size_stays_well_under_terminal_cap() -> None:
    assert 0 < CHUNK_SIZE < TERMINAL_MAX_BARS


def test_merge_pages_returns_chronological_bars() -> None:
    newest = [make_bar(600), make_bar(900)]
    oldest = [make_bar(0), make_bar(300)]
    assert [bar.time for bar in merge_pages([newest, oldest])] == [0, 300, 600, 900]


def test_merge_pages_handles_empty_and_single_page() -> None:
    assert merge_pages([]) == []
    assert [bar.time for bar in merge_pages([[make_bar(0)]])] == [0]


def test_format_bar_range_renders_span_and_count() -> None:
    assert format_bar_range([]) == "no bars"
    rendered = format_bar_range([make_bar(0), make_bar(300), make_bar(600)])
    assert "1970-01-01 00:00" in rendered
    assert "3 bars" in rendered


def test_depth_notice_matches_documented_m15_start() -> None:
    # 2024-02-20 22:45 UTC, the broker-facts M15 start.
    assert depth_notice("M15", [make_bar(1708469100), make_bar(1708470000)]) is None


def test_depth_notice_flags_drift_with_new_range() -> None:
    notice = depth_notice("M5", [make_bar(1708469100)])
    assert notice is not None
    assert "NOTICE" in notice
    assert "broker-facts.md" in notice
    assert "2024-02-20" in notice


def test_depth_notice_ignores_empty_range() -> None:
    assert depth_notice("H1", []) is None


def test_parse_timeframes_defaults_and_case() -> None:
    assert parse_timeframes("M5,M15,H1,H4") == ["M5", "M15", "H1", "H4"]
    assert parse_timeframes("m15,h1") == ["M15", "H1"]
    assert parse_timeframes("H4,H4") == ["H4"]


def test_parse_timeframes_rejects_unknown_and_empty() -> None:
    with pytest.raises(SystemExit):
        parse_timeframes("M5,NOPE")
    with pytest.raises(SystemExit):
        parse_timeframes("  ")


def test_parse_symbols_defaults_dedupes_and_rejects_empty() -> None:
    assert parse_symbols(None, gold=GOLD, dxy=DXY) == [GOLD, DXY]
    assert parse_symbols(f"{GOLD}, {GOLD},{DXY}", gold=GOLD, dxy=DXY) == [GOLD, DXY]
    with pytest.raises(SystemExit):
        parse_symbols("  , ", gold=GOLD, dxy=DXY)
