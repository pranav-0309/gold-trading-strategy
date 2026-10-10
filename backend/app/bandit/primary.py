"""Maps a causal market regime to one of the fixed strategy primaries.

Roadmap Phase 7: the bandit reallocates weight over a tiny FIXED set of
primaries; this module is the total, causal bridge from the Phase 2 regime
classifier (:mod:`app.strategy.regime`) to that primary set. It reads no state
and holds no logic beyond the mapping, so backtest and live classify
identically (``docs/strategy-improvement/03-SELF-IMPROVING-SYSTEM.md`` §5).

Pure module: stdlib (``enum``) + :class:`app.strategy.regime.Regime` only.
"""

from __future__ import annotations

from enum import Enum

from app.strategy.regime import Regime


class Primary(str, Enum):  # noqa: UP042 - (str, Enum) is the pinned public shape
    """The fixed set of strategy primaries (roadmap Phase 7)."""

    TREND = "trend"
    RANGE_FADE = "range_fade"
    EVENT_FADE = "event_fade"


def classify_primary(regime: Regime) -> Primary:
    """Return the primary that owns ``regime``; total and never raises.

    ``TREND`` -> trend-follow, ``RANGE`` -> range-fade, ``HIGH_VOL_EVENT`` ->
    event-fade. The final ``return`` is unconditional, so any future regime
    member still maps to a primary rather than raising ``KeyError``.
    """
    if regime is Regime.TREND:
        return Primary.TREND
    if regime is Regime.RANGE:
        return Primary.RANGE_FADE
    return Primary.EVENT_FADE


__all__ = ["Primary", "classify_primary"]
