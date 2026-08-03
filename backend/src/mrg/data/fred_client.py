"""FRED client (10Y TIPS real yield, series DFII10)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

from mrg.utils.logging import get_logger

log = get_logger("mrg.data.fred")

FRED_BASE_URL = "https://api.stlouisfed.org/fred/series/observations"


@dataclass(frozen=True)
class FredObservation:
    date: date
    value: float


class FredError(Exception):
    pass


async def fetch_series(
    api_key: str,
    series_id: str,
    start: date,
    end: date | None = None,
) -> list[FredObservation]:
    if not api_key:
        raise FredError("FRED_API_KEY is not set")
    params: dict[str, Any] = {
        "series_id": series_id,
        "observation_start": start.isoformat(),
        "file_type": "json",
        "api_key": api_key,
    }
    if end is not None:
        params["observation_end"] = end.isoformat()
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
        try:
            resp = await client.get(FRED_BASE_URL, params=params)
        except httpx.HTTPError as exc:
            raise FredError(f"FRED transport error: {exc}") from exc
    if resp.status_code != 200:
        raise FredError(f"FRED HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    obs: list[FredObservation] = []
    for o in data.get("observations", []):
        v = o.get("value")
        if v in (".", None, ""):
            continue
        try:
            obs.append(FredObservation(date=date.fromisoformat(o["date"]), value=float(v)))
        except (ValueError, KeyError):
            log.warning("fred_skip_bad_observation", raw=o)
    return obs
