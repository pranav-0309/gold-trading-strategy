"""ATR trailing-stop + break-even calculator (plan §5.5).

Pure function: given entry, current price, direction, ATR at entry, and the
highest-favourable excursion, return the new stop or ``None`` ("hold").
The live loop (Phase 5) calls this per bar; the backtest per closed bar.

Behaviour (gated by ``enabled``):

* Break-even move: once price reaches +1R, SL moves to entry ± buffer
  (``break_even_buffer_points`` of XAUUSD-VIP, default 10).
* ATR trail: thereafter SL trails at ``entry_atr × atr_trail_multiplier``
  (default 2.0) behind the excursion, ratcheting only in the favourable
  direction — never loosening past ``current_sl``.

``break_even_at_r`` (default ``None`` = 1.0, i.e. the historical behaviour)
overrides the R multiple at which the stop first moves: the break-even level
and the ATR trail both trigger off it. Setting it also arms a break-even-only
move when ``enabled=False`` — so an operator can run "break even at +0.5R"
without the ATR trail (the post-mortem §4.2 lever). ``None`` reproduces the
previous byte-for-byte behaviour.

Pure module: stdlib only. No MT5/Mongo/FastAPI/Backtrader imports.
"""

from __future__ import annotations

from typing import Literal

Direction = Literal["long", "short"]


def compute_trailing_stop(
    *,
    entry: float,
    current: float,
    direction: Direction,
    entry_atr: float,
    excursion: float,
    enabled: bool = True,
    atr_trail_multiplier: float = 2.0,
    break_even_buffer_points: float = 10.0,
    point: float = 0.01,
    sl_distance: float | None = None,
    current_sl: float | None = None,
    break_even_at_r: float | None = None,
) -> float | None:
    """Return the new stop price, or ``None`` to hold the current stop.

    ``excursion`` is the highest high (longs) or lowest low (shorts) since
    entry. ``sl_distance`` defaults to ``entry_atr × 1.5`` (plan §5.1.1);
    1R is measured from it. ``current`` is accepted for call-site symmetry
    with the Phase 5 loop and is otherwise unused.

    ``break_even_at_r`` is the R multiple at which the stop first moves to
    entry ± buffer (and the ATR trail is armed). ``None`` preserves the
    historical +1R trigger. A value below the default arms only the
    break-even move when ``enabled`` is False, letting a caller run
    R-triggered break-even without the trailing trail.
    """
    _ = current
    trigger_r = 1.0 if break_even_at_r is None else break_even_at_r
    if trigger_r <= 0.0:
        return None
    if not enabled and break_even_at_r is None:
        return None
    risk = sl_distance if sl_distance is not None else entry_atr * 1.5
    if risk <= 0.0:
        return None
    buffer = break_even_buffer_points * point
    trigger = risk * trigger_r
    if direction == "long":
        if excursion < entry + trigger:
            return None
        candidate = entry + buffer
        if enabled:
            candidate = max(candidate, excursion - entry_atr * atr_trail_multiplier)
        if current_sl is not None:
            candidate = max(candidate, current_sl)
        return candidate
    if excursion > entry - trigger:
        return None
    candidate = entry - buffer
    if enabled:
        candidate = min(candidate, excursion + entry_atr * atr_trail_multiplier)
    if current_sl is not None:
        candidate = min(candidate, current_sl)
    return candidate


__all__ = ["Direction", "compute_trailing_stop"]
