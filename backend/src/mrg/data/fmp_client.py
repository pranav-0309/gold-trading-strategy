"""FMP (Financial Modeling Prep) economic calendar client.

FMP stable endpoint per docs/DATA_PIPELINE.md §5:
    https://financialmodelingprep.com/stable/economic-calendar

We only keep USD high-impact events relevant to the strategy
(FOMC, CPI, NFP, PCE, ECB). Other events are dropped.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import httpx

from mrg.utils.logging import get_logger

log = get_logger("mrg.data.fmp")

FMP_STABLE_URL = "https://financialmodelingprep.com/stable/economic-calendar"

KEEP_TYPES = {"FOMC", "CPI", "NFP", "PCE", "ECB"}


@dataclass(frozen=True)
class FmpEvent:
    date: date
    time_uae: str  # 'HH:MM' in Asia/Dubai
    type: str
    name: str


class FmpError(Exception):
    pass


async def fetch_events(
    api_key: str,
    start: date,
    end: date,
) -> list[FmpEvent]:
    if not api_key:
        raise FmpError("FMP_API_KEY is not set")
    params = {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "apikey": api_key,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
        try:
            resp = await client.get(FMP_STABLE_URL, params=params)
        except httpx.HTTPError as exc:
            raise FmpError(f"FMP transport error: {exc}") from exc
    if resp.status_code != 200:
        raise FmpError(f"FMP HTTP {resp.status_code}: {resp.text[:200]}")
    raw = resp.json()
    if not isinstance(raw, list):
        raise FmpError(f"FMP unexpected payload shape: {type(raw).__name__}")
    out: list[FmpEvent] = []
    for row in raw:
        ev_type = _classify_event(row)
        if ev_type is None or ev_type not in KEEP_TYPES:
            continue
        try:
            d = date.fromisoformat(row["date"])
        except (KeyError, ValueError):
            continue
        time_uae = _to_uae_hhmm(row.get("time"), row.get("country"))
        if time_uae is None:
            continue
        out.append(
            FmpEvent(
                date=d,
                time_uae=time_uae,
                type=ev_type,
                name=str(row.get("event", ev_type)),
            )
        )
    return out


def _classify_event(row: dict) -> str | None:
    name = (row.get("event") or "").upper()
    country = (row.get("country") or "").upper()
    if "FOMC" in name or "FEDERAL FUNDS" in name or "INTEREST RATE" in name and country == "US":
        return "FOMC"
    if "CPI" in name and country == "US":
        return "CPI"
    if "NONFARM" in name or "NON-FARM" in name or "NFP" in name:
        return "NFP"
    if "PCE" in name and country == "US":
        return "PCE"
    if "ECB" in name or "EUROPEAN CENTRAL BANK" in name:
        return "ECB"
    return None


def _to_uae_hhmm(time_str: str | None, country: str | None) -> str | None:
    """Convert FMP time string (event-local) to UAE HH:MM."""
    if not time_str:
        return None
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from mrg.utils import UAE

    # FMP `time` is event-local; for USD/EU we use US/Eastern.
    local_tz = ZoneInfo("US/Eastern")
    try:
        # FMP times are like "08:30" or "13:30" or "08:30 AM"
        t = time_str.strip()
        for fmt in ("%H:%M", "%I:%M %p", "%I:%M%p"):
            try:
                parsed = datetime.strptime(t, fmt).time()
                break
            except ValueError:
                parsed = None
        if parsed is None:
            return None
        today = datetime.now(local_tz).date()
        local_dt = datetime.combine(today, parsed).replace(tzinfo=local_tz)
        uae_dt = local_dt.astimezone(UAE)
        return uae_dt.strftime("%H:%M")
    except Exception:
        log.warning("fmp_time_parse_failed", time=time_str)
        return None
