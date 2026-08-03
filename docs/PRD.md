# PRD — Gold Trading Platform (codename `MRG`)

**Document type:** Product Requirements Document
**Status:** Open questions resolved, pre-implementation
**Version:** 0.5
**Owner:** Product (you)
**Related:** [`STRATEGY.md`](./STRATEGY.md) (v1.3) — the trading rules this product implements

---

## 1. Vision

A self-hosted, single-user trading system that runs the **TIPS-DXY Regime Gold Breakout** strategy on XAU/USD via OANDA, with end-to-end visibility: rolling out-of-sample backtest → paper trading → live trading, all observable through a Next.js dashboard, with hard safety rails and a one-click kill switch.

**One-line product description:** "A macro-regime-filtered gold breakout system you can actually trust, with full visibility into every decision it makes."

---

## 2. Problem

Generic gold trading strategies fail because:
- They use the same indicators (RSI, MA crosses) as everyone else
- They don't account for gold's macro drivers (real yields, DXY, VIX)
- They have no visibility — you can't tell why a trade fired
- They can't be safely walked from paper to live without behavior changes

This product solves all four by:
- Encoding the macro drivers as a regime filter
- Logging every signal decision with full context
- Using the same code path for backtest, paper, and live
- Hard-coding safety rails that can't be bypassed

---

## 3. Goals & Non-Goals

### v1 goals
1. Walk-forward backtest of the v1.3 strategy across 2010–2026 with regime-segmented reports (the v1 method is rolling out-of-sample; "walk-forward" here is shorthand)
2. Paper trading on OANDA `fxTrade Practice` for ≥3 months / ≥30 trades with frozen spec
3. Live trading on OANDA `fxTrade` with hard caps and a kill switch
4. Next.js dashboard showing: regime state, equity curve, open positions, trade log, signal log, risk metrics
5. Zero data cost (all free sources)

### v1 non-goals
- Multi-user / auth (single local user, no login)
- Mobile app (responsive web only)
- ML-based regime detection
- Short side (longs only in v1.3)
- Multi-instrument (XAU/USD only)
- Tax / reporting / accounting
- Broker abstraction beyond OANDA (no MT5, no IBKR, no other brokers)
- Self-hosting / manual server management (deploying to Railway instead; user does not run a server)

### Future (out of v1 scope, but designed for)
- Short side (v1.3)
- Multi-instrument (silver, copper/gold) (v2)
- ML regime classifier (v2)
- Other brokers via adapter pattern (v2+)

---

## 4. Users

| Role | Description | Permissions |
|---|---|---|
| **Owner** (you) | Sole operator. Manages config, monitors runs, can flatten positions, can switch paper↔live. | All |
| **Viewer** (read-only) | Future: trusted person who can see the dashboard but not act. v1: not implemented. | None in v1 |

**v1 auth model:** env-var basic auth. A single username and password are stored in environment variables (`DASHBOARD_USERNAME`, `DASHBOARD_PASSWORD`). The FastAPI backend enforces HTTP basic auth on all dashboard endpoints; the Next.js dashboard uses the same credentials when calling the API. This allows the dashboard to be exposed on a public URL behind a password, with no need for a separate auth server. The credentials are never stored in code or the database — only in env vars.

---

## 5. Build Phases

Sequential, each phase must clear its gate before the next starts.

### Phase 0 — Foundation
**Goal:** Project skeleton, OANDA paper account working, Next.js dashboard up.
**Deliverables:**
- Repo structure (monorepo: `backend/` Python, `frontend/` Next.js)
- OANDA `fxTrade Practice` account created, API key stored in `.env`
- OANDA v20 client library (thin wrapper over REST endpoints we need)
- Data ingestion jobs: 4H `XAU_USD` candles, daily DXY/TIPS/VIX, event calendar (FMP + JSON fallback)
- Next.js 15 + TypeScript + Tailwind + shadcn/ui scaffold, dark theme + gold accent
- One dashboard page: "Overview" showing last regime state and last close

**Gate:** Dashboard renders real data from OANDA Practice.

### Phase 1 — Backtest engine
**Goal:** Rolling out-of-sample backtest of the v1.3 strategy with full reports.
**Deliverables:**
- Backtest engine (Python) that consumes the same strategy module the live system will use
- Rolling out-of-sample methodology (6m train / 1m test, rolling monthly)
- Segmented reports: full 2010–2026, 2010–2021, 2022–2026
- Metrics: PF, win rate, max DD, Sharpe, expectancy, by-regime breakdown
- Dashboard page: "Backtest" with run history, equity curve, monthly heatmap, regime coverage

**Gate:** All hard-floor targets from STRATEGY.md §12 met (or spec iterated).

### Phase 2 — Paper trading
**Goal:** Live signal evaluation against OANDA Practice, no real orders.
**Deliverables:**
- Strategy runner: polls 4H candles at candle close, evaluates signals
- Position state machine (flat → long → trimmed → flat)
- Local SQLite for trades, signals, regime history, audit log
- Dashboard pages: "Trades" (live log), "Signals" (would-have-fired), "Regime" (timeline)
- No order submission — paper only, manual execution off the dashboard

**Gate:** ≥3 months / ≥30 trades of paper data, metrics meet STRATEGY.md §14 go-live criteria.

### Phase 3 — Live trading
**Goal:** Real orders via OANDA v20, with all safety rails.
**Deliverables:**
- `OandaBroker` adapter implementing `BrokerAdapter` interface (placement, modification, cancel, fetch positions, fetch account)
- Order placement on signal, with idempotency keys
- Pre-flight checks: account active, margin available, kill-switch state, position size within caps
- Reconciliation loop (every 5 min): compare local position state vs OANDA state, alert on mismatch
- Kill switch: one-click flatten all, with a 2-step confirmation modal
- Dashboard page: "Live" with positions, P&L, manual controls, kill switch

**Gate:** 30 days of live mode with a hard $5 daily-loss cap (auto-flattens). This is the 'shadow' period where the system is in live mode but with a protective cap to catch integration bugs.

### Phase 4 — Polish
**Goal:** Production-grade.
**Deliverables:**
- Alerts: Telegram bot for regime changes, signal fires, circuit breaker hits, kill-switch activations
- Structured logging (JSON), shipped to a local log file
- Backups: daily SQLite snapshot, retained 30 days
- Health endpoint: `/health` returns component status (OANDA reachable, DB readable, last candle age, last eval time)
- Documentation: `OPERATIONS.md` runbook (restart, kill-switch, common errors)

**Gate:** Operates unattended for 7 days without manual intervention.

---

## 6. Functional Requirements

### 6.1 Data ingestion

| Stream | Source | Cadence | Storage |
|---|---|---|---|
| `XAU_USD` 4H candles | OANDA v20 `/v3/instruments/XAU_USD/candles` | 6×/day, aligned to 4H boundaries (04:00, 08:00, 12:00, 16:00, 20:00, 00:00 UAE) | SQLite `candles` table |
| DXY daily | yfinance `DX-Y.NYB` | 1×/day at 01:00 UAE | SQLite `daily_indicators` |
| 10Y TIPS real yield | FRED `DFII10` | 1×/day at 01:00 UAE | SQLite `daily_indicators` |
| VIX daily | yfinance `^VIX` | 1×/day at 01:00 UAE | SQLite `daily_indicators` |
| Event calendar | FMP `/stable/economic-calendar` API (free tier) | 1×/day at 01:30 UAE, cached locally | SQLite `events` |
| OANDA account state | v20 `/v3/accounts/{id}` | Every 60s (live mode) or 5 min (paper) | In-memory + snapshot to DB every 5 min |

**Event calendar fallback:** if the FMP API call fails (rate limit, API change, network error), fall back to a local `events.json` file (maintained manually as a backup). FMP free tier is 250 calls/day; we use ~1/day, so well within limits. If FMP changes its free tier or endpoint shape, the system logs a warning and continues with cached events from the last successful fetch.

### 6.2 Strategy engine

Single Python module (`strategy/engine.py`) implementing the v1.3 spec. Exposes:
- `evaluate_regime(daily_data) -> RegimeState` — daily at 01:15 UAE (after `ingest_daily`)
- `evaluate_signal(candle, position_state, regime) -> Optional[Signal]` — every 4H close
- `compute_position_size(account, atr, regime) -> Units` — pre-trade
- `update_position(position, candle) -> PositionUpdate` — every 4H close for trims/stops

**Critical: same module is used by backtest, paper, and live.** No spec drift.

### 6.3 Broker adapter

```python
class BrokerAdapter(Protocol):
    def get_account(self) -> Account: ...
    def get_positions(self) -> list[Position]: ...
    def get_open_trades(self) -> list[dict]: ...   # used by reconciliation
    def place_order(self, order: Order) -> OrderResult: ...
    def modify_order(self, order_id: str, **changes) -> OrderResult: ...
    def cancel_order(self, order_id: str) -> None: ...
    def close_all(self) -> CloseAllResult: ...   # kill switch
    def get_candles(self, instrument: str, granularity: str, count: int) -> list[Candle]: ...
    def stream_pricing(self, instruments: list[str]) -> Iterator[PriceTick]: ...
```

v1.3 implements `OandaAdapter`. Other brokers slot in later without touching the strategy engine.

### 6.4 Storage schema (SQLite, v1)

See [`ARCHITECTURE.md`](./ARCHITECTURE.md) §3 for the canonical DDL. The schema includes: candles, daily_indicators, events, regime_state, signals, positions, trades, backtest_runs, audit_log, settings.

### 6.5 UI pages (Next.js)

| Page | Path | Phase | Purpose |
|---|---|---|---|
| Overview | `/` | 0 | Regime now, last close, P&L today/week/month, open positions, system health |
| Equity | `/equity` | 1 | Equity curve, drawdown underwater, monthly returns heatmap (live + backtest) |
| Backtest | `/backtest` | 1 | Run list, config of each run, comparison, regime coverage analysis |
| Trades | `/trades` | 2 | Filterable trade log with regime at entry/exit, link to chart |
| Signals | `/signals` | 2 | All signals (fired and would-have-fired) with full context |
| Regime | `/regime` | 2 | Timeline of BULL/BEAR/MIXED with TIPS/DXY/VIX overlays |
| Live | `/live` | 3 | Positions, P&L, manual controls, **kill switch** (2-step confirm) |
| Settings | `/settings` | 3 | Risk parameters, broker connection, data health, event calendar refresh |

**Design system:** dark theme default, gold accent (`#D4AF37` family), shadcn/ui base, TradingView Lightweight Charts for price, Recharts for analytics.

---

## 7. Non-Functional Requirements

| Category | Requirement |
|---|---|
| **Uptime** | 99%+ during market hours (Sun 22:00 UTC – Fri 22:00 UTC) |
| **Latency** | Signal-to-order < 5s in live mode (when an entry triggers) |
| **Data freshness** | Last 4H candle within 5 min of close; daily indicators within 1 hour of evaluation time |
| **Reliability** | Auto-recover from network blips; reconcile state on restart; no double-orders |
| **Security** | API keys in env vars only; secrets never in code or DB; Dashboard is exposed on a public Railway URL behind env-var basic auth; secrets never leave the backend |
| **Audit** | Every decision logged with full context (regime, indicator values, signal details) |
| **Idempotency** | Order placement is idempotent; restart-during-flight does not double-place |
| **Backups** | Daily SQLite snapshot, retained 30 days |
| **Observability** | `/health` endpoint with component status; structured JSON logs |
| **Time discipline** | All internal times in UAE (UTC+4); OANDA timestamps in UTC, converted at boundary |

---

## 8. Technical Architecture

### 8.1 High-level diagram

```
┌─────────────────────────────────────────────────────────────┐
│                    Next.js Dashboard (UI)                   │
│   /  /equity  /backtest  /trades  /signals  /regime         │
│   /live  /settings                                           │
│   - shadcn/ui + Tailwind + dark + gold accent               │
│   - Reads: SQLite via a thin FastAPI layer                  │
└──────────────────┬──────────────────────────────────────────┘
                   │  HTTP (read-only, local-only binding)
                   ▼
┌─────────────────────────────────────────────────────────────┐
│               Backend (Python, single process)              │
│                                                              │
│  ┌─────────────┐  ┌──────────────┐  ┌──────────────────┐  │
│  │ Data        │  │ Strategy     │  │ Broker           │  │
│  │ Ingestion   │  │ Engine       │  │ Adapter          │  │
│  │             │  │              │  │  (OandaAdapter)  │  │
│  │ - OANDA v20 │  │ - Regime     │  │                  │  │
│  │ - yfinance  │  │ - Signal     │  │ - Place/modify   │  │
│  │ - FRED      │  │ - Sizing     │  │ - Cancel         │  │
│  │ - Events    │  │ - Trims/SL   │  │ - Stream         │  │
│  └──────┬──────┘  └──────┬───────┘  └────────┬─────────┘  │
│         │                │                    │             │
│         └────────────────┼────────────────────┘             │
│                          ▼                                  │
│                   ┌──────────────┐                           │
│                   │ SQLite DB    │                           │
│                   │ (single file)│                           │
│                   └──────────────┘                           │
└──────────────────┬──────────────────────────────────────────┘
                   │  HTTPS REST
                   ▼
┌─────────────────────────────────────────────────────────────┐
│            External Services                                 │
│  - OANDA v20 API (Practice + Live)                          │
│  - yfinance (DXY, VIX)                                       │
│  - FRED (TIPS real yield)                                    │
│  - Telegram Bot API (alerts, Phase 4)                        │
└─────────────────────────────────────────────────────────────┘
```

### 8.2 Tech stack

| Layer | Choice | Rationale |
|---|---|---|
| Backend language | **Python 3.12+** | Best for data + strategy; rich libs (pandas, numpy) |
| Backend framework | **FastAPI** (thin) | For dashboard reads; async-friendly |
| Job scheduling | **APScheduler** | In-process cron, simple |
| HTTP client | **httpx** | Async, modern |
| Database | **SQLite** (v1) | Zero-config, single file, sufficient for single-user scale |
| ORM | **SQLAlchemy 2.0** with `Mapped`/`mapped_column` typing (decisive choice; SQLModel deferred) | Type-safe, explicit ORM mapping |
| Frontend framework | **Next.js 15** (App Router) | As you requested |
| Frontend language | **TypeScript** | Type safety |
| Styling | **Tailwind CSS v4** | Utility-first |
| UI components | **shadcn/ui** | High-quality, customizable |
| Charts (price) | **TradingView Lightweight Charts** | Industry standard for financial charts |
| Charts (analytics) | **Recharts** | Simple, composable |
| Tables | **TanStack Table** | Filterable trade log |
| State management | **Zustand** + **TanStack Query** | Minimal, no Redux |
| Deployment | **Railway** (PaaS) | Single platform hosts Next.js + Python + persistent volume for SQLite. ~$5-10/mo. Free tier to start. |
| Containerization | **Docker** (docker-compose for local dev; Dockerfiles for Railway build) | Both services (Next.js, Python) containerized. Local dev with docker-compose; production via Railway's Docker build path. |
| Alerts (Phase 4) | **Telegram Bot** | Free, easy, instant |

### 8.3 Data flow (live mode)

```
Every 4H boundary (e.g., 04:00 UAE):
  1. Fetch new 4H candle from OANDA
  2. Update `candles` table
  3. Strategy engine: evaluate_signal(candle, position, regime)
  4. If signal fires:
     a. Compute position size
     b. Pre-flight checks (account, margin, kill-switch)
     c. Place order via OandaAdapter (with idempotency key)
     d. Wait for fill (or timeout)
     e. Update local position state
     f. Log signal + order + fill to audit_log
  5. For open positions:
     a. Check stop / trim triggers
     b. Execute trim/stop orders if triggered
     c. Log actions

Every 5 min (live mode):
  - Reconcile: local position state vs OANDA state, alert on mismatch
  - If mismatch: alert via Telegram, log to audit_log
  - Update dashboard data (read-only)

Every 1 min (live mode, dashboard):
  - Stream /pricing to UI for live price display (separate from strategy)
```

---

## 9. User Flows

### F1. Daily check (read-only)
1. Open dashboard `/`
2. See regime state, today's P&L, open positions, system health
3. (Optional) click into `/trades` or `/regime` for detail

### F2. Start a backtest run
1. Navigate to `/backtest`
2. Click "New run"
3. Select config: date range, capital, walk-forward settings
4. Click "Run" — backend runs async, status updates via polling
5. When complete: see equity curve, metrics, regime coverage

### F3. Start paper trading
1. Verify `.env` has OANDA Practice API keys
2. Navigate to `/settings`, confirm "Mode: Paper"
3. Click "Start paper trading"
4. Service starts; first log line appears in `/signals` within 1 hour
5. System runs unattended; dashboard updates

### F4. Promote to live
1. Verify all STRATEGY.md §14 go-live criteria met
2. Add live OANDA API keys to `.env` (separate from practice)
3. Navigate to `/settings`, switch "Mode: Live"
4. Confirm 2-step modal: "I understand this trades real money"
5. Service restarts in live mode; first order possible within 4H

### F5. Kill switch (live, emergency)
1. From any page: top-bar kill-switch button
2. Modal 1: "Flatten ALL positions. Are you sure?" → Confirm
3. Modal 2: "Type KILL to confirm" → Type KILL → Confirm
4. All positions closed via OANDA in <60s
5. Telegram alert: "Kill switch pulled by user at HH:MM:SS UAE"
6. Service halts new orders until manual restart

### F6. Adjust risk parameter
1. Navigate to `/settings`
2. Risk params are read-only in v1 (changes require editing config and restarting the backend)
3. (v1.2+: click "Save" — change applied to next signal evaluation)
4. Changes logged to audit_log with old/new values

---

## 10. UI/UX

### Design tokens (default, editable in `tailwind.config.ts`)

| Token | Value | Use |
|---|---|---|
| `bg.base` | `#0A0A0F` | Page background |
| `bg.elevated` | `#14141A` | Card background |
| `border` | `#1F1F28` | Dividers |
| `text.primary` | `#F5F5F7` | Main text |
| `text.muted` | `#8B8B95` | Secondary text |
| `accent.gold` | `#D4AF37` | Brand accent (gold asset) |
| `accent.gold.hover` | `#E5C158` | Hover state |
| `state.bull` | `#22C55E` | Long / BULL / profit |
| `state.bear` | `#EF4444` | Short / BEAR / loss |
| `state.mixed` | `#F59E0B` | MIXED / neutral |
| `font.sans` | `Inter` (or Geist) | UI |
| `font.mono` | `JetBrains Mono` | Numbers, prices |

### Layout pattern
- Persistent top bar: logo, current regime pill, P&L today, kill switch
- Left sidebar: nav (Overview, Equity, Backtest, Trades, Signals, Regime, Live, Settings)
- Main content: page-specific
- Bottom: footer with last data refresh, system health, version

---

## 11. Risk & Safety

| Control | Implementation |
|---|---|
| Position size caps | Hard cap in `compute_position_size`; cannot be bypassed from UI |
| Daily loss limit | Auto-pause new entries at -2% (configurable, capped at 5%) |
| Weekly loss limit | Auto-pause for 5 trading days at -5% |
| Monthly loss limit | Auto-reduce risk to 0.5% at -8% |
| Trailing 30-day DD | Full system pause at -10%, manual resume required |
| Max units cap | Hard cap (500 for $100K) regardless of formula |
| Order idempotency | Every order has a UUID; OANDA rejects duplicates |
| Pre-flight checks | Account active, margin available, kill-switch state, size within caps |
| Reconciliation | Every 5 min in live mode; alerts on mismatch |
| Kill switch | 2-step confirm; halts new orders; manual restart to resume |
| API key scope | OANDA keys limited to `read + trade` (no withdrawal scope) |
| Live-mode double confirm | Switch paper→live requires explicit 2-step modal |
| Shadow mode | Phase 3 has 30-day shadow period with $5 daily-loss cap |

---

## 12. Success Metrics

### Phase 0 / 1
- Backtest runs complete without errors
- All hard-floor metrics from STRATEGY.md §12 met (or spec iterated)

### Phase 2
- ≥30 paper trades over ≥3 months
- Paper profit factor ≥1.3
- Paper max drawdown <10%
- Paper Sharpe ≥0.8
- Zero unintended manual interventions

### Phase 3
- Same as Phase 2 metrics, on live
- Zero fat-finger errors (every order has audit trail)
- Zero untracked positions
- Reconciliation reports zero mismatches

### Operational
- Uptime ≥99% during market hours
- Signal-to-order latency <5s
- No data-source outages >1 trading day
- Recovery from restart in <2 minutes

---

## 13. Out of Scope (v1)

Explicitly **not** building in v1:
- Multi-user / authentication (add in v1.3)
- Mobile app (responsive web only)
- Short-side trading (v1.3 is long-only)
- Multi-instrument (gold only)
- ML-based regime detection
- Tax / accounting / P&L export to CSV (basic CSV export only)
- Other brokers (OANDA only)
- Cloud SaaS / hosted offering
- Social / copy-trading

---

## 14. Resolved Decisions

All open questions from PRD v0.1 are resolved. Locked-in choices:

| # | Decision | Choice | Notes |
|---|---|---|---|
| 1 | OANDA entity | **OANDA UK (FCA)** | 20:1 retail leverage cap on gold (FCA rules); well-regulated; negative balance protection (FCA-mandated for retail CFDs); FSCS protects deposits up to £85k in event of firm insolvency, not trading P&L. On OANDA UK, XAU/USD is a CFD (not spot). Spreads are the execution cost; no commissions; overnight financing fees apply for held positions. Unit convention is 1 unit = 1 troy oz. User to confirm UK entity accepts UAE residents during account opening. |
| 2 | Hosting | **Railway** | Single platform hosts Next.js + Python + persistent volume for SQLite. ~$5-10/mo. Free tier to start. User picked this; not VPS self-host. |
| 3 | Database | **SQLite** | Zero-config, single file, sufficient for single-user. Backtest results stored in same DB. |
| 4 | Deployment | **Docker** | Both services containerized. Local dev with docker-compose; production via Railway. |
| 5 | Alerts | **Telegram** | Phase 4 only. Free bot, instant. |
| 6 | Event calendar | **FMP `/stable/economic-calendar` API** (free tier) | 1 call/day. Fallback: local `events.json` if API fails. |
| 7 | Auth | **Env-var basic auth** | `DASHBOARD_USERNAME` + `DASHBOARD_PASSWORD` in env vars. FastAPI middleware enforces. |
| 8 | Backtest storage | **SQLite** (same as #3) | Same DB; dedicated `backtest_runs` table. |
| 9 | Small account mode | **Enabled** | When equity < $4,000: 0.1× ATR stop, single TP at +1× ATR, 2% risk cap, trims disabled. User-chosen trade-off; backtest required to verify edge before live. |

### Implications of these choices

**OANDA UK (FCA) leverage cap (20:1 on gold):** does not constrain the strategy. The position sizing formula is `risk_pct × account_equity ÷ stop_distance`, which for typical ATR values ($40–$60) on a $100K account yields 17–25 oz = $50K–$75K notional = ~0.5–0.75x leverage. Far below the 20:1 cap. Live on a small account ($200–$1K), the constraint that matters is OANDA's 1-unit minimum, not FCA's leverage cap (already documented in STRATEGY.md §7).

**Railway + SQLite:** Railway containers have ephemeral disk by default. We will use a Railway persistent volume mounted at `/data` inside the Python container, with the SQLite file at `/data/mrg.db`. Daily snapshot to a second location (e.g., Railway's bucket storage or an off-platform backup) is in Phase 4 (Polish).

**Docker:** docker-compose.yml at the repo root for local dev (starts `backend`, `frontend`, and mounts a `./data` volume for SQLite). Production: two Railway services, each built from its own Dockerfile. `backend/Dockerfile` and `frontend/Dockerfile`.

**FMP free tier:** 250 calls/day, we use ~1/day. The fetch is scheduled at 01:00 UAE, well below any limit. If FMP tightens the free tier or changes the endpoint, the system falls back to local `events.json` and logs a warning.

**Env-var basic auth:** credentials are set once in Railway's environment variables. The Next.js dashboard prompts for username/password on first visit (or stores them in a `localStorage` if "Remember me" is checked). API calls from the dashboard include the credentials. There is no separate user database, no password reset flow, no session management — by design.

**Small account mode (equity < $4,000):** user chose to deploy live with $200, accepting 0.1× ATR stops (giving ~$4/trade = 2% of equity). The full-spec 1.5× ATR stop would risk 30% per trade at $200, which is unacceptable. Small account mode is a degraded strategy: same Donchian entry signal, but tight stop + single take-profit + no trims. The strategy's edge is reduced; **a backtest of this mode is required before going live** (per STRATEGY.md §7). If the backtest fails (PF < 1.3, max DD > 12%), the user is committed to running paper at $100K until equity reaches $4K, not going live at $200.

---

## 15. Risks & Mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Strategy doesn't pass backtest gates | Medium | High (project pause) | Spec is iterated, not the project killed; per STRATEGY.md §12 |
| OANDA API outage | Low | High | Auto-pause new orders; alert via Telegram; manual flatten via OANDA web if needed |
| Network blip causes missed 4H close | Medium | Medium | Retry logic; on restart, fetch last missed candle and re-evaluate |
| OANDA account suspended | Low | High | Pre-event entry block reduces news-spike risk; size caps limit per-trade impact |
| Data source (FRED) delayed/lagged | Low | Low | TIPS is 1-day lagged by design; substitute with 10Y-5Y5Y if real-time needed |
| Cron drift / timezone bugs | Medium | Medium | All times in UAE; APScheduler pinned to Asia/Dubai; tests assert timezone behavior |
| User fat-finger in live mode | Low | High | 2-step kill switch, 2-step live-mode switch, idempotency keys, reconciliation loop |
| Small account can't honor 1% risk | High (for $200) | Low (documented) | Log actual risk % per trade; user aware per STRATEGY.md §7 |
| **Small account mode degrades strategy edge** | Medium (if used) | High | Mode is opt-in by equity threshold; backtest required before live; falls back to paper at $100K if backtest fails |
| **FMP API changes or free tier removed** | Medium | Low | Fall back to local `events.json`; log warning; cached events still work for ~30 days |
| **Railway data loss** (volume corruption) | Low | High | Daily snapshot in Phase 4 to off-platform location; reconstruction from OANDA candle history for non-trade data |
| **OANDA UK leverage cap (20:1 on gold) limits positions** | Low | Low | Strategy uses 0.5-0.75x leverage typically; 1-unit minimum is the real constraint, already documented in STRATEGY.md §7 |
| **Env-var auth credentials leaked** (e.g., exposed frontend code) | Low | Medium | Credentials are server-side only (FastAPI), never sent to client except in Authorization header; no exposure vector if standard web security is maintained |

---

## 16. Glossary

- **TIPS** — Treasury Inflation-Protected Securities; the 10Y TIPS yield is the real (inflation-adjusted) risk-free rate.
- **DXY** — US Dollar Index, basket of USD vs major currencies.
- **VIX** — CBOE Volatility Index, the market's "fear gauge."
- **Donchian breakout** — Entry when price closes above the highest high of the last N periods.
- **ATR** — Average True Range, a volatility measure.
- **Regime** — The macro state (BULL / BEAR / MIXED) that filters signals.
- **Walk-forward** — Backtest methodology that re-trains on rolling windows, simulating live performance. (In this project, the v1 method is "rolling out-of-sample" — fixed parameters, rolling windows; "walk-forward" is reserved for the future parameter-optimization feature.)
- **R-multiple** — Profit expressed in units of initial risk (e.g., 2R = won 2× the stop distance).
- **Sharpe** — Risk-adjusted return (excess return / volatility).
- **Expectancy** — Average R-multiple per trade.

---

**End of PRD v0.5.** All 9 open questions resolved; clarified 20:1 OANDA UK leverage cap, FMP stable endpoint, daily-evaluation timing, Phase 3 gate wording, and SQLAlchemy 2.0 commitment. Next step per user direction: TBD (likely `ARCHITECTURE.md` or start Phase 0).

## Changelog

### v0.3 → v0.4
| Change | Reason |
|---|---|
| Added small account mode (equity < $4,000) per user choice. 0.1× ATR stop, single +1× ATR TP, 2% risk cap, trims disabled. Acknowledged trade-off: smaller strategy edge. Backtest gate required. | Support the user's chosen small-account deployment with explicit safeguards |

| Corrected OANDA UK leverage cap from 30:1 to 20:1 on gold; rephrased FSCS protection as deposit insurance only | Match FCA retail CFD rules and avoid misrepresenting broker protections |
| Added CFD unit convention and overnight financing note | Document OANDA UK XAU/USD mechanics |
| Switched FMP endpoint to `/stable/economic-calendar`; bumped daily event fetch to 01:30 UAE | Match FMP's current endpoint and ordering against other jobs |
| Aligned Phase 3 gate wording with the "shadow = live mode with cap" model | Remove ambiguity around "alongside paper" |
| Locked ORM to SQLAlchemy 2.0 with `Mapped` typing | Resolve hedging between SQLModel and raw SQLAlchemy |
| Aligned regime-evaluation time to 01:15 UAE; added `backtest_runs` table; changed `signals.context_json` to JSON type | Keep schema and timing consistent with `ARCHITECTURE.md` and `STRATEGY.md` |
| Aligned live reconciliation cadence to "every 5 min" (was 60s) | Match every other spec |

### v0.4 → v0.5
| Change | Reason |
|---|---|
| Bumped strategy reference to v1.3 (was v1.2); flagged short-side as v1.3 (was v1.2) | Stay in sync with `STRATEGY.md` v1.3 |
| Phase 0 deliverables: added event calendar ingestion (FMP + JSON fallback) | Reflect Phase 0 scope; event calendar was missing from Phase 0 |
| Phase 1 deliverable: "Walk-forward methodology" → "Rolling out-of-sample methodology" | Match `STRATEGY.md` terminology |
| Phase 2 gate citation: `STRATEGY.md` §13 → §14 | Go-live criteria moved to §14 in `STRATEGY.md` v1.3 |
| §6.3 `BrokerAdapter` Protocol: added `get_open_trades(self) -> list[dict]` | Used by reconciliation per `ARCHITECTURE.md` §12 |
| §6.4 storage schema replaced with a pointer to `ARCHITECTURE.md` §3 | Avoid drift between PRD and canonical DDL |
| §7 NFR Uptime row: "Sun 23:00 UTC" → "Sun 22:00 UTC" | Forex week opens at 22:00 UTC Sunday |
| §7 NFR Security row: clarified that the dashboard is exposed on a public Railway URL behind env-var basic auth | Match `ARCHITECTURE.md` §6 and the Railway deployment topology |
| §9 F5 step 4: kill switch SLA `<10s` → `<60s` | Match `STRATEGY.md` §14 and `LIVE_TRADING.md` |
| §9 F5 step 5: Telegram alert format `HH:MM UAE` → `HH:MM:SS UAE` | Seconds precision for an emergency timestamp |
| §9 F6: risk params are read-only in v1 (changes require config edit + backend restart) | Match `UI_DESIGN.md` §4.8 (read-only in v1) |
