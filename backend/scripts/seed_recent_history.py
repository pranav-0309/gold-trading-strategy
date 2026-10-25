"""Manual, operator-run seed of recent MT5 history into ``ticks_ohlc``.

Pulls a recent window of bars for the configured symbols and timeframes and
upserts them through :class:`OhlcRepository`, so re-running is safe (bars are
keyed by ``(symbol, timeframe, time)``). Also measures the M5 history depth —
Phase 0 recorded only M15/H1/H4 — and appends the measured row to the History
Depth table in ``docs/operations/broker-facts.md``.

Run from ``backend/``::

    uv run python scripts/seed_recent_history.py --days 30

The MT5 session mirrors ``scripts/mt5_session.py`` (shared context manager);
the terminal must be running and logged in. If it is unavailable the script
prints the failure and exits without touching the database or the docs.
"""

# ruff: noqa: E402 - the app imports must follow the sys.path bootstrap below
import argparse
import asyncio
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import MetaTrader5 as mt5  # noqa: N813
from mt5_session import mt5_session

from app.broker.base import Bar
from app.db.client import close_db, connect_db, get_database
from app.db.collections import ensure_indexes
from app.db.repositories import OhlcRepository
from app.settings import Settings, get_settings
from app.timeframes import ALL_TIMEFRAMES, Timeframe, is_timeframe
from app.timeutil import SECONDS_PER_DAY

DOCS_PATH = BACKEND_DIR.parent / "docs" / "operations" / "broker-facts.md"
HISTORY_DEPTH_HEADER = "| Timeframe | Bars | Start (UTC) | End (UTC) | Span |"

# Terminal MaxBars (100k in config) caps single requests; page in chunks below it.
PAGE_SIZE = 50_000
# Pages are requested by (start_pos, count); walk until a page comes back short.
MAX_PAGES = 100

TIMEFRAME_CONSTANTS: dict[str, int] = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "H1": mt5.TIMEFRAME_H1,
    "H4": mt5.TIMEFRAME_H4,
}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30, help="Window size in days (default: 30).")
    parser.add_argument(
        "--symbols",
        default=None,
        help="Comma-separated symbols (default: configured gold + DXY symbols).",
    )
    parser.add_argument(
        "--timeframes",
        default="M5,M15,H1,H4",
        help="Comma-separated timeframes (default: M5,M15,H1,H4).",
    )
    return parser.parse_args()


def _parse_symbols(raw: str | None, settings: Settings) -> list[str]:
    if raw is None:
        return [settings.mt5_symbol_gold, settings.mt5_symbol_dxy]
    symbols = [part.strip() for part in raw.split(",") if part.strip()]
    if not symbols:
        raise SystemExit("No symbols given.")
    return symbols


def _parse_timeframes(raw: str) -> list[tuple[Timeframe, int]]:
    parsed: list[tuple[Timeframe, int]] = []
    for name in (part.strip().upper() for part in raw.split(",")):
        if not name:
            continue
        if not is_timeframe(name):
            raise SystemExit(f"Unknown timeframe {name!r}; expected one of {ALL_TIMEFRAMES}.")
        parsed.append((cast(Timeframe, name), TIMEFRAME_CONSTANTS[name]))
    if not parsed:
        raise SystemExit("No timeframes given.")
    return parsed


def _fetch_window(symbol: str, tf_const: int, window_start: int, offset_seconds: int) -> list[Bar]:
    """Page backwards from the newest bar, returning bars at/after ``window_start``.

    Stops when the window start is reached, a page comes back short, or a page
    is None/empty. Pages arrive newest-chunk-first while each chunk is itself
    chronological, so the pages are reversed (not the bars inside them) to
    return the whole window oldest first.
    """
    pages: list[list[Bar]] = []
    start_pos = 0
    for _ in range(MAX_PAGES):
        rates = mt5.copy_rates_from_pos(symbol, tf_const, start_pos, PAGE_SIZE)
        if rates is None or len(rates) == 0:
            break
        times = rates["time"]
        page: list[Bar] = []
        for i in range(len(rates)):
            bar_time = int(times[i]) - offset_seconds
            if bar_time < window_start:
                continue
            page.append(
                Bar(
                    time=bar_time,
                    open=float(rates["open"][i]),
                    high=float(rates["high"][i]),
                    low=float(rates["low"][i]),
                    close=float(rates["close"][i]),
                    volume=int(rates["tick_volume"][i]),
                )
            )
        pages.append(page)
        if int(times[0]) < window_start:
            break
        if len(rates) < PAGE_SIZE:
            break
        start_pos += PAGE_SIZE
    return [bar for page in reversed(pages) for bar in page]


def _fetch_all(
    symbols: list[str],
    timeframes: list[tuple[Timeframe, int]],
    window_start: int,
    offset_seconds: int,
) -> dict[tuple[str, Timeframe], list[Bar]]:
    fetched: dict[tuple[str, Timeframe], list[Bar]] = {}
    for symbol in symbols:
        info = mt5.symbol_info(symbol)
        if info is None:
            print(f"{symbol}: not found ({mt5.last_error()}); skipping.")
            continue
        if not info.visible and not mt5.symbol_select(symbol, True):
            print(f"{symbol}: could not select in Market Watch ({mt5.last_error()}); skipping.")
            continue
        for tf_name, tf_const in timeframes:
            bars = _fetch_window(symbol, tf_const, window_start, offset_seconds)
            fetched[(symbol, tf_name)] = bars
            print(f"{symbol} {tf_name}: fetched {len(bars):,} bars in window")
    return fetched


def _measure_depth(symbol: str, tf_const: int) -> tuple[int, int, int] | None:
    """Page a timeframe backwards as far as it goes; return (bars, first, last)."""
    first_time: int | None = None
    last_time: int | None = None
    total = 0
    start_pos = 0
    for _ in range(MAX_PAGES):
        rates = mt5.copy_rates_from_pos(symbol, tf_const, start_pos, PAGE_SIZE)
        if rates is None or len(rates) == 0:
            break
        if first_time is None:
            last_time = int(rates["time"][-1])
        first_time = int(rates["time"][0])
        total += len(rates)
        if len(rates) < PAGE_SIZE:
            break
        start_pos += PAGE_SIZE
    if first_time is None or last_time is None:
        return None
    return total, first_time, last_time


def _report_depth(tf_name: str, depth: tuple[int, int, int]) -> None:
    total, first_time, last_time = depth
    start = datetime.fromtimestamp(first_time, tz=UTC)
    end = datetime.fromtimestamp(last_time, tz=UTC)
    span = end - start
    print(
        f"{tf_name}: {total:,} bars | {start:%Y-%m-%d %H:%M} -> {end:%Y-%m-%d %H:%M} UTC"
        f" | span {span.days // 365}y {(span.days % 365) // 30}mo"
    )


def _depth_row(tf_name: str, depth: tuple[int, int, int]) -> str:
    total, first_time, last_time = depth
    start = datetime.fromtimestamp(first_time, tz=UTC)
    end = datetime.fromtimestamp(last_time, tz=UTC)
    span = end - start
    return (
        f"| {tf_name} | {total:,} | {start:%Y-%m-%d %H:%M} | {end:%Y-%m-%d %H:%M} "
        f"| ~{span.days // 365}y {(span.days % 365) // 30}mo |"
    )


def _update_history_depth_doc(row: str) -> None:
    """Insert (or replace) the M5 row in the History Depth table, keeping the rest."""
    text = DOCS_PATH.read_text(encoding="utf-8")
    trailing_newline = text.endswith("\n")
    lines = text.splitlines()
    try:
        header_idx = lines.index(HISTORY_DEPTH_HEADER)
    except ValueError:
        print(f"History Depth table not found in {DOCS_PATH}; skipping doc update.")
        return
    first_row = header_idx + 2
    end = first_row
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    for i in range(first_row, end):
        if lines[i].startswith("| M5 "):
            lines[i] = row
            break
    else:
        lines.insert(first_row, row)
    updated = "\n".join(lines) + ("\n" if trailing_newline else "")
    DOCS_PATH.write_text(updated, encoding="utf-8")
    print(f"Updated {DOCS_PATH} with the M5 history-depth row.")


async def _write_bars(fetched: dict[tuple[str, Timeframe], list[Bar]], settings: Settings) -> None:
    client = await connect_db(settings.mongodb_uri)
    try:
        db = get_database(client, settings.mongodb_db)
        await ensure_indexes(db, settings.raw_tick_ttl_days)
        repo = OhlcRepository(db)
        for (symbol, timeframe), bars in fetched.items():
            written = await repo.upsert_bars(symbol, timeframe, bars)
            print(f"{symbol} {timeframe}: {written:,} bars written ({len(bars):,} fetched)")
    finally:
        await close_db(client)


def main() -> int:
    args = _parse_args()
    settings = get_settings()
    symbols = _parse_symbols(args.symbols, settings)
    timeframes = _parse_timeframes(args.timeframes)
    window_start = int(time.time()) - args.days * SECONDS_PER_DAY

    print(f"Seeding {args.days}-day window from {symbols} on {[tf for tf, _ in timeframes]}\n")
    offset_seconds = int(round(settings.mt5_server_utc_offset_hours * 3600))
    try:
        with mt5_session():
            fetched = _fetch_all(symbols, timeframes, window_start, offset_seconds)
            depth = _measure_depth(settings.mt5_symbol_gold, mt5.TIMEFRAME_M5)
    except RuntimeError as exc:
        print(f"MT5 terminal unavailable: {exc}")
        print("No bars written and docs/operations/broker-facts.md left unchanged.")
        return 1

    asyncio.run(_write_bars(fetched, settings))

    if depth is None:
        print("M5 depth measurement failed; docs/operations/broker-facts.md left unchanged.")
    else:
        _report_depth("M5", depth)
        _update_history_depth_doc(_depth_row("M5", depth))
    return 0


if __name__ == "__main__":
    sys.exit(main())
