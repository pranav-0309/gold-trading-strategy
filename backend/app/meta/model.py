"""Phase 4 meta-label model: pure training + threshold + sizing (roadmap 4.3/4.5).

The meta-filter (doc 03 §3) is a second, binary model that maximises *precision*
on bets the frozen primary already generates. It never sets direction, entry,
or exit — callers may only scale size or reject. This module is **pure**:
stdlib + numpy + scikit-learn + lightgbm only. No MT5/Mongo/FastAPI/Backtrader
imports and no IO; the artifact is serialised to/from bytes by the caller
(``scripts/train_meta.py`` writes it, :mod:`app.meta.service` reads it).

Contents:

* :data:`FEATURE_COLUMNS` — the ordered feature registry, the **single source of
  truth** shared by the dataset builder, the trainer, and inference. Every column
  must be numeric; categoricals are integer-coded by the builder (see the module
  constants).
* :class:`MetaModel` — a thin wrapper around ``lightgbm.LGBMClassifier`` (with a
  ``GradientBoostingClassifier`` fallback) that imputes non-finite inputs with the
  training medians so both estimators behave on the sparse AI/calendar features.
* :func:`train_meta_model` — purged walk-forward (reuses
  :mod:`app.backtest.validation`), threshold tuned on **train only**.
* :func:`meta_shuffled_label_gate` — the permuted-label sanity gate: OOS AUC must
  collapse to ≈ 0.5 or the pipeline has leakage.
* :func:`size_from_pwin` — the doc 03 §3.4 sizing ramps.

Model vocabulary: the label is ``1`` when the primary's profit target is touched
first (pessimistic SL tie-break; see the builder) and ``0`` otherwise.
"""

from __future__ import annotations

import pickle
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from sklearn.metrics import f1_score, roc_auc_score

from app.backtest.validation import purged_embargoed_splits, shuffled_label_gate

#: Vertical barrier (M15 bars) shared by the builder's label scan and the
#: trainer's purge spans: a label spans ``(entry_index, entry_index + N)``.
VERTICAL_BARRIER_BARS = 8

#: Ordered model feature registry — the single source of truth. The dataset
#: builder emits exactly these columns (numeric); the trainer and inference read
#: them in this order. Continuous features may be ``NaN`` (missing AI/calendar
#: joins); the wrapper imputes them.
FEATURE_COLUMNS: tuple[str, ...] = (
    "atr_percentile_20",
    "atr_percentile_252d",
    "session_code",
    "hour_utc",
    "day_of_week",
    "dist_from_session_extreme_atr",
    "consecutive_higher_lows",
    "consecutive_lower_highs",
    "realized_vol_5",
    "realized_vol_20",
    "dxy_change",
    "dxy_correlation_state",
    "minutes_to_usd_high",
    "agent_direction_technical",
    "agent_direction_macro",
    "agent_direction_forecast",
    "agent_direction_trader",
    "timesfm_direction",
    "timesfm_band_width_percentile",
    "forecast_vs_technical_disagreement",
    "trailing_primary_hit_rate",
    "direction_code",
)

#: Integer codes for the shared ``long``/``short``/``flat``/``missing`` direction
#: vocabulary (:mod:`app.meta.features`). Shared by the builder encoder.
DIRECTION_CODES: dict[str, int] = {"missing": 0, "flat": 1, "short": 2, "long": 3}

#: Integer codes for the session feature (mirrors ``app.risk.session`` order).
SESSION_CODES: dict[str, int] = {"asian": 0, "london": 1, "newyork": 2, "rollover": 3}

#: Primary-direction code: shorts are historically the primary's edge, so they
#: are ``0`` and longs ``1`` (an ordinal the tree splits on; not a magnitude).
PRIMARY_DIRECTION_CODES: dict[str, int] = {"short": 0, "long": 1}

#: Sizing ramp constants (doc 03 §3.4).
HARD_THRESHOLD = 0.55
LINEAR_LOW = 0.45
LINEAR_HIGH = 0.65
SIZE_MODES = ("off", "hard", "linear", "kelly")


def _make_estimator(seed: int = 0) -> Any:
    """Return the small, regularized classifier (LightGBM, else GradientBoosting).

    Imported lazily so this module (and therefore the risk-engine seam that
    imports :func:`size_from_pwin` only when the filter is enabled) stays cheap
    to import and survives an environment without lightgbm.
    """
    try:
        from lightgbm import LGBMClassifier

        return LGBMClassifier(
            n_estimators=200,
            max_depth=3,
            num_leaves=7,
            learning_rate=0.05,
            subsample=0.9,
            colsample_bytree=0.9,
            min_child_samples=20,
            random_state=seed,
            verbosity=-1,
        )
    except Exception:  # noqa: BLE001 - any import/runtime failure degrades to sklearn
        from sklearn.ensemble import GradientBoostingClassifier

        return GradientBoostingClassifier(max_depth=3, n_estimators=200, random_state=seed)


def _as_2d(x: Any) -> np.ndarray:
    """Coerce ``x`` to a 2-D float array (1-D becomes a single row)."""
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    return arr


def _column_medians(arr: np.ndarray) -> np.ndarray:
    """Per-column median with non-finite (all-NaN) columns mapped to ``0.0``."""
    if arr.size == 0:
        return np.zeros(arr.shape[1] if arr.ndim == 2 else 0, dtype=np.float64)
    with np.errstate(invalid="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN slice -> 0.0 below
        medians = np.nanmedian(arr, axis=0)
    return np.where(np.isfinite(medians), medians, 0.0)


def _impute(arr: np.ndarray, medians: np.ndarray) -> np.ndarray:
    """Replace every non-finite value with its column median."""
    if medians.size != arr.shape[1]:
        medians = _column_medians(arr)
    out = np.array(arr, dtype=np.float64, copy=True)
    mask = ~np.isfinite(out)
    if mask.any():
        out[mask] = np.take(medians, np.nonzero(mask)[1])
    return out


class MetaModel:
    """Wrapper around a binary classifier with median imputation (pure, no IO)."""

    def __init__(self, estimator: Any | None = None, medians: np.ndarray | None = None) -> None:
        self._estimator: Any = estimator if estimator is not None else _make_estimator()
        self._medians: np.ndarray | None = None if medians is None else np.asarray(medians)

    def fit(
        self,
        X: Any,  # noqa: N803 - matches the sklearn API
        y: Sequence[int] | np.ndarray,
        sample_weight: Sequence[float] | np.ndarray | None = None,
    ) -> MetaModel:
        """Fit the classifier, learning the imputation medians from ``X``."""
        arr = _as_2d(X)
        self._medians = _column_medians(arr)
        kwargs: dict[str, Any] = {}
        if sample_weight is not None:
            kwargs["sample_weight"] = np.asarray(sample_weight, dtype=np.float64)
        self._estimator.fit(_impute(arr, self._medians), np.asarray(y), **kwargs)
        return self

    def predict_proba(self, X: Any) -> np.ndarray:  # noqa: N803 - sklearn API
        """Return ``P(label=1)`` per row as a 1-D array."""
        arr = _as_2d(X)
        medians = self._medians if self._medians is not None else _column_medians(arr)
        proba = np.asarray(self._estimator.predict_proba(_impute(arr, medians)), dtype=np.float64)
        return proba[:, -1]

    @property
    def feature_importances(self) -> np.ndarray:
        """Raw feature importances aligned to :data:`FEATURE_COLUMNS`."""
        importances = getattr(self._estimator, "feature_importances_", None)
        if importances is None:
            return np.zeros(len(FEATURE_COLUMNS), dtype=np.float64)
        return np.asarray(importances, dtype=np.float64)

    def to_bytes(self) -> bytes:
        """Serialise the fitted model (pure; the caller writes the bytes)."""
        return pickle.dumps({"estimator": self._estimator, "medians": self._medians})

    @classmethod
    def from_bytes(cls, data: bytes) -> MetaModel:
        """Rebuild a model from :meth:`to_bytes` output (pure)."""
        payload = pickle.loads(data)  # noqa: S301 - trusted local artifact
        return cls(payload["estimator"], payload.get("medians"))


@dataclass(frozen=True, slots=True)
class MetaTrainingReport:
    """Outcome of one purged walk-forward meta-model fit."""

    oos_auc: float
    threshold: float
    train_positive_rate: float
    test_positive_rate: float
    n_folds: int
    n_train_total: int
    n_test_total: int


def _best_threshold(y: np.ndarray, proba: np.ndarray) -> float:
    """F1-maximising decision threshold on a *training* block (deterministic).

    Scans a fixed 0.05..0.95 grid (plus 0.5) so the cost is O(n) regardless of
    sample size; ties resolve to the lowest threshold. A single-class block
    returns 0.5 (no usable decision rule).
    """
    if y.size == 0 or len(np.unique(y)) < 2:
        return 0.5
    grid = np.unique(np.concatenate(([0.5], np.linspace(0.05, 0.95, 91))))
    best_threshold = 0.5
    best_f1 = -1.0
    for threshold in grid:
        score = float(f1_score(y, (proba >= threshold).astype(int), zero_division=0))
        if score > best_f1:
            best_f1 = score
            best_threshold = float(threshold)
    return best_threshold


def train_meta_model(
    X: Any,  # noqa: N803 - sklearn-style matrix argument
    y: Sequence[int] | np.ndarray,
    *,
    label_spans: Sequence[tuple[int, int]] | np.ndarray | None = None,
    sample_weight: Sequence[float] | np.ndarray | None = None,
    n_splits: int = 5,
    embargo: float = 0.01,
    seed: int = 0,
) -> MetaTrainingReport:
    """Fit the meta-model with purged walk-forward and a train-only threshold.

    ``label_spans`` are positional ``(start, end)`` original-sample-index spans
    (see :func:`app.backtest.validation.purged_embargoed_splits`); rows whose
    span overlaps a test fold are purged so overlapping futures cannot leak.
    The decision threshold is the median of the per-fold F1-optimum computed on
    each **train** block — never on the test block. The pooled out-of-fold
    probabilities give the reported ``oos_auc``.
    """
    Xa = _as_2d(X)  # noqa: N806 - sklearn-style local name
    ya = np.asarray(y, dtype=int)
    weights = None if sample_weight is None else np.asarray(sample_weight, dtype=np.float64)
    n_samples = ya.shape[0]
    splits = purged_embargoed_splits(
        n_samples, n_splits=n_splits, embargo=embargo, label_spans=label_spans
    )
    oof = np.full(n_samples, np.nan, dtype=np.float64)
    thresholds: list[float] = []
    train_rates: list[float] = []
    test_rates: list[float] = []
    n_train_total = 0
    n_test_total = 0
    for train_idx, test_idx in splits:
        if train_idx.size == 0 or test_idx.size == 0:
            continue
        if len(np.unique(ya[train_idx])) < 2:
            continue
        fold_weight = None if weights is None else weights[train_idx]
        model = MetaModel(_make_estimator(seed)).fit(Xa[train_idx], ya[train_idx], fold_weight)
        thresholds.append(_best_threshold(ya[train_idx], model.predict_proba(Xa[train_idx])))
        oof[test_idx] = model.predict_proba(Xa[test_idx])
        train_rates.append(float(ya[train_idx].mean()))
        test_rates.append(float(ya[test_idx].mean()))
        n_train_total += int(train_idx.size)
        n_test_total += int(test_idx.size)
    mask = np.isfinite(oof)
    if mask.any() and len(np.unique(ya[mask])) > 1:
        oos_auc = float(roc_auc_score(ya[mask], oof[mask]))
    else:
        oos_auc = float("nan")
    return MetaTrainingReport(
        oos_auc=oos_auc,
        threshold=float(np.median(thresholds)) if thresholds else 0.5,
        train_positive_rate=float(np.mean(train_rates)) if train_rates else 0.0,
        test_positive_rate=float(np.mean(test_rates)) if test_rates else 0.0,
        n_folds=len(thresholds),
        n_train_total=n_train_total,
        n_test_total=n_test_total,
    )


class _PurgedCvAdapter:
    """``cv.split`` adapter over :func:`purged_embargoed_splits` for the gate."""

    def __init__(
        self,
        label_spans: Sequence[tuple[int, int]] | np.ndarray | None,
        *,
        n_splits: int,
        embargo: float,
    ) -> None:
        self._label_spans = label_spans
        self._n_splits = n_splits
        self._embargo = embargo

    def split(self, X: Any, y: Any = None) -> list[tuple[np.ndarray, np.ndarray]]:  # noqa: N803
        """Return the purged folds for the row count implied by ``X``/``y``."""
        n_samples = int(np.asarray(X).shape[0])
        if y is not None:
            n_samples = int(np.asarray(y).shape[0])
        return purged_embargoed_splits(
            n_samples,
            n_splits=self._n_splits,
            embargo=self._embargo,
            label_spans=self._label_spans,
        )

    def get_n_splits(self, X: Any = None, y: Any = None, groups: Any = None) -> int:  # noqa: N803
        """Number of purged folds (sklearn splitter compatibility)."""
        _ = (X, y, groups)
        return self._n_splits


def meta_shuffled_label_gate(
    X: Any,  # noqa: N803 - sklearn-style matrix argument
    y: Sequence[int] | np.ndarray,
    *,
    label_spans: Sequence[tuple[int, int]] | np.ndarray | None = None,
    n_permutations: int = 10,
    n_splits: int = 5,
    embargo: float = 0.01,
    seed: int = 0,
) -> dict[str, float]:
    """Permuted-label gate over the *same* purged folds (leakage check).

    Delegates to :func:`app.backtest.validation.shuffled_label_gate` with a
    purged-fold splitter, so ``auc_real`` is the purged OOF AUC and
    ``auc_perm_mean`` the mean over label permutations. A real edge collapses
    to ≈0.5 under permutation; if it does not, the features leak the future.
    """
    y_arr = np.asarray(y)
    cv = _PurgedCvAdapter(label_spans, n_splits=n_splits, embargo=embargo)
    estimator = _make_estimator(seed)
    return shuffled_label_gate(
        estimator, _as_2d(X), y_arr, n_permutations=n_permutations, cv=cv, random_state=seed
    )


def size_from_pwin(p_win: float | None, mode: str = "linear") -> float:
    """Map ``P(win)`` to a size multiplier in ``[0, 1]`` (doc 03 §3.4).

    Modes: ``off`` always 1.0 (no filter); ``hard`` 1.0 iff ``p >= 0.55`` else
    0.0; ``linear`` ``clip((p - 0.45) / 0.20, 0, 1)`` (recommended default);
    ``kelly`` ``clip(2p - 1, 0, 1)``. A missing/non-finite probability yields
    ``0.0`` (fail-closed: no bet is sized from an unknown edge).
    """
    if mode not in SIZE_MODES:
        raise ValueError(f"mode must be one of {SIZE_MODES}, got {mode!r}")
    if mode == "off":
        return 1.0
    if p_win is None or not np.isfinite(p_win):
        return 0.0
    if mode == "hard":
        return 1.0 if p_win >= HARD_THRESHOLD else 0.0
    if mode == "linear":
        return float(np.clip((p_win - LINEAR_LOW) / (LINEAR_HIGH - LINEAR_LOW), 0.0, 1.0))
    return float(np.clip(2.0 * p_win - 1.0, 0.0, 1.0))


def feature_importances_as_dict(model: MetaModel) -> dict[str, float]:
    """Map a fitted model's importances onto :data:`FEATURE_COLUMNS` (pure)."""
    importances = model.feature_importances
    return {name: float(value) for name, value in zip(FEATURE_COLUMNS, importances, strict=False)}


def row_to_features(feature_row: Mapping[str, float]) -> list[float]:
    """Build a model-ready vector from a named feature mapping (pure).

    Missing keys become ``NaN`` so the wrapper's imputation handles them.
    """
    return [float(feature_row.get(name, float("nan"))) for name in FEATURE_COLUMNS]


__all__ = [
    "DIRECTION_CODES",
    "FEATURE_COLUMNS",
    "HARD_THRESHOLD",
    "LINEAR_HIGH",
    "LINEAR_LOW",
    "PRIMARY_DIRECTION_CODES",
    "SESSION_CODES",
    "SIZE_MODES",
    "VERTICAL_BARRIER_BARS",
    "MetaModel",
    "MetaTrainingReport",
    "feature_importances_as_dict",
    "meta_shuffled_label_gate",
    "row_to_features",
    "size_from_pwin",
    "train_meta_model",
]
