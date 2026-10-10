"""Pure numeric tests for the roadmap Phase 7 bandit core (``app.bandit``).

Exercises the regime -> primary map and the non-stationary Thompson sampler
(hard sliding window and geometric discount) as pure functions with a seeded
``random.Random``; every float is asserted with ``pytest.approx``. Pure numeric
assertions — no IO, no Mongo, no async, no fixtures.
"""

from __future__ import annotations

import random

import pytest

from app.bandit.primary import Primary, classify_primary
from app.bandit.thompson import (
    ArmState,
    BanditParams,
    allocation,
    effective_counts,
    is_cold,
    multipliers,
    observe,
    posterior_mean,
    sample,
)
from app.strategy.regime import Regime


def _arm(outcomes: tuple[int, ...]) -> ArmState:
    return ArmState(outcomes=outcomes)


# --- 1. regime -> primary map ---


def test_classify_primary_maps_all_regimes_and_is_total() -> None:
    assert classify_primary(Regime.TREND) is Primary.TREND
    assert classify_primary(Regime.RANGE) is Primary.RANGE_FADE
    assert classify_primary(Regime.HIGH_VOL_EVENT) is Primary.EVENT_FADE
    # Total over every member of the regime enum — never raises, always a Primary.
    for regime in Regime:
        assert isinstance(classify_primary(regime), Primary)


# --- 2. BanditParams validation ---


def test_bandit_params_validation() -> None:
    with pytest.raises(ValueError):
        BanditParams(window=0)
    with pytest.raises(ValueError):
        BanditParams(decay=0.0)
    with pytest.raises(ValueError):
        BanditParams(decay=1.5)
    with pytest.raises(ValueError):
        BanditParams(min_observations=0)
    with pytest.raises(ValueError):
        BanditParams(prior_alpha=0.0)
    with pytest.raises(ValueError):
        BanditParams(prior_beta=0.0)
    with pytest.raises(ValueError):
        BanditParams(min_multiplier=0.0)
    with pytest.raises(ValueError):
        BanditParams(min_multiplier=1.5)
    with pytest.raises(ValueError):
        BanditParams(max_multiplier=0.9)


# --- 3. observe ---


def test_observe_appends_and_trims_to_window() -> None:
    params = BanditParams(window=3)
    state = ArmState()
    state = observe(state, True, params)
    assert state.outcomes == (1,)
    state = observe(state, False, params)
    state = observe(state, True, params)
    assert state.outcomes == (1, 0, 1)
    state = observe(state, True, params)
    assert state.outcomes == (0, 1, 1)  # oldest (leading 1) dropped
    state = observe(state, False, params)
    state = observe(state, False, params)
    assert state.outcomes == (1, 0, 0)


# --- 4. effective_counts, hard window ---


def test_effective_counts_hard_window_all_and_trimmed() -> None:
    params = BanditParams(window=3)
    assert effective_counts(_arm((1, 1, 1)), params) == (3.0, 0.0)
    assert effective_counts(_arm((0, 0)), params) == (0.0, 2.0)
    # Only the newest 3 of 5 outcomes count.
    assert effective_counts(_arm((1, 1, 1, 0, 0)), params) == (1.0, 2.0)


# --- 5. effective_counts, geometric discount ---


def test_effective_counts_discount_weights_newest_most() -> None:
    params = BanditParams(decay=0.5)
    wins, losses = effective_counts(_arm((0, 1)), params)  # loss then win (newest)
    assert wins == pytest.approx(1.0)
    assert losses == pytest.approx(0.5)
    # Order matters: the same values reversed weight the loss as newest.
    wins, losses = effective_counts(_arm((1, 0)), params)
    assert wins == pytest.approx(0.5)
    assert losses == pytest.approx(1.0)


# --- 6. posterior_mean ---


def test_posterior_mean_all_win_beats_all_loss_and_cold_is_prior() -> None:
    params = BanditParams()
    win = _arm((1,) * 30)
    loss = _arm((0,) * 30)
    assert posterior_mean(win, params) > posterior_mean(loss, params)
    assert posterior_mean(ArmState(), params) == pytest.approx(0.5)  # prior 1/1


# --- 7. sample ---


def test_sample_seeded_is_deterministic_and_bounded() -> None:
    params = BanditParams()
    state = _arm((1, 0, 1, 1))
    first = sample(state, params, random.Random(0))
    second = sample(state, params, random.Random(0))
    assert first == second
    assert 0.0 < first < 1.0


# --- 8. is_cold boundary ---


def test_is_cold_boundary_exact_min_observations_is_warm() -> None:
    params = BanditParams(min_observations=5)
    assert is_cold(_arm((1,) * 4), params) is True
    assert is_cold(_arm((1,) * 5), params) is False


# --- 9. allocation ---


def test_allocation_all_cold_is_equal_and_empty_is_empty() -> None:
    params = BanditParams(min_observations=20)
    states = {"a": ArmState(), "b": ArmState(), "c": _arm((1,))}
    alloc = allocation(states, params, random.Random(0))
    assert set(alloc) == {"a", "b", "c"}
    for value in alloc.values():
        assert value == pytest.approx(1.0 / 3.0)
    assert sum(alloc.values()) == pytest.approx(1.0)
    assert allocation({}, params, random.Random(0)) == {}


def test_allocation_favours_strong_winner_over_loser() -> None:
    params = BanditParams(min_observations=1)
    states = {"win": _arm((1,) * 30), "loss": _arm((0,) * 30)}
    alloc = allocation(states, params, random.Random(0))
    assert alloc["win"] > alloc["loss"]
    assert sum(alloc.values()) == pytest.approx(1.0)


# --- 10. multipliers ---


def test_multipliers_all_cold_is_exactly_one_and_empty_is_empty() -> None:
    params = BanditParams(min_observations=20)
    states = {"a": ArmState(), "b": _arm((1,))}
    mult = multipliers(states, params, random.Random(0))
    assert set(mult) == {"a", "b"}
    for value in mult.values():
        assert value == 1.0  # exactly, byte-identical neutral path
    assert multipliers({}, params, random.Random(0)) == {}


def test_multipliers_clamp_at_bounds_inclusive() -> None:
    params = BanditParams(min_observations=1, min_multiplier=0.5, max_multiplier=1.5)
    states = {"win": _arm((1,) * 50), "loss": _arm((0,) * 50)}
    mult = multipliers(states, params, random.Random(0))
    assert mult["win"] == params.max_multiplier
    assert mult["loss"] == params.min_multiplier


# --- 11. mixed cold/warm: cold arms stay neutral, never sampled ---


def test_multipliers_cold_arm_is_exactly_one_amid_warm_arms() -> None:
    # P1 regression: a cold (under-observed) arm must NEVER be sized off a lucky
    # prior draw, no matter how many warm siblings exist. It is exactly 1.0 every
    # draw; only the warm arms rank against each other.
    params = BanditParams(min_observations=20, min_multiplier=0.5, max_multiplier=1.5)
    states = {
        "win": _arm((1,) * 40),
        "loss": _arm((0,) * 40),
        "cold": _arm((1,) * 5),
    }
    for seed in range(50):
        mult = multipliers(states, params, random.Random(seed))
        assert mult["cold"] == 1.0  # exactly, every draw
        assert mult["win"] >= mult["loss"]
        assert params.min_multiplier <= mult["win"] <= params.max_multiplier
        assert params.min_multiplier <= mult["loss"] <= params.max_multiplier


def test_allocation_cold_arm_holds_neutral_share_amid_warm_arms() -> None:
    params = BanditParams(min_observations=20)
    states = {"win": _arm((1,) * 40), "loss": _arm((0,) * 40), "cold": _arm((1,) * 3)}
    for seed in range(50):
        alloc = allocation(states, params, random.Random(seed))
        assert alloc["cold"] == pytest.approx(1.0 / 3.0)  # neutral share, never sampled
        assert sum(alloc.values()) == pytest.approx(1.0)
        assert alloc["win"] > alloc["loss"]


def test_multipliers_single_warm_arm_is_one() -> None:
    # One arm is degenerate: its share is 1/1, so the multiplier is 1.0 whatever
    # its record — there is nothing to reallocate against.
    params = BanditParams(min_observations=1)
    mult = multipliers({"only": _arm((1,) * 50)}, params, random.Random(0))
    assert mult["only"] == pytest.approx(1.0)

