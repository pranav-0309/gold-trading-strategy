"""Numeric regression tests for ``app.backtest.validation``.

Pins the behaviours the OOS report and the runner's holdout provenance depend on:
fold/path counts, purging, uniqueness weights, PBO, DSR, the permutation gate and
the report shapes. Pure numeric assertions — no IO, no Mongo.
"""

from __future__ import annotations

import numpy as np
import pytest
from sklearn.linear_model import LogisticRegression

from app.backtest import validation as v

# Positional label spans for a 10-sample timeline. Sample 4's label reaches one
# step forward (span (4, 5)); sample 5 (span (5, 5)) therefore overlaps it and
# must be purged from fold 0 (test = samples [0, 5)) even though index 5 is
# outside the fold's index range — the purge is by LABEL SPAN, not bounding box.
PURGE_SPANS = [
    (0, 0),
    (1, 1),
    (2, 2),
    (3, 3),
    (4, 5),
    (5, 5),
    (6, 6),
    (7, 7),
    (8, 8),
    (9, 9),
]


def test_purged_embargoed_splits_purges_by_label_overlap() -> None:
    splits = v.purged_embargoed_splits(10, n_splits=2, embargo=0.0, label_spans=PURGE_SPANS)
    assert len(splits) == 2
    train0, test0 = splits[0]
    assert test0.tolist() == [0, 1, 2, 3, 4]
    # Sample 5's span (5, 5) overlaps sample 4's forward label (4, 5) -> purged.
    assert 5 not in train0.tolist()
    assert sorted(train0.tolist()) == [6, 7, 8, 9]
    # Fold 1 tests [5, 9]; sample 4's span (4, 5) overlaps it -> purged from train.
    train1, test1 = splits[1]
    assert test1.tolist() == [5, 6, 7, 8, 9]
    assert 4 not in train1.tolist()
    assert train1.tolist() == [0, 1, 2, 3]
    for train, test in splits:
        assert np.intersect1d(train, test).size == 0


def test_purged_embargoed_splits_default_and_embargo() -> None:
    default = v.purged_embargoed_splits(10, n_splits=2, embargo=0.0)
    assert len(default) == 2
    # Degenerate point labels: nothing extra purged beyond the held-out fold.
    assert default[0][0].tolist() == [5, 6, 7, 8, 9]
    assert v.purged_embargoed_splits(1, n_splits=2) == []
    emb = v.purged_embargoed_splits(10, n_splits=5, embargo=0.2)
    for train, test in emb:
        assert np.intersect1d(train, test).size == 0


def test_combinatorial_purged_cv_fold_counts() -> None:
    assert len(v.combinatorial_purged_cv(60, n_groups=6, k_test=2)) == 15
    assert len(v.combinatorial_purged_cv(60, n_groups=6, k_test=3)) == 20
    # Purge never removes samples inside the test groups.
    for train, test in v.combinatorial_purged_cv(60, n_groups=6, k_test=2):
        assert np.intersect1d(train, test).size == 0


def test_cpcv_paths_tile_all_samples() -> None:
    paths = v.cpcv_paths(60, n_groups=6, k_test=2)
    assert len(paths) == 5
    for path in paths:
        assert len(path) == 60
        assert len(np.unique(path)) == 60
        assert np.array_equal(path, np.sort(path))
    assert len(v.cpcv_paths(60, n_groups=6, k_test=3)) == 10
    for path in v.cpcv_paths(60, n_groups=6, k_test=3):
        assert len(path) == 60 and len(np.unique(path)) == 60


def test_uniqueness_weights_ordering_and_clip() -> None:
    w = v.uniqueness_weights([(0, 3), (1, 4), (1, 4)])
    assert w[0] > w[1]
    assert np.isclose(w[1], w[2])
    assert w.max() <= 1.0 + 1e-9
    assert np.all(w > 0.0)
    # Non-overlapping labels are maximally unique -> weight 1.
    assert np.allclose(v.uniqueness_weights([(0, 0), (1, 1), (2, 2)]), 1.0)
    assert v.uniqueness_weights([]).size == 0


def test_pbo_dominating_and_noise() -> None:
    dom = np.tile(np.arange(8, dtype=float)[:, None], (1, 16))
    dom[7] += 100.0
    assert v.pbo_cscv(dom) < 0.15
    noise = [v.pbo_cscv(np.random.RandomState(s).randn(8, 16)) for s in range(5)]
    assert 0.25 < float(np.mean(noise)) < 0.75
    # Degenerate matrices are guarded (shape[1] < 2), not the old != 16.
    assert v.pbo_cscv(np.zeros((3, 1))) == 0.0
    assert v.pbo_cscv(np.zeros((3, 2))) >= 0.0
    assert v.pbo_cscv(np.zeros((1, 16))) == 0.0


def test_pbo_many_columns_does_not_blow_up() -> None:
    # Regression: CSCV must group columns into ``n_splits`` blocks first, not
    # enumerate C(n_columns, n_columns/2). A 30-month matrix (the real sweep
    # grid) made the old code raise MemoryError on C(30,15) ~ 1.5e8 subsets.
    m = np.random.RandomState(0).randn(4, 30)
    assert 0.0 <= v.pbo_cscv(m) <= 1.0
    # A larger column count stays bounded (C(16,8) = 12,870 combinations max).
    assert 0.0 <= v.pbo_cscv(np.random.RandomState(1).randn(3, 60)) <= 1.0


def test_pbo_n_splits_changes_partition() -> None:
    # ``n_splits`` is honoured: different block counts give different groupings.
    m = np.random.RandomState(2).randn(6, 24)
    assert v.pbo_cscv(m, n_splits=4) != v.pbo_cscv(m, n_splits=16)


def test_cscv_partition_avoids_degenerate_two_block() -> None:
    # Regression: the first search returned the largest even divisor of the
    # raw column count, collapsing 22/26/34 months to a C(2,1)=2-combination
    # split. The partition must prefer a non-degenerate block count, trimming a
    # few trailing columns if needed.
    assert v._cscv_partition(30, 16) == (30, 10)
    for n in (22, 26, 34, 38, 46, 58):
        usable, blocks = v._cscv_partition(n, 16)
        assert blocks >= 4 and usable % blocks == 0 and usable <= n
    # Exact old behaviour in the singleton regime (even n <= 16).
    for n in (2, 4, 8, 12, 16):
        assert v._cscv_partition(n, 16) == (n, n)
    # Too-short inputs are refused, not silently 2-blocked.
    assert v._cscv_partition(0, 16) == (0, 0)
    assert v._cscv_partition(1, 16) == (0, 0)


def test_deflated_sharpe_positive_and_degenerate() -> None:
    res = v.deflated_sharpe_ratio(np.linspace(0.01, 0.02, 200), n_trials=1)
    assert res.dsr > 0.9 and res.sharpe > 0.0
    assert np.isfinite(res.dsr) and np.isfinite(res.sharpe)
    for bad in ([], [0.0, 0.0, 0.0], [float("nan"), float("inf")]):
        r = v.deflated_sharpe_ratio(bad, n_trials=1)
        assert r.dsr == 0.0 and r.sharpe == 0.0
        assert np.isfinite(r.dsr) and np.isfinite(r.sharpe)
    # Deterministic: identical inputs give identical output.
    a = v.deflated_sharpe_ratio(np.linspace(0.01, 0.02, 200), n_trials=10)
    b = v.deflated_sharpe_ratio(np.linspace(0.01, 0.02, 200), n_trials=10)
    assert a == b


def test_shuffled_label_gate_noise_is_chance() -> None:
    rng = np.random.RandomState(0)
    x = rng.randn(120, 4)
    y = (rng.rand(120) < 0.5).astype(int)
    gate = v.shuffled_label_gate(LogisticRegression(max_iter=200), x, y, n_permutations=10)
    assert abs(gate["auc_perm_mean"] - 0.5) < 0.1
    assert abs(gate["auc_real"] - 0.5) < 0.1
    empty = v.shuffled_label_gate(LogisticRegression(), x, [], n_permutations=5)
    assert empty == {"auc_perm_mean": 0.0, "auc_real": 0.0}


def test_oos_distribution_and_window_table() -> None:
    report = v.oos_distribution([[1.0, 1.1, 1.2], [1.0, 0.9, 1.05], [1.0, 1.0, 1.0]])
    assert set(report) == {
        "n_paths",
        "terminal_min",
        "terminal_median",
        "terminal_max",
        "p5",
        "p25",
        "p50",
        "p75",
        "p95",
        "max_drawdowns",
    }
    assert report["n_paths"] == 3
    assert len(report["max_drawdowns"]) == 3  # type: ignore[arg-type]
    assert report["terminal_max"] == pytest.approx(1.2)
    assert v.oos_distribution(np.empty((0, 1)))["n_paths"] == 0
    assert v.per_window_table([]) == []
    rows = v.per_window_table([{"window": "w1", "net_pnl": [1.0, -2.0, 3.0]}])
    assert set(rows[0]) == {
        "window",
        "runs",
        "mean_net_pnl",
        "positive_runs",
        "positive_share",
    }
    assert rows[0]["runs"] == 3 and rows[0]["positive_runs"] == 2
    assert rows[0]["mean_net_pnl"] == pytest.approx(2.0 / 3.0, abs=1e-9)


def test_corpus_report_excludes_duplicate_config_runs() -> None:
    """Roadmap §0.3: the corpus report must not count duplicate re-runs."""
    from app.backtest.runner import deduplicated_corpus

    runs = [
        {"provenance": {"config_hash": "h"}},
        {"provenance": {"config_hash": "h", "duplicate_of": "first"}},
        {"provenance": {"config_hash": "g"}},
    ]
    assert deduplicated_corpus(runs) == {"total": 3, "unique": 2, "duplicates": 1}
    assert deduplicated_corpus([]) == {"total": 0, "unique": 0, "duplicates": 0}
