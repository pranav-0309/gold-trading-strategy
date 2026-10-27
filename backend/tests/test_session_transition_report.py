"""Pure tests for the session-transition forward-test scoring (plan §6.4)."""

from __future__ import annotations

import pytest

from app.session_transition.report import (
    ROUND_TRIP_COST_PIPS,
    StSummary,
    StTradePoint,
    checkpoint_verdict,
    summarise,
    trade_pips,
)

TP_PIPS = 872


def _point(
    pips: float, close_reason: str | None = None, ticket: str = "1", *, partial: bool = False
) -> StTradePoint:
    return StTradePoint(
        ticket=ticket, closedAt=0, pips=pips, closeReason=close_reason, partialClose=partial
    )


def _summary(*, n: int, rate: float) -> StSummary:
    n_full = round(n * rate)
    return StSummary(
        n=n,
        excluded_unknown_exit=0,
        n_full_target=n_full,
        full_target_rate=n_full / n,
        n_win=n_full,
        win_rate=n_full / n,
        mean_pips=0.0,
        median_pips=0.0,
    )


def test_trade_pips_signs_and_unknown_direction() -> None:
    assert trade_pips(direction="long", entry=3300.0, exit=3308.72) == 872.0
    assert trade_pips(direction="short", entry=3300.0, exit=3291.28) == 872.0
    assert trade_pips(direction="short", entry=3300.0, exit=3308.72) == -872.0
    with pytest.raises(ValueError, match="direction"):
        trade_pips(direction="flat", entry=3300.0, exit=3308.72)


def test_summarise_excludes_unknown_exit() -> None:
    points = [_point(872.0), _point(-300.0), _point(0.0, "unknown-exit"), _point(900.0)]
    summary = summarise(points, tp_pips=TP_PIPS)
    assert summary.n == 3
    assert summary.excluded_unknown_exit == 1
    assert summary.n_full_target == 2
    assert summary.full_target_rate == pytest.approx(2 / 3)
    assert summary.win_rate == pytest.approx(2 / 3)
    # The zero-pip unknown-exit row would have made this 2/4 without the exclusion.
    assert summary.full_target_rate > 0.5


def test_unknown_exit_alone_cannot_dilute_the_rate() -> None:
    summary = summarise([_point(0.0, "unknown-exit")], tp_pips=TP_PIPS)
    assert summary.n == 0
    assert summary.excluded_unknown_exit == 1
    assert summary.full_target_rate == 0.0


def test_full_target_boundary_is_inclusive() -> None:
    # Price-derived pips: a limit fill at entry + $8.72 is exactly 872 pips.
    hit = StTradePoint(
        ticket="1",
        closedAt=0,
        pips=trade_pips(direction="long", entry=4000.0, exit=4008.72),
        closeReason="take-profit",
    )
    summary = summarise([hit, _point(871.99)], tp_pips=TP_PIPS)
    assert summary.n_full_target == 1
    assert summary.full_target_rate == pytest.approx(0.5)


def test_empty_input_is_all_zeros() -> None:
    summary = summarise([], tp_pips=TP_PIPS)
    assert summary == StSummary(0, 0, 0, 0.0, 0, 0.0, 0.0, 0.0)


def test_checkpoint_verdict_lines() -> None:
    assert "nothing to judge yet" in checkpoint_verdict(_summary(n=10, rate=0.25))
    assert "29.7%" in checkpoint_verdict(_summary(n=10, rate=0.25))

    assert "needs 60" in checkpoint_verdict(_summary(n=30, rate=0.21))
    assert "needs 60" in checkpoint_verdict(_summary(n=59, rate=0.50))

    assert "stop" in checkpoint_verdict(_summary(n=60, rate=0.21))
    assert "keep logging" in checkpoint_verdict(_summary(n=60, rate=0.25))

    assert "stop" in checkpoint_verdict(_summary(n=120, rate=0.29))
    assert "continue" in checkpoint_verdict(_summary(n=120, rate=0.31))

    assert "real-money decision point" in checkpoint_verdict(_summary(n=381, rate=0.31))


def test_partial_closes_are_visible_but_stay_in_the_rate() -> None:
    summary = summarise([_point(872.0), _point(872.0, partial=True)], tp_pips=TP_PIPS)
    assert summary.n == 2
    assert summary.n_partial_close == 1
    assert summary.full_target_rate == 1.0


def test_mean_net_pips_subtracts_the_round_trip_cost() -> None:
    summary = summarise([_point(872.0), _point(-300.0)], tp_pips=TP_PIPS)
    assert summary.mean_pips == pytest.approx(286.0)
    assert summary.mean_net_pips == pytest.approx(286.0 - ROUND_TRIP_COST_PIPS)
    assert summarise([], tp_pips=TP_PIPS).mean_net_pips == 0.0


def test_checkpoint_verdict_uses_the_passed_break_even() -> None:
    verdict = checkpoint_verdict(_summary(n=10, rate=0.25), break_even=0.5)
    assert "50.0%" in verdict
    assert "29.7%" not in verdict
