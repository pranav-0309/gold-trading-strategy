"""Phase 4 meta-filter inference seam (roadmap 4.4).

Loads the trained meta artifact (lazily, cached) and exposes ``p_win(context)``
to the decision path. IO is confined to :meth:`MetaService.load`; every scoring
call is pure. A missing or unreadable artifact degrades to ``None`` — the filter
is **inert until trained**, never a crash:

* :func:`p_win` returns ``None`` when no model is loaded (callers pass through).
* :func:`size_multiplier` returns ``1.0`` in the ``off`` mode (byte-identical to
  no filter) and ``0.0`` for a missing ``p_win`` in an active ramp (fail closed).
* :func:`rejection_reason` names why a candidate was filtered so the caller can
  log the reject and its counterfactual.

The meta-model may only scale size or reject — it never sets direction, entry,
or exit. That constraint lives in the caller (``app.risk.engine``'s optional
``p_win`` seam): this module only produces a probability.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path

from app.meta.model import (
    HARD_THRESHOLD,
    MetaModel,
    row_to_features,
    size_from_pwin,
)

#: Default artifact location (populated by ``scripts/train_meta.py``). Relative to
#: the ``backend/`` root: ``app/meta/service.py`` -> parents[2] == backend.
DEFAULT_ARTIFACT_PATH = Path(__file__).resolve().parents[2] / "data" / "meta" / "meta_model.pkl"


def _no_model() -> None:
    """No-op placeholder documenting the missing-artifact path."""


class MetaService:
    """Owns a loaded :class:`MetaModel` plus the sizing mode; pure after load."""

    def __init__(self, model: MetaModel | None = None, *, mode: str = "off") -> None:
        self._model = model
        self._mode = mode

    @classmethod
    def load(cls, path: str | Path | None = None, *, mode: str = "off") -> MetaService:
        """Load the artifact at ``path`` (default :data:`DEFAULT_ARTIFACT_PATH`).

        The **only** IO in this module. A missing/unreadable/corrupt artifact
        returns a model-less service (``p_win`` → ``None``) and logs a warning —
        never raises.
        """
        resolved = Path(path) if path is not None else DEFAULT_ARTIFACT_PATH
        try:
            data = resolved.read_bytes()
        except OSError as exc:
            logging.getLogger(__name__).warning(
                "meta: no model artifact at %s (%s); meta-filter inert", resolved, exc
            )
            return cls(None, mode=mode)
        try:
            model = MetaModel.from_bytes(data)
        except Exception as exc:  # noqa: BLE001 - a corrupt artifact must not crash a run
            logging.getLogger(__name__).warning(
                "meta: artifact at %s is unreadable (%s); meta-filter inert", resolved, exc
            )
            return cls(None, mode=mode)
        return cls(model, mode=mode)

    @property
    def loaded(self) -> bool:
        """True when a usable model is loaded."""
        return self._model is not None

    @property
    def mode(self) -> str:
        """The active sizing mode (``off``/``hard``/``linear``/``kelly``)."""
        return self._mode

    def p_win(self, feature_row: Mapping[str, float]) -> float | None:
        """Return ``P(win | context)`` in ``[0, 1]``, or ``None`` without a model.

        Pure: builds the model vector from the named feature mapping and scores
        it. Any unexpected scoring failure degrades to ``None`` rather than
        propagating into the decision path.
        """
        if self._model is None:
            return None
        try:
            vector = row_to_features(feature_row)
            probability = float(self._model.predict_proba([vector])[0])
        except Exception as exc:  # noqa: BLE001 - scoring must never break a run
            logging.getLogger(__name__).warning("meta: scoring failed (%s)", exc)
            return None
        if probability != probability:  # NaN guard
            return None
        return min(max(probability, 0.0), 1.0)

    def size_multiplier(self, feature_row: Mapping[str, float]) -> float:
        """Sizing multiplier for ``feature_row`` in the configured mode.

        ``off`` (or no model) → ``1.0`` (pass-through). An active ramp with a
        missing/unknown ``p_win`` → ``0.0`` (fail closed: never size an unknown
        edge). The caller multiplies its lots by this factor.
        """
        if self._mode == "off":
            return 1.0
        probability = self.p_win(feature_row)
        if probability is None:
            return 0.0
        return size_from_pwin(probability, self._mode)

    def rejection_reason(self, feature_row: Mapping[str, float]) -> str | None:
        """Return a machine-readable reason when the filter rejects, else None.

        ``None`` when the filter is off, has no model, or passes the candidate;
        ``"meta-low-pwin"`` when an active mode scales size to zero — i.e. the
        candidate would be dropped (`p_below_hard` names the hard gate).
        """
        if self._mode == "off":
            return None
        probability = self.p_win(feature_row)
        if probability is None:
            return None
        if self._mode == "hard" and probability < HARD_THRESHOLD:
            return "meta-pwin-below-hard"
        if size_from_pwin(probability, self._mode) <= 0.0:
            return "meta-low-pwin"
        return None


#: Process-wide cache so the artifact is read at most once (tests call
#: :func:`reset_cache` between cases).
_CACHED: MetaService | None = None


def reset_cache() -> None:
    """Drop the cached service (tests / after retraining)."""
    global _CACHED
    _CACHED = None


def load_cached(path: str | Path | None = None, *, mode: str = "off") -> MetaService:
    """Return the cached service, loading it on first use.

    Returns the model-less service when no artifact exists, so callers can call
    :func:`p_win` unconditionally. Pass a ``path``/``mode`` only on the first
    call per process; later calls return the cached instance.
    """
    global _CACHED
    if _CACHED is None:
        _CACHED = MetaService.load(path, mode=mode)
    return _CACHED


def p_win(feature_row: Mapping[str, float]) -> float | None:
    """Module-level ``P(win)`` from the cached service (None when no model)."""
    return load_cached().p_win(feature_row)


def log_rejection(
    logger: logging.Logger,
    *,
    reason: str,
    p_win_value: float | None,
    feature_row: Mapping[str, float] | None = None,
    counterfactual: str | None = None,
) -> None:
    """Log a filtered candidate with its reason and optional counterfactual.

    The audit requirement of roadmap 4.4: every rejected candidate records why
    and what would have happened. Plain ``%s`` formatting keeps this usable
    without the structured ``log_extra`` helper (avoids an import cycle).
    """
    logger.info(
        "meta-filter reject: reason=%s p_win=%s counterfactual=%s",
        reason,
        "n/a" if p_win_value is None else f"{p_win_value:.4f}",
        counterfactual or "not-evaluated",
    )
    _ = feature_row


__all__ = [
    "DEFAULT_ARTIFACT_PATH",
    "MetaService",
    "load_cached",
    "log_rejection",
    "p_win",
    "reset_cache",
]
