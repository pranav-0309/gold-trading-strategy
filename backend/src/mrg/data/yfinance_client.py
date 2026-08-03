"""yfinance client for DXY and VIX daily history.

yfinance is synchronous and unofficial. We wrap calls in `asyncio.to_thread`
so the scheduler can call them from async code without blocking the loop.

Pinned version: yfinance>=0.2.40 in requirements.txt (per docs/DATA_PIPELINE.md §3).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd


@dataclass(frozen=True)
class YFinanceSeries:
    indicator: str
    rows: list[tuple[date, float]]  # (date, close)


async def fetch_dxy(lookback_days: int = 60) -> YFinanceSeries:
    rows = await asyncio.to_thread(_fetch_history, "DX-Y.NYB", lookback_days)
    return YFinanceSeries(indicator="DXY", rows=rows)


async def fetch_vix(lookback_days: int = 60) -> YFinanceSeries:
    rows = await asyncio.to_thread(_fetch_history, "^VIX", lookback_days)
    return YFinanceSeries(indicator="VIX", rows=rows)


def _fetch_history(symbol: str, lookback_days: int) -> list[tuple[date, float]]:
    import yfinance as yf  # imported here so tests can monkeypatch

    ticker = yf.Ticker(symbol)
    period = f"{max(lookback_days, 5)}d"
    df: pd.DataFrame = ticker.history(period=period, interval="1d", auto_adjust=False)
    if df.empty:
        return []
    rows: list[tuple[date, float]] = []
    for ts, row in df.iterrows():
        # yfinance returns tz-aware timestamps in US/Eastern
        d = ts.date() if hasattr(ts, "date") else ts
        close = float(row.get("Close", 0.0))
        if close > 0:
            rows.append((d, close))
    return rows


async def fetch_dxy_daily_for_range(start: date, end: date) -> YFinanceSeries:
    days = (end - start).days + 1
    return await fetch_dxy(lookback_days=days)


async def fetch_vix_daily_for_range(start: date, end: date) -> YFinanceSeries:
    days = (end - start).days + 1
    return await fetch_vix(lookback_days=days)
