"""Tests for the Phase 7 bandit service (``app.bandit.service``): no IO, no Mongo.

Exercises the persisted-state wrapper as a pure/inert holder around the frozen
numeric core. The only IO seam (``load``/``save``) is fed a tiny in-memory fake
store defined here; the real Mongo repository is never constructed and the
``test_db`` fixture is not used. All async tests run under ``asyncio_mode =
"auto"`` (no decorators).
"""

from __future__ import annotations

import random

import pytest

from app.bandit.primary import Primary
from app.bandit.service import BanditService
from app.bandit.thompson import ArmState
from app.db.models import PrimaryWeightsDoc


class _FakeRepo:
    """In-memory stand-in for ``PrimaryWeightsRepository`` (no Mongo).

    Backed by a single attribute so ``get``/``save`` round-trip in-process. An
    initial ``doc=None`` models an absent document.
    """

    def __init__(self, doc: PrimaryWeightsDoc | None = None) -> None:
        self.doc = doc

    async def get(self) -> PrimaryWeightsDoc | None:
        return self.doc

    async def save(self, doc: PrimaryWeightsDoc) -> None:
        self.doc = doc


class _BrokenRepo:
    """A store whose read always fails, to prove ``load`` never raises."""

    async def get(self) -> PrimaryWeightsDoc:
        raise RuntimeError("store unavailable")

    async def save(self, doc: PrimaryWeightsDoc) -> None:
        raise RuntimeError("store unavailable")


def _warm(mode: str = "size", rounds: int = 30) -> BanditService:
    """A service with one clear winner, one clear loser, one neutral arm.

    All arms are warmed (>= the default ``min_observations`` of 20).
    """
    svc = BanditService(mode=mode)
    for _ in range(rounds):
        svc = svc.record(Primary.TREND, True)
    for _ in range(rounds):
        svc = svc.record(Primary.RANGE_FADE, False)
    for i in range(rounds):
        svc = svc.record(Primary.EVENT_FADE, i % 2 == 0)
    return svc


# --- 1. inert empty service ------------------------------------------------


def test_from_doc_none_is_inert_empty_and_respects_mode() -> None:
    svc = BanditService.from_doc(None, mode="size")
    assert svc.mode == "size"
    assert svc.weights() == {}  # no arms
    for primary in Primary:
        assert svc.multiplier(primary) == 1.0
    assert BanditService.from_doc(None).mode == "off"


# --- 2. off mode is byte-identical ----------------------------------------


def test_mode_off_never_changes_sizing() -> None:
    svc = BanditService(mode="off")
    for _ in range(40):
        svc = svc.record(Primary.TREND, True)
    svc.refresh(rng=random.Random(0))
    for primary in Primary:
        assert svc.multiplier(primary) == 1.0


# --- 3. all-cold arms are exactly neutral ---------------------------------


def test_all_cold_arms_are_neutral_and_equally_weighted() -> None:
    doc = PrimaryWeightsDoc(
        outcomes={"trend": [1] * 5, "range_fade": [0] * 5, "event_fade": [1, 0, 1, 0, 1]},
    )
    svc = BanditService.from_doc(doc, mode="size")
    for primary in Primary:
        assert svc.multiplier(primary) == 1.0
    weights = svc.weights()
    assert set(weights) == {primary.value for primary in Primary}
    for value in weights.values():
        assert value == pytest.approx(1.0 / 3.0)


# --- 4. warm winner boosted, loser penalised, clamped ---------------------


def test_warm_winner_boosted_and_loser_penalised_within_bounds() -> None:
    svc = _warm("size")
    svc.refresh(rng=random.Random(0))
    assert svc.multiplier(Primary.TREND) > 1.0
    assert svc.multiplier(Primary.RANGE_FADE) < 1.0
    for primary in Primary:
        assert 0.5 <= svc.multiplier(primary) <= 1.5


# --- 5. seeded refresh is deterministic ------------------------------------


def test_refresh_seeded_is_deterministic() -> None:
    first = _warm("size")
    second = _warm("size")
    assert first.refresh(rng=random.Random(0)) == second.refresh(rng=random.Random(0))
    assert first.weights() == second.weights()
    for primary in Primary:
        assert first.multiplier(primary) == second.multiplier(primary)


# --- 6. to_doc / from_doc round-trip ---------------------------------------


def test_to_doc_from_doc_round_trips_outcomes_params_weights() -> None:
    svc = _warm("size")
    doc = svc.to_doc()
    rebuilt = BanditService.from_doc(doc, mode="size")
    assert rebuilt.weights() == svc.weights()
    again = rebuilt.to_doc()
    assert again.outcomes == doc.outcomes
    assert again.window == doc.window == 200
    assert again.decay == doc.decay == 1.0
    assert again.minObservations == doc.minObservations == 20
    assert again.minMultiplier == doc.minMultiplier == 0.5
    assert again.maxMultiplier == doc.maxMultiplier == 1.5


def test_from_doc_ignores_unknown_primary_strings() -> None:
    doc = PrimaryWeightsDoc(
        outcomes={"trend": [1, 1], "bogus": [0, 0]},
        weights={"trend": 1.0, "bogus": 0.0},
    )
    svc = BanditService.from_doc(doc, mode="size")
    assert set(svc.weights()) == {"trend"}
    assert svc.to_doc().outcomes == {"trend": [1, 1]}


# --- 7. load / save IO seam ------------------------------------------------


async def test_load_empty_repo_is_inert_and_never_raises() -> None:
    svc = await BanditService.load(_FakeRepo())
    assert svc.mode == "off"
    assert svc.weights() == {}
    assert svc.multiplier(Primary.TREND) == 1.0
    # A failing store is swallowed too.
    broken = await BanditService.load(_BrokenRepo())
    assert broken.multiplier(Primary.TREND) == 1.0


async def test_save_then_load_round_trips_weights() -> None:
    repo = _FakeRepo()
    warm = _warm("size")
    await warm.save(repo)
    assert repo.doc is not None
    loaded = await BanditService.load(repo, mode="size")
    assert loaded.mode == "size"
    assert loaded.weights() == warm.weights()


# --- 8. record is immutable-ish --------------------------------------------


def test_record_returns_new_service_without_mutating_original() -> None:
    svc = BanditService(mode="size")
    nxt = svc.record(Primary.TREND, True)
    assert nxt is not svc
    assert svc.to_doc().outcomes == {}  # receiver untouched: still no arms
    assert all(svc.multiplier(primary) == 1.0 for primary in Primary)
    assert nxt.to_doc().outcomes == {"trend": [1]}


# --- 9. warm but unrefreshed: deterministic, draw-free, neutral -------------


def test_warm_without_snapshot_is_neutral_and_deterministic() -> None:
    # P1 regression: constructing with warm outcomes but no persisted weights
    # must NOT draw. Two independent constructions are identical and neutral
    # (1.0) until an explicit refresh.
    states = {
        Primary.TREND: ArmState(outcomes=(1,) * 30),
        Primary.RANGE_FADE: ArmState(outcomes=(0,) * 30),
    }
    first = BanditService(states, mode="size")
    second = BanditService(states, mode="size")
    assert first.weights() == second.weights()  # deterministic: no draw
    for primary in Primary:
        assert first.multiplier(primary) == 1.0  # neutral until refreshed
    assert first.to_doc().weights == {}


def test_refresh_then_cold_arm_stays_neutral() -> None:
    # After a refresh with one cold arm present, the cold arm is exactly 1.0 and
    # only the two warm arms differ.
    svc = BanditService(mode="size")
    for _ in range(30):
        svc = svc.record(Primary.TREND, True)
    for _ in range(30):
        svc = svc.record(Primary.RANGE_FADE, False)
    svc = svc.record(Primary.EVENT_FADE, True)  # 1 outcome -> cold
    svc.refresh(rng=random.Random(0))
    assert svc.multiplier(Primary.EVENT_FADE) == 1.0
    assert svc.multiplier(Primary.TREND) > 1.0
    assert svc.multiplier(Primary.RANGE_FADE) < 1.0


def test_refreshed_at_round_trips() -> None:
    svc = _warm("size")
    assert svc.to_doc().refreshedAt is None
    svc.refresh(rng=random.Random(0))
    stamped = svc.to_doc().refreshedAt
    assert stamped is not None
    rebuilt = BanditService.from_doc(svc.to_doc(), mode="size")
    assert rebuilt.to_doc().refreshedAt == stamped


def test_orphan_weight_without_arm_is_dropped() -> None:
    # A hand-written doc whose weights reference an untracked primary must not
    # distort the arm count: the orphan key is dropped on load.
    doc = PrimaryWeightsDoc(
        outcomes={"trend": [1] * 30},
        weights={"trend": 0.1, "range_fade": 0.9},
    )
    svc = BanditService.from_doc(doc, mode="size")
    assert set(svc.weights()) == {"trend"}
    assert svc.multiplier(Primary.RANGE_FADE) == 1.0  # unknown arm
    assert 0.5 <= svc.multiplier(Primary.TREND) <= 1.5

