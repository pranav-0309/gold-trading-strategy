"""Per-timeframe poll state for the live loop: closed-bar discipline.

The scheduler (plan §5.1) polls ``BrokerClient.rates_from_pos`` every
``LOOP_POLL_INTERVAL_S`` for M5/M15/H1/H4. This module owns the rule that a bar
is *actionable* only when a strictly newer bar for the same timeframe has been
seen — the newest polled bar is still forming and must never reach the
detector.

Everything here is pure except :meth:`BarTracker.poll_once`, which performs the
single broker read. Tests drive :func:`update_poll_state` /
:meth:`BarTracker.update` with scripted series and never touch MT5.

Gap rule: bar-open times must advance by exactly ``timeframe_seconds(tf)``. A
poll whose observed chain (closed bars plus the forming bar) skips a slot
reports status ``"gap"`` and yields no actionable bars for that cycle, so the
detector pauses for that timeframe until the next clean poll resyncs it. The
gap cycle still advances ``last_closed_time`` past the hole, so one skipped bar
pauses exactly one cycle rather than wedging the timeframe forever.

Cold start is exempt from the gap rule. The first poll of a timeframe seeds
every already-closed bar it returned and adopts the newest as the anchor; the
gap rule only governs the *live* transition between successive polls. Without
this carve-out a first poll whose 100-bar window spans a market closure
(weekend, rollover) would be judged a gap, promote nothing, and leave the
detector's window empty for days after every boot.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.broker.base import Bar, BrokerClient
from app.timeframes import CANDLE_TIMEFRAMES, Timeframe, timeframe_seconds

PollStatus = Literal["warming", "synced", "gap"]


@dataclass(frozen=True, slots=True)
class PollOutcome:
    """What one poll produced for one timeframe."""

    timeframe: Timeframe
    newly_closed: tuple[Bar, ...]
    forming: Bar | None
    status: PollStatus
    last_closed_time: int | None
    #: Every closed bar in the poll (the poll minus the forming bar).
    closed: tuple[Bar, ...] = ()


@dataclass(slots=True)
class TimeframePollState:
    """Mutable per-timeframe tracking state owned by :class:`BarTracker`."""

    timeframe: Timeframe
    latest_seen_time: int | None = None
    last_closed_time: int | None = None
    status: PollStatus = "warming"


def _deduped_chain(polled: Sequence[Bar]) -> list[Bar]:
    """Return polled bars sorted by open time, one entry per timestamp."""
    ordered = sorted(polled, key=lambda bar: bar.time)
    chain: list[Bar] = []
    for bar in ordered:
        if chain and chain[-1].time == bar.time:
            chain[-1] = bar
        else:
            chain.append(bar)
    return chain


def update_poll_state(state: TimeframePollState, polled: Sequence[Bar]) -> PollOutcome:
    """Fold one poll of ``state.timeframe`` bars into ``state`` (pure).

    The newest bar in ``polled`` is the forming bar: it is reported back but
    never included in ``newly_closed``. Closed bars newer than the previously
    recorded ``last_closed_time`` are promoted — but only when the full
    observed chain from the old anchor to the forming bar advances bar by bar;
    any skipped slot yields status ``"gap"`` with no promotions this cycle.
    Polls that promote nothing (empty, single forming bar, duplicates) leave
    ``status`` untouched.

    Cold start (``last_closed_time is None``) promotes every closed bar in the
    poll, seeding the detector's window, and adopts the newest as the anchor.
    The gap check is deliberately skipped here: historical closures inside the
    fetched window are a fact of the market, not a live discontinuity, and
    treating them as one would starve the window until it refilled bar by bar.
    """
    if not polled:
        return PollOutcome(state.timeframe, (), None, state.status, state.last_closed_time, ())

    chain = _deduped_chain(polled)
    forming = chain[-1]
    closed = chain[:-1]
    if state.latest_seen_time is None or forming.time > state.latest_seen_time:
        state.latest_seen_time = forming.time
    anchor = state.last_closed_time
    if anchor is None:
        # Cold start: seed the whole closed prefix rather than gapping on any
        # historical hole inside the fetched window. The forming bar stays out.
        if closed:
            state.status = "synced"
            state.last_closed_time = closed[-1].time
            return PollOutcome(
                state.timeframe,
                tuple(closed),
                forming,
                "synced",
                closed[-1].time,
                tuple(closed),
            )
        return PollOutcome(state.timeframe, (), forming, state.status, None, ())
    step = timeframe_seconds(state.timeframe)
    observed = {bar.time for bar in chain}
    start = anchor + step
    missing = False
    slot = start
    while slot <= forming.time:
        if slot not in observed:
            missing = True
            break
        slot += step
    if not any(bar.time > anchor for bar in closed):
        # Duplicate or stale poll: nothing new to promote, keep status.
        return PollOutcome(state.timeframe, (), forming, state.status, anchor, tuple(closed))
    if missing:
        # Skipped slot: pause this timeframe for one cycle, advance past the hole.
        state.status = "gap"
        state.last_closed_time = closed[-1].time if closed else anchor
        return PollOutcome(
            state.timeframe, (), forming, "gap", state.last_closed_time, tuple(closed)
        )
    newly = tuple(bar for bar in closed if bar.time > anchor)
    state.status = "synced"
    if newly:
        state.last_closed_time = newly[-1].time
    return PollOutcome(
        state.timeframe, newly, forming, "synced", state.last_closed_time, tuple(closed)
    )


class BarTracker:
    """Per-timeframe poll states for the loop's candle timeframes."""

    def __init__(self, timeframes: Sequence[Timeframe] = CANDLE_TIMEFRAMES) -> None:
        self._states: dict[Timeframe, TimeframePollState] = {
            timeframe: TimeframePollState(timeframe=timeframe) for timeframe in timeframes
        }

    def update(self, timeframe: Timeframe, polled: Sequence[Bar]) -> PollOutcome:
        """Fold a scripted or polled series for ``timeframe`` (pure)."""
        state = self._states.setdefault(timeframe, TimeframePollState(timeframe=timeframe))
        return update_poll_state(state, polled)

    async def poll_once(
        self, broker: BrokerClient, timeframe: Timeframe, count: int
    ) -> PollOutcome:
        """Read ``count`` bars via the broker and fold them into poll state.

        The only impure function in this module; everything else is pure.
        """
        polled = await broker.rates_from_pos(timeframe, count)
        return self.update(timeframe, polled)

    def last_closed_time(self, timeframe: Timeframe) -> int | None:
        """Return the newest promoted closed-bar time, or None before any promotion."""
        return self._states[timeframe].last_closed_time

    def status(self, timeframe: Timeframe) -> PollStatus:
        """Return the current poll status for ``timeframe``."""
        return self._states[timeframe].status


__all__ = [
    "BarTracker",
    "PollOutcome",
    "PollStatus",
    "TimeframePollState",
    "update_poll_state",
]
