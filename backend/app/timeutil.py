"""The single normalization point between broker timestamps and UTC.

Everything persisted by this system is UTC. MT5 hands back Unix epochs for bars
and, depending on the call, for ticks as well; this module is the only place that
conversion is allowed to happen (see plan §5.4).

Storage conventions fixed here:

* Bars store ``time`` as Unix **seconds** at the bar OPEN (contract ``Candle.time``).
* Raw ticks store a BSON-aware ``datetime`` (the TTL field) plus ``epochMs``
  (contract ``Tick.timestamp``).

This module must never import MetaTrader5.
"""

from datetime import UTC, datetime, timedelta

SECONDS_PER_DAY = 86400
MILLISECONDS_PER_SECOND = 1000

# Integer-exact epoch arithmetic: float seconds lose sub-millisecond precision
# (``int(dt.timestamp() * 1000)`` truncates 1 ms low for ~0.6% of timestamps),
# so conversions go through integer division on timedeltas instead.
_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_MILLISECOND = timedelta(milliseconds=1)

# The startup empirical check (§5.4) tolerates up to one day of drift, which
# absorbs timezone offsets (GMT+4 is observed in terminal logs) and weekend gaps
# without accepting a genuinely different time base.
TIME_BASE_TOLERANCE = timedelta(days=1)


def broker_epoch_to_utc(epoch_seconds: int) -> datetime:
    """Convert a broker-supplied Unix epoch in seconds to an aware UTC datetime."""
    return datetime.fromtimestamp(epoch_seconds, tz=UTC)


def epoch_ms_to_utc(ms: int) -> datetime:
    """Convert a Unix epoch in milliseconds to an aware UTC datetime, exactly."""
    seconds, milliseconds = divmod(ms, MILLISECONDS_PER_SECOND)
    return datetime.fromtimestamp(seconds, tz=UTC) + timedelta(milliseconds=milliseconds)


def utc_to_epoch_seconds(dt: datetime) -> int:
    """Convert a datetime to a Unix epoch in seconds (naive datetimes are UTC)."""
    return int(as_utc(dt).timestamp())


def utc_to_epoch_ms(dt: datetime) -> int:
    """Convert a datetime to a Unix epoch in milliseconds (naive datetimes are UTC)."""
    return (as_utc(dt) - _UNIX_EPOCH) // _ONE_MILLISECOND


def now_utc() -> datetime:
    """Return the current time as an aware UTC datetime."""
    return datetime.now(UTC)


def as_utc(dt: datetime) -> datetime:
    """Return ``dt`` as an aware UTC datetime, treating naive values as already UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def utc_day_key(dt: datetime) -> str:
    """Return the ``YYYY-MM-DD`` UTC day key for ``dt`` (the daily-equity baseline)."""
    return as_utc(dt).strftime("%Y-%m-%d")


def verify_broker_time_base(
    fetched_bar_epoch: int,
    fetched_tick_epoch: int | None,
    wall_clock: datetime,
) -> tuple[bool, str]:
    """Check that freshly fetched broker epochs are consistent with UTC epochs.

    Pure: the caller supplies ``wall_clock`` so the check is deterministic and
    unit-testable. A bar and a tick are compared against the wall clock and the
    largest gap must stay within ``TIME_BASE_TOLERANCE`` (one day). Returns a
    ``(ok, diagnostic)`` pair; ``diagnostic`` always names the observed offsets
    so the startup log is useful even when the check passes.
    """
    reference = as_utc(wall_clock)
    bar_delta = reference - broker_epoch_to_utc(fetched_bar_epoch)
    parts = [f"wall_clock={reference.isoformat()}", f"bar_offset={bar_delta}"]
    within_tolerance = abs(bar_delta) <= TIME_BASE_TOLERANCE
    if fetched_tick_epoch is not None:
        tick_delta = reference - broker_epoch_to_utc(fetched_tick_epoch)
        parts.append(f"tick_offset={tick_delta}")
        within_tolerance = within_tolerance and abs(tick_delta) <= TIME_BASE_TOLERANCE
    parts.append(f"tolerance={TIME_BASE_TOLERANCE}")
    parts.append(f"ok={within_tolerance}")
    return within_tolerance, ", ".join(parts)


__all__ = [
    "SECONDS_PER_DAY",
    "TIME_BASE_TOLERANCE",
    "as_utc",
    "broker_epoch_to_utc",
    "epoch_ms_to_utc",
    "now_utc",
    "utc_day_key",
    "utc_to_epoch_ms",
    "utc_to_epoch_seconds",
    "verify_broker_time_base",
]
