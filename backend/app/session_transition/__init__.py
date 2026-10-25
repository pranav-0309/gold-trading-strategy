"""Opt-in session-transition strategy (06:30 broker momentum window).

The package is split so the rule stays unit-testable: :mod:`strategy` is pure,
the runner (Phase 2) owns the clock, broker reads and order placement.
"""

from app.db.models import SessionTransitionConfig
from app.session_transition.strategy import (
    ENTRY_TOLERANCE_S,
    SIGNAL_MINUTES,
    Signal,
    Skip,
    broker_hhmm_to_utc,
    decide_signal,
    minutes_of_day,
)

__all__ = [
    "ENTRY_TOLERANCE_S",
    "SIGNAL_MINUTES",
    "SessionTransitionConfig",
    "Signal",
    "Skip",
    "broker_hhmm_to_utc",
    "decide_signal",
    "minutes_of_day",
]
