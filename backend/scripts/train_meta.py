"""Phase 4.3: train + validate the meta-model from the built dataset (roadmap 4.3).

Loads ``backend/data/meta/meta_dataset.csv`` (see
``scripts/build_meta_dataset.py``), trains the :class:`app.meta.model.MetaModel`
with purged walk-forward, prints OOS AUC / chosen threshold / shuffled-label AUC
/ feature importances, and writes the artifact
``backend/data/meta/meta_model.pkl`` (read lazily by ``app.meta.service``).

Run from ``backend/``::

    uv run python scripts/train_meta.py

The primary label is ``label_k1`` (the 1R barrier); ``label_k2`` is retained as
an alternative and can be selected with ``--label``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.meta.model import (  # noqa: E402
    FEATURE_COLUMNS,
    MetaModel,
    feature_importances_as_dict,
    meta_shuffled_label_gate,
    train_meta_model,
)

DEFAULT_DATASET = BACKEND_DIR / "data" / "meta" / "meta_dataset.csv"
DEFAULT_MODEL = BACKEND_DIR / "data" / "meta" / "meta_model.pkl"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET))
    parser.add_argument("--out", default=str(DEFAULT_MODEL))
    parser.add_argument("--label", choices=("label_k1", "label_k2"), default="label_k1")
    parser.add_argument("--n-splits", type=int, default=5)
    parser.add_argument("--embargo", type=float, default=0.01)
    parser.add_argument("--permutations", type=int, default=10)
    return parser.parse_args()


def main() -> int:
    import pandas as pd

    args = _parse_args()
    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        print(
            f"No dataset at {dataset_path}; run scripts/build_meta_dataset.py first."
        )
        return 1
    frame = pd.read_csv(dataset_path, na_values=["nan", "NaN", ""])
    if frame.empty:
        print(f"Dataset {dataset_path} is empty.")
        return 1
    missing = [name for name in FEATURE_COLUMNS if name not in frame.columns]
    if missing:
        print(f"Dataset is missing feature columns: {missing}")
        return 1
    x = frame[list(FEATURE_COLUMNS)].to_numpy(dtype=float)
    y = frame[args.label].to_numpy(dtype=int)
    weights = frame["weight"].to_numpy(dtype=float) if "weight" in frame.columns else None
    spans = frame[["entry_index"]].to_numpy(dtype=np.int64)
    spans = np.column_stack([spans[:, 0], spans[:, 0] + 8])

    report = train_meta_model(
        x,
        y,
        label_spans=spans,
        sample_weight=weights,
        n_splits=args.n_splits,
        embargo=args.embargo,
    )
    gate = meta_shuffled_label_gate(
        x,
        y,
        label_spans=spans,
        n_permutations=args.permutations,
        n_splits=args.n_splits,
        embargo=args.embargo,
    )
    final = MetaModel().fit(x, y, weights)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(final.to_bytes())

    print(f"Dataset: {dataset_path} ({len(frame)} rows, label={args.label})")
    print(
        f"OOS AUC (purged walk-forward): {report.oos_auc:.4f} "
        f"| folds={report.n_folds} train={report.n_train_total} test={report.n_test_total}"
    )
    print(
        f"Threshold (train-only): {report.threshold:.3f} | "
        f"train pos rate={report.train_positive_rate:.3f} "
        f"test pos rate={report.test_positive_rate:.3f}"
    )
    print(
        f"Shuffled-label gate: real AUC={gate['auc_real']:.4f} "
        f"permuted mean AUC={gate['auc_perm_mean']:.4f} (want ~0.5)"
    )
    imports = feature_importances_as_dict(final)
    top = sorted(imports.items(), key=lambda item: item[1], reverse=True)
    print("Top feature importances:")
    for name, value in top[:10]:
        print(f"  {name:<34} {value:.4f}")
    print(f"Saved model artifact: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
