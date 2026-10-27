"""Pure scoring of the session-transition forward test (plan 2026-10-27 §6.4).

The metric is the **full-target rate**: trades whose exit price reached the fixed
pip target, whatever closed them. Break-even is :data:`BREAK_EVEN_FULL_TARGET`.
Rows closed with ``closeReason="unknown-exit"`` carry ``pnl=0.0`` and
``rMultiple=0.0`` because the broker deal history was unreadable; they say
nothing about the price and are dropped, never counted as losses.

No IO: the script :mod:`scripts.st_forward_check` builds the points from Mongo.
"""

# ruff: noqa: N815 - the field names mirror the camelCase ``trades`` contract.

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from app.session_transition.strategy import PIP_PRICE

#: ``(sl 300 + cost 48) / (tp 872 + sl 300)`` - plan §4.3 / §6.4.
BREAK_EVEN_FULL_TARGET = 0.297
#: Round-trip cost of one gold round turn in pips (plan §4): spread 0.30 +
#: 0.08 slippage per side + commission.
ROUND_TRIP_COST_PIPS = 48.0
UNKNOWN_EXIT = "unknown-exit"


@dataclass(frozen=True, slots=True)
class StTradePoint:
    """One closed session-transition leg, reduced to what the metric needs."""

    ticket: str
    closedAt: int
    pips: float  # signed, price only (no cost model)
    closeReason: str | None
    #: A ``partial-close:`` lifecycle note was seen: ``pips``/``pnl`` cover the
    #: remaining volume only, but entry→final exit still makes the price valid.
    partialClose: bool = False


@dataclass(frozen=True, slots=True)
class StSummary:
    n: int
    excluded_unknown_exit: int
    n_full_target: int
    full_target_rate: float
    n_win: int
    win_rate: float
    mean_pips: float
    median_pips: float
    n_partial_close: int = 0
    mean_net_pips: float = 0.0


def trade_pips(*, direction: str, entry: float, exit: float) -> float:
    """Signed move in pips for one leg; ``ValueError`` on an unknown direction."""
    if direction == "long":
        move = exit - entry
    elif direction == "short":
        move = entry - exit
    else:
        raise ValueError(f"unknown direction: {direction!r}")
    # A $8.72 move is 871.999... pips in binary floats; 2 dp keeps the 872 boundary exact.
    return round(move / PIP_PRICE, 2)


def summarise(points: Sequence[StTradePoint], *, tp_pips: int) -> StSummary:
    """Score closed legs, excluding ``unknown-exit`` rows from every count."""
    eligible = [point for point in points if point.closeReason != UNKNOWN_EXIT]
    n = len(eligible)
    if n == 0:
        return StSummary(
            n=0,
            excluded_unknown_exit=len(points),
            n_full_target=0,
            full_target_rate=0.0,
            n_win=0,
            win_rate=0.0,
            mean_pips=0.0,
            median_pips=0.0,
        )
    pips = [point.pips for point in eligible]
    n_full_target = sum(1 for value in pips if value >= tp_pips)
    n_win = sum(1 for value in pips if value > 0)
    mean_pips = statistics.fmean(pips)
    return StSummary(
        n=n,
        excluded_unknown_exit=len(points) - n,
        n_full_target=n_full_target,
        full_target_rate=n_full_target / n,
        n_win=n_win,
        win_rate=n_win / n,
        mean_pips=mean_pips,
        median_pips=statistics.median(pips),
        n_partial_close=sum(1 for point in eligible if point.partialClose),
        mean_net_pips=mean_pips - ROUND_TRIP_COST_PIPS,
    )


def checkpoint_verdict(summary: StSummary, *, break_even: float = BREAK_EVEN_FULL_TARGET) -> str:
    """One line implementing the pre-registered checkpoints of plan §6.4."""
    n = summary.n
    rate = summary.full_target_rate
    stats = f"full-target {rate:.1%} vs {break_even:.1%} break-even"
    if n < 30:
        return f"nothing to judge yet ({n}/30); {stats}"
    if n < 60:
        return f"log-sanity checkpoint reached; verdict needs 60; {stats}"
    if n < 120:
        if rate < 0.22:
            return f"stop: below the 22% floor at 60 trades; {stats}"
        return f"keep logging: above the 22% floor; {stats}"
    if n < 381:
        if rate < 0.30:
            return f"stop: below the 30% continuation floor at 120 trades; {stats}"
        return f"continue: at or above the 30% floor; {stats}"
    return f"real-money decision point - compare the interval against {break_even:.3f}; {stats}"


__all__ = [
    "BREAK_EVEN_FULL_TARGET",
    "PIP_PRICE",
    "ROUND_TRIP_COST_PIPS",
    "UNKNOWN_EXIT",
    "StSummary",
    "StTradePoint",
    "checkpoint_verdict",
    "summarise",
    "trade_pips",
]
