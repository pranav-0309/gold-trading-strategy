"""Bar poll-state tests: closed-bar discipline on scripted series (plan §12 row).

No live MT5, no network: every test drives the pure ``update_poll_state`` /
``BarTracker.update`` with scripted bars, except one ``poll_once`` test that
reads from ``FakeBroker`` (in-memory, no terminal).
"""

from __future__ import annotations

from app.broker.base import Bar
from app.broker.fake import FakeBroker
from app.live.bars import BarTracker, TimeframePollState, update_poll_state

T0 = 1_700_000_000
STEP = 900  # M15


def _bar(time: int, *, close: float = 2650.0, volume: int = 10) -> Bar:
    return Bar(
        time=time,
        open=close - 1.0,
        high=close + 1.0,
        low=close - 2.0,
        close=close,
        volume=volume,
    )


def _times(*offsets: int) -> list[Bar]:
    return [_bar(T0 + index * STEP) for index in offsets]


def test_first_sighting_is_forming_only() -> None:
    state = TimeframePollState(timeframe="M15")
    outcome = update_poll_state(state, _times(0))
    assert outcome.newly_closed == ()
    assert outcome.forming is not None and outcome.forming.time == T0
    assert outcome.status == "warming"
    assert outcome.last_closed_time is None


def test_closed_bar_promoted_only_on_newer_bar_sighting() -> None:
    state = TimeframePollState(timeframe="M15")
    first = update_poll_state(state, _times(0))
    assert first.newly_closed == ()
    second = update_poll_state(state, _times(0, 1))
    assert [bar.time for bar in second.newly_closed] == [T0]
    assert second.forming is not None and second.forming.time == T0 + STEP
    assert second.status == "synced"
    assert second.last_closed_time == T0


def test_forming_bar_never_actionable() -> None:
    tracker = BarTracker(timeframes=["M15"])
    seen_forming: list[int] = []
    for end in range(1, 5):
        outcome = tracker.update("M15", _times(*range(end + 1)))
        assert outcome.forming is not None
        seen_forming.append(outcome.forming.time)
        assert all(bar.time != outcome.forming.time for bar in outcome.newly_closed)
    # Each cycle promotes exactly the previously-forming bar.
    assert seen_forming == [T0 + index * STEP for index in range(1, 5)]
    assert tracker.last_closed_time("M15") == T0 + 3 * STEP


def test_duplicate_poll_promotes_nothing() -> None:
    tracker = BarTracker(timeframes=["M15"])
    tracker.update("M15", _times(0, 1))
    repeat = tracker.update("M15", _times(0, 1))
    assert repeat.newly_closed == ()
    assert repeat.status == "synced"
    assert repeat.last_closed_time == T0


def test_empty_poll_is_noop() -> None:
    tracker = BarTracker(timeframes=["M15"])
    tracker.update("M15", _times(0, 1))
    outcome = tracker.update("M15", [])
    assert outcome.newly_closed == ()
    assert outcome.forming is None
    assert outcome.status == "synced"
    assert outcome.last_closed_time == T0


def test_gap_missing_bar_named_state_and_pause() -> None:
    tracker = BarTracker(timeframes=["M15"])
    tracker.update("M15", _times(0, 1))  # last closed T0, forming T0+STEP
    # Bar T0+2*STEP never observed: closed T0+STEP, forming T0+3*STEP.
    gap = tracker.update("M15", _times(1, 3))
    assert gap.status == "gap"
    assert gap.newly_closed == ()
    assert gap.last_closed_time == T0 + STEP


def test_gap_resyncs_on_next_clean_poll() -> None:
    tracker = BarTracker(timeframes=["M15"])
    tracker.update("M15", _times(0, 1))
    tracker.update("M15", _times(1, 3))
    resync = tracker.update("M15", _times(2, 3))
    assert resync.status == "synced"
    assert [bar.time for bar in resync.newly_closed] == [T0 + 2 * STEP]


def test_stale_poll_is_noop() -> None:
    tracker = BarTracker(timeframes=["M15"])
    tracker.update("M15", _times(0, 1, 2))
    stale = tracker.update("M15", _times(0, 1))
    assert stale.newly_closed == ()
    assert stale.status == "synced"
    assert stale.last_closed_time == T0 + STEP


def test_cold_start_seeds_full_closed_window() -> None:
    """The first poll promotes every closed bar, seeding the detector window.

    Regression: the window used to start empty because a gapless first poll is
    required by the gap rule; the live broker's window always spans a market
    closure, so nothing was ever promoted and the detector reported
    ``insufficient-data`` for days after every boot.
    """
    state = TimeframePollState(timeframe="M15")
    outcome = update_poll_state(state, _times(0, 1, 2, 3))
    assert [bar.time for bar in outcome.newly_closed] == [
        T0,
        T0 + STEP,
        T0 + 2 * STEP,
    ]
    assert outcome.forming is not None and outcome.forming.time == T0 + 3 * STEP
    assert outcome.status == "synced"
    assert state.last_closed_time == T0 + 2 * STEP


def test_cold_start_seeds_across_a_historical_gap() -> None:
    """A closure inside the first fetched window must not veto the seed.

    ``_times(0, 1, 5, 6)`` skips slots 2-4 (weekend/rollover). The cold-start
    seed takes every closed bar regardless, so the window still fills.
    """
    state = TimeframePollState(timeframe="H4")
    outcome = update_poll_state(state, _times(0, 1, 5, 6))
    assert [bar.time for bar in outcome.newly_closed] == [T0, T0 + STEP, T0 + 5 * STEP]
    assert outcome.status == "synced"
    assert state.last_closed_time == T0 + 5 * STEP


def test_cold_start_single_forming_bar_stays_warming() -> None:
    """A first poll holding only the forming bar seeds nothing (unchanged)."""
    state = TimeframePollState(timeframe="M15")
    outcome = update_poll_state(state, _times(0))
    assert outcome.newly_closed == ()
    assert outcome.status == "warming"
    assert state.last_closed_time is None


def test_warm_gap_still_pauses_after_seed() -> None:
    """Once anchored, the gap rule applies exactly as before."""
    state = TimeframePollState(timeframe="M15")
    seeded = update_poll_state(state, _times(0, 1, 2))  # anchor T0+STEP
    assert len(seeded.newly_closed) == 2
    gap = update_poll_state(state, _times(1, 4, 5))  # slots 2-3 skipped
    assert gap.status == "gap"
    assert gap.newly_closed == ()
    assert state.last_closed_time == T0 + 4 * STEP


async def test_poll_once_reads_broker() -> None:
    broker = FakeBroker()
    broker.rates["M15"] = _times(0, 1)
    tracker = BarTracker(timeframes=["M15"])
    outcome = await tracker.poll_once(broker, "M15", 2)
    assert [bar.time for bar in outcome.newly_closed] == [T0]
    assert outcome.forming is not None and outcome.forming.time == T0 + STEP
