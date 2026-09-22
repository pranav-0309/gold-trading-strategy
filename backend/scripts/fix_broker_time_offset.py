"""One-off repair: shift broker-server-stamped history onto true UTC.

Background: before ``MT5_SERVER_UTC_OFFSET_HOURS`` existed, every broker
timestamp was stored verbatim, so ``ticks_ohlc.time`` and ``ticks_raw.epochMs``
carried the broker *server* clock (VT Markets demo runs +3h). The live paths now
subtract the offset on ingress; this script applies the same shift to data
written before the fix, so stored history, polled bars, and the session/news
windows all share one UTC base.

Why a rebuild instead of ``update_many``: the stored series is dense (one bar per
slot), so shifting every ``time`` down by 3h maps each bar onto a slot that is
already occupied -> a bulk in-place update trips the unique
``(symbol, timeframe, time)`` index on ~94% of rows. The shift is a pure
bijection, so this script writes the shifted documents to a temp collection and
then atomically renames it over the original.

Run from ``backend/`` (dry run first)::

    uv run python scripts/fix_broker_time_offset.py            # dry run
    uv run python scripts/fix_broker_time_offset.py --apply    # write + swap

Idempotent: completion is recorded in the ``migrations`` collection, so a second
``--apply`` is a no-op. Intended to run once, BEFORE restarting the backend with
the new code -- bars written after the restart are already UTC and must not be
shifted again.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.client import close_db, connect_db, get_database
from app.db.collections import TICKS_OHLC, TICKS_RAW
from app.settings import Settings, get_settings

MIGRATION_ID = "broker_time_offset_to_utc"
MIGRATIONS = "migrations"

_BATCH = 5000


async def _already_applied(db: object, name: str) -> bool:
    return await db[MIGRATIONS].find_one({"_id": name}) is not None  # type: ignore[index]


async def _mark_applied(db: object, name: str, detail: dict[str, int]) -> None:
    await db[MIGRATIONS].replace_one(  # type: ignore[index]
        {"_id": name}, {"_id": name, "detail": detail}, upsert=True
    )


async def _rebuild_collection(
    db: object,
    source: str,
    *,
    transform: dict,
    keys: list[tuple[str, int]],
    unique: bool,
) -> int:
    """Rewrite ``source`` into ``<_source>_utc_tmp`` shifted, then swap in place.

    ``transform`` is an aggregation-pipeline ``$set`` stage applied to every
    document; ``keys``/``unique`` recreate the original index on the temp
    collection so the swap leaves the source's guarantees intact.
    """
    tmp = f"{source}_utc_tmp"
    await db[tmp].drop()  # type: ignore[index]
    pipeline = [{"$set": transform}]
    cursor = await db[source].aggregate(pipeline)  # type: ignore[index]
    batch: list[dict] = []
    total = 0
    async for doc in cursor:
        batch.append(doc)
        if len(batch) >= _BATCH:
            await db[tmp].insert_many(batch, ordered=False)  # type: ignore[index]
            total += len(batch)
            batch = []
    if batch:
        await db[tmp].insert_many(batch, ordered=False)  # type: ignore[index]
        total += len(batch)

    await db[tmp].create_index(keys, unique=unique)  # type: ignore[index]
    # Swap: rename the original aside so a failure leaves it recoverable, then
    # rename the rebuilt collection into the canonical name with dropTarget.
    await db[source].rename(f"{source}_pre_utc_backup", dropTarget=True)  # type: ignore[index]
    await db[tmp].rename(source, dropTarget=True)  # type: ignore[index]
    return total


async def _run(settings: Settings, *, apply: bool, offset_hours: float) -> int:
    offset_seconds = int(round(offset_hours * 3600))
    offset_ms = offset_seconds * 1000
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)

        if await _already_applied(db, MIGRATION_ID):
            print(f"Migration {MIGRATION_ID!r} already applied; nothing to do.")
            return 0

        bars = await db[TICKS_OHLC].count_documents({})  # type: ignore[index]
        ticks = await db[TICKS_RAW].count_documents({})  # type: ignore[index]

        mode = "APPLIED" if apply else "DRY RUN"
        print(f"[{mode}] offset = {offset_hours:g}h ({offset_seconds}s)")
        print(f"  {TICKS_OHLC}: {bars:,} bars -> shift time by -{offset_seconds}s")
        print(f"  {TICKS_RAW}:  {ticks:,} ticks -> shift ts + epochMs by -{offset_ms}ms")

        if not apply:
            # Prove the rebuild is collision-free before touching anything.
            for symbol in await db[TICKS_OHLC].distinct("symbol"):  # type: ignore[index]
                for timeframe in await db[TICKS_OHLC].distinct("timeframe"):  # type: ignore[index]
                    times = [
                        row["time"]
                        async for row in db[TICKS_OHLC].find(  # type: ignore[index]
                            {"symbol": symbol, "timeframe": timeframe}, {"time": 1, "_id": 0}
                        )
                    ]
                    if len(times) != len(set(times)):
                        print(f"  !! {symbol} {timeframe}: source has duplicate times")
            print("\nNo changes written. Re-run with --apply to commit.")
            return 0

        await _rebuild_collection(
            db,
            TICKS_OHLC,
            transform={"time": {"$subtract": ["$time", offset_seconds]}},
            keys=[("symbol", 1), ("timeframe", 1), ("time", 1)],
            unique=True,
        )
        await db[TICKS_OHLC].create_index([("timeframe", 1), ("time", 1)])  # type: ignore[index]

        await _rebuild_collection(
            db,
            TICKS_RAW,
            transform={
                "epochMs": {"$subtract": ["$epochMs", offset_ms]},
                "ts": {"$subtract": ["$ts", offset_ms]},
            },
            keys=[("symbol", 1), ("ts", 1)],
            unique=False,
        )
        await db[TICKS_RAW].create_index(  # type: ignore[index]
            "ts", expireAfterSeconds=settings.raw_tick_ttl_days * 86400
        )

        await _mark_applied(db, MIGRATION_ID, {"bars": bars, "ticks": ticks})
        print("\nRebuilt + swapped. Originals kept as *_pre_utc_backup.")
        print("Migration recorded; re-runs are now no-ops.")
        return 0
    finally:
        await close_db(client)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the shift (default is a dry run that only reports counts).",
    )
    parser.add_argument(
        "--offset-hours",
        type=float,
        default=None,
        help="Server lead over UTC (default: MT5_SERVER_UTC_OFFSET_HOURS).",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    settings = get_settings()
    offset_hours = (
        args.offset_hours if args.offset_hours is not None else settings.mt5_server_utc_offset_hours
    )
    if offset_hours == 0:
        print("Offset is 0h; nothing to shift.")
        return 0
    return asyncio.run(_run(settings, apply=args.apply, offset_hours=offset_hours))


if __name__ == "__main__":
    sys.exit(main())
