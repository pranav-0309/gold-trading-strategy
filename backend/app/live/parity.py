"""Polled-vs-stored bar parity: the cost of the independent-poll decision.

Because the loop polls MT5 directly instead of consuming ingestion events
(plan §6), polled bars and stored ``ticks_ohlc`` bars can diverge (terminal
restart mid-bar, paging gaps, clock skew). :func:`compare_bars` is the pure
comparison: it joins both series on bar-open timestamps and reports every
OHLCV divergence plus every timestamp present on only one side.

Mismatch policy lives with the caller (the scheduler runs the detector on
polled bars regardless, flags the decision row, and counts): :class:`ParityTracker`
only counts consecutive mismatches and reports when the configured threshold
trips entry-halt.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.broker.base import Bar

#: Fields compared for parity. ``volume`` is deliberately excluded: the stored
#: series counts locally-sampled ticks while the polled series carries MT5's
#: ``tick_volume``, so the two can never agree and including it would make every
#: healthy bar look divergent. Price provenance is the signal worth auditing.
OHLCV_FIELDS: tuple[str, ...] = ("open", "high", "low", "close")


@dataclass(frozen=True, slots=True)
class BarMismatch:
    """One bar-open timestamp where polled and stored bars disagree."""

    time: int
    fields: tuple[str, ...]
    polled: Bar
    stored: Bar


@dataclass(frozen=True, slots=True)
class ParityResult:
    """Outcome of comparing one polled window against one stored window."""

    compared: int
    mismatches: tuple[BarMismatch, ...] = ()
    only_polled: tuple[int, ...] = ()
    only_stored: tuple[int, ...] = ()

    @property
    def match(self) -> bool:
        """True when every shared bar's price fields agree.

        One-sided bars are *reported* but do not break the match: the polled
        window only holds bars closed since loop start while the stored window
        is a fixed-length slice, so they legitimately cover different ranges.
        Coverage is surfaced via ``only_polled``/``only_stored`` for the operator
        without treating it as divergence.
        """
        return not self.mismatches


def _divergent_fields(polled: Bar, stored: Bar) -> tuple[str, ...]:
    """Return the compared field names whose values differ, in canonical order."""
    polled_values = (polled.open, polled.high, polled.low, polled.close)
    stored_values = (stored.open, stored.high, stored.low, stored.close)
    zipped = zip(OHLCV_FIELDS, polled_values, stored_values, strict=True)
    return tuple(name for name, new, old in zipped if new != old)


def compare_bars(polled: Sequence[Bar], stored: Sequence[Bar]) -> ParityResult:
    """Compare polled bars against stored bars on bar-open timestamps (pure).

    Both inputs may be in any order; outputs are sorted by timestamp. Float
    fields compare exactly: Mongo stores doubles losslessly, so any
    representable difference is a real divergence and must be loud.
    """
    by_time_polled = {bar.time: bar for bar in polled}
    by_time_stored = {bar.time: bar for bar in stored}
    mismatches: list[BarMismatch] = []
    for timestamp in sorted(by_time_polled.keys() & by_time_stored.keys()):
        polled_bar = by_time_polled[timestamp]
        stored_bar = by_time_stored[timestamp]
        fields = _divergent_fields(polled_bar, stored_bar)
        if fields:
            mismatches.append(
                BarMismatch(
                    time=timestamp, fields=fields, polled=polled_bar, stored=stored_bar
                )
            )
    only_polled = tuple(sorted(by_time_polled.keys() - by_time_stored.keys()))
    only_stored = tuple(sorted(by_time_stored.keys() - by_time_polled.keys()))
    return ParityResult(
        compared=len(by_time_polled.keys() & by_time_stored.keys()),
        mismatches=tuple(mismatches),
        only_polled=only_polled,
        only_stored=only_stored,
    )


@dataclass(slots=True)
class ParityTracker:
    """Counts consecutive mismatches; trips entry-halt at ``halt_after``.

    A matching result resets the counter: only *persistent* disagreement halts
    entries (plan §6 + §9.2). ``halt_after`` mirrors the
    ``PARITY_MISMATCH_HALT_COUNT`` setting the scheduler wires in later.
    """

    halt_after: int = 3
    consecutive_mismatches: int = 0

    def __post_init__(self) -> None:
        if self.halt_after < 1:
            raise ValueError(f"halt_after must be >= 1, got {self.halt_after}")

    def observe(self, result: ParityResult) -> bool:
        """Fold one comparison; return True when entries must halt."""
        if result.match:
            self.consecutive_mismatches = 0
            return False
        self.consecutive_mismatches += 1
        return self.consecutive_mismatches >= self.halt_after


__all__ = [
    "OHLCV_FIELDS",
    "BarMismatch",
    "ParityResult",
    "ParityTracker",
    "compare_bars",
]
