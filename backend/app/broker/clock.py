"""Broker-clock diagnostic: a wrong assumed UTC offset shifts every broker-time window.

Boot-time only — nothing here gates trading, it just makes a silent broker clock
change loud.
"""

from dataclasses import dataclass

DEFAULT_TOLERANCE_MINUTES = 20.0


@dataclass(frozen=True, slots=True)
class ClockOffset:
    """Observed broker-clock offset against UTC."""

    expected_hours: float
    observed_hours: float
    skew_minutes: float
    tolerance_minutes: float = DEFAULT_TOLERANCE_MINUTES

    @property
    def ok(self) -> bool:
        """True when the observed offset is within the configured tolerance."""
        return abs(self.skew_minutes) <= self.tolerance_minutes


def check_clock_offset(
    *,
    skew_seconds: float | None,
    expected_hours: float,
    tolerance_minutes: float = DEFAULT_TOLERANCE_MINUTES,
) -> ClockOffset | None:
    """Compare one measured ``server_stamp - (utc_now + expected)`` skew to the config.

    ``None`` means the offset could not be measured (market closed, no tick), which
    is never an alarm.
    """
    if skew_seconds is None:
        return None
    return ClockOffset(
        expected_hours=expected_hours,
        observed_hours=expected_hours + skew_seconds / 3600,
        skew_minutes=skew_seconds / 60,
        tolerance_minutes=tolerance_minutes,
    )


__all__ = ["ClockOffset", "check_clock_offset"]
