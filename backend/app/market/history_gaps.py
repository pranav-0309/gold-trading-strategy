"""Missing-interval detection for cached history (pure, no IO).

``find_missing_intervals`` compares the bar open-times already stored for one
symbol/timeframe against the desired ``[fetch_start, end_s]`` window and
returns the inclusive-second ``[from, to]`` ranges the caller still needs to
fetch (e.g. from MT5). The caller upserts what comes back, so overlaps are
harmless and ranges stay second-granular on purpose.

Weekends are deliberately NOT filtered here: Saturday bars are naturally
absent from a 24/5 feed, so a prefix/suffix range may cover a weekend and the
broker will simply return nothing for it. Callers that need calendar-aware
skipping can filter via the session calendar; v1 keeps this deterministic.
"""

from __future__ import annotations


def find_missing_intervals(
    existing_times_sorted: list[int],
    fetch_start: int,
    end_s: int,
    tf_seconds: int,
) -> list[tuple[int, int]]:
    """Return missing inclusive-second ``[from, to]`` intervals.

    * Empty (after clamping to the window) -> ``[(fetch_start, end_s)]``.
    * Prefix ``(fetch_start, first - 1)`` when the first stored bar is after
      ``fetch_start``.
    * A hole ``(prev + 1, next - 1)`` wherever ``next - prev > 1.5 * tf``.
    * Suffix ``(last + 1, end_s)`` when the last stored bar is before ``end_s``.

    Times outside ``[fetch_start, end_s]`` are ignored. Full coverage yields
    ``[]``. ``end_s < fetch_start`` also yields ``[]``.
    """
    if end_s < fetch_start:
        return []
    if tf_seconds <= 0:
        raise ValueError(f"tf_seconds must be > 0, got {tf_seconds}")
    in_window = sorted(t for t in existing_times_sorted if fetch_start <= t <= end_s)
    if not in_window:
        return [(fetch_start, end_s)]
    missing: list[tuple[int, int]] = []
    first = in_window[0]
    if first > fetch_start:
        missing.append((fetch_start, first - 1))
    threshold = 1.5 * tf_seconds
    for prev, nxt in zip(in_window, in_window[1:], strict=False):
        if nxt - prev > threshold:
            missing.append((prev + 1, nxt - 1))
    last = in_window[-1]
    if last < end_s:
        missing.append((last + 1, end_s))
    return missing


__all__ = ["find_missing_intervals"]
