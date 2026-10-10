"""Backtest validation utilities: purged CV, CPCV, uniqueness weights, PBO, DSR, permutation gates.

Pure module — stdlib + numpy + pandas + scipy.stats + sklearn only. No IO, no broker deps.

All purging/embargoing is performed in ORIGINAL sample-index space; ``label_spans`` is
positional (sample i carries span ``(t0, t1)``), never re-sorted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats
from sklearn.base import clone
from sklearn.metrics import roc_auc_score

M15_BARS_PER_YEAR = 24192

__all__ = [
    "DeflatedSharpeResult",
    "M15_BARS_PER_YEAR",
    "combinatorial_purged_cv",
    "cpcv_paths",
    "deflated_sharpe_ratio",
    "oos_distribution",
    "pbo_cscv",
    "per_window_table",
    "purged_embargoed_splits",
    "shuffled_label_gate",
    "uniqueness_weights",
]


def _spans_matrix(
    label_spans: Sequence[tuple[int, int]] | np.ndarray | pd.DataFrame | None, n_samples: int
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(starts, ends)`` in ORIGINAL sample-index order.

    When ``label_spans`` is None each sample is a degenerate point label ``(i, i)`` so a
    sample overlaps the test fold exactly when it is in it. No sorting is applied: every
    downstream purge compares the returned arrays against original index ranges.
    """
    if label_spans is None:
        idx = np.arange(n_samples, dtype=np.int64)
        return idx, idx.copy()
    if isinstance(label_spans, pd.DataFrame):
        arr = label_spans[["t0", "t1"]].to_numpy(dtype=np.int64)
    else:
        arr = np.asarray(label_spans, dtype=np.int64)
        if arr.ndim == 1:
            arr = np.stack([arr, arr], axis=1) if arr.size == n_samples else arr.reshape(-1, 2)
    if arr.size == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    starts = np.asarray(arr[:, 0], dtype=np.int64)
    ends = np.asarray(arr[:, 1], dtype=np.int64)
    return starts, ends


def _group_bounds(n_samples: int, n_groups: int) -> list[tuple[int, int]]:
    edges = np.linspace(0.0, float(n_samples), n_groups + 1)
    return [
        (int(round(edges[g])), min(int(round(edges[g + 1])), n_samples)) for g in range(n_groups)
    ]


def _span_overlap_mask(
    starts: np.ndarray, ends: np.ndarray, test_idx: np.ndarray, n_samples: int
) -> np.ndarray:
    """Sample ``i`` overlaps the TEST set iff its span intersects ANY test label.

    This is the exact López de Prado purge rule. A bounding-range comparison
    against ``min/max`` of the test indices is NOT equivalent: a train sample
    outside the test fold's bounding box but overlapping a *long* test label
    (span reaching past the box) would leak, and a combo whose box spans the
    whole timeline would purge every train sample (empty-train fold).
    """
    mask = np.zeros(n_samples, dtype=bool)
    if test_idx.size == 0 or starts.size == 0:
        return mask
    t_starts = starts[test_idx]
    t_ends = ends[test_idx]
    lo = starts[:, None] <= t_ends[None, :]
    hi = ends[:, None] >= t_starts[None, :]
    overlap: np.ndarray = (lo & hi).any(axis=1)
    return overlap


def purged_embargoed_splits(
    n_samples: int,
    *,
    n_splits: int = 6,
    embargo: float = 0.01,
    label_spans: Sequence[tuple[int, int]] | np.ndarray | pd.DataFrame | None = None,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Purged + embargoed K-fold over a timeline.

    Train samples whose label span overlaps the test fold are purged in ORIGINAL
    sample-index space, plus ``round(embargo * n_samples)`` bars immediately after the
    test fold. Returns ``[(train_idx, test_idx), ...]``.
    """
    if n_samples <= 1 or n_splits < 2:
        return []
    starts, ends = _spans_matrix(label_spans, n_samples)
    emb_bars = int(round(embargo * n_samples))
    edges = np.linspace(0.0, float(n_samples), n_splits + 1)
    out: list[tuple[np.ndarray, np.ndarray]] = []
    for i in range(n_splits):
        lo, hi = int(round(edges[i])), min(int(round(edges[i + 1])), n_samples)
        if hi <= lo:
            continue
        test = np.arange(lo, hi, dtype=np.int64)
        train_mask = np.ones(n_samples, dtype=bool)
        train_mask[lo:hi] = False
        train_mask &= ~_span_overlap_mask(starts, ends, test, n_samples)
        emb_hi = min(hi + emb_bars, n_samples)
        if emb_hi > hi:
            train_mask[hi:emb_hi] = False
        out.append((np.flatnonzero(train_mask), test))
    return out


def combinatorial_purged_cv(
    n_samples: int,
    *,
    n_groups: int = 6,
    k_test: int = 2,
    embargo: float = 0.01,
    label_spans: Sequence[tuple[int, int]] | np.ndarray | pd.DataFrame | None = None,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """CPCV: one fold per size-``k_test`` combination of contiguous groups.

    Returns exactly ``C(n_groups, k_test)`` folds. Only samples OUTSIDE the test groups
    are candidates for purging (embargo bars follow each test group).
    """
    if n_samples <= 1 or n_groups < 2 or k_test < 1 or k_test >= n_groups:
        return []
    starts, ends = _spans_matrix(label_spans, n_samples)
    emb_bars = int(round(embargo * n_samples))
    groups = _group_bounds(n_samples, n_groups)
    out: list[tuple[np.ndarray, np.ndarray]] = []
    for combo in combinations(range(n_groups), k_test):
        train_mask = np.ones(n_samples, dtype=bool)
        test_parts: list[np.ndarray] = []
        for g in combo:
            g_lo, g_hi = groups[g]
            if g_hi <= g_lo:
                continue
            test_parts.append(np.arange(g_lo, g_hi, dtype=np.int64))
            train_mask[g_lo:g_hi] = False
            emb_hi = min(g_hi + emb_bars, n_samples)
            if emb_hi > g_hi:
                train_mask[g_hi:emb_hi] = False
        if not test_parts:
            continue
        test = np.concatenate(test_parts)
        # Purge train samples whose label span overlaps any TEST label; this can
        # only ever clear rows OUTSIDE the test groups (those are already False,
        # and any test-group row that self-overlaps stays excluded).
        train_mask &= ~_span_overlap_mask(starts, ends, test, n_samples)
        out.append((np.flatnonzero(train_mask), test))
    return out


def _path_classes(n_groups: int, k_test: int) -> list[list[tuple[int, ...]]] | None:
    """Partition all size-``k_test`` group-subsets into parallel classes (standard CPCV).

    A class is a set of pairwise-disjoint test-sets that together cover every group; a
    path is the union of a class's test groups. There are ``C(n_groups-1, k_test-1)``
    classes. Exact constructions are used for ``k_test == 2`` (round-robin
    1-factorization) and ``k_test == n_groups // 2`` (complement pairing); other
    combinations, which are not needed here, return None.
    """
    k = k_test
    if k == 1:
        return [[(g,) for g in range(n_groups)]]
    if k == 2 and n_groups % 2 == 0:
        rot = list(range(n_groups - 1))
        fixed = n_groups - 1
        classes: list[list[tuple[int, ...]]] = []
        for _ in range(n_groups - 1):
            cls = [tuple(sorted((fixed, rot[0])))]
            for j in range(1, n_groups // 2):
                cls.append(tuple(sorted((rot[j], rot[-j]))))
            classes.append(cls)
            rot = rot[1:] + rot[:1]
        return classes
    if 2 * k == n_groups:
        seen: set[frozenset[int]] = set()
        classes2: list[list[tuple[int, ...]]] = []
        for c in combinations(range(n_groups), k):
            fc = frozenset(c)
            if fc in seen:
                continue
            comp = frozenset(range(n_groups)) - fc
            seen.add(fc)
            seen.add(comp)
            classes2.append([tuple(sorted(c)), tuple(sorted(comp))])
        return classes2
    return None


def cpcv_paths(
    n_samples: int,
    n_groups: int = 6,
    k_test: int = 2,
    embargo: float = 0.01,
    label_spans: Sequence[tuple[int, int]] | np.ndarray | pd.DataFrame | None = None,
) -> list[np.ndarray]:
    """Standard CPCV paths: ``C(n_groups-1, k_test-1)`` FULL time-ordered OOS arrays.

    Each path covers all ``n_samples`` exactly once (the ``k_test``-group test-sets of a
    parallel class tile the full group set); every sample appears in every path.
    """
    if n_samples <= 1 or n_groups < 2 or k_test < 1 or k_test >= n_groups:
        return []
    groups = _group_bounds(n_samples, n_groups)
    classes = _path_classes(n_groups, k_test)
    if classes is None:
        return []
    out: list[np.ndarray] = []
    for cls in classes:
        parts = [
            np.arange(groups[g][0], groups[g][1], dtype=np.int64)
            for members in cls
            for g in members
            if groups[g][1] > groups[g][0]
        ]
        arr = np.sort(np.concatenate(parts)) if parts else np.empty(0, dtype=np.int64)
        out.append(arr)
    return out


def uniqueness_weights(
    label_spans: Sequence[tuple[int, int]] | np.ndarray | pd.DataFrame,
) -> np.ndarray:
    """López de Prado average-uniqueness weights.

    For each label, ``raw_i = mean(1 / concurrency(t))`` over the label's span (span
    endpoints inclusive). Weights are scaled to mean 1 and then clipped to ``(0, 1]``;
    the final clip can leave the mean slightly below 1 when any weight exceeds 1.
    """
    if isinstance(label_spans, pd.DataFrame):
        if "t1" in label_spans.columns:
            arr = label_spans[["t0", "t1"]].to_numpy(dtype=np.float64)
        else:
            return np.empty(0, dtype=np.float64)
    else:
        if len(label_spans) == 0:
            return np.empty(0, dtype=np.float64)
        arr = np.asarray(label_spans, dtype=np.float64)
        if arr.ndim == 1:
            arr = np.stack([arr, arr], axis=1)
    if arr.ndim != 2 or arr.shape[0] == 0:
        return np.empty(0, dtype=np.float64)
    n = arr.shape[0]
    starts = arr[:, 0].astype(np.int64)
    ends = np.maximum(arr[:, 0], arr[:, 1]).astype(np.int64)
    horizon = int(ends.max()) + 2 if ends.size else 1
    deltas = np.zeros(horizon, dtype=np.float64)
    for a, b in zip(starts.tolist(), ends.tolist(), strict=True):
        deltas[a] += 1.0
        if b + 1 < horizon:
            deltas[b + 1] -= 1.0
    conc = np.cumsum(deltas)
    raw = np.zeros(n, dtype=np.float64)
    for i in range(n):
        seg = conc[int(starts[i]) : int(ends[i]) + 1]
        pos = seg[seg > 0]
        raw[i] = float(np.mean(1.0 / pos)) if pos.size else 0.0
    mean = float(raw.mean())
    if not np.isfinite(mean) or mean <= 0:
        return np.full(n, 1.0 / n, dtype=np.float64)
    w: np.ndarray = raw / mean
    out: np.ndarray = np.clip(np.nan_to_num(w, nan=1.0), 1e-12, 1.0)
    return out


@dataclass(frozen=True, slots=True)
class DeflatedSharpeResult:
    """DSR outcome: annualised Sharpe, deflated probability, trials used and SR null mean."""

    sharpe: float
    dsr: float
    n_trials: int
    sr0: float


def deflated_sharpe_ratio(
    returns: Sequence[float] | np.ndarray | pd.Series,
    *,
    n_trials: int,
    all_trial_sharpes: Sequence[float] | np.ndarray | None = None,
    periods_per_year: int = M15_BARS_PER_YEAR,
) -> DeflatedSharpeResult:
    """Deflated Sharpe Ratio (Bailey & López de Prado) as a probability in [0, 1]."""
    r = np.asarray(returns, dtype=np.float64)
    r = r[np.isfinite(r)]
    if r.size < 2 or n_trials < 1:
        return DeflatedSharpeResult(0.0, 0.0, max(int(n_trials), 0), 0.0)
    std = float(np.std(r, ddof=1))
    if not np.isfinite(std) or std <= 0:
        return DeflatedSharpeResult(0.0, 0.0, int(n_trials), 0.0)
    mean = float(np.mean(r))
    sr_annual = float(mean / std * np.sqrt(periods_per_year))
    sr = mean / std
    n_obs = int(r.size)
    skew = float(stats.skew(r)) if n_obs >= 3 else 0.0
    kurt = float(stats.kurtosis(r, fisher=True)) if n_obs >= 4 else 0.0
    skew = skew if np.isfinite(skew) else 0.0
    kurt = kurt if np.isfinite(kurt) else 0.0
    trials = int(n_trials)
    if all_trial_sharpes is not None:
        trial_arr = np.asarray(all_trial_sharpes, dtype=np.float64)
        trial_arr = trial_arr[np.isfinite(trial_arr)]
        if trial_arr.size >= 2:
            trials = max(trials, int(trial_arr.size))
    with np.errstate(divide="ignore", invalid="ignore"):
        # Sharpe-estimator variance (Lo / Mertens). With scipy's EXCESS kurtosis
        # (normal -> 0) the non-normality term is 1 - skew*SR + (kurt+2)/4*SR^2
        # (which is 1 + 0.5*SR^2 under normality). Var(SR) = term/(n-1).
        variance_term = max(1.0 - skew * sr + (kurt + 2.0) / 4.0 * sr * sr, 1e-12)
        # Expected maximum Sharpe under the null over ``trials`` independent
        # strategies (Bailey & Lopez de Prado).
        sr0 = float(
            stats.norm.ppf(1.0 - 1.0 / max(trials, 2)) * np.sqrt(variance_term / max(n_obs - 1, 1))
        )
        z = float((sr - sr0) * np.sqrt(max(n_obs - 1, 1)) / np.sqrt(variance_term))
    dsr = float(stats.norm.cdf(z)) if np.isfinite(z) else 0.5
    return DeflatedSharpeResult(sr_annual, min(max(dsr, 0.0), 1.0), int(n_trials), float(sr0))


def _cscv_partition(n_paths: int, n_splits: int) -> tuple[int, int]:
    """Pick an equal, even CSCV partition ``(usable_columns, n_blocks)``.

    Bailey & Lopez de Prado CSCV divides the column sub-periods into ``S``
    disjoint blocks of EQUAL length, so ``usable % S == 0`` is required (uneven
    blocks would weight some calendar spans more heavily). ``n_splits`` is
    capped at 16 to bound the ``C(S, S/2)`` enumeration (16 -> 12,870 combos;
    the old code enumerated half the raw columns and blew up at ~30 columns).

    Minimise the number of trailing columns dropped, and within that prefer the
    LARGEST block count. A degenerate 2-block split is rejected whenever a
    non-degenerate one is reachable by trimming (e.g. 22 columns -> 20, 10
    blocks rather than 22, 2). If nothing non-degenerate fits, ``(0, 0)``.
    """
    cap = min(max(int(n_splits), 2), 16)
    cap -= cap % 2
    if n_paths < 2 or cap < 2:
        return 0, 0
    # Reject the C(2,1)=2-combination collapse unless the data is too short to
    # do better (n_paths < 4). A 2-block split makes PBO near-meaningless.
    min_s = 2 if n_paths < 4 else 4
    for trim in range(cap):
        usable = n_paths - trim
        start = min(cap, usable)
        if start % 2:
            start -= 1
        for s in range(start, 1, -2):
            if usable % s == 0:
                if s >= min_s:
                    return usable, s
                break  # largest divisor here is already < min_s; try more trim
    return 0, 0


def pbo_cscv(
    performance_matrix: Sequence[Sequence[float]] | np.ndarray | pd.DataFrame,
    n_splits: int = 16,
) -> float:
    """Probability of Backtest Overfitting via CSCV.

    ``performance_matrix`` is (n_configs x n_paths); rows are strategy configs, columns
    are CPCV OOS paths (in time order). Returns PBO in [0, 1]; degenerate input -> 0.0.

    ``n_splits`` is the requested number of equal, contiguous time blocks; it is
    capped at 16 and coarsened to the largest even divisor of the usable column
    count (see :func:`_cscv_partition`), so the enumeration stays bounded.
    """
    m = (
        performance_matrix.to_numpy(dtype=np.float64)
        if isinstance(performance_matrix, pd.DataFrame)
        else np.asarray(performance_matrix, dtype=np.float64)
    ).copy()
    if m.ndim != 2 or m.shape[0] < 2 or m.shape[1] < 2:
        return 0.0
    m = np.nan_to_num(m, nan=0.0, posinf=0.0, neginf=0.0)
    n_configs, n_paths = m.shape
    if n_paths < 2:
        return 0.0
    # Enumerate combinations of half the GROUPS, not half the raw columns: the
    # latter is combinatorial in the column count (32 months -> C(32,16) ~ 6e8
    # -> MemoryError). Equal contiguous blocks are the canonical CSCV layout.
    usable, splits = _cscv_partition(n_paths, n_splits)
    if splits < 2:
        return 0.0
    m = m[:, :usable]
    block = usable // splits
    groups = [np.arange(i * block, (i + 1) * block) for i in range(splits)]
    half = splits // 2
    logits: list[float] = []
    for combo in combinations(range(splits), half):
        test_cols = np.concatenate([groups[g] for g in combo])
        train_cols = np.concatenate([groups[g] for g in range(splits) if g not in combo])
        train_perf = np.mean(m[:, train_cols], axis=1)
        test_perf = np.mean(m[:, test_cols], axis=1)
        best = int(np.argmax(train_perf))
        t = float(test_perf[best])
        r = float(np.mean(test_perf <= t)) if np.isfinite(t) else 0.5
        r = min(max(r, 1.0 / (n_configs + 1.0)), n_configs / (n_configs + 1.0))
        logits.append(float(np.log(r / (1.0 - r))))
    if not logits:
        return 0.0
    exceed = float(np.mean(np.asarray(logits) <= 0.0))
    return float(min(max(exceed, 0.0), 1.0))


def shuffled_label_gate(
    estimator: Any,
    X: Any,  # noqa: N803
    y: Sequence[int] | np.ndarray | pd.Series,
    *,
    n_permutations: int = 10,
    cv: Any = None,
    random_state: int = 0,
) -> dict[str, float]:
    """Real vs permutation AUC gate ``{'auc_perm_mean', 'auc_real'}`` via manual OOF scoring."""
    y_arr = np.asarray(y)
    if len(y_arr) == 0 or n_permutations < 1:
        return {"auc_perm_mean": 0.0, "auc_real": 0.0}
    rng = np.random.RandomState(random_state)
    n = len(y_arr)
    indices = np.arange(n)
    folds: list[tuple[np.ndarray, np.ndarray]] = []
    if cv is not None:
        for train_idx, test_idx in cv.split(np.zeros((n, 0)), y_arr):
            folds.append((np.asarray(train_idx), np.asarray(test_idx)))
    else:
        perm = rng.permutation(n)
        for part in np.array_split(perm, 5):
            if part.size == 0:
                continue
            test_idx = part
            train_idx = indices[~np.isin(indices, test_idx)]
            if train_idx.size:
                folds.append((train_idx, test_idx))
    if not folds:
        return {"auc_perm_mean": 0.0, "auc_real": 0.0}

    def _oof(labels: np.ndarray) -> np.ndarray:
        oof = np.full(n, np.nan)
        for train_idx, test_idx in folds:
            if len(np.unique(labels[train_idx])) < 2:
                continue
            try:
                est = clone(estimator) if hasattr(estimator, "get_params") else estimator
                est.fit(X[train_idx], labels[train_idx])
                oof[test_idx] = np.asarray(est.predict_proba(X[test_idx])[:, -1], dtype=np.float64)
            except Exception:
                continue
        return oof

    def _auc(labels: np.ndarray, scores: np.ndarray) -> float:
        ok = np.isfinite(scores)
        if not ok.any() or len(np.unique(labels[ok])) < 2:
            return float("nan")
        try:
            return float(roc_auc_score(labels[ok], scores[ok]))
        except Exception:
            return float("nan")

    real = _auc(y_arr, _oof(y_arr))
    if not np.isfinite(real):
        return {"auc_perm_mean": 0.0, "auc_real": 0.0}
    perm_aucs: list[float] = []
    for _ in range(n_permutations):
        y_perm = rng.permutation(y_arr)
        a = _auc(y_perm, _oof(y_perm))
        if np.isfinite(a):
            perm_aucs.append(a)
    auc_perm = float(np.mean(perm_aucs)) if perm_aucs else 0.0
    return {
        "auc_perm_mean": float(min(max(auc_perm, 0.0), 1.0)),
        "auc_real": float(min(max(real, 0.0), 1.0)),
    }


def oos_distribution(
    equity_paths: Sequence[Sequence[float]] | np.ndarray | pd.DataFrame,
) -> dict[str, object]:
    """Summary of OOS equity paths: terminal stats, max drawdown per path, percentiles."""
    if isinstance(equity_paths, pd.DataFrame):
        arr = equity_paths.to_numpy(dtype=np.float64)
    else:
        arr = np.asarray(equity_paths, dtype=np.float64)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
    if arr.ndim != 2 or arr.shape[0] == 0 or arr.shape[1] == 0:
        return {
            "n_paths": 0,
            "terminal_min": 0.0,
            "terminal_median": 0.0,
            "terminal_max": 0.0,
            "p5": 0.0,
            "p25": 0.0,
            "p50": 0.0,
            "p75": 0.0,
            "p95": 0.0,
            "max_drawdowns": [],
        }
    arr = np.nan_to_num(arr, nan=1.0)
    terminals = arr[:, -1].astype(np.float64)
    peaks = np.maximum.accumulate(arr, axis=1)
    rel = np.divide(arr, np.where(peaks != 0, peaks, 1.0))
    per_path_dd = np.clip(1.0 - rel, 0.0, 1.0).max(axis=1)
    qs = np.percentile(terminals, [5, 25, 50, 75, 95])
    return {
        "n_paths": int(arr.shape[0]),
        "terminal_min": float(terminals.min()),
        "terminal_median": float(np.median(terminals)),
        "terminal_max": float(terminals.max()),
        "p5": float(qs[0]),
        "p25": float(qs[1]),
        "p50": float(qs[2]),
        "p75": float(qs[3]),
        "p95": float(qs[4]),
        "max_drawdowns": [float(v) for v in per_path_dd],
    }


def per_window_table(windows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Normalize raw window rows to
    {window, runs, mean_net_pnl, positive_runs, positive_share}.
    """
    out: list[dict[str, Any]] = []
    for row in windows:
        try:
            m = dict(row)
        except Exception:
            continue
        pnl_vals = m.get("net_pnl")
        pnls: Any
        if isinstance(pnl_vals, Sequence) and not isinstance(pnl_vals, (str, bytes)):
            pnls = list(pnl_vals)
        elif pnl_vals is None:
            pnls = []
        else:
            pnls = [pnl_vals]
        clean = [float(v) for v in pnls if np.isfinite(np.asarray(v, dtype=np.float64))]
        runs = int(m.get("runs", len(clean)))
        mean_pnl = float(np.mean(clean)) if clean else 0.0
        positive = int(m.get("positive_runs", sum(1 for v in clean if v > 0)))
        share = float(positive / runs) if runs > 0 else 0.0
        out.append(
            {
                "window": m.get("window"),
                "runs": runs,
                "mean_net_pnl": mean_pnl,
                "positive_runs": positive,
                "positive_share": float(round(share, 6)),
            }
        )
    return out
