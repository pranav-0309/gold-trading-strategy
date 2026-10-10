"""Non-stationary Thompson-sampling bandit over a fixed set of arms.

Roadmap Phase 7: once 2-3 strategy primaries (trend / range-fade / event-fade)
exist, a non-stationary bandit reallocates WEIGHT among them from their recent
outcomes. It is NEVER used to tune parameters -- only whole primaries get
re-weighted (``docs/strategy-improvement/03-SELF-IMPROVING-SYSTEM.md`` §5).

Pure module: stdlib only (``dataclasses``, ``random``, ``collections.abc``); no
``app.*`` imports and no IO, so the backtest and the live loop share one
implementation. Generic over any hashable arm key.

Non-stationarity comes from one ``decay`` knob: ``decay == 1.0`` reproduces a
plain hard sliding window (only the newest ``window`` outcomes count, each
equally), while ``decay`` in ``(0, 1)`` geometrically discounts older outcomes
so the newest counts most. A per-arm Beta posterior turns the weighted win/loss
counts into a Thompson draw; arms below ``min_observations`` are "cold" and stay
neutral so a fresh arm is not starved of evidence.
"""

from __future__ import annotations

import random
from collections.abc import Hashable, Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BanditParams:
    """Non-stationary bandit knobs; validated in ``__post_init__``.

    ``window`` -- max recent outcomes kept (and read) per arm.
    ``decay`` -- ``1.0`` is a hard sliding window; ``(0, 1)`` geometrically
      discounts older outcomes so the newest counts most.
    ``min_observations`` -- arms with fewer recent raw outcomes are "cold".
    ``prior_alpha`` / ``prior_beta`` -- Beta prior (uninformative at 1/1).
    ``min_multiplier`` / ``max_multiplier`` -- clamp bounds for the sizing
      multiplier returned by :func:`multipliers`.
    """

    window: int = 200
    decay: float = 1.0
    min_observations: int = 20
    prior_alpha: float = 1.0
    prior_beta: float = 1.0
    min_multiplier: float = 0.5
    max_multiplier: float = 1.5

    def __post_init__(self) -> None:
        if self.window < 1:
            raise ValueError(f"window must be >= 1, got {self.window}")
        if not 0.0 < self.decay <= 1.0:
            raise ValueError(f"decay must be within (0, 1], got {self.decay}")
        if self.min_observations < 1:
            raise ValueError(f"min_observations must be >= 1, got {self.min_observations}")
        if self.prior_alpha <= 0.0:
            raise ValueError(f"prior_alpha must be > 0, got {self.prior_alpha}")
        if self.prior_beta <= 0.0:
            raise ValueError(f"prior_beta must be > 0, got {self.prior_beta}")
        if not 0.0 < self.min_multiplier <= 1.0 <= self.max_multiplier:
            raise ValueError(
                "multiplier bounds must satisfy 0 < min_multiplier <= 1.0 <= "
                f"max_multiplier, got min={self.min_multiplier} max={self.max_multiplier}"
            )


@dataclass(frozen=True, slots=True)
class ArmState:
    """One arm's outcome history; ``1`` = win, ``0`` = loss, OLDEST -> NEWEST."""

    outcomes: tuple[int, ...] = ()


def observe(state: ArmState, won: bool, params: BanditParams) -> ArmState:
    """Append one outcome and trim the history to the newest ``window`` values."""
    outcomes = (*state.outcomes, 1 if won else 0)[-params.window :]
    return ArmState(outcomes=outcomes)


def effective_counts(state: ArmState, params: BanditParams) -> tuple[float, float]:
    """Return ``(wins, losses)`` after the window/decay weighting.

    ``decay == 1.0`` counts every outcome in the newest ``window`` once.
    ``decay < 1.0`` walks the window NEWEST -> oldest with age ``0, 1, 2, ...``
    and adds ``decay ** age`` to the win or loss tally, so the newest dominates.
    """
    windowed = state.outcomes[-params.window :]
    if params.decay >= 1.0:
        wins = float(sum(windowed))
        losses = float(len(windowed) - wins)
        return (wins, losses)
    wins = 0.0
    losses = 0.0
    for age, outcome in enumerate(reversed(windowed)):
        weight = params.decay**age
        if outcome:
            wins += weight
        else:
            losses += weight
    return (wins, losses)


def posterior_mean(state: ArmState, params: BanditParams) -> float:
    """Beta posterior mean win probability in ``(0, 1)`` (uses effective counts)."""
    wins, losses = effective_counts(state, params)
    return (params.prior_alpha + wins) / (params.prior_alpha + params.prior_beta + wins + losses)


def sample(state: ArmState, params: BanditParams, rng: random.Random) -> float:
    """One Thompson sample: a ``Beta(prior_alpha + wins, prior_beta + losses)`` draw."""
    wins, losses = effective_counts(state, params)
    return rng.betavariate(params.prior_alpha + wins, params.prior_beta + losses)


def is_cold(state: ArmState, params: BanditParams) -> bool:
    """True while the arm has fewer than ``min_observations`` recent outcomes.

    This is the raw recent count, not the decayed weight, so a heavily
    discounted history still "warms up" once it holds enough samples.
    """
    return len(state.outcomes) < params.min_observations


def _warm_keys[K: Hashable](states: Mapping[K, ArmState], params: BanditParams) -> list[K]:
    """Keys of every arm that is NOT cold, in mapping order."""
    return [key for key, state in states.items() if not is_cold(state, params)]


def _warm_shares[K: Hashable](
    states: Mapping[K, ArmState], warm: list[K], params: BanditParams, rng: random.Random
) -> dict[K, float]:
    """Normalised Thompson shares over the WARM arms only (sum to ``1.0``).

    Cold arms are deliberately excluded: an arm without enough evidence is kept
    neutral rather than sampled, so a never-traded primary can never be sized up
    on a lucky prior draw. A degenerate non-positive sample sum falls back to an
    equal split over the warm arms.
    """
    draws = {key: sample(states[key], params, rng) for key in warm}
    total = sum(draws.values())
    if total <= 0.0:
        equal = 1.0 / len(warm)
        return {key: equal for key in warm}
    return {key: value / total for key, value in draws.items()}


def allocation[K: Hashable](
    states: Mapping[K, ArmState], params: BanditParams, rng: random.Random
) -> dict[K, float]:
    """Share of weight per arm, summing to ``1.0``.

    Keys are ``states.keys()``; an empty mapping returns ``{}``. Cold arms are
    held at the neutral ``1 / n`` share (never sampled). When at least one arm is
    warm its Thompson shares are redistributed over the warm ``1 / n_each``
    budget; with no warm arm every arm is an equal ``1 / n``. Values sum to 1.0.
    """
    n = len(states)
    if n == 0:
        return {}
    warm = _warm_keys(states, params)
    cold_share = 1.0 / n
    if not warm:
        return {key: cold_share for key in states}
    shares = _warm_shares(states, warm, params, rng)
    warm_factor = len(warm) / n
    out = {key: shares[key] * warm_factor for key in warm}
    for key in states:
        if key not in out:
            out[key] = cold_share
    return out


def multipliers[K: Hashable](
    states: Mapping[K, ArmState], params: BanditParams, rng: random.Random
) -> dict[K, float]:
    """Sizing multiplier per arm.

    An empty mapping returns ``{}``. Cold arms are EXACTLY ``1.0`` (neutral,
    never sampled). Warm arms are ranked among themselves: each gets its
    ``clamp(share * n_warm, min, max)``, so an average warm arm is ``1.0`` and a
    dominant/lagging warm arm clamps to the band. The clamp is inclusive.
    """
    n = len(states)
    if n == 0:
        return {}
    warm = _warm_keys(states, params)
    if not warm:
        return {key: 1.0 for key in states}
    shares = _warm_shares(states, warm, params, rng)
    out = {
        key: min(max(shares[key] * len(warm), params.min_multiplier), params.max_multiplier)
        for key in warm
    }
    for key in states:
        if key not in out:
            out[key] = 1.0
    return out


__all__ = [
    "ArmState",
    "BanditParams",
    "allocation",
    "effective_counts",
    "is_cold",
    "multipliers",
    "observe",
    "posterior_mean",
    "sample",
]
