"""Read-only forward-test check for the ``session_transition`` strategy.

Scores the closed legs on the pre-registered metric (plan 2026-10-27 §6.4): the
full-target rate, break-even 29.7%, ``unknown-exit`` rows excluded. No writes, no
MT5, no network. Run from ``backend/``::

    uv run python scripts/st_forward_check.py
    uv run python scripts/st_forward_check.py --json --limit 100
"""

# ruff: noqa: E402 - app imports follow the sys.path bootstrap
import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.client import close_db, connect_db, get_database
from app.session_transition.report import (
    ROUND_TRIP_COST_PIPS,
    StTradePoint,
    checkpoint_verdict,
    summarise,
    trade_pips,
)
from app.session_transition.strategy import ST_METHOD
from app.settings import get_settings


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _points(rows: list[dict[str, Any]]) -> tuple[list[StTradePoint], int]:
    """Build points oldest-first; the second value counts malformed rows."""
    points: list[StTradePoint] = []
    skipped = 0
    for row in rows:
        entry, exit_price = row.get("entry"), row.get("exit")
        closed_at = row.get("closedAt")
        if (
            not _is_number(entry)
            or not _is_number(exit_price)
            or not _is_number(closed_at)
            or row.get("direction") not in ("long", "short")
        ):
            skipped += 1
            continue
        points.append(
            StTradePoint(
                ticket=str(row.get("ticket") or ""),
                closedAt=int(closed_at),
                pips=trade_pips(
                    direction=str(row["direction"]), entry=float(entry), exit=float(exit_price)
                ),
                closeReason=row.get("closeReason"),
                partialClose=any(
                    str(event.get("reason", "")).startswith("partial-close:")
                    for event in row.get("lifecycle") or []
                ),
            )
        )
    return points, skipped


async def _main(args: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        client = await connect_db(settings.mongodb_uri)
    except RuntimeError as exc:
        print(f"cannot read trades: {exc}", file=sys.stderr)
        print("is MongoDB running on localhost:27017?", file=sys.stderr)
        return 1
    try:
        db = get_database(client, settings.mongodb_db)
        cursor = (
            db["trades"]
            .find({"method": ST_METHOD, "status": {"$ne": "open"}})
            .sort("closedAt", -1)
            .limit(args.limit)
        )
        rows = await cursor.to_list(length=args.limit)
    finally:
        await close_db(client)

    rows.reverse()  # newest --limit, oldest first
    if len(rows) == args.limit:
        print(
            f"warning: newest-{args.limit} cap reached; the pre-registered sample may be truncated",
            file=sys.stderr,
        )
    points, skipped = _points(rows)
    summary = summarise(points, tp_pips=args.tp_pips)

    if args.json:
        print(json.dumps({**asdict(summary), "skipped": skipped}))
        return 0

    if summary.n == 0:
        if summary.excluded_unknown_exit > 0:
            print("all closed ST rows are unknown-exit; nothing scorable")
        else:
            print("no closed session-transition trades yet")
        print(f"skipped malformed: {skipped}")
        return 0

    break_even = (args.sl_pips + ROUND_TRIP_COST_PIPS) / (args.tp_pips + args.sl_pips)
    print("session-transition forward test (plan 2026-10-27, 6.4)")
    print(
        f"closed trades: {summary.n} "
        f"(excluded unknown-exit: {summary.excluded_unknown_exit}, skipped malformed: {skipped})"
    )
    print(
        f"full target: {summary.full_target_rate:.1%} ({summary.n_full_target}/{summary.n})"
        f" vs {break_even:.1%} break-even"
        f" [arithmetic ({args.sl_pips} + {ROUND_TRIP_COST_PIPS:g}) /"
        f" ({args.tp_pips} + {args.sl_pips}) = {break_even:.1%}]"
    )
    print(
        f"manual partial closes: {summary.n_partial_close}"
        " (their pnl and R cover the remaining volume only)"
    )
    print(
        f"win rate: {summary.win_rate:.1%}"
        f" | mean pips: {summary.mean_pips:+.1f} gross / {summary.mean_net_pips:+.1f} net"
        f" | median pips (gross): {summary.median_pips:+.1f}"
    )
    print(f"verdict: {checkpoint_verdict(summary, break_even=break_even)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tp-pips", type=int, default=872, help="Full-target distance (pips).")
    parser.add_argument("--sl-pips", type=int, default=300, help="Stop distance (pips).")
    parser.add_argument("--limit", type=int, default=1000, help="Newest closed legs to load.")
    parser.add_argument("--json", action="store_true", help="Print the summary as JSON.")
    args = parser.parse_args()
    if args.limit <= 0:
        parser.error("--limit must be > 0")
    return asyncio.run(_main(args))


if __name__ == "__main__":
    sys.exit(main())
