# ARCHITECTURE — Gold Trading Platform (`MRG`)

**Document type:** Architecture / Detailed Design
**Status:** Pre-implementation
**Version:** 0.4
**Related:** [`STRATEGY.md`](./STRATEGY.md) (v1.3), [`PRD.md`](./PRD.md) (v0.4)

This document turns the PRD into a concrete, implementable design. It covers module structure, type definitions, database schema, API contracts, Docker setup, environment variables, state machines, and deployment topology.

---

## 1. Module Structure

Monorepo with two top-level packages: `backend/` (Python) and `frontend/` (Next.js).

```
mrg/
├── backend/
│   ├── Dockerfile
│   ├── pyproject.toml
│   ├── requirements.txt
│   └── src/mrg/
│       ├── main.py                # FastAPI app entry + scheduler start
│       ├── config.py              # Settings (env vars via pydantic-settings)
│       ├── db.py                  # SQLAlchemy engine + session factory
│       ├── models.py              # SQLAlchemy ORM models
│       ├── schemas.py             # Pydantic request/response schemas
│       ├── auth.py                # HTTP basic auth via env vars
│       ├── strategy/
│       │   ├── engine.py          # Core: regime, signal, sizing, exits (single source of truth)
│       │   ├── regime.py          # Daily regime state machine with 2-day hysteresis
│       │   ├── reports.py         # Equity-curve, drawdown, regime-coverage, monthly-heatmap generators
│       │   ├── indicators.py      # ATR, Donchian, SMA, etc.
│       │   └── backtest.py        # Rolling out-of-sample backtest runner
│       ├── broker/
│       │   ├── base.py            # BrokerAdapter Protocol
│       │   └── oanda.py           # OandaAdapter implementation
        │   ├── data/                 # Data ingestion and source clients (used across phases 0–2; first use is Phase 0 for initial backfill and live ingestion)
        │   │   ├── oanda_client.py    # Thin async wrapper over v20 REST
        │   │   ├── yfinance_client.py
        │   │   ├── fred_client.py
        │   │   ├── fmp_client.py
        │   │   ├── backfill.py        # One-time historical ingestion job (16y candles + daily indicators)
        │   │   └── events.py          # Event calendar fetcher (FMP + JSON fallback)
        │   ├── jobs/
        │   │   ├── scheduler.py       # APScheduler wiring
        │   │   ├── ingest_candles.py  # 4H XAU_USD candles
        │   │   ├── ingest_daily.py    # DXY, TIPS, VIX
        │   │   ├── ingest_events.py   # FMP events
        │   │   ├── eval_regime.py     # Daily regime evaluation
        │   │   ├── eval_signal.py     # 4H signal evaluation
        │   │   ├── reconcile.py       # Local vs OANDA state compare
        │   │   └── close_stale.py     # Time-stop and stale-position cleanup
        │   ├── api/
        │   │   ├── health.py
        │   │   ├── overview.py
        │   │   ├── equity.py
        │   │   ├── backtest.py
        │   │   ├── trades.py
        │   │   ├── signals.py
        │   │   ├── regime.py
        │   │   ├── live.py
        │   │   └── settings.py
        │   ├── alerts/
        │   │   └── telegram.py
        │   └── utils/
        │       ├── time.py            # UAE ↔ UTC helpers
        │       ├── logging.py         # Structured JSON logging
        │       └── ids.py             # UUID / idempotency keys
        ├── cli/
        │   └── run_backtest.py     # CLI entry: `python -m mrg.cli.run_backtest --config ...`
├── frontend/
│   ├── Dockerfile
│   ├── package.json
│   ├── next.config.ts
│   ├── tailwind.config.ts
│   └── src/
│       ├── app/
│       │   ├── layout.tsx
│       │   ├── page.tsx           # Overview
│       │   ├── equity/page.tsx
│       │   ├── backtest/page.tsx
│       │   ├── trades/page.tsx
│       │   ├── signals/page.tsx
│       │   ├── regime/page.tsx
│       │   ├── live/page.tsx
│       │   ├── settings/page.tsx
│       │   └── login/page.tsx
│       ├── components/
│       │   ├── layout/{TopBar,Sidebar,Footer}.tsx
│       │   ├── charts/{PriceChart,EquityCurve,DrawdownChart,MonthlyHeatmap}.tsx
│       │   ├── kill-switch/{KillButton,ConfirmDialog,TypeToConfirm}.tsx
│       │   ├── tables/TradeTable.tsx
│       │   └── forms/SettingForm.tsx
│       ├── lib/{api,auth,utils}.ts
│       └── types/api.ts
├── docker-compose.yml             # Local dev
├── .env.example
├── .gitignore
├── README.md
└── docs/
    ├── STRATEGY.md
    ├── PRD.md
    └── ARCHITECTURE.md (this file)
```

---

## 2. Key Types (Python)

All types live in `backend/src/mrg/strategy/engine.py` (for trading types) and `backend/src/mrg/models.py` (for DB types). Pydantic is used for runtime validation.

```python
# strategy/engine.py

from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, date
from enum import Enum
from typing import Literal

class RegimeState(str, Enum):
    BULL = "BULL"
    BEAR = "BEAR"
    MIXED = "MIXED"

class Side(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"

class SignalType(str, Enum):
    ENTRY = "ENTRY"
    TRIM_1 = "TRIM_1"      # +1× ATR
    TRIM_2 = "TRIM_2"      # +2× ATR
    STOP = "STOP"
    TIME_EXIT = "TIME_EXIT"
    REGIME_EXIT = "REGIME_EXIT"

@dataclass(frozen=True)
class Candle:
    timestamp: datetime       # UTC
    open: float
    high: float
    low: float
    close: float
    volume: int

@dataclass(frozen=True)
class DailyIndicators:
    date: date                # UAE date
    tips_real_yield: float    # in %
    tips_20d_change: float    # in % points
    dxy_close: float
    dxy_50sma: float
    vix_close: float
    vix_5d_change: float

@dataclass(frozen=True)
class RegimeEvaluation:
    state: RegimeState
    tips_bullish: bool
    dxy_bullish: bool
    vix_bullish: bool
    persistent_days: int      # for hysteresis

@dataclass(frozen=True)
class Signal:
    type: SignalType
    side: Side
    timestamp: datetime       # UTC
    price: float
    units: int
    reason: str
    context: dict             # regime, ATR, all relevant numbers

@dataclass
class Position:
    id: str
    side: Side
    units: int                # original entry units
    remaining_units: int
    entry_price: float
    entry_time: datetime
    initial_stop: float
    current_stop: float
    trim_count: int           # 0, 1, or 2
    unrealized_pnl: float

@dataclass
class Account:
    balance: float
    currency: str
    margin_used: float
    margin_available: float
    unrealized_pnl: float
```

---

## 3. Database Schema (SQLite DDL)

Single file at `/data/mrg.db` (Railway persistent volume).

```sql
-- Candles (4H XAU_USD; can extend to other instruments/granularities)
CREATE TABLE candles (
    instrument   TEXT NOT NULL,           -- e.g. 'XAU_USD'
    granularity  TEXT NOT NULL,           -- e.g. 'H4'
    timestamp    TEXT NOT NULL,           -- ISO8601 UTC
    open         REAL NOT NULL,
    high         REAL NOT NULL,
    low          REAL NOT NULL,
    close        REAL NOT NULL,
    volume       INTEGER NOT NULL,
    PRIMARY KEY (instrument, granularity, timestamp)
);
CREATE INDEX idx_candles_ts ON candles(instrument, granularity, timestamp);

-- Daily indicators
CREATE TABLE daily_indicators (
    indicator     TEXT NOT NULL,          -- 'DXY' | 'TIPS10Y' | 'VIX'
    date          TEXT NOT NULL,          -- ISO8601 date
    value         REAL NOT NULL,
    extra_json    TEXT,                   -- e.g. dxy_50sma, tips_20d_change
    stale_since   TEXT,                   -- ISO8601 timestamp; set when source data is older than staleness threshold (DATA_PIPELINE §7)
    PRIMARY KEY (indicator, date)
);

-- Economic events
CREATE TABLE events (
    date          TEXT NOT NULL,
    time_uae      TEXT NOT NULL,          -- 'HH:MM'
    type          TEXT NOT NULL,          -- 'FOMC' | 'CPI' | 'NFP' | 'PCE' | 'ECB'
    name          TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    PRIMARY KEY (date, type)
);

-- Daily regime evaluations
CREATE TABLE regime_state (
    date              TEXT NOT NULL,
    state             TEXT NOT NULL,      -- 'BULL' | 'BEAR' | 'MIXED'
    tips_bullish      INTEGER NOT NULL,
    dxy_bullish       INTEGER NOT NULL,
    vix_bullish       INTEGER NOT NULL,
    persistent_days   INTEGER NOT NULL,
    tips_value        REAL NOT NULL,
    dxy_value         REAL NOT NULL,
    dxy_sma           REAL NOT NULL,
    vix_value         REAL NOT NULL,
    vix_5d_change     REAL NOT NULL,      -- VIX 5-day change (used in regime condition #3)
    tips_20d_change   REAL NOT NULL,      -- TIPS real-yield 20-day change (used in regime condition #1)
    PRIMARY KEY (date)
);

-- Signals (fired and would-have-fired)
CREATE TABLE signals (
    id              TEXT PRIMARY KEY,     -- UUID
    timestamp       TEXT NOT NULL,        -- ISO8601 UTC
    type            TEXT NOT NULL,        -- SignalType
    side            TEXT NOT NULL,
    fired           INTEGER NOT NULL,     -- 0 or 1
    reason          TEXT NOT NULL,
    context_json    TEXT NOT NULL,        -- full debug context
    position_id     TEXT                  -- nullable
);

-- Positions
CREATE TABLE positions (
    id                  TEXT PRIMARY KEY,
    opened_at           TEXT NOT NULL,
    closed_at           TEXT,             -- null while open
    side                TEXT NOT NULL,
    original_units      INTEGER NOT NULL,
    remaining_units     INTEGER NOT NULL,
    entry_price         REAL NOT NULL,
    exit_price          REAL,
    initial_stop        REAL NOT NULL,
    current_stop        REAL NOT NULL,
    trim_count          INTEGER NOT NULL DEFAULT 0,
    realized_pnl        REAL,
    regime_at_entry     TEXT NOT NULL,
    regime_at_exit      TEXT
);

-- Trades (closed positions, denormalized for analytics)
CREATE TABLE trades (
    id                  TEXT PRIMARY KEY,
    position_id         TEXT NOT NULL,
    opened_at           TEXT NOT NULL,
    closed_at           TEXT NOT NULL,
    side                TEXT NOT NULL,
    units               INTEGER NOT NULL,
    entry_price         REAL NOT NULL,
    exit_price          REAL NOT NULL,
    pnl                 REAL NOT NULL,
    fees                REAL NOT NULL DEFAULT 0,
    r_multiple          REAL,             -- pnl / initial_risk_dollars
    regime_at_entry     TEXT NOT NULL,
    regime_at_exit      TEXT NOT NULL,
    exit_reason         TEXT NOT NULL,
    FOREIGN KEY (position_id) REFERENCES positions(id)
);
CREATE INDEX idx_trades_closed_at ON trades(closed_at);

-- Backtest runs
CREATE TABLE backtest_runs (
    id                  TEXT PRIMARY KEY,
    started_at          TEXT NOT NULL,
    completed_at        TEXT,
    status              TEXT NOT NULL,    -- 'RUNNING' | 'COMPLETED' | 'FAILED'
    config_json         TEXT NOT NULL,    -- date range, capital, rolling out-of-sample settings
    metrics_json        TEXT,             -- PF, win rate, max DD, Sharpe, etc.
    error_message       TEXT
);

-- Audit log
CREATE TABLE audit_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp       TEXT NOT NULL,
    component       TEXT NOT NULL,        -- 'STRATEGY' | 'BROKER' | 'INGEST' | 'JOB' | 'API'
    level           TEXT NOT NULL,        -- 'DEBUG' | 'INFO' | 'WARNING' | 'ERROR' | 'CRITICAL'
    message         TEXT NOT NULL,
    context_json    TEXT
);
CREATE INDEX idx_audit_ts ON audit_log(timestamp);

-- Settings (key-value store for runtime config)
CREATE TABLE settings (
    key             TEXT PRIMARY KEY,
    value           TEXT NOT NULL,        -- JSON-encoded
    updated_at      TEXT NOT NULL
);
```

---

## 4. Strategy Engine API

`strategy/engine.py` is the single source of truth. Same module is used by backtest, paper, and live. Pure functions where possible.

```python
# Public interface
def evaluate_regime(
    today: date,
    indicators_today: DailyIndicators,
    indicators_history: list[DailyIndicators],   # last 60 days
) -> RegimeEvaluation: ...

def evaluate_signal(
    candle: Candle,                             # latest closed 4H
    candle_history: list[Candle],               # last 200 4H candles
    position: Position | None,
    regime: RegimeEvaluation,
    upcoming_events: list[Event],
) -> Signal | None: ...

def compute_position_size(
    account_equity: float,
    atr: float,
    regime: RegimeEvaluation,
    risk_pct: float = 0.01,
    max_units_cap: int = 500,
    mode: Literal["full", "small_account"] = "full",
) -> int: ...    # returns units, floored at 1, capped at max_units_cap; selects small-account-mode sizing rule when mode="small_account"

def update_position(
    position: Position,
    candle: Candle,
    regime: RegimeEvaluation,
    mode: Literal["full", "small_account"] = "full",
) -> tuple[Position, Signal | None]: ...    # returns updated position and optional action; small_account mode disables trim structure
```

**Critical invariant:** this module is pure. No I/O, no DB calls, no broker calls. All I/O happens in the jobs layer that calls into it. This makes backtests deterministic and unit-testable.

---

## 5. Broker Adapter

```python
# broker/base.py
from typing import Protocol, Iterator
from datetime import datetime

class BrokerAdapter(Protocol):
    def get_account(self) -> Account: ...
    def get_positions(self) -> list[Position]: ...
    def get_open_trades(self) -> list[dict]: ...
    def place_order(self, order: Order) -> OrderResult: ...
    def modify_order(self, order_id: str, **changes) -> OrderResult: ...
    def cancel_order(self, order_id: str) -> None: ...
    def close_all(self) -> CloseAllResult: ...
    def get_candles(self, instrument: str, granularity: str, count: int) -> list[Candle]: ...
    def stream_pricing(self, instruments: list[str]) -> Iterator[PriceTick]: ...
```

`OandaAdapter` implements this against OANDA v20 REST. Idempotency: every order has a UUID stored as OANDA's `clientExtensions` tag; OANDA rejects duplicates. Reconciliation: `reconcile.py` calls `get_positions()` and `get_open_trades()` every 5 min in live mode and diffs against the local `positions` table.

Note: OANDA's streaming pricing endpoint (SSE) uses a different host: `stream-fxpractice.oanda.com` (practice) or `stream-fxtrade.oanda.com` (live). v1 uses polling on the REST endpoint, so this is informational for v1.2+ streaming.

---

## 6. FastAPI Endpoints

All endpoints require HTTP basic auth (env-var creds) except `/api/health`.

| Method | Path | Purpose | Returns |
|---|---|---|---|
| GET | `/api/health` | Liveness + component status | `{status, db, oanda, last_candle_age_s, last_eval_at}` |
| GET | `/api/overview` | Dashboard home | regime state, last close, P&L today/week/month, open positions, system health |
| GET | `/api/equity` | Equity curve | timeseries of account equity, drawdown, monthly returns |
| GET | `/api/backtest/runs` | List past runs | array of run summaries |
| POST | `/api/backtest/runs` | Start new run | run id (returns 202 Accepted; run is async) |
| GET | `/api/backtest/runs/{id}` | Run details | config, metrics, equity curve, regime coverage |
| GET | `/api/trades` | Trade log | filterable list (by date, side, regime) |
| GET | `/api/signals` | Signal log | all signals with full context |
| GET | `/api/regime` | Regime history | daily state + indicator overlays |
| GET | `/api/live/positions` | Open positions (live mode) | positions with live P&L |
| GET | `/api/live/account` | Account state | balance, margin, unrealized P&L |
| POST | `/api/live/close-all` | Kill switch | closes all positions, returns close result |
| GET | `/api/settings` | Current settings | all settings |
| PUT | `/api/settings` | Update settings | updated settings, writes to audit log |

Authentication: `Authorization: Basic base64(username:password)`. FastAPI middleware checks against env vars. On failure, returns 401. The Next.js dashboard stores creds in `localStorage` and includes them on every request.

---

## 7. Job Scheduling (APScheduler)

All times in `Asia/Dubai` (UAE, UTC+4).

| Job | Trigger | Action |
|---|---|---|
| `ingest_4h_candles` | Cron, aligned to 4H boundaries: 04:05, 08:05, 12:05, 16:05, 20:05, 00:05 UAE | Fetch latest `XAU_USD` H4 candle from OANDA, store |
| `ingest_daily` | Cron, 01:00 UAE daily | Fetch DXY, TIPS, VIX for previous day, store |
| `ingest_events` | Cron, 01:30 UAE daily | Fetch next 30 days of events from FMP, store |
| `eval_regime` | Cron, 01:15 UAE daily (after `ingest_daily`) | Call `evaluate_regime`, store to `regime_state` table |
| `eval_signal` | Cron, 5 min after each `ingest_4h_candles` (04:10, 08:10, 12:10, 16:10, 20:10, 00:10 UAE) | Call `evaluate_signal` against the just-fetched candle; may emit a `Signal` and place/modify orders in live mode |
| `reconcile` | Interval, every 5 min (live mode only) | Compare local `positions` to OANDA state, alert on mismatch |
| `live_poll` | Interval, every 60s (live mode only) | Poll OANDA account / positions / pricing to keep `/api/overview`, `/api/live/*`, and reconciliation inputs fresh |
| `close_stale` | Cron, every 4H, offset +1 min from candle fetch | Check time-stops on open positions, close if needed |
| `daily_backup` | Cron, 02:00 UAE daily (Phase 4) | Snapshot SQLite to off-platform location |

Each job is idempotent and re-entrant. A run is skipped if the previous one is still in flight (per-job lock).

---

## 8. Time Zone Handling

- All internal logic: `Asia/Dubai` (UTC+4)
- OANDA API: returns UTC timestamps (RFC3339). Convert at the boundary.
- yfinance: returns naive datetimes in exchange local time. Convert to UAE.
- FRED: dates in US/Eastern. Convert to UAE.
- Scheduler: `apscheduler` initialized with `timezone="Asia/Dubai"`. All `CronTrigger(...)` calls use UAE time.
- Frontend: stores timestamps as ISO8601 UTC, displays in UAE via `Intl.DateTimeFormat`.

```python
# utils/time.py
from zoneinfo import ZoneInfo
from datetime import datetime, timezone

UAE = ZoneInfo("Asia/Dubai")
UTC = timezone.utc

def now_utc() -> datetime:
    return datetime.now(UTC)

def to_uae(dt: datetime) -> datetime:
    return dt.astimezone(UAE)

def to_utc(dt: datetime) -> datetime:
    return dt.astimezone(UTC)

def uae_today() -> date:
    return datetime.now(UAE).date()
```

---

## 9. Environment Variables

Defined in `.env` (local) and Railway env vars (prod). `.env.example` is checked in.

| Variable | Required | Default | Description |
|---|---|---|---|
| `MODE` | yes | `paper` | `paper` or `live` |
| `OANDA_API_KEY_PRACTICE` | yes (live mode) | — | OANDA Practice API key |
| `OANDA_ACCOUNT_ID_PRACTICE` | yes (live mode) | — | OANDA Practice account ID |
| `OANDA_API_KEY_LIVE` | yes (live mode) | — | OANDA Live API key |
| `OANDA_ACCOUNT_ID_LIVE` | yes (live mode) | — | OANDA Live account ID |
| `OANDA_API_URL` | no | derived | Derived from `MODE`: `https://api-fxpractice.oanda.com` if `MODE=paper`, `https://api-fxtrade.oanda.com` if `MODE=live`. Not a separate env var. |
| `DASHBOARD_USERNAME` | yes | — | Basic auth user |
| `DASHBOARD_PASSWORD` | yes | — | Basic auth password (use a secret manager) |
| `FMP_API_KEY` | yes | — | Financial Modeling Prep API key |
| `FRED_API_KEY` | yes | — | FRED API key for 10Y TIPS real yield (DFII10) |
| `DATABASE_URL` | no | `sqlite:////data/mrg.db` | SQLAlchemy DB URL |
| `LOG_LEVEL` | no | `INFO` | DEBUG / INFO / WARNING / ERROR |
| `LOG_JSON` | no | `true` | Structured JSON logs in prod |
| `TELEGRAM_BOT_TOKEN` | Phase 4 | — | Telegram bot token |
| `TELEGRAM_CHAT_ID` | Phase 4 | — | Telegram chat ID for alerts |
| `BACKUP_DESTINATION` | Phase 4 | — | Off-platform backup location (e.g., S3 bucket) |
| `PORT` | no | `8000` | FastAPI bind port |

**Mode selection:** `MODE` env var (`paper` or `live`) determines which key pair is used and which base URL is selected. The same `OandaAdapter` works for both modes; only the credentials and URL differ.

Secrets are never logged. The `Settings` class (pydantic-settings) reads env vars on startup and validates that required ones are present.

---

## 10. Docker Setup

### Local dev (`docker-compose.yml`)

```yaml
version: "3.9"
services:
  backend:
    build: ./backend
    env_file: .env
    volumes:
      - ./data:/data          # SQLite persistent volume
    ports:
      - "8000:8000"

  frontend:
    build: ./frontend
    env_file: .env
    environment:
      - NEXT_PUBLIC_API_URL=http://localhost:8000
      - NEXT_PUBLIC_DASHBOARD_USERNAME=${DASHBOARD_USERNAME}
    ports:
      - "3000:3000"
    depends_on:
      - backend
```

### Production (Railway)

Two services in a Railway project:
- `mrg-backend` — Dockerfile from `backend/Dockerfile`, persistent volume mounted at `/data`
- `mrg-frontend` — Dockerfile from `frontend/Dockerfile`, environment points `NEXT_PUBLIC_API_URL` to the backend's Railway URL

Each service has its own env vars set in the Railway UI. Persistent volume is created on the backend service via Railway's Volume UI and mounted at `/data`.

### Backend Dockerfile (sketch)

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ ./src/
ENV PYTHONPATH=/app/src
EXPOSE 8000
CMD ["uvicorn", "mrg.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

### Frontend Dockerfile (sketch)

```dockerfile
FROM node:20-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci

FROM node:20-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:20-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
COPY --from=builder /app/.next ./.next
COPY --from=builder /app/public ./public
COPY --from=builder /app/package.json ./package.json
COPY --from=builder /app/node_modules ./node_modules
EXPOSE 3000
CMD ["npm", "start"]
```

---

## 11. State Machines

### Position state machine

```
                       ┌──────────────┐
                       │   FLAT       │
                       └──────┬───────┘
                              │ signal ENTRY
                              ▼
                  ┌──────────────────────┐
                  │   LONG (trim 0)      │
                  │ units: full          │
                  │ stop: initial        │
                  └────┬─────────┬───────┘
                       │ +1×ATR  │ stop / time / regime exit
                       ▼         │
            ┌──────────────────────┐
            │   LONG (trim 1)      │
            │ units: ⅔             │
            │ stop: breakeven      │
            └────┬─────────┬───────┘
                 │ +2×ATR  │ stop / time / regime exit
                 ▼         │
          ┌──────────────────────┐
          │   LONG (trim 2)      │
          │ units: ⅓             │
          │ stop: entry+1×ATR    │
          └────┬─────────┬───────┘
               │ +trail  │ stop / time / regime exit
               ▼         ▼
        ┌──────────────────────┐
        │   TRAILING           │
        │ stop: 2×ATR trail    │
        └────┬─────────────────┘
             │ any exit
             ▼
        ┌──────────────┐
        │   FLAT       │
        └──────────────┘
```

Implemented as plain Python transitions, not a library. Each transition is a function that takes the current state + new candle and returns the new state + any side-effect signals.

**Small-account mode alternative path:** when `mode == "small_account"` (equity < $4,000 per `STRATEGY.md` §7), the trim structure is disabled and the position state machine simplifies to `FLAT → LONG → TP at +1× ATR → FLAT` — no intermediate trim states, no trailing chandelier, no 2× ATR trail. The `mode` parameter on `update_position` (see §4) selects which path the engine takes. Small-account-mode backtest gate is in `BACKTEST.md` §15.5/§15.6.

### Regime state machine

```
BULL ←→ MIXED ←→ BEAR
(with 2-day hysteresis: state must persist for 2 daily evaluations)
```

Implemented in `strategy/regime.py` as a small class that tracks the last 2 daily evaluations and only emits a state change when both match.

---

## 12. Reconciliation Logic

Every 5 minutes in live mode:

1. Call `oanda.get_positions()` and `oanda.get_open_trades()`
2. Compare to local `positions` table (filtered to `closed_at IS NULL`)
3. Three possible mismatches:
   - **Local has position, OANDA doesn't** → position was closed externally (manual via fxTrade). Update local `positions.closed_at`, log warning, alert via Telegram.
   - **OANDA has position, local doesn't** → order filled but local update failed. Insert local row, log critical, alert via Telegram.
   - **Both have position, but units or SL differ** → update local to match OANDA, log warning, alert via Telegram.
4. All mismatches logged to `audit_log` with full diff.

---

## 13. Error Handling

- All external API calls wrapped in `tenacity` retry with exponential backoff (3 attempts, base 2s, max 10s)
- Critical errors (order failure, reconciliation mismatch): `CRITICAL` log + Telegram alert
- Non-critical errors (single candle fetch fail): `WARNING` log, retry next cycle
- All exceptions in jobs caught and logged; one bad candle doesn't crash the scheduler
- FastAPI returns structured errors: `{error: str, code: str, request_id: str}`
- OANDA API errors: map to typed exceptions (`OandaAuthError`, `OandaRateLimitError`, `OandaOrderError`) so the strategy layer can decide whether to retry or give up

---

## 14. Testing Strategy

| Layer | Tool | What's tested |
|---|---|---|
| Indicators (ATR, Donchian, SMA) | `pytest` | Known-input → known-output |
| Strategy engine (regime, signal, sizing) | `pytest` | Hand-crafted scenarios, golden outputs |
| Backtest reproducibility | `pytest` | Same data → identical metrics every run |
| Broker adapter (OandaAdapter) | `pytest` + `respx` (HTTP mock) | Each REST call against mocked responses |
| API endpoints | `pytest` + `httpx.AsyncClient` | Status codes, auth, response shapes |
| Time zone handling | `pytest` | Edge cases at UTC ↔ UAE boundaries (DST-safe via `zoneinfo`) |
| Frontend components | `vitest` + `@testing-library/react` | Render, props, interactions |
| End-to-end smoke | Manual | One full happy-path: backtest → paper trade → kill switch |

Coverage target: 80%+ on `strategy/`, `broker/`, `data/`. Lower on `api/` and `alerts/` (mostly plumbing).

---

## 15. Logging

Structured JSON via `structlog`. Each log line:
```json
{
  "ts": "2026-08-01T14:00:00.123+04:00",
  "level": "INFO",
  "component": "STRATEGY",
  "event": "signal_evaluated",
  "context": {
    "signal_type": "ENTRY",
    "side": "LONG",
    "fired": true,
    "regime": "BULL",
    "atr": 42.5,
    "units": 17,
    "price": 2384.52
  }
}
```

Logs go to stdout (Railway captures to its log dashboard) and to `/data/logs/mrg.log` (rotated daily, retained 30 days). In dev, plain text via `LOG_JSON=false`.

---

## 16. Local Dev Workflow

```bash
# 1. Clone and copy env template
cp .env.example .env
# Edit .env with OANDA Practice keys, FMP key, dashboard creds

# 2. Start everything
docker-compose up --build

# 3. Backend at http://localhost:8000 (API + docs at /docs)
# 4. Frontend at http://localhost:3000

# 5. Run tests
docker-compose exec backend pytest
docker-compose exec frontend npm test

# 6. Tail logs
docker-compose logs -f backend
```

`/docs` (FastAPI's auto-generated Swagger UI) is the fastest way to poke the API in dev. The dashboard is the user-facing surface.

---

## 17. Deployment Topology (Railway)

```
┌────────────────────────────────────────────────────────────┐
│                       Railway Project                       │
│                                                             │
│  ┌──────────────────────┐    ┌──────────────────────┐     │
│  │  mrg-backend         │    │  mrg-frontend        │     │
│  │  (Dockerfile)        │    │  (Dockerfile)        │     │
│  │  Python 3.12 + FastAPI│    │  Next.js 15          │     │
│  │  Port 8000           │◄──┤  Port 3000           │     │
│  │  Volume /data        │    │                      │     │
│  │  SQLite file         │    │  Static export       │     │
│  └──────────┬───────────┘    └──────────────────────┘     │
│             │                                                │
└─────────────┼────────────────────────────────────────────────┘
              │
              ▼
         ┌────────────┐
         │ OANDA v20  │
         │  API       │
         └────────────┘
```

- Backend URL (internal): e.g. `mrg-backend.up.railway.app`
- Frontend URL (public): e.g. `mrg.up.railway.app` (or custom domain)
- Frontend → Backend: same Railway private network (no public exposure of backend)
- Persistent volume: `/data` on the backend container, ~1 GB
- Auto-deploy: GitHub push to `main` triggers redeploy of both services

---

## 18. Open Questions (Architecture)

A few things to confirm during implementation:

1. **Frontend hosting on Railway** — Railway supports Next.js but the cold start is slower than Vercel. If responsiveness matters, split: Next.js on Vercel, Python on Railway. Default: both on Railway.
2. **SQLite WAL mode** — should be enabled for better concurrent read performance. Trivial to set in `db.py`.
3. **Telegram chat ID discovery** — need a one-time setup to find the chat ID. Will document in `OPERATIONS.md` (Phase 4).
4. **OANDA Practice → Live cutover** — separate API keys for practice and live. Both can be in env vars; `MODE` selects which is used. Switching `MODE=live` does not require code changes.
5. **First backtest duration** — 16 years of 4H candles from OANDA is ~9000 candles per fetch (OANDA limits to 5000 per request). Backtest will need to paginate. Implementation detail, not blocking.

---

**End of ARCHITECTURE v0.4.** Next step: Phase 0 (scaffold the repo) or `UI_DESIGN.md` (if you want to nail the dashboard design before code).

### v0.3 → v0.4
| Change | Reason |
|---|---|
| Header version links bumped to STRATEGY v1.3 / PRD v0.4; document version bumped to 0.4 | Cross-doc consistency with parallel v0.4 / v1.3 / v0.5 bumps |
| `mode: Literal["full", "small_account"]` added to `compute_position_size` and `update_position` signatures in §4 | Per `BACKTEST.md` §15.3 — small-account mode needs explicit threading through the engine API |
| `regime_state` table gained `vix_5d_change REAL` and `tips_20d_change REAL` columns | Match the regime conditions defined in `STRATEGY.md` §5 (VIX 5-day change, TIPS 20-day change) |
| `daily_indicators` table gained `stale_since TEXT` column | Track indicator staleness explicitly instead of burying it in `extra_json` (canonical schema, per `DATA_PIPELINE.md` §3/§7/§10) |
| `eval_signal` split into its own scheduler row (was bundled into `ingest_4h_candles`); added `live_poll` row for 60s account/positions/pricing polling in live mode | Align scheduler with the live-mode 60s polling cadence and make signal evaluation independently observable |
| §11 Position state machine: added small-account-mode alternative path note (`FLAT → LONG → TP at +1× ATR → FLAT`, no trims) | Make small-account mode visible in the architecture diagram, not only in STRATEGY.md |
| Added `strategy/regime.py`, `strategy/reports.py`, `data/backfill.py`, `cli/run_backtest.py` to module tree | Match planned files in `STRATEGY.md` §12 and `OPERATIONS.md` §3 / §9 |
| §9 env var table: added `FRED_API_KEY` row | Document the FRED dependency on `DFII10` real yield (see `DATA_PIPELINE.md` §4) |
| §10 docker-compose: removed `NEXT_PUBLIC_DASHBOARD_PASSWORD=${DASHBOARD_PASSWORD}` line | Security: password must not be embedded in the frontend bundle; `/login` form handles both local and prod auth |
| `walk-forward` → `rolling out-of-sample` (kept reserved for future parameter-optimization feature) | Per cross-doc rule; reserve "walk-forward" for true parameter optimization in `STRATEGY.md` §16 v2 candidates |

### v0.2 → v0.3
| Change | Reason |
|---|---|
| Dual-key env var scheme (`*_PRACTICE` / `*_LIVE`) replaces single `OANDA_API_KEY`. `OANDA_API_URL` derived from `MODE`. Aligned with `LIVE_TRADING.md` §3.3. | Align credential and mode selection behavior across documents |


| Change | Reason |
|---|---|
| Added streaming host note (`stream-fxpractice.oanda.com` / `stream-fxtrade.oanda.com`) | Document OANDA SSE host separation from REST; v1 polls, v1.2+ may stream |
| Documented that `data/` package is used across phases 0–2, with first use in Phase 0 | Aligns `INDEX.md` Phase 0 tag for `DATA_PIPELINE.md` |
