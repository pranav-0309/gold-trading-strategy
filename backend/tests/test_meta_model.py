"""Phase 4 meta-model tests: size ramps, purged training, train-only threshold,
and the shuffled-label gate. Pure numeric assertions — no IO, no Mongo.
"""

from __future__ import annotations

import numpy as np
import pytest

import app.meta.model as m
from app.backtest import validation as v


def _separable(n: int = 400, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """A synthetic dataset with a real (non-permutable) edge on feature 0."""
    rng = np.random.RandomState(seed)
    x = rng.randn(n, len(m.FEATURE_COLUMNS))
    probability = 1.0 / (1.0 + np.exp(-2.0 * x[:, 0]))
    y = (rng.rand(n) < probability).astype(int)
    return x, y


# --- size ramps (doc 03 §3.4) ------------------------------------------------


def test_size_from_pwin_exact_ramps() -> None:
    assert m.size_from_pwin(0.0, "off") == 1.0
    assert m.size_from_pwin(0.4, "off") == 1.0
    # hard: 1.0 iff p >= 0.55 (boundary inclusive).
    assert m.size_from_pwin(0.55, "hard") == 1.0
    assert m.size_from_pwin(0.549, "hard") == 0.0
    # linear: clip((p - 0.45) / 0.20, 0, 1).
    assert m.size_from_pwin(0.45, "linear") == 0.0
    assert m.size_from_pwin(0.65, "linear") == 1.0
    assert m.size_from_pwin(0.55, "linear") == pytest.approx(0.5)
    assert m.size_from_pwin(0.35, "linear") == 0.0
    assert m.size_from_pwin(0.95, "linear") == 1.0
    # kelly: clip(2p - 1, 0, 1).
    assert m.size_from_pwin(0.5, "kelly") == 0.0
    assert m.size_from_pwin(0.75, "kelly") == pytest.approx(0.5)
    assert m.size_from_pwin(0.9, "kelly") == pytest.approx(0.8)
    assert m.size_from_pwin(0.2, "kelly") == 0.0


def test_size_from_pwin_missing_is_fail_closed() -> None:
    assert m.size_from_pwin(None, "linear") == 0.0
    assert m.size_from_pwin(float("nan"), "kelly") == 0.0
    assert m.size_from_pwin(None, "off") == 1.0  # off passes through regardless
    with pytest.raises(ValueError):
        m.size_from_pwin(0.6, "bogus")


# --- training + gate --------------------------------------------------------


def test_train_meta_model_auc_beats_chance_and_gate_collapses() -> None:
    x, y = _separable()
    spans = np.column_stack([np.arange(len(y)), np.arange(len(y)) + m.VERTICAL_BARRIER_BARS])
    report = m.train_meta_model(x, y, label_spans=spans, n_splits=5)
    assert report.oos_auc > 0.5
    assert 0.0 <= report.threshold <= 1.0
    assert 0.0 <= report.train_positive_rate <= 1.0

    gate = m.meta_shuffled_label_gate(x, y, label_spans=spans, n_permutations=10, n_splits=5)
    assert gate["auc_real"] > 0.5
    assert abs(gate["auc_perm_mean"] - 0.5) < 0.1


def test_threshold_is_chosen_on_train_not_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """The threshold must never be read off a test block.

    ``_best_threshold`` is spied: every label vector it sees must match a
    *training* fold's ``(size, positive count)``; it must never match a test
    fold's. Folds are reconstructed with the same deterministic splitter.
    """
    x, y = _separable(seed=1)
    spans = np.column_stack([np.arange(len(y)), np.arange(len(y)) + m.VERTICAL_BARRIER_BARS])
    folds = v.purged_embargoed_splits(len(y), n_splits=5, embargo=0.01, label_spans=spans)
    train_pairs = {(len(tr), int(y[tr].sum())) for tr, _te in folds if tr.size}
    test_pairs = {(len(te), int(y[te].sum())) for _tr, te in folds if te.size}

    captured: list[tuple[int, int]] = []
    real = m._best_threshold

    def spy(labels: np.ndarray, proba: np.ndarray) -> float:
        captured.append((int(len(labels)), int(np.asarray(labels).sum())))
        return real(labels, proba)

    monkeypatch.setattr(m, "_best_threshold", spy)
    m.train_meta_model(x, y, label_spans=spans, n_splits=5, embargo=0.01)
    assert captured, "threshold was never tuned"
    for pair in captured:
        assert pair in train_pairs
        assert pair not in test_pairs


def test_purged_splits_used_with_no_index_leakage() -> None:
    """The adapter exposes purged folds: disjoint train/test, spans respected."""
    n = 40
    spans = [(i, i + m.VERTICAL_BARRIER_BARS) for i in range(n)]
    adapter = m._PurgedCvAdapter(spans, n_splits=4, embargo=0.0)
    x = np.zeros((n, 3))
    for train_idx, test_idx in adapter.split(x):
        assert np.intersect1d(train_idx, test_idx).size == 0
        for ti in train_idx:
            # A train row whose label span overlaps the test block must be purged.
            lo, hi = spans[int(ti)]
            overlap = [
                t
                for t in test_idx
                if lo <= spans[int(t)][1] and hi >= spans[int(t)][0]
            ]
            assert not overlap
