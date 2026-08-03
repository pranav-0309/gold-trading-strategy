# MRG — Macro Regime Gold Trading System

A self-hosted, single-user trading system that runs the **TIPS-DXY Regime Gold Breakout** strategy on XAU/USD via OANDA, with end-to-end visibility (backtest → paper → live) through a Next.js dashboard.

**Codename:** `MRG`
**Version:** 1.0
**Asset:** XAU/USD (gold, CFD on OANDA UK)
**Broker:** OANDA UK (FCA), v20 REST API
**Time zone:** UAE (UTC+4)
**Status:** Planning complete, Phase 0 starting

---

## What it does

Gold isn't a generic asset — it's a macro instrument. This system:

1. Filters trading decisions by macro regime (real yields, USD, VIX)
2. Executes only on 4H breakout signals in the direction of the regime
3. Manages risk with ATR-based stops, time exits, and circuit breakers
4. Logs every decision with full context (so you can audit why every trade fired)
5. Runs the same code path for backtest, paper, and live — no spec drift

---

## Quick architecture

```
   Next.js Dashboard ──► FastAPI Backend ──► SQLite
                              │
                              ├──► OANDA v20 (XAU/USD, account, orders)
                              ├──► yfinance (DXY, VIX)
                              ├──► FRED (10Y TIPS real yield)
                              ├──► FMP (economic calendar)
                              └──► Telegram (alerts, Phase 4)
```

The strategy engine is **pure functions** shared by backtest, paper, and live. A `BrokerAdapter` interface abstracts the broker, so OANDA is just one implementation.

---

## Tech stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, APScheduler, SQLAlchemy, httpx |
| Frontend | Next.js 15, TypeScript, Tailwind v4, shadcn/ui, TradingView LWC, Recharts |
| Database | SQLite (WAL mode, persistent volume on Railway) |
| Deployment | Docker → Railway (Next.js + Python in one project) |
| Alerts | Telegram bot (Phase 4) |

**Cost:** $0 for data (all free sources), $5-10/mo for Railway hosting, $0 for OANDA Practice, $0 commissions on OANDA standard spreads.

---

## Project structure

```
mrg/
├── backend/              # Python (strategy, broker, data, jobs, API)
├── frontend/             # Next.js (dashboard)
├── docker-compose.yml    # Local dev
├── .env.example
├── README.md             # ← you are here
└── docs/                 # Full planning documentation
    ├── INDEX.md          # Start here for the doc map
    ├── STRATEGY.md       # Trading rules
    ├── PRD.md            # Product requirements
    ├── ARCHITECTURE.md   # Implementation design
    ├── DATA_PIPELINE.md  # Data sources + fallbacks
    ├── UI_DESIGN.md      # Dashboard design
    ├── BACKTEST.md       # Backtest engine
    ├── PAPER_TRADING.md  # Paper trading operations
    ├── LIVE_TRADING.md   # Live trading operations
    ├── OPERATIONS.md     # Runbook (restart, errors, backups)
    └── perplexity_chat/  # Original Perplexity research (reference)
```

---

## Documentation

**Start with [`docs/INDEX.md`](./docs/INDEX.md)** — it's the table of contents and reading-order guide.

| Document | What it covers |
|---|---|
| [`STRATEGY.md`](./docs/STRATEGY.md) | The trading rules (TIPS-DXY Regime Gold Breakout, v1.3) |
| [`PRD.md`](./docs/PRD.md) | What we're building (8 open questions resolved) |
| [`ARCHITECTURE.md`](./docs/ARCHITECTURE.md) | How it's built (modules, DDL, API, Docker, Railway) |
| [`DATA_PIPELINE.md`](./docs/DATA_PIPELINE.md) | All data sources, cadence, fallbacks |
| [`UI_DESIGN.md`](./docs/UI_DESIGN.md) | Dashboard design (pages, components, charts) |
| [`BACKTEST.md`](./docs/BACKTEST.md) | Rolling out-of-sample backtest engine |
| [`PAPER_TRADING.md`](./docs/PAPER_TRADING.md) | Paper trading operations |
| [`LIVE_TRADING.md`](./docs/LIVE_TRADING.md) | Live trading operations |
| [`OPERATIONS.md`](./docs/OPERATIONS.md) | Runbook (errors, restart, backups) |

Total planning: **~167 KB** of structured documentation.

---

## Build phases

| Phase | Goal | Status |
|---|---|---|
| 0 | Foundation: repo, OANDA client, data ingestion, Next.js shell | 🚧 Starting |
| 1 | Rolling out-of-sample backtest engine with regime-segmented reports | 📝 Planned |
| 2 | Paper trading on OANDA Practice (≥3 months / ≥30 trades) | 📝 Planned |
| 3 | Live trading (30-day shadow → sized → full) | 📝 Planned |
| 4 | Polish: alerts, logging, backups, runbook | 📝 Planned |

Each phase has an explicit gate that must pass before the next starts.

---

## Quick start

```bash
git clone <repo>
cd mrg
cp .env.example .env
# Edit .env with OANDA Practice API key, FMP key, FRED key, dashboard creds

docker-compose up --build
# Backend at http://localhost:8000  (API docs at /docs)
# Dashboard at http://localhost:3000

# Apply the canonical schema
docker-compose exec backend alembic upgrade head

# Run tests
docker-compose exec backend pytest

# Tail logs
docker-compose logs -f backend
```

## Phase 0 status

Phase 0 (Foundation) is complete. The dashboard renders the Overview page
(regime state, last 4H close, system health) backed by real OANDA Practice
data once `OANDA_API_KEY_PRACTICE` and `OANDA_ACCOUNT_ID_PRACTICE` are set
in `.env`. Until those keys are set, the dashboard renders with `null`
data fields and the API returns `degraded` health.

### Architecture

- **Backend** (`backend/`): Python 3.12 + FastAPI + SQLAlchemy 2.0 + Alembic
  + APScheduler + httpx + structlog. Async OANDA client with typed
  exceptions and UTC-aligned candle requests (`alignmentTimezone=UTC`,
  `dailyAlignment=0`, `smooth=false`).
- **Frontend** (`frontend/`): Next.js 15 (App Router) + TypeScript + Tailwind
  v4 + hand-picked shadcn-style primitives. Custom `/login` page posts to
  `POST /api/auth/login` which validates against `DASHBOARD_USERNAME` /
  `DASHBOARD_PASSWORD` env vars.
- **Database**: SQLite at `/data/mrg.db` with WAL mode.
- **Scheduler**: APScheduler (AsyncIOScheduler) on `Asia/Dubai` timezone:
  - `ingest_4h_candles` at 04:05, 08:05, 12:05, 16:05, 20:05, 00:05 UAE
  - `ingest_daily` at 01:00 UAE
  - `eval_regime` at 01:15 UAE
  - `ingest_events` at 01:30 UAE

### Phase 0 gate

The Phase 0 → Phase 1 gate is: "Dashboard renders real data from OANDA
Practice on the Overview page." Set the OANDA Practice credentials in
`.env`, then `docker-compose up --build` and visit `http://localhost:3000`.
On the Overview page, the Regime card, Last 4H Close card, and System
Health card populate from OANDA Practice data.

### What's NOT in Phase 0

- The backtest engine, paper-trading runner, live trading, and kill switch
  (Phases 1, 2, 3).
- A non-trivial login UI (the current `/login` page is a small form;
  a full shadcn-styled login flow is in Phase 2+).
- Equity, Backtest, Trades, Signals, Regime, Live, and Settings pages
  (next phases).

---

## Safety rails (highlights)

- **Same code path** for backtest, paper, live — no spec drift
- **Hard position size caps** in the strategy engine (not configurable from the UI)
- **Daily / weekly / monthly circuit breakers** that pause trading automatically
- **2-step kill switch** with type-to-confirm
- **Order idempotency** — every order has a UUID, OANDA rejects duplicates
- **5-minute reconciliation** — local state vs OANDA state, alerts on mismatch
- **30-day shadow mode** in live — daily-loss cap of $5 catches integration bugs before real money is at risk
- **FCA-regulated broker** (OANDA UK) with 20:1 leverage cap on gold, negative balance protection; FSCS-eligible deposits

---

## Origin

This started as a research question to an AI ("how would I build a trading algorithm for gold?"). The full Perplexity conversation that seeded the project is preserved at [`docs/perplexity_chat/chat.md`](./docs/perplexity_chat/chat.md) for reference. The strategy was then critically reviewed, refined (v1.0 → v1.1), and specified in full across 9 planning documents before any code was written.

The key adjustments from the original proposal:
- Donchian period 20 → 50 (less chopping)
- Volume filter removed (retail data unreliable)
- 3× ATR trail → 2× ATR (less stop-outs)
- Scale-in → trim (less risk at the worst moment)
- Added VIX to the regime filter (third macro driver)
- Added circuit breakers, event-day handling, rolling out-of-sample backtest
- Switched broker from MT5 to OANDA v20 REST
- Time zone formalized to UAE (UTC+4)
- Position sizing corrected for OANDA's unit convention (1 unit = 1 troy oz)
- Small Account Mode added (equity < $4,000): 0.1× ATR stop, single +1× ATR take-profit, 2% risk cap, trims disabled — a degraded but accessible variant of the strategy for users deploying at $200 (v1.2 → v1.3)

See `STRATEGY.md` §17 for the full changelog.

---

## License

Personal project. Not licensed for redistribution. The trading strategy and code are for the author's use only.

---

**Status:** 9 planning documents complete. Phase 0 (scaffold the repo) is next.
