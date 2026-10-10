"""Phase 7 bandit service: persisted, immutable-ish holder around the pure core.

Wraps :mod:`app.bandit.thompson` (non-stationary Thompson sampling) and
:mod:`app.bandit.primary` (the fixed primary set) with the tiny amount of state
the live loop and the backtest need to share: a per-primary outcome history, a
snapshot of the last computed allocation, and the params it was produced with.
The numeric work stays pure; the only IO is :meth:`BanditService.load` /
:meth:`BanditService.save`, which read/write the ``primary_weights`` singleton
via :class:`app.db.repositories.PrimaryWeightsRepository`.

Design constraints (roadmap Phase 7):

* ``mode == "off"`` makes the service fully INERT: :meth:`multiplier` returns
  ``1.0`` for every primary and no rng is drawn. This is byte-identical to the
  pre-Phase-7 sizing path, so the engine's output is unchanged unless an
  operator opts in.
* With no persisted data every arm is cold, so
  :func:`app.bandit.thompson.multipliers` is exactly ``1.0`` for every arm
  anyway — the neutral path holds by construction, not by a special case.
* The bandit only reallocates weight among whole primaries. It never tunes
  parameters, direction, entry, or exit; the caller (``app.risk.engine``) owns
  what the multiplier is applied to.
* :meth:`record` is immutable-ish: it returns a NEW service and never mutates
  the receiver, so a persisted snapshot can be handed around without aliasing.

The value returned by :meth:`multiplier` comes from the *persisted* allocation
snapshot, not a fresh draw, so calling it is deterministic and stable between
refreshes. :meth:`refresh` (re)draws the allocation once and stores it.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal, Protocol

from app.bandit.primary import Primary
from app.bandit.thompson import ArmState, BanditParams, allocation, is_cold, observe
from app.db.models import PrimaryWeightsDoc

logger = logging.getLogger(__name__)

#: primary value -> enum member, for parsing persisted string keys.
_PRIMARY_BY_VALUE: dict[str, Primary] = {primary.value: primary for primary in Primary}


class PrimaryWeightsStore(Protocol):
    """Minimal duck-typed store the service reads/writes (fakes satisfy it)."""

    async def get(self) -> PrimaryWeightsDoc | None: ...

    async def save(self, doc: PrimaryWeightsDoc) -> None: ...


def _clamped_multipliers(
    weights: Mapping[Primary, float], params: BanditParams, n: int
) -> dict[Primary, float]:
    """Clamp a stored allocation snapshot into sizing multipliers.

    Mirrors :func:`app.bandit.thompson.multipliers` (``clamp(share * n, min,
    max)``, with ``n`` the arm count) but consumes a fixed snapshot instead of
    re-drawing, so the service reports the *persisted* multiplier
    deterministically. Cold arms hold the neutral ``1 / n`` share, so they clamp
    back to exactly ``1.0``; the warm shares reproduce the warm-arm ranking.
    """
    if n == 0:
        return {}
    return {
        key: min(max(share * n, params.min_multiplier), params.max_multiplier)
        for key, share in weights.items()
    }


class BanditService:
    """Holds per-primary bandit state; pure except for :meth:`load`/:meth:`save`."""

    def __init__(
        self,
        states: Mapping[Primary, ArmState] | None = None,
        params: BanditParams | None = None,
        *,
        mode: str = "off",
        weights: Mapping[Primary, float] | None = None,
    ) -> None:
        self._mode = mode
        self._params = params if params is not None else BanditParams()
        self._states: dict[Primary, ArmState] = dict(states) if states else {}
        self._refreshed_at: datetime | None = None
        # Never draw here: an unrefreshed service holds NO snapshot, so weighting
        # stays neutral (multiplier 1.0) until an explicit ``refresh``. This keeps
        # construction deterministic and draw-free even in an active mode. A
        # supplied snapshot is intersected with the tracked arms so an orphan key
        # can never distort the arm count.
        self._weights: dict[Primary, float] = (
            {p: w for p, w in weights.items() if p in self._states} if weights is not None else {}
        )

    @classmethod
    def from_doc(cls, doc: PrimaryWeightsDoc | None, *, mode: str = "off") -> BanditService:
        """Build a service from a persisted document (``None`` -> inert empty).

        The caller-supplied ``mode`` (config-driven) is authoritative — the
        persisted ``doc.mode`` is an audit snapshot — mirroring
        :meth:`app.meta.service.MetaService.load`. Unknown primary strings in
        ``outcomes``/``weights`` are ignored; known ones round-trip.
        """
        if doc is None:
            return cls(mode=mode)
        states: dict[Primary, ArmState] = {}
        for key, values in doc.outcomes.items():
            primary = _PRIMARY_BY_VALUE.get(key)
            if primary is not None:
                states[primary] = ArmState(outcomes=tuple(int(value) for value in values))
        weights: dict[Primary, float] = {}
        for key, value in doc.weights.items():
            primary = _PRIMARY_BY_VALUE.get(key)
            if primary is not None:
                weights[primary] = float(value)
        # Drop any weight without a matching arm: an orphan key would otherwise
        # inflate the arm count used to rescale the shares.
        weights = {primary: value for primary, value in weights.items() if primary in states}
        params = BanditParams(
            window=doc.window,
            decay=doc.decay,
            min_observations=doc.minObservations,
            min_multiplier=doc.minMultiplier,
            max_multiplier=doc.maxMultiplier,
        )
        service = cls(states, params, mode=mode, weights=weights)
        service._refreshed_at = doc.refreshedAt
        return service

    def to_doc(self, *, now: datetime | None = None) -> PrimaryWeightsDoc:
        """Snapshot the service as a :class:`PrimaryWeightsDoc`.

        ``updatedAt`` defaults to the current UTC time; ``refreshedAt`` is the
        tracked last-refresh stamp (or ``None`` when never refreshed/loaded).
        """
        doc_mode: Literal["off", "size"] = "size" if self._mode == "size" else "off"
        return PrimaryWeightsDoc(
            mode=doc_mode,
            refreshedAt=self._refreshed_at,
            updatedAt=now if now is not None else datetime.now(UTC),
            weights={primary.value: weight for primary, weight in self._weights.items()},
            outcomes={
                primary.value: list(state.outcomes) for primary, state in self._states.items()
            },
            window=self._params.window,
            decay=self._params.decay,
            minObservations=self._params.min_observations,
            minMultiplier=self._params.min_multiplier,
            maxMultiplier=self._params.max_multiplier,
        )

    @property
    def mode(self) -> str:
        """The active weighting mode (``off`` never consults the bandit)."""
        return self._mode

    def record(self, primary: Primary, won: bool) -> BanditService:
        """Return a NEW service with one more outcome appended to ``primary``.

        The receiver is never mutated (the state map is copied), so the
        operation is safe to call on a shared/persisted snapshot.
        """
        states = dict(self._states)
        states[primary] = observe(states.get(primary, ArmState()), won, self._params)
        service = BanditService(states, self._params, mode=self._mode, weights=self._weights)
        service._refreshed_at = self._refreshed_at
        return service

    def multiplier(self, primary: Primary) -> float:
        """Sizing multiplier for ``primary``.

        ``1.0`` when the mode is ``off``, the primary is unknown, or every arm
        is cold (all byte-identical neutral paths). Otherwise the persisted
        allocation share is rescaled to ``n`` and clamped to the params' band by
        :func:`_clamped_multipliers`, so an average arm is ``~1.0``.
        """
        if self._mode == "off" or primary not in self._states:
            return 1.0
        if all(is_cold(state, self._params) for state in self._states.values()):
            return 1.0
        if not self._weights:
            # Warm arms but no persisted snapshot yet: stay neutral until a
            # refresh draws one, so this is deterministic and draw-free.
            return 1.0
        return _clamped_multipliers(self._weights, self._params, len(self._states)).get(
            primary, 1.0
        )

    def weights(self) -> dict[str, float]:
        """Normalised allocation snapshot (``1 / n`` per arm when none stored).

        Empty when there are no arms. A snapshot produced by :meth:`refresh`
        sums to ``1.0``; a partial snapshot loaded from a hand-written document
        is returned as-is (the multipliers, not this display vector, are what the
        engine consumes).
        """
        if self._weights:
            return {primary.value: weight for primary, weight in self._weights.items()}
        n = len(self._states)
        if n == 0:
            return {}
        equal = 1.0 / n
        return {primary.value: equal for primary in self._states}

    def refresh(self, *, rng: random.Random | None = None) -> dict[str, float]:
        """Recompute the allocation from the current states and store it.

        Deterministic for a seeded ``rng``. Returns the normalised snapshot
        (``primary value -> share``) that was stored.
        """
        alloc = allocation(self._states, self._params, rng if rng is not None else random.Random())
        self._weights = dict(alloc)
        self._refreshed_at = datetime.now(UTC)
        return {primary.value: weight for primary, weight in self._weights.items()}

    @classmethod
    async def load(cls, repo: PrimaryWeightsStore, *, mode: str = "off") -> BanditService:
        """Read the singleton via ``repo.get()`` and build a service.

        A missing/``None`` document yields an inert empty service; any read
        failure is swallowed (logged) so a broken store can never crash a run.
        """
        try:
            doc = await repo.get()
        except Exception as exc:  # noqa: BLE001 - a broken store must not crash a run
            logger.warning("bandit: primary-weights read failed (%s); inert", exc)
            return cls(mode=mode)
        try:
            return cls.from_doc(doc, mode=mode)
        except Exception as exc:  # noqa: BLE001 - a corrupt document must not crash a run
            logger.warning("bandit: primary-weights document invalid (%s); inert", exc)
            return cls(mode=mode)

    async def save(self, repo: PrimaryWeightsStore) -> None:
        """Upsert :meth:`to_doc` via ``repo.save(doc)`` (the only other IO)."""
        await repo.save(self.to_doc())


__all__ = ["BanditService", "PrimaryWeightsStore"]
