"""One-off cleanup: delete H4 bars written by the local tick aggregator.

Two producers wrote ``ticks_ohlc`` H4: MT5 pulls anchor H4 to *server* midnight,
which after the ``-3h`` UTC conversion lands on 21:00/01:00/05:00/09:00/13:00/
17:00 UTC (the series the live detector reads), while ``app.market.aggregator``
bucketed a UTC epoch and wrote 00:00/04:00/08:00/12:00/16:00/20:00 UTC. The two
grids interleave, so the store holds H4 pairs less than four hours apart and a
read can mix series. The aggregator no longer emits H4 (MT5 is now the single
H4 writer, via the live loop's poll sink); this script removes the rows it
already wrote.

The UTC-epoch grid is exactly ``time % 14400 == 0``; the broker grid is not on
that modulo (it runs 3h later), so the modulo isolates the contaminating rows.
``--since`` defaults to the first post-migration aggregator H4 bar
(2026-09-21T16:00:00Z); before that point timestamps were broker-server-stamped
and rewritten wholesale by ``scripts/fix_broker_time_offset.py``, making those
rows indistinguishable from broker bars — **pre-migration H4 rows cannot be
repaired by this script** and must be handled manually.

``USDX.`` is equally contaminated (the aggregator ran for every subscribed
symbol) and needs its own invocation: ``--symbol USDX.``.

Dry run by default: prints the offset-guard verdict, the candidate count, date
range and a 5-row sample. Pass ``--apply`` to delete; it refuses to run when the
configured server offset is a multiple of 4h, because then the broker grid
matches the same modulo and the two writers cannot be told apart. MT5 rows are
the source of truth and are never matched otherwise.

Run from ``backend/``::

    uv run python scripts/purge_aggregator_h4.py
    uv run python scripts/purge_aggregator_h4.py --symbol USDX.
    uv run python scripts/purge_aggregator_h4.py --apply
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.client import close_db, connect_db, get_database
from app.db.collections import TICKS_OHLC
from app.settings import get_settings

H4_SECONDS = 14400
DEFAULT_SYMBOL = "XAUUSD-VIP"
DEFAULT_SINCE = int(datetime(2026, 9, 21, 16, tzinfo=UTC).timestamp())


def _candidate_filter(symbol: str, since: int) -> dict[str, object]:
    """Return the aggregator-grid H4 filter: symbol, H4, window, modulo 4h."""
    return {
        "symbol": symbol,
        "timeframe": "H4",
        "time": {"$gte": since, "$mod": [H4_SECONDS, 0]},
    }


def _utc(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%d %H:%M")


async def _run(symbol: str, since: int, apply: bool) -> int:
    settings = get_settings()
    offset_seconds = int(round(settings.mt5_server_utc_offset_hours * 3600))
    aligned = offset_seconds % H4_SECONDS == 0
    if aligned:
        # With a 4h-aligned server offset the broker grid also satisfies the
        # modulo, so the filter cannot tell the two writers apart.
        verdict = (
            "FAIL: MT5_SERVER_UTC_OFFSET_HOURS is a multiple of 4h, so the broker "
            "H4 grid also matches time % 14400 == 0"
        )
    else:
        verdict = "OK: broker grid is off the UTC-epoch modulo"
    print(f"  offset guard: {verdict}")
    if apply and aligned:
        print("Refusing --apply: the two H4 writers cannot be told apart.")
        return 1
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        collection = db[TICKS_OHLC]
        query = _candidate_filter(symbol, since)
        count = await collection.count_documents(query)

        mode = "APPLY" if apply else "DRY RUN"
        print(f"[{mode}] {symbol} H4 aggregator-grid bars since {_utc(since)} UTC")
        print(f"  candidates: {count:,}")
        if count == 0:
            return 0

        first = await collection.find_one(query, {"time": 1}, sort=[("time", 1)])
        last = await collection.find_one(query, {"time": 1}, sort=[("time", -1)])
        assert first is not None and last is not None
        print(f"  range: {_utc(int(first['time']))} -> {_utc(int(last['time']))} UTC")
        sample = [doc async for doc in collection.find(query).sort("time", 1).limit(5)]
        for doc in sample:
            print(
                f"  {_utc(int(doc['time']))} UTC  o={doc['open']} h={doc['high']} "
                f"l={doc['low']} c={doc['close']} v={doc['volume']}"
            )

        if not apply:
            print("  dry run: nothing deleted. Re-run with --apply to delete these rows.")
            return 0

        result = await collection.delete_many(query)
        print(f"  deleted: {result.deleted_count:,}")
        return 0
    finally:
        await close_db(client)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--symbol",
        default=DEFAULT_SYMBOL,
        help=f"Symbol to purge (default: {DEFAULT_SYMBOL}).",
    )
    parser.add_argument(
        "--since",
        type=int,
        default=DEFAULT_SINCE,
        help="Earliest bar time, epoch seconds (default: 2026-09-21T16:00:00Z).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete the candidates (default is a dry run that only reports them).",
    )
    args = parser.parse_args()
    return asyncio.run(_run(args.symbol, args.since, args.apply))


if __name__ == "__main__":
    sys.exit(main())
