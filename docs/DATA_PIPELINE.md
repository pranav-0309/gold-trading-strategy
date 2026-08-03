# DATA_PIPELINE — Gold Trading Platform (`MRG`)

**Document type:** Data Pipeline Specification
**Status:** Pre-implementation
**Version:** 0.3
**Related:** [`STRATEGY.md`](./STRATEGY.md) (v1.3), [`PRD.md`](./PRD.md) (v0.4), [`ARCHITECTURE.md`](./ARCHITECTURE.md) (v0.4)

This document specifies every data source the system uses, the APIs to call, the schedule for fetching, the validation rules, and the fallback behavior. The strategy engine never talks to external APIs directly — it only reads from the local SQLite database. All external I/O is owned by the data pipeline.

---

## 1. Sources at a Glance

| Source | Purpose | Cadence | Cost | Auth | Notes |
|---|---|---|---|---|---|
| OANDA v20 REST | XAU/USD 4H candles, account state, live pricing | 4H candles 6×/day; account 60s (live); pricing 60s | Free with account | Bearer token | Primary source for trading instrument |
| yfinance | DXY, VIX daily | 1×/day | Free | None | Unofficial API; sometimes flaky |
| FRED | 10Y TIPS real yield (`DFII10`) | 1×/day | Free | API key (instant) | 1-day publication lag |
| FMP | Economic event calendar | 1×/day | Free tier (250 calls/day) | API key (instant) | Fallback: local `events.json` |

**All sources are free.** Total data cost: $0/month.

**Time zone handling.** All internal logic and scheduling uses **UAE time (UTC+4)**. Source-specific quirks are summarized below; full conversion rules and helpers are in `ARCHITECTURE.md` §8 (and `STRATEGY.md` §4). OANDA 4H candles are requested with `alignmentTimezone=UTC&dailyAlignment=0&smooth=false` so candle boundaries are UTC-aligned and **DST-safe** — they do not shift when the US or Europe moves its clocks. This is what keeps our 4H schedule stable year-round (UAE itself does not observe DST). Source-local times (yfinance in US/Eastern, FRED in US/Eastern, FMP in event-local zone) are converted to UAE at the boundary using `zoneinfo`.

---

## 2. OANDA v20 REST (Primary)

### Endpoints used

| Endpoint | Purpose | Frequency |
|---|---|---|
| `GET /v3/instruments/XAU_USD/candles` | 4H OHLCV history | 6×/day (after each 4H close) + on-demand for backfill |
| `GET /v3/accounts/{id}` | Account state (balance, margin, P&L) | 60s (live mode), 5 min (paper mode) |
| `GET /v3/accounts/{id}/positions` | Open positions | 60s (live mode), 5 min (paper mode) |
| `GET /v3/accounts/{id}/trades` | Open trades | 60s (live mode), 5 min (paper mode) |
| `GET /v3/accounts/{id}/pricing` | Current bid/ask | 60s for live dashboard (replace with streaming in Phase 4) |
| `POST /v3/accounts/{id}/orders` | Place order | On-demand (Phase 3) |
| `PUT /v3/accounts/{id}/orders/{id}` | Modify order | On-demand (Phase 3) |
| `DELETE /v3/accounts/{id}/orders/{id}` | Cancel order | On-demand (Phase 3) |
| `GET /v3/instruments/XAU_USD/orderBook` | Order book (optional, for future) | Not used in v1 |

### Authentication

- **Practice:** `Authorization: Bearer <PRACTICE_API_KEY>`, base URL `https://api-fxpractice.oanda.com`
- **Live:** `Authorization: Bearer <LIVE_API_KEY>`, base URL `https://api-fxtrade.oanda.com`
- Which is used is determined by `MODE` env var (`paper` vs `live`)

### Rate limits

- REST: 100 requests/second for established connections (OANDA's recommended limit; 2/s for new connections)
- Streaming: rate-limited per instrument, but unlimited connections
- Our usage: ~6 candle fetches/day + 1,440 account fetches/day (live) = trivially under limits

### Candle history depth and pagination

- OANDA returns max **5,000 candles per request**
- For backtest 2010–2026 at 4H: ~24,000 candles total → 5 paginated requests
- Pagination via `?to=<iso_timestamp>` (the API returns candles from newest to oldest, so we walk backwards)
- Initial backfill: kick off in `ingest_candles.py` with a `backfill` mode that loops until all candles are stored
- For live ingestion: only fetch the latest candle since last successful fetch

### Implementation: `data/oanda_client.py`

Thin async wrapper using `httpx`. Handles:
- Auth header injection
- Practice vs live URL selection
- Pagination for backfill
- Retry with exponential backoff (3 attempts: 2s, 4s, 8s)
- Typed exceptions (`OandaAuthError`, `OandaRateLimitError`, `OandaServerError`)

```python
# Sketch
class OandaClient:
    def __init__(self, api_key: str, account_id: str, mode: str):
        self.base_url = "https://api-fxpractice.oanda.com" if mode == "paper" else "https://api-fxtrade.oanda.com"
        self.headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        self.account_id = account_id

    async def get_candles(self, instrument: str, granularity: str,
                          count: int = 500, to: str | None = None) -> list[Candle]:
        # All candle requests should pass alignmentTimezone=UTC, dailyAlignment=0,
        # smooth=false to ensure UTC-aligned 4H candle boundaries independent of DST.
        ...
    async def get_account(self) -> Account: ...
    async def get_positions(self) -> list[Position]: ...
    async def place_order(self, order: Order) -> OrderResult: ...
    async def close_all(self) -> CloseAllResult: ...
```

---

## 3. yfinance (DXY, VIX)

### Symbols

| Indicator | yfinance symbol | Notes |
|---|---|---|
| US Dollar Index | `DX-Y.NYB` | Yahoo Finance ticker for DXY |
| VIX | `^VIX` | Caret prefix is part of the symbol |

### Usage

- Daily fetch at 01:00 UAE for the previous day's close
- yfinance returns a pandas DataFrame with `Open, High, Low, Close, Volume`
- We only need the daily close → `df['Close'].iloc[-1]`
- Time zone: yfinance returns naive timestamps in exchange local time. For DXY and VIX, that's US/Eastern. We capture the date in exchange local time, then store as the calendar date (which is what the strategy uses).

### Known issues

- yfinance is an unofficial scraper; occasionally returns errors or empty data
- Yahoo has rate limits (~2,000 req/hour is safe; we use 2 req/day)
- No SLA, no official support
- Pin yfinance version `yfinance>=0.2.40` in `requirements.txt` for reproducibility; Yahoo has changed symbol schemes in the past

### Fallback

- If yfinance fails 3 times in a row, the system logs `WARNING` and uses the last known value (with a `stale_since` field on the indicator)
- After 7 days of staleness, log `CRITICAL` and alert via Telegram (Phase 4)
- Future: replace with a paid source (Polygon, Tiingo) if reliability becomes an issue

### Implementation: `data/yfinance_client.py`

```python
# Sketch
import yfinance as yf
import pandas as pd

class YFinanceClient:
    def get_dxy_daily(self, lookback_days: int = 5) -> pd.DataFrame:
        ticker = yf.Ticker("DX-Y.NYB")
        return ticker.history(period=f"{lookback_days}d", interval="1d")

    def get_vix_daily(self, lookback_days: int = 5) -> pd.DataFrame:
        ticker = yf.Ticker("^VIX")
        return ticker.history(period=f"{lookback_days}d", interval="1d")

    def get_history(self, symbol: str, years: int) -> pd.DataFrame:
        """Used by the one-shot backfill job. Fetches ~`years` of daily history;
        the caller (data/backfill.py) may use `period="max"` to grab everything
        yfinance has if `years` exceeds the symbol's available history."""
        ticker = yf.Ticker(symbol)
        return ticker.history(period=f"{years}y", interval="1d")
```

The `backfill` job (`data/backfill.py`) calls `get_history(symbol, years=16)`; if a symbol's history starts later than the requested window, `period="max"` is used as a fallback (yfinance returns everything available).

---

## 4. FRED (10Y TIPS Real Yield)

### API endpoint

```
https://api.stlouisfed.org/fred/series/observations
  ?series_id=DFII10
  &observation_start=<backfill_start_date>   # e.g. "2010-01-01" for full backtest, or set by operator
  &file_type=json
  &api_key=<FRED_API_KEY>
```

- Returns observations with `date` and `value` fields
- TIPS yields are published with a **1-day lag** (yesterday's close published today afternoon ET)
- This is acceptable — the strategy's regime filter evaluates at 01:00 UAE, which is well after FRED publishes the prior day's value

### Rate limit

- 120 requests/minute on free tier
- We use 1 request/day
- Free tier also has per-day limits; we use 1/day so fine.

### Fallback

- If FRED fails, the system uses the last known TIPS value
- Real-time alternative: compute TIPS as `10Y nominal yield − 5Y5Y breakeven inflation` (both available from FRED with same lag)
- For v1, the lagged `DFII10` is sufficient

> **Storage note:** TIPS data is stored in the `daily_indicators` table under `indicator='TIPS10Y'` (not `'TIPS'`). The 20-day change is stored in `extra_json` as `tips_20d_change`. The canonical DDL lives in `ARCHITECTURE.md` §3.

### Implementation: `data/fred_client.py`

```python
# Sketch
import httpx

class FredClient:
    BASE_URL = "https://api.stlouisfed.org/fred/series/observations"

    def __init__(self, api_key: str):
        self.api_key = api_key

    async def get_series(self, series_id: str, start_date: str) -> list[dict]:
        params = {
            "series_id": series_id,
            "observation_start": start_date,
            "file_type": "json",
            "api_key": self.api_key,
        }
        async with httpx.AsyncClient() as client:
            resp = await client.get(self.BASE_URL, params=params, timeout=10.0)
            resp.raise_for_status()
            return resp.json()["observations"]
```

---

## 5. FMP (Economic Event Calendar)

### API endpoint

```
https://financialmodelingprep.com/stable/economic-calendar
  ?from=2026-08-01
  &to=2026-12-31
  &apikey=<FMP_API_KEY>
```

Note: as of 2026, FMP's stable endpoint is `/stable/economic-calendar`. The legacy `/api/v3/economic_calendar` may still work but is deprecated. The system tries stable first, falls back to v3 on failure.

- Returns array of events: `date`, `time` (event's local zone), `country`, `event`, `impact`, `previous`, `estimate`, `actual`
- We filter to USD events with high impact (FOMC, CPI, NFP, PCE, etc.)

### Rate limit

- Free tier: 250 API calls/day
- We use 1 call/day → 30/month. Well within limits.

### Time zone handling

- FMP returns event times in the event's local time zone (typically US/Eastern for USD events)
- We need them in UAE (UTC+4) for the strategy's pre-event block windows
- Conversion: ET → UAE is +8 hours (during EDT) or +9 hours (during EST). Use `zoneinfo` to handle DST correctly.
- Stored as ISO date + HH:MM string in UAE time

### Fallback

**Critical:** if FMP API is unavailable, the system must not stop working. The strategy needs event timing to block entries correctly.

Fallback chain (in order):
1. **FMP API** (primary)
2. **Local `events.json`** (manually maintained) — if file exists and has events for the requested date range, use those
3. **Pattern-based generation** (last resort) — for events with predictable schedules:
   - FOMC: 8 fixed dates per year, listed in `events.json` under a "fomc_2026" key (user-maintained annually)
   - NFP: first Friday of each month
   - CPI: ~10th–13th of each month (varies; user can override in `events.json`)
   - PCE: last week of each month
4. **Empty result with WARNING** — if all sources fail, log a warning and the strategy operates without event filtering (degraded mode)

### Implementation: `data/events.py`

```python
# Sketch
from datetime import date

class EventCalendarFetcher:
    def __init__(self, fmp_client: FmpClient, fallback_path: Path):
        self.fmp = fmp_client
        self.fallback_path = fallback_path

    async def get_events(self, start: date, end: date) -> list[Event]:
        try:
            events = await self._from_fmp(start, end)
            if events:
                return events
        except FmpError as e:
            log.warning(f"FMP fetch failed: {e}; trying fallback")

        events = self._from_local_json(start, end)
        if events:
            return events

        events = self._from_patterns(start, end)
        if events:
            log.warning("Using pattern-based event generation (less reliable)")
            return events

        log.error("All event calendar sources failed")
        return []
```

### Local `events.json` format

```json
{
  "fomc_2026": [
    {"date": "2026-01-28", "time_et": "14:00"},
    {"date": "2026-03-18", "time_et": "14:00"},
    {"date": "2026-04-29", "time_et": "14:00"},
    {"date": "2026-06-17", "time_et": "14:00"},
    {"date": "2026-07-29", "time_et": "14:00"},
    {"date": "2026-09-16", "time_et": "14:00"},
    {"date": "2026-11-04", "time_et": "14:00"},
    {"date": "2026-12-16", "time_et": "14:00"}
  ],
  "overrides": [
    {"date": "2026-07-15", "time_uae": "16:30", "type": "CPI", "name": "June CPI"}
  ]
}
```

This file is checked in to the repo. User updates it when FOMC announces new dates or when CPI/NFP dates shift.

---

## 6. Cadence and Scheduling

All jobs in UAE time (UTC+4). Detailed in `ARCHITECTURE.md` §7; summarized here for data-pipeline reference:

| Job | Cron | Source | Stored in | Notes |
|---|---|---|---|---|
| `ingest_4h_candles` | 04:05, 08:05, 12:05, 16:05, 20:05, 00:05 UAE | OANDA | `candles` | 5-min offset from candle close to ensure final value is settled |
| `ingest_daily` | 01:00 UAE | yfinance (DXY, VIX), FRED (TIPS) | `daily_indicators` | Fetch previous day's data |
| `ingest_events` | 01:30 UAE | FMP (with fallbacks) | `events` | Fetch next 30 days |
| `eval_regime` | 01:15 UAE | (compute) | `regime_state` | Runs after `ingest_daily` |
| `eval_signal` | 04:10, 08:10, 12:10, 16:10, 20:10, 00:10 UAE | (compute) | `signals`, `positions` | Runs after each `ingest_4h_candles` |

Intraday account state fetches (live mode only):
- `account_state` every 60s
- `positions` every 60s
- `pricing` every 60s (dashboard only; strategy doesn't need intra-candle pricing)

---

## 7. Data Validation

Each ingestion step validates its data before storing. A bad fetch doesn't pollute the database.

### 4H candle validation

| Check | Rule | On failure |
|---|---|---|
| Required fields | `time, open, high, low, close, volume` all present | Drop the candle, log WARNING |
| OHLC consistency | `low ≤ open, close ≤ high` | Drop the candle, log WARNING |
| Sanity range | `1000 ≤ close ≤ 10000` (gold per oz) | Drop the candle, log WARNING |
| No duplicates | `(instrument, granularity, timestamp)` is unique | Skip insert (idempotent) |
| Continuity | Gap > 2 candles from previous timestamp | Log WARNING, continue |

### Daily indicator validation

| Indicator | Sanity range | Staleness threshold |
|---|---|---|
| DXY | 70–130 | 5 days |
| TIPS real yield | -3% to +5% | 5 days |
| VIX | 5–100 | 5 days |

If a value is outside sanity range, drop and log WARNING. If data is older than staleness threshold, mark as stale and log CRITICAL.

### Event validation

- Date is a valid ISO date
- Time is HH:MM in 24-hour format
- Type is one of: FOMC, CPI, NFP, PCE, ECB
- Country is US or EU (we don't care about other events)

---

## 8. Error Handling and Fallbacks

Per-source retry policy:
- OANDA: 3 attempts, exponential backoff (2s, 4s, 8s)
- yfinance: 3 attempts, exponential backoff (5s, 15s, 30s) — more lenient because yfinance is flaky
- FRED: 3 attempts, exponential backoff (2s, 4s, 8s)
- FMP: 3 attempts, exponential backoff (2s, 4s, 8s)

Per-source circuit breaker (prevents hammering a downed service):
- After 3 consecutive failures → open circuit for 15 minutes
- During open: skip the call, use last known good value (with `stale_since` flag)
- After 15 min → try once; if success, close circuit; if fail, re-open for 30 minutes

Critical data missing:
- 4H candle missing for current 4H period → wait 5 minutes and retry. If still missing after 3 retries, alert via Telegram (Phase 4) and skip the signal evaluation for that period.
- Daily indicator missing at 01:00 UAE → retry every 30 minutes until 06:00 UAE. If still missing, alert.
- Event missing → fallback to local JSON / pattern generation (per §5)

All failures logged to `audit_log` with component `INGEST` and full context.

---

## 9. Backfill (for Backtesting)

The backtest engine needs 16 years of 4H XAU_USD candles. Initial backfill is a one-time job that:

1. Loops backwards from today in 5,000-candle chunks
2. Stores each chunk in `candles`
3. Validates continuity (no gaps)
4. If the `candles` continuity check fails for any range, fetch the missing range from `yfinance GC=F` (4H) and merge before re-checking. This handles any OANDA history gaps for older XAU/USD periods.
5. Reports progress to `audit_log`
6. Estimated duration: ~30 seconds (5 paginated requests × ~6s each)

If a gap is detected after the yfinance fallback, log `CRITICAL` and re-fetch the affected range; halt backfill if 3 consecutive gaps occur (signals a deeper data-availability issue worth investigating before continuing).

For the daily indicators, backfill is shorter:
- DXY: 16 years of daily = ~4,000 data points
- TIPS: 16 years = ~4,000 data points
- VIX: 16 years = ~4,000 data points
- Each takes ~5 seconds

The backfill is triggered manually before the first backtest run:
```bash
docker-compose exec backend python -m mrg.jobs.backfill
```

Backfill is resumable: on restart, it queries `SELECT MAX(timestamp) FROM candles WHERE instrument='XAU_USD' AND granularity='H4'` and resumes from there. If no rows, it starts from `start_date`.

After initial backfill, only incremental ingestion runs.

---

## 10. Storage Recap

Schema is in `ARCHITECTURE.md` §3. Data-pipeline-specific notes:

- **Indexes:** all tables have indexes on the date/timestamp column used for queries
- **No compression:** SQLite is fine for our scale (~30K candles + 20K daily indicators + a few hundred events + ~1000 signals/year + ~100 trades/year)
- **WAL mode:** enabled in `db.py` for better concurrent read performance (matters once the dashboard is reading while ingestion is writing)
- **Vacuum:** monthly `VACUUM` to reclaim space (Phase 4)

---

## 11. Testing

| What | How |
|---|---|
| OANDA client | `pytest` + `respx` (HTTP mock) — fake responses for each endpoint |
| yfinance client | `pytest` + monkeypatch `yf.Ticker` |
| FRED client | `pytest` + `respx` |
| FMP client | `pytest` + `respx` |
| Event fallback chain | Unit test each path (FMP success, FMP fail + JSON success, FMP fail + JSON fail + pattern success, all fail) |
| Data validation | Unit tests for each check (OHLC consistency, sanity range, etc.) |
| Backfill | Integration test with mocked OANDA — verify all candles stored, no duplicates, continuity checks pass |
| Time zone conversion | Unit tests at DST boundaries (e.g., FOMC at 14:00 ET on a date near DST transition) |

---

## 12. Cost Recap

| Source | Free tier | Our usage | Headroom |
|---|---|---|---|
| OANDA v20 | Unlimited with account | ~6 candles/day + ≈5,800 REST fetches/day (4 endpoints × 60s × 24h), well under 100/s cap | Massive |
| yfinance | Unofficial, ~2,000 req/hr safe | 2 req/day | Massive |
| FRED | 120 req/min | 1 req/day | Massive |
| FMP | 250 req/day | 1 req/day | 249/day spare |

**No source is anywhere near its limit. Cost: $0/month.**

---

## 13. Open Questions

1. **FMP free tier stability** — FMP has changed its free tier before (shrunk it). If they cut the economic calendar endpoint, we have a 3-tier fallback (local JSON → pattern-based → degraded). Should be fine, but worth a periodic check.
2. **yfinance reliability over time** — yfinance is unofficial. If it breaks (Yahoo changes their HTML), we need to switch to a paid source. Polygon.io is the natural replacement (~$30/mo). Decision deferred until/unless yfinance breaks.
3. **TIPS real-time alternative** — 1-day lag is fine for the strategy. If we ever want real-time TIPS, the formula is `10Y nominal (DGS10) − 5Y5Y breakeven (T5YIE)`. Both available from FRED with same 1-day lag, so no real improvement. Documenting for completeness.
4. **Event timezone DST handling** — FMP returns event times in local zone. US/Eastern switches between EST and EDT. The system must convert correctly at DST boundaries. Implemented via `zoneinfo`. Tested explicitly.

---

**End of DATA_PIPELINE v0.3.** With this complete, Phase 0 implementation can begin. Every data source, endpoint, cadence, validation rule, and fallback is now specified.

## Changelog

### v0.2 → v0.3
| Change | Reason |
|---|---|
| Header version links bumped to STRATEGY v1.3 / PRD v0.4 / ARCHITECTURE v0.4; document version bumped to 0.3 | Cross-doc consistency with parallel v0.4 / v1.3 bumps |
| §1: added "Time zone handling" paragraph noting DST-safety of `alignmentTimezone=UTC` and pointing to `ARCHITECTURE.md` §8 | Make the time zone rules discoverable from the data-pipeline spec |
| §3 yfinance: added `get_history(symbol, years)` variant and noted that backfill uses `period="max"` as a fallback when `years` exceeds the symbol's available history | Support the `data/backfill.py` job (canonical module per `ARCHITECTURE.md` §1) |
| §4 FRED: replaced hardcoded `observation_start=2026-07-25` with `<backfill_start_date>` placeholder | Allow the same endpoint to be used for backfill (`2010-01-01`) and incremental fetches |
| §4: added storage footnote "TIPS data is stored under `indicator='TIPS10Y'`" | Make the canonical DDL mapping (in `ARCHITECTURE.md` §3) explicit from the data spec |
| §5 `events.json` example: listed all 8 FOMC dates for 2026 (was 3) | Avoid implying only 3 FOMC dates; user-maintained annual list should be complete |
| §9 Backfill: added step "if continuity check fails, fetch missing range from yfinance `GC=F` (4H) and merge before re-checking"; added "log CRITICAL and re-fetch on gap; halt after 3 consecutive gaps" | Match `STRATEGY.md` §3 fallback policy and prevent silently incomplete backfills |
| §12 Cost Recap: replaced "≈1,500 account fetches/day (live)" with "≈5,800 REST fetches/day (4 endpoints × 60s × 24h), well under 100/s cap" | Reflect 60s live polling for account / positions / pricing (per `ARCHITECTURE.md` §7 `live_poll`) |
| §13 Open Questions: removed #2 (OANDA streaming vs polling — deferred to v1.2+ per `STRATEGY.md` §15/§16) | Resolve and keep only genuinely still-open questions |

### v0.1 → v0.2
| Change | Reason |
|---|---|
| FMP endpoint moved to `/stable/economic-calendar` with v3 fallback note | Match FMP's current stable endpoint and document legacy path |
| Corrected OANDA REST rate limit to 100/s for established connections | Match OANDA's Best Practices guide |
| Added `alignmentTimezone=UTC&dailyAlignment=0&smooth=false` note on candle requests | Ensure UTC-aligned 4H candle boundaries (DST-safe) |
| Pinned `yfinance>=0.2.40` in `requirements.txt` | Reproducibility across Yahoo symbol-scheme changes |
| Documented backfill resumability via `SELECT MAX(timestamp)` | Allow restarts without re-fetching all history |
