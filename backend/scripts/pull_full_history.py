"""Phase 3 full-history pull: page the full broker bar depth into ``ticks_ohlc``.

Pulls every available bar for the configured symbols (gold ``XAUUSD-VIP`` plus
DXY ``USDX.``) and timeframes (``M5/M15/H1/H4``) through
:class:`BrokerClient.rates_from_pos` — one ``Mt5Client`` per symbol, since the
worker binds history requests to its primary symbol — in 50k-bar pages, well
under the terminal's 100k ``MaxBars`` cap (see ``docs/operations/broker-facts.md``), and
upserts them through :class:`OhlcRepository`.

Properties:

* Idempotent and resumable: bars are keyed by ``(symbol, timeframe, time)``,
  so re-running inserts only new bars and fills gaps.
* DXY history is stored for Phase 4 TimesFM inputs; it is NOT consumed by the
  Phase 3 strategy.
* Measured depth is logged per timeframe and compared against the
  ``broker-facts.md`` ranges (M15/H1/H4 from 2024-02-20, M5 from 2025-04-21).
  On drift a notice with the new ranges is printed; the docs file itself is
  never edited by this script.
* Never imports backtrader (hard Phase 3 isolation rule).

Run from ``backend/``::

    python scripts/pull_full_history.py [--symbols XAUUSD-VIP,USDX.] [--timeframes M5,M15,H1,H4]

The terminal must be running and logged in. When MT5 is unreachable the script
prints the failure, writes nothing, and exits non-zero (no silent partial
pulls). The full fetch completes before any database write for the same
reason.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, cast

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.broker.base import Bar, BrokerClient, BrokerError
from app.broker.mt5_client import Mt5Client
from app.db.client import close_db, connect_db, get_database
from app.db.collections import ensure_indexes
from app.db.repositories import OhlcRepository
from app.settings import Settings, get_settings
from app.timeframes import ALL_TIMEFRAMES, Timeframe, is_timeframe

CHUNK_SIZE: Final = 50_000
"""Bars per ``rates_from_pos`` call: well under the 100k terminal MaxBars cap."""

MAX_PAGES: Final = 100
"""Safety bound on paging; full M5 depth (~100k bars) needs just two pages."""

TERMINAL_MAX_BARS: Final = 100_000
"""Terminal ``MaxBars`` cap per ``docs/operations/broker-facts.md``; ``CHUNK_SIZE`` stays clear."""

DEFAULT_TIMEFRAMES: Final = ("M5", "M15", "H1", "H4")

EXPECTED_START_DATES: Final = {
    "M5": "2025-04-21",
    "M15": "2024-02-20",
    "H1": "2024-02-20",
    "H4": "2024-02-20",
}
"""Oldest-bar dates per ``docs/operations/broker-facts.md`` (2026-09-14 measurement)."""


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--symbols",
        default=None,
        help="Comma-separated symbols (default: configured gold + DXY symbols).",
    )
    parser.add_argument(
        "--timeframes",
        default=",".join(DEFAULT_TIMEFRAMES),
        help="Comma-separated timeframes (default: M5,M15,H1,H4).",
    )
    return parser.parse_args()


def parse_symbols(raw: str | None, *, gold: str, dxy: str) -> list[str]:
    """Resolve ``--symbols`` to a deduplicated symbol list, defaulting to gold + DXY."""
    if raw is None:
        return [gold, dxy]
    symbols: list[str] = []
    for part in raw.split(","):
        symbol = part.strip()
        if symbol and symbol not in symbols:
            symbols.append(symbol)
    if not symbols:
        raise SystemExit("No symbols given.")
    return symbols


def parse_timeframes(raw: str) -> list[Timeframe]:
    """Resolve ``--timeframes`` to validated timeframe names (case-insensitive)."""
    parsed: list[Timeframe] = []
    for part in raw.split(","):
        name = part.strip().upper()
        if not name:
            continue
        if not is_timeframe(name):
            raise SystemExit(f"Unknown timeframe {name!r}; expected one of {ALL_TIMEFRAMES}.")
        timeframe = cast(Timeframe, name)
        if timeframe not in parsed:
            parsed.append(timeframe)
    if not parsed:
        raise SystemExit("No timeframes given.")
    return parsed


def merge_pages(pages: Sequence[Sequence[Bar]]) -> list[Bar]:
    """Merge newest-first ``rates_from_pos`` pages into one chronological bar list.

    Each page arrives newest-chunk-first while the bars inside a page are
    already chronological, so only the page order is reversed.
    """
    return [bar for page in reversed(pages) for bar in page]


def format_bar_range(bars: Sequence[Bar]) -> str:
    """Render ``"<first> -> <last> UTC (N bars)"`` for log lines, or ``"no bars"``."""
    if not bars:
        return "no bars"
    start = datetime.fromtimestamp(bars[0].time, tz=UTC)
    end = datetime.fromtimestamp(bars[-1].time, tz=UTC)
    return f"{start:%Y-%m-%d %H:%M} -> {end:%Y-%m-%d %H:%M} UTC ({len(bars):,} bars)"


def depth_notice(timeframe: Timeframe, bars: Sequence[Bar]) -> str | None:
    """Return a drift notice when the measured oldest bar moved vs broker-facts.

    Returns None when the range is empty (nothing to compare) or the oldest
    bar still falls on the documented start date. Never edits any file.
    """
    if not bars:
        return None
    expected = EXPECTED_START_DATES.get(timeframe)
    if expected is None:
        return None
    measured = datetime.fromtimestamp(bars[0].time, tz=UTC)
    if f"{measured:%Y-%m-%d}" == expected:
        return None
    return (
        f"NOTICE: {timeframe} depth differs from docs/operations/broker-facts.md "
        f"(documented start {expected}): measured {format_bar_range(bars)}"
    )


async def _fetch_timeframe(client: BrokerClient, timeframe: Timeframe) -> list[Bar]:
    """Page the full available range for one timeframe, oldest bar last write.

    A ``None`` past the terminal's history end surfaces as a broker error
    (``-1 'Terminal: Call failed'``); once at least one page landed that
    means exhaustion, not failure, so stop paging. An empty first page still
    yields no bars and is reported downstream as a refused partial pull.
    """
    pages: list[list[Bar]] = []
    start = 0
    for _ in range(MAX_PAGES):
        try:
            page = await client.rates_from_pos(timeframe, CHUNK_SIZE, start=start)
        except BrokerError:
            if pages:
                break
            raise
        if not page:
            break
        pages.append(page)
        if len(page) < CHUNK_SIZE:
            break
        start += len(page)
    return merge_pages(pages)


async def _pull_symbol(
    symbol: str, timeframes: Sequence[Timeframe], settings: Settings
) -> dict[Timeframe, list[Bar]]:
    """Fetch every timeframe for one symbol through its own ``Mt5Client``."""
    client = Mt5Client(settings, [symbol])
    try:
        await client.connect()
    except BrokerError:
        await client.shutdown()
        raise
    try:
        fetched: dict[Timeframe, list[Bar]] = {}
        for timeframe in timeframes:
            bars = await _fetch_timeframe(client, timeframe)
            fetched[timeframe] = bars
            print(f"{symbol} {timeframe}: fetched {len(bars):,} bars | {format_bar_range(bars)}")
            notice = depth_notice(timeframe, bars)
            if notice is not None:
                print(notice)
        return fetched
    finally:
        await client.shutdown()


async def _write_bars(
    fetched: dict[str, dict[Timeframe, list[Bar]]], settings: Settings
) -> dict[tuple[str, Timeframe], int]:
    """Upsert every fetched bar; returns stored totals per (symbol, timeframe)."""
    stored: dict[tuple[str, Timeframe], int] = {}
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        await ensure_indexes(db, settings.raw_tick_ttl_days)
        repo = OhlcRepository(db)
        for symbol, per_timeframe in fetched.items():
            for timeframe, bars in per_timeframe.items():
                written = await repo.upsert_bars(symbol, timeframe, bars)
                total = await repo.count(symbol, timeframe)
                stored[(symbol, timeframe)] = total
                print(
                    f"{symbol} {timeframe}: {written:,} new bars written, "
                    f"{total:,} stored | {format_bar_range(bars)}"
                )
    finally:
        await close_db(client)
    return stored


async def _amain(symbols: list[str], timeframes: list[Timeframe], settings: Settings) -> int:
    fetched: dict[str, dict[Timeframe, list[Bar]]] = {}
    try:
        for symbol in symbols:
            fetched[symbol] = await _pull_symbol(symbol, timeframes, settings)
    except (BrokerError, RuntimeError) as exc:
        print(f"MT5 terminal unavailable: {exc}")
        print("No bars written.")
        return 1
    missing = [
        f"{symbol} {timeframe}"
        for symbol, per_timeframe in fetched.items()
        for timeframe, bars in per_timeframe.items()
        if not bars
    ]
    if missing:
        print(f"No bars fetched for: {', '.join(missing)}; refusing a silent partial pull.")
        print("No bars written.")
        return 1
    try:
        await _write_bars(fetched, settings)
    except RuntimeError as exc:
        print(f"MongoDB write failed: {exc}")
        return 1
    print("DXY (USDX.) history is stored for Phase 4 TimesFM inputs, not consumed by Phase 3.")
    return 0


def main() -> int:
    args = _parse_args()
    settings = get_settings()
    symbols = parse_symbols(
        args.symbols, gold=settings.mt5_symbol_gold, dxy=settings.mt5_symbol_dxy
    )
    timeframes = parse_timeframes(args.timeframes)
    print(f"Pulling full history for {symbols} on {[str(tf) for tf in timeframes]}\n")
    return asyncio.run(_amain(symbols, timeframes, settings))


if __name__ == "__main__":
    sys.exit(main())
