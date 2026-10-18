"""Analyze the detector-only ``setup_decisions`` audit/ML feed.

Prints rolling 50-trade expectancy, win rate and profit factor, plus buckets
by session / regime / reason. Read-only; run from ``backend/``::

    uv run python scripts/analyze_decisions.py
    uv run python scripts/analyze_decisions.py --limit 10000
"""

# ruff: noqa: E402 - app imports follow the sys.path bootstrap
import argparse
import asyncio
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.client import close_db, connect_db, get_database
from app.db.repositories import DecisionRepository
from app.settings import get_settings

ROLLING = 50


def _stats(rows: list[dict[str, Any]]) -> tuple[int, float, float, float]:
    """Return ``(n, win_rate, expectancy_r, profit_factor)`` for closed rows."""
    r_values = [float(row["rMultiple"]) for row in rows if row.get("rMultiple") is not None]
    if not r_values:
        return (0, 0.0, 0.0, 0.0)
    wins = [value for value in r_values if value > 0]
    losses = [value for value in r_values if value < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = gross_win / gross_loss if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)
    return (
        len(r_values),
        len(wins) / len(r_values),
        statistics.fmean(r_values),
        pf,
    )


def _bucket(rows: list[dict[str, Any]], key: str) -> dict[str, list[dict[str, Any]]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        buckets[str(row.get(key) or "unknown")].append(row)
    return buckets


def _print_table(title: str, rows: list[dict[str, Any]], key: str) -> None:
    print(f"\n{title}")
    print(f"{key:<16} {'n':>5} {'win':>7} {'expectancy':>10} {'PF':>7}")
    print("-" * 50)
    for name, bucket in sorted(_bucket(rows, key).items()):
        n, win, exp, pf = _stats(bucket)
        print(f"{name:<16} {n:>5} {win * 100:>6.1f}% {exp:>10.3f} {pf:>7.2f}")


async def _main(limit: int) -> int:
    settings = get_settings()
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        rows = await DecisionRepository(db).list_recent(limit=limit)
        rows.sort(key=lambda row: int(row["triggeredAt"]))
        traded = [row for row in rows if row.get("traded")]

        print(f"decisions: {len(rows)} rows, {len(traded)} closed trades")
        if not traded:
            return 0

        print(f"\nrolling {ROLLING}-trade blocks")
        print(f"{'block':<10} {'n':>5} {'win':>7} {'expectancy':>10} {'PF':>7}")
        print("-" * 50)
        for start in range(0, len(traded), ROLLING):
            block = traded[start : start + ROLLING]
            n, win, exp, pf = _stats(block)
            print(f"{start + 1:<10} {n:>5} {win * 100:>6.1f}% {exp:>10.3f} {pf:>7.2f}")

        _print_table("by session", traded, "session")
        _print_table("by regime", traded, "regime")
        _print_table("by decision reason", rows, "reason")
        return 0
    finally:
        await close_db(client)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=5000, help="Newest decision rows to load.")
    return asyncio.run(_main(parser.parse_args().limit))


if __name__ == "__main__":
    sys.exit(main())
