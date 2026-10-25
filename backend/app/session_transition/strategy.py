"""Pure signal decision for the opt-in session-transition strategy.

No IO and no broker library: the caller passes closed M5 bars, ATR and the live
mid quote, and gets either a :class:`Signal` (direction + SL/TP geometry) or a
:class:`Skip` with a machine-readable reason. That keeps the rule unit-testable
and identical between any live/backtest caller.

``entry_ts_utc`` is the ENTRY instant (signal-window start + :data:`SIGNAL_MINUTES`),
i.e. the first moment both M5 bars of the window are closed. The window itself is
``entry_ts_utc - 10 min .. entry_ts_utc``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from app.broker.base import Bar
from app.db.models import SessionTransitionConfig
from app.timeutil import as_utc

SIGNAL_MINUTES = 10
ENTRY_TOLERANCE_S = 90
#: Trade/leg tag for this strategy. It is deliberately NOT a ``StrategyMethod``.
ST_METHOD = "session_transition"

_M5_SECONDS = 300
_HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


@dataclass(frozen=True, slots=True)
class Signal:
    direction: Literal["long", "short"]
    entry: float
    sl: float
    tp: float  # 0.0 = no broker-side TP
    atr: float
    body: float
    sl_distance: float


@dataclass(frozen=True, slots=True)
class Skip:
    reason: str  # "no-data" | "flat-open" | "bad-atr" | "bad-quote"
    detail: str


def minutes_of_day(hhmm: str) -> int:
    """Return ``"HH:MM"`` as minutes since midnight; ``ValueError`` on anything else."""
    match = _HHMM.fullmatch(hhmm)
    if match is None:
        raise ValueError(f"must be HH:MM (00:00-23:59), got {hhmm!r}")
    return int(match.group(1)) * 60 + int(match.group(2))


def broker_hhmm_to_utc(day_broker: date, hhmm: str, offset_hours: float) -> datetime:
    """Convert a broker-clock ``"HH:MM"`` on ``day_broker`` to an aware UTC datetime.

    The broker clock is UTC + ``offset_hours``. ``offset_hours`` is an explicit
    input (from settings), never an implicit local-time call.
    """
    minutes = minutes_of_day(hhmm)
    broker_local = datetime.combine(day_broker, time(minutes // 60, minutes % 60), tzinfo=UTC)
    return broker_local - timedelta(hours=offset_hours)


def decide_signal(
    *,
    bars_m5: Sequence[Bar],
    atr: float,
    mid: float,
    entry_ts_utc: datetime,
    cfg: SessionTransitionConfig,
) -> Signal | Skip:
    """Decide the session-transition entry from the two closed signal bars.

    Direction is the sign of the 10-minute body (``second.close - first.open``);
    a body smaller than ``cfg.minBodyAtr * atr`` is a skip (equality trades).
    Stop and target are mirrored per direction. Only bars fully closed at
    ``entry_ts_utc`` are considered, at their exact expected epoch: never a
    forming bar, a future bar, or a nearby substitute.
    """
    entry_epoch = int(as_utc(entry_ts_utc).timestamp())
    closed = {bar.time: bar for bar in bars_m5 if bar.time + _M5_SECONDS <= entry_epoch}

    signal_start = entry_epoch - SIGNAL_MINUTES * 60
    first = closed.get(signal_start)
    second = closed.get(signal_start + _M5_SECONDS)
    if first is None or second is None:
        missing = [
            epoch
            for epoch, bar in ((signal_start, first), (signal_start + _M5_SECONDS, second))
            if bar is None
        ]
        return Skip("no-data", f"missing closed M5 bar(s) at epoch {missing}")

    if not math.isfinite(atr) or atr <= 0:
        return Skip("bad-atr", f"atr={atr!r}")

    body = second.close - first.open
    threshold = cfg.minBodyAtr * atr
    if not math.isfinite(body) or body == 0 or abs(body) < threshold:
        return Skip("flat-open", f"body={body!r} threshold={threshold!r}")

    direction: Literal["long", "short"] = "long" if body > 0 else "short"
    sl_distance = cfg.slAtrMultiple * atr
    if direction == "long":
        sl = mid - sl_distance
        tp = mid + cfg.takeProfitR * sl_distance if cfg.takeProfitR is not None else 0.0
    else:
        sl = mid + sl_distance
        tp = mid - cfg.takeProfitR * sl_distance if cfg.takeProfitR is not None else 0.0

    quote = f"mid={mid!r} sl={sl!r} sl_distance={sl_distance!r} atr={atr!r}"
    if not all(math.isfinite(v) and v > 0 for v in (mid, sl, sl_distance, atr)):
        return Skip("bad-quote", quote)
    if tp != 0.0 and not (math.isfinite(tp) and tp > 0):
        return Skip("bad-quote", f"{quote} tp={tp!r}")

    return Signal(
        direction=direction,
        entry=mid,
        sl=sl,
        tp=tp,
        atr=atr,
        body=body,
        sl_distance=sl_distance,
    )


__all__ = [
    "ENTRY_TOLERANCE_S",
    "SIGNAL_MINUTES",
    "ST_METHOD",
    "Signal",
    "Skip",
    "broker_hhmm_to_utc",
    "decide_signal",
    "minutes_of_day",
]
