# Phase 2 Paper Trading — Design Spec

**Project:** MRG — Macro Regime Gold Trading System
**Phase:** 2 (Paper trading)
**Status:** Approved design, pre-implementation
**Date:** 2026-08-04
**Author:** Brainstorming session between user and assistant
**Related canonical docs:**
- [`docs/STRATEGY.md`](../../STRATEGY.md) v1.4 — trading rules, §14 go-live criteria
- [`docs/PRD.md`](../../PRD.md) v0.5 — product requirements, Phase 2 gate
- [`docs/ARCHITECTURE.md`](../../ARCHITECTURE.md) v0.4 — module layout, DDL, API
- [`docs/PAPER_TRADING.md`](../../PAPER_TRADING.md) v0.4 — operations guide
- [`docs/BACKTEST.md`](../../BACKTEST.md) v0.4 — backtest engine (same code path)
- [`docs/UI_DESIGN.md`](../../UI_DESIGN.md) v0.3 — dashboard pages
- [`docs/DATA_PIPELINE.md`](../../DATA_PIPELINE.md) v0.3 — data sources, fallbacks

---

## 0. Goal & Scope

**Goal (PRD §5 Phase 2):** Run the v1.4 strategy against live OANDA Practice prices, persist what it *would* do, and surface everything to the dashboard. **No order placement.**

**Gate (PRD §5 + STRATEGY.md §14):** ≥3 months of continuous paper run AND ≥30 closed trades, with metrics meeting the go-live criteria (PF > 1.3, max DD < 10%, Sharpe > 0.8). If any fail, the spec is iterated — the project is not skipped.

**Out of scope (Phase 2):**
- Phase 3 (live trading, kill switch, broker reconciliation)
- Phase 4 (Telegram alerts, daily SQLite backups, structured logging polish)
- Manual-fill tracking (user's OANDA Practice fills) — deferred per PAPER_TRADING.md §11 Q1
- Real-time price streaming on dashboard — SSE is for events, not tick-by-tick
- Live mode SSE — Phase 3
- `/live` and `/settings` pages — Phase 3
- Multi-user auth — single-user env-var auth; v1.3 adds multi-user

---

## 1. Resolved decisions (this session)

These were locked in via one-at-a-time questions during brainstorming:

| # | Decision | Choice | Reason |
|---|---|---|---|
| 1 | Scope of manual-fill tracking | Strictly PRD: observation only, no manual-fill tracking | Per PAPER_TRADING.md §5.3 — manual fills are tracked externally |
| 2 | Dashboard refresh model | SSE push via single `/api/events/stream` endpoint with event-type filtering | Real-time feel for 3-month unattended run |
| 3 | SSE authentication | Cookie-based session after `POST /api/auth/login` sets HttpOnly cookie; HTTP Basic kept as fallback for REST/debug | EventSource can't send Authorization header |
| 4 | Missed-candle recovery | On-restart bounded replay (≤24h); gap > 24h logs warning and skips | Handles Railway restarts without overdoing logic |
| 5 | State storage | DB is source of truth (`positions` where `closed_at IS NULL`); no in-memory cache | Durable, simple, predictable |
| 6 | Page scope | 3 new pages (`/trades`, `/signals`, `/regime`) + 2 updates (`/overview` adds P&L/open positions; `/equity` adds Live mode) | Per PRD §6.5 |
| 7 | Metrics computation | Same `compute_metrics()` from Phase 1, applied to live trades (where `run_id IS NULL`) | Direct comparison to backtest metrics |
| 8 | Manual execution on OANDA Practice | Not in scope; user can follow externally; system tracks only its own decisions | Per PAPER_TRADING.md §5 |
| 9 | Runner mode switching | `MODE=paper` already wired in Phase 0; runner always active, behaves by mode | Per PAPER_TRADING.md §3.2 |
| 10 | Driver organization | Single per-candle function `evaluate_latest_candle()` rather than a continuous loop | Idempotent, replayable, testable |

These are the canonical Phase 2 decisions. Anything that contradicts them is a bug.

---

## 2. Module layout & changes

### 2.1 New files

| Path | Purpose |
|---|---|
| `backend/src/mrg/paper/__init__.py` | Package marker |
| `backend/src/mrg/paper/runner.py` | Per-candle eval pipeline (`evaluate_latest_candle()`) |
| `backend/src/mrg/paper/replay.py` | On-restart bounded replay (≤24h gap) |
| `backend/src/mrg/paper/live_metrics.py` | Live equity curve + metrics computation |
| `backend/src/mrg/jobs/eval_signal.py` | APScheduler job — calls runner, publishes events |
| `backend/src/mrg/events/__init__.py` | Package marker |
| `backend/src/mrg/events/bus.py` | In-process pub/sub for SSE (asyncio `Queue` per subscriber) |
| `backend/src/mrg/api/auth.py` | Cookie session management (`/api/auth/login`, `/logout`, `/me`) |
| `backend/src/mrg/api/events.py` | SSE endpoint `/api/events/stream` |
| `backend/src/mrg/api/trades.py` | `GET /api/trades` with filters |
| `backend/src/mrg/api/signals.py` | `GET /api/signals` with filters |
| `backend/src/mrg/api/regime.py` | `GET /api/regime` (timeline + indicator overlays) |
| `backend/src/mrg/api/equity.py` | `GET /api/equity?mode=paper` (live equity curve) |
| `backend/alembic/versions/<rev>_add_pending_fills_and_paper_state.py` | `pending_fills`, `paper_state` table migrations |
| `backend/alembic/versions/<rev>_add_user_sessions.py` | `user_sessions` table migration |
| `frontend/src/app/trades/page.tsx` | Trade log (UI_DESIGN §4.4) |
| `frontend/src/app/signals/page.tsx` | Signal log (UI_DESIGN §4.5) |
| `frontend/src/app/regime/page.tsx` | Regime timeline + indicators (UI_DESIGN §4.6) |
| `frontend/src/app/api/_lib/sse.ts` | EventSource client wrapper |
| `frontend/src/components/charts/PriceChart.tsx` | TradingView LWC integration (UI_DESIGN §6.1) |
| `frontend/src/components/charts/EquityCurve.tsx` | Recharts equity curve component (shared with /equity) |
| `frontend/src/components/charts/DrawdownChart.tsx` | Recharts drawdown component |
| `frontend/src/components/charts/MonthlyHeatmap.tsx` | Custom HTML table heatmap |
| `frontend/src/components/charts/SignalBadge.tsx` | Fired/not-fired badge |

### 2.2 Expanded files

| Path | Addition |
|---|---|
| `backend/src/mrg/main.py` | Mount new API routers; cookie auth middleware |
| `backend/src/mrg/auth.py` | Add `validate_session_cookie()`; keep HTTP Basic as fallback |
| `backend/src/mrg/api/auth_router.py` | Route `/api/auth/login` to new `api/auth.py` for cookie issuance |
| `backend/src/mrg/api/overview.py` | Add P&L today/week/month, open positions, recent signals |
| `backend/src/mrg/api/health.py` | Add `last_eval_signal_at`, `last_candle_at` |
| `backend/src/mrg/jobs/scheduler.py` | Wire `eval_signal` job (existing placeholder); call `replay_on_startup()` |
| `backend/src/mrg/models.py` | Add `PendingFill`, `UserSession` ORM models |
| `frontend/src/app/login/page.tsx` | POST `/api/auth/login`, store cookie, validate via `/api/auth/me` |
| `frontend/src/app/overview/page.tsx` | Add P&L cards, open positions card, recent signals |
| `frontend/src/app/equity/page.tsx` | Add Live mode selector; query `/api/equity?mode=paper` |
| `frontend/src/app/api/_lib/queryClient.ts` | TanStack Query config (60s stale, 5min GC, focus refetch) |

### 2.3 Data flow

```
┌────────────────────────────────────────────────────────────────┐
│  External sources (4H-aligned)                                  │
│  OANDA v20 Practice (4H XAU/USD)  yfinance  FRED  FMP          │
└──────────┬──────────────────┬──────────┬──────────┬────────────┘
           │ 6×/day           │ 1×/day   │ 1×/day   │ 1×/day
           ▼                  ▼          ▼          ▼
┌────────────────────────────────────────────────────────────────┐
│  Ingestion jobs (Phase 0, already wired)                       │
│  ingest_4h_candles  ingest_daily  ingest_events                │
│  eval_regime (daily 01:15 UAE)                                 │
└──────────┬─────────────────────────────────────────────────────┘
           │ writes to SQLite
           ▼
┌────────────────────────────────────────────────────────────────┐
│  SQLite /data/mrg.db                                           │
│  candles · daily_indicators · events · regime_state            │
│  signals · positions · trades · pending_fills (NEW)            │
│  audit_log · user_sessions (NEW)                               │
└──────────┬─────────────────────────────────────────────────────┘
           │ reads
           ▼
┌────────────────────────────────────────────────────────────────┐
│  eval_signal job (Phase 2, NEW)                                │
│  Triggers at 04:10, 08:10, 12:10, 16:10, 20:10, 00:10 UAE    │
│  1. on-startup replay (≤24h)                                  │
│  2. load latest candle + regime + open position                │
│  3. process pending fills (entry/exit at this candle's open)   │
│  4. evaluate_signal() or update_position()                     │
│  5. persist signals, trades, position (DB transactions)       │
│  6. publish events to bus ({trades:[...]}, {signals:[...]})    │
└──────────┬─────────────────────────────────────────────────────┘
           │ publishes
           ▼
┌────────────────────────────────────────────────────────────────┐
│  EventBus (in-process asyncio)                                 │
│  Subscribers: SSE endpoint per connected client                │
└──────────┬─────────────────────────────────────────────────────┘
           │ streams
           ▼
┌────────────────────────────────────────────────────────────────┐
│  Browser (Next.js) via EventSource                             │
│  /api/events/stream?types=trades,signals,regime,overview      │
│  Updates TanStack Query cache on event receipt                 │
└────────────────────────────────────────────────────────────────┘
```

### 2.4 Entry points

| Surface | Path | Behavior |
|---|---|---|
| **APScheduler** | `eval_signal` cron at 04:10, 08:10, 12:10, 16:10, 20:10, 00:10 UAE | Calls `evaluate_latest_candle()`; publishes events |
| **APScheduler** | `replay_on_startup` runs once at backend start | Calls `replay_missed_candles()` (≤24h bound) |
| **API: page views** | `GET /api/trades`, `/api/signals`, `/api/regime`, `/api/equity?mode=paper`, `/api/overview` | Read-only; serve dashboard data |
| **API: SSE** | `GET /api/events/stream?types=...` | Streams events to one client |
| **API: auth** | `POST /api/auth/login`, `/logout`, `GET /me` | Issue / clear / validate session cookie |
| **Dashboard** | `/trades`, `/signals`, `/regime`, `/equity`, `/` | Read-only views; SSE-driven updates |

### 2.5 Determinism guarantees

The runner is **idempotent** given the same DB state and the same candle. This is the foundation for:
- **Replay on restart** — calling the runner with `forced_candle` for each missed candle produces the same result as if the runner had run continuously
- **Manual trigger** — a "Run now" button on `/settings` (Phase 3) calls the same function
- **Testability** — unit tests pass a single candle and assert the result

Same-code-path invariant: paper uses the same `evaluate_signal()` and `update_position()` from `strategy/engine.py` as backtest. No spec drift.

Trade IDs for paper trades use UUIDv4 (not UUIDv5 like backtest), because there's no parent `run_id` for the live runner. Paper trades have `run_id = NULL` per Phase 1's schema decision.

---

## 3. The Runner

### 3.1 `paper/runner.py` interface

```python
@dataclass
class EvalResult:
    """Returned by evaluate_latest_candle(). Mutates DB; emits events."""
    signals: list[Signal]              # signals evaluated this cycle
    trades: list[Trade]                # trades closed this cycle (could be empty)
    position_after: Position | None    # current open position after this eval
    pending_fills_after: list[PendingFill]  # fills scheduled for next candle
    candle_evaluated: Candle           # the candle that was processed
    events_published: list[str]        # event-type names published to bus
    latest_equity: float               # equity at this candle's close


def evaluate_latest_candle(
    db: Session,
    *,
    forced_candle: Candle | None = None,   # for replay; None = use latest from DB
) -> EvalResult:
    """Process the latest 4H candle.

    Steps:
    1. Hydrate state from DB:
       - open position (where closed_at IS NULL)
       - pending fills scheduled for this candle's open (where fired_at IS NULL, schedule_ts = this candle's timestamp)
       - paper_state.cash_balance (single row, id=1)
       - latest 200 candles (for indicators)
       - today's regime (from regime_state table)
       - last 60 daily indicators (for regime continuity)

    2. Process pending fills at this candle's open:
       - ENTRY fill: open position, debit paper_state.cash_balance (entry_price × units + slippage)
       - TRIM/STOP/TIME_EXIT/REGIME_EXIT fill: reduce position, credit paper_state.cash_balance
         (exit_price × units - slippage), persist Trade row
       - Slippage applied unfavorably (same as backtest)
       - Mark each pending fill's fired_at = now()

    3. If no open position:
       - Evaluate ENTRY signal via evaluate_signal()
       - If signal fires: compute_position_size() (with MIXED halving)
       - If units > 0: schedule PendingFill for NEXT candle's open
       - If units == 0: record non-fired signal with reason='sizing_rejected_hard_floor'

    4. If open position:
       - update_position() with current candle
       - If signal fires (TRIM/STOP/etc.): schedule PendingFill for NEXT candle's open

    5. Persist all changes in a single DB transaction:
       - Insert signals table rows
       - Insert/update positions table row
       - Insert pending_fills table rows
       - Insert trades table rows (one per close)
       - Update paper_state.cash_balance and paper_state.last_eval_at

    6. Compute latest_equity = cash_balance + (unrealized_pnl of open position at this candle's close)

    7. Publish events to the bus (each event is separate, see §3.7):
       - 'trades' event with new trades
       - 'signals' event with new signals
       - 'position' event with updated position (or None)
       - 'overview' event with {pnl_today, pnl_week, pnl_month, open_positions, candle_ts}
    """
```

### 3.2 Why a single function (not a loop)

The runner is a **per-cycle** function, not a continuous loop. The APScheduler cron (`eval_signal`) calls it once per 4H candle. Each call is idempotent — given the same DB state and the same candle, it produces the same result. This is essential for:

- **Replay on restart** (§3.3): call the same function with `forced_candle` for each missed candle
- **Manual trigger from `/settings`** (Phase 3): a "Run now" button calls the same function
- **Testability**: unit tests pass a single candle and assert the result

### 3.3 Replay (`paper/replay.py`)

```python
def replay_missed_candles(db: Session, max_gap_hours: int = 24) -> int:
    """Called on backend startup. Returns the number of candles replayed.

    1. Look up last successful eval_signal:
       - SELECT MAX(timestamp) FROM signals WHERE fired = 1
       - Fallback: last audit_log entry with event='eval_signal_succeeded'
       - If neither found: log "first startup, no replay needed"

    2. If last_eval < now - 4h:
       - candles_to_replay = all 4H candles between last_eval and now
       - If > max_gap_hours / 4 candles: log warning, truncate to last
         max_gap_hours of candles (e.g., 24h gap = 6 candles)

    3. For each candle in chronological order:
       - Call evaluate_latest_candle(db, forced_candle=candle)
       - Log audit_log row with component=JOB, event=eval_signal_replay,
         context={candle_ts, gap_seconds}

    4. Return count of candles replayed.
    """
```

The replay uses `forced_candle` so the runner processes each candle in sequence. The runner's "pending fills at this candle's open" logic naturally handles the sequential replay.

**Edge case:** If the gap spans the paper-start or a regime boundary, the replay still works because pending fills are scheduled and process at the next candle's open — the same as a live eval.

### 3.4 Sign-of-life — the runner's worst-case failure mode

If the runner crashes mid-cycle:
- DB transaction is atomic — either everything persists or nothing does
- Next eval (at the next 4H boundary) re-evaluates the latest candle (no double-processing, because the runner's `evaluate_signal` is idempotent given the persisted state)
- The `forced_candle` parametrization ensures replay doesn't re-emit signals that already fired

### 3.5 New table: `pending_fills`

```sql
CREATE TABLE pending_fills (
    id              TEXT PRIMARY KEY,     -- UUID
    schedule_ts     TEXT NOT NULL,        -- ISO8601 UTC; the candle that should TRIGGER the fill
    candle_id       TEXT NOT NULL,        -- the candle that needs to be ingested for the fill to fire
    side            TEXT NOT NULL,        -- LONG | SHORT
    type            TEXT NOT NULL,        -- ENTRY | TRIM_1 | TRIM_2 | STOP | TIME_EXIT | REGIME_EXIT
    units           INTEGER NOT NULL,
    expected_fill_price REAL,             -- null for entries; set to next-candle-open for exits
    parent_position_id TEXT,              -- the position this fill belongs to
    parent_signal_id TEXT,                -- the signal that triggered it
    created_at      TEXT NOT NULL,
    fired_at        TEXT,                 -- null while pending
    FOREIGN KEY (parent_position_id) REFERENCES positions(id),
    FOREIGN KEY (parent_signal_id) REFERENCES signals(id)
);
CREATE INDEX idx_pending_fills_schedule ON pending_fills(schedule_ts, fired_at);
```

When a signal fires:
1. Insert a `pending_fills` row with `schedule_ts` = the next 4H candle's timestamp
2. The next eval cycle (at the next 4H boundary) sees the row, processes it at that candle's open

When the fill fires:
1. Update `pending_fills.fired_at` to `now()`
2. Write the resulting `trades` row (if exit) or open the `positions` row (if entry)

### 3.6 Equity tracking

The runner doesn't track equity curve point-by-point (that's the equity page's job). It computes:
- `latest_equity` at the end of `evaluate_latest_candle()`: `cash + (unrealized P&L of open position at this candle's close)`
- Publishes this in the `overview` event for the dashboard

The full equity curve is computed on-demand by `live_metrics.py` for the `/equity` page.

### 3.7 Wire format

`EvalResult` is internal to the runner. The bus publishes **separate** events per type, each with a focused payload:

```python
# runner publishes these (one event per call)
bus.publish('trades',   {'trades': [<new Trade rows from this cycle>]})
bus.publish('signals',  {'signals': [<new Signal rows from this cycle>]})
bus.publish('position', {'position': <updated Position, or None>})
bus.publish('overview', {'pnl_today': 234.56, 'pnl_week': 1234.56, 'pnl_month': 4321.00,
                          'open_positions': 1, 'candle_ts': '2026-08-04T12:00:00Z'})
```

Each SSE event has exactly one event_type and a typed payload. Subscribers pick which event types to filter via the `?types=` query parameter.

### 3.8 Cash balance persistence

The runner needs a persistent cash balance (the backtest driver has it in-memory only). Add a singleton `paper_state` table:

```sql
CREATE TABLE paper_state (
    id              INTEGER PRIMARY KEY CHECK (id = 1),   -- singleton
    cash_balance    REAL NOT NULL,
    initial_capital REAL NOT NULL,
    start_date      TEXT NOT NULL,        -- ISO8601 date
    last_eval_at    TEXT NOT NULL,        -- ISO8601 UTC of last successful eval
    last_updated_at TEXT NOT NULL
);
```

Created on first startup with `cash_balance = settings.PAPER_INITIAL_CAPITAL` (default 100,000), `initial_capital = same`, `start_date = today`. The runner reads/writes `cash_balance` on every cycle (debit on entry fill, credit on exit fill). `last_eval_at` is updated on every successful eval; the replay uses this to find the gap.

This is intentionally distinct from `positions.realized_pnl` (sum of closed trade PnLs) — `cash_balance` is the canonical per-candle cash state, more accurate than `initial_capital + sum(trades.pnl)` because pending fills may not yet be in `trades`.

---

## 4. API endpoints + SSE auth

### 4.1 REST endpoints

| Method | Path | Purpose | Auth | Returns |
|---|---|---|---|---|
| `GET` | `/api/health` | Liveness + system health | None | `{status, db, oanda, last_candle_age_s, last_eval_at, last_signal_at, last_trade_at, mode}` |
| `GET` | `/api/overview` | Dashboard home | Cookie or Basic | `{regime, last_close, pnl_today, pnl_week, pnl_month, open_positions, system_health, recent_signals}` |
| `GET` | `/api/equity?mode=paper` | Live equity curve | Cookie or Basic | `{equity_curve, drawdown_curve, monthly_returns, metrics}` |
| `GET` | `/api/trades` | Trade log | Cookie or Basic | `{trades: [...], total_count, pnl_summary}` |
| `GET` | `/api/signals` | Signal log | Cookie or Basic | `{signals: [...], total_count, by_type}` |
| `GET` | `/api/regime` | Regime history | Cookie or Basic | `{timeline: [...], indicators: {tips, dxy, vix}, stats}` |
| `GET` | `/api/events/stream` | **SSE endpoint** | Cookie only | stream of events |
| `POST` | `/api/auth/login` | Sets session cookie | None | `204 No Content` or 401 |
| `POST` | `/api/auth/logout` | Clears session cookie | Cookie or Basic | `204 No Content` |
| `GET` | `/api/auth/me` | Confirms session validity | Cookie or Basic | `{username, mode}` |

All endpoints (except `/api/health` and `/api/auth/login`) require:
- Valid session cookie (preferred), OR
- HTTP Basic auth (fallback for API/debug calls and tools like `curl`)

Middleware checks cookie first, then Basic. Returns 401 if both fail.

### 4.2 Query parameters

| Endpoint | Param | Type | Default | Range |
|---|---|---|---|---|
| `/api/trades` | `date_from`, `date_to` | ISO8601 | last 30 days | any |
| `/api/trades` | `side` | `LONG\|SHORT` | None | — |
| `/api/trades` | `regime` | `BULL\|BEAR\|MIXED` | None | — |
| `/api/trades` | `exit_reason` | `TRIM_1\|TRIM_2\|STOP\|TIME_EXIT\|REGIME_EXIT` | None | — |
| `/api/trades` | `format` | `json\|csv` | `json` | — |
| `/api/trades` | `limit` | int | 200 | 1-1000 |
| `/api/trades` | `offset` | int | 0 | 0-∞ |
| `/api/signals` | `date_from`, `date_to` | ISO8601 | last 7 days | any |
| `/api/signals` | `type` | `ENTRY\|TRIM_1\|TRIM_2\|STOP\|TIME_EXIT\|REGIME_EXIT` | None | — |
| `/api/signals` | `side` | `LONG\|SHORT` | None | — |
| `/api/signals` | `fired` | int (0/1) | None | — |
| `/api/signals` | `limit` | int | 200 | 1-1000 |
| `/api/signals` | `offset` | int | 0 | 0-∞ |
| `/api/regime` | `date_from`, `date_to` | ISO8601 | last 90 days | any |
| `/api/equity` | `mode` | `paper\|live` | `paper` | — |
| `/api/equity` | `date_from`, `date_to` | ISO8601 | paper start | any |
| `/api/events/stream` | `types` | comma-list | `trades,signals,regime,overview,position` | — |

### 4.3 SSE endpoint contract

**`GET /api/events/stream?types=trades,signals,regime,overview,position`**

- **Auth:** Valid session cookie (HTTP Basic doesn't work with EventSource). The middleware accepts the cookie. If unauthenticated, returns 401 — the browser stops the EventSource.
- **Event types (comma-separated):** `trades`, `signals`, `regime`, `overview`, `position`. Client picks which to subscribe to.
- **Heartbeat:** Server sends `:heartbeat\n\n` every 15s (SSE comment line — keeps connection alive through proxies).
- **Server-initiated events:** `event: <type>\ndata: <json>\n\n` per event published to the bus.
- **Initial snapshot:** On connect, the server sends a `snapshot` event with the current state for each subscribed type. The snapshot payload:

```json
{
  "regime": "BULL",
  "last_eval_at": "2026-08-04T12:10:00Z",
  "last_candle_at": "2026-08-04T12:00:00Z",
  "open_position": { "id": "...", "remaining_units": 33, "current_stop": 2390.50, ... } | null,
  "recent_signals": [<last 10 signals>],
  "recent_trades": [<last 10 closed trades>],
  "pnl_today": 234.56, "pnl_week": 1234.56, "pnl_month": 4321.00
}
```

The client uses this to populate TanStack Query caches on first connect, so subsequent SSE deltas are appends, not overwrites.
- **Reconnect:** Standard EventSource auto-reconnect on disconnect. Initial snapshot ensures the client is in sync after reconnect.
- **Backpressure:** If a client is too slow, the bus's per-subscriber `Queue` (max 100 items) drops the oldest events and emits a `dropped` event. Client should fall back to a REST refetch on `dropped`.

**Example SSE stream:**
```
event: snapshot
data: {"trades": [...], "position": null, "last_eval_at": "2026-08-04T12:10:00Z"}

event: trades
data: {"trades": [{"id": "...", "side": "LONG", "units": 17, ...}]}

event: signals
data: {"signals": [{"id": "...", "type": "TRIM_1", "fired": true, ...}]}

event: overview
data: {"pnl_today": 234.56, "pnl_week": 1234.56, "open_positions": 1}

:heartbeat

event: position
data: {"position": {"id": "...", "remaining_units": 33, "current_stop": 2390.50, ...}}
```

### 4.4 EventBus (`events/bus.py`)

```python
class EventBus:
    """In-process pub/sub for SSE. Per-subscriber bounded queue."""
    
    def __init__(self, max_queue_size: int = 100):
        self._subscribers: list[asyncio.Queue] = []
        self._max_queue_size = max_queue_size
    
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.append(q)
        return q
    
    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.remove(q)
    
    def publish(self, event_type: str, data: dict) -> None:
        for q in self._subscribers:
            if q.full():
                # Drop oldest; emit 'dropped' if subscriber's listener cares
                try: q.get_nowait()
                except asyncio.QueueEmpty: pass
                # Mark the dropped event
                try:
                    q.put_nowait(("dropped", {}))
                except asyncio.QueueFull: pass
            try:
                q.put_nowait((event_type, data))
            except asyncio.QueueFull: pass


# Singleton: bus = EventBus() exposed via mrg.events.bus.bus
```

### 4.5 Cookie auth — `api/auth.py`

```python
@router.post("/api/auth/login")
async async def login(request: Request, form: OAuth2PasswordRequestForm = Depends()):
    """Validates against env vars, sets HttpOnly session cookie."""
    if not (form.username == settings.DASHBOARD_USERNAME
            and form.password == settings.DASHBOARD_PASSWORD):
        raise HTTPException(401, "Invalid credentials")
    session_id = secrets.token_urlsafe(32)
    expires_at = datetime.utcnow() + timedelta(days=7)
    db.add(UserSession(id=session_id, username=form.username, expires_at=expires_at, ...))
    db.commit()
    response = JSONResponse({"username": form.username})
    response.set_cookie(
        key="mrg_session",
        value=session_id,
        httponly=True,
        secure=True,             # HTTPS only in production
        samesite="none",         # required for cross-origin (frontend on *.up.railway.app, backend on *.up.railway.app)
        expires=expires_at,
    )
    return response

@router.post("/api/auth/logout")
async def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    session_id = request.cookies.get("mrg_session")
    if session_id:
        db.query(UserSession).filter_by(id=session_id).delete()
        db.commit()
    response.delete_cookie("mrg_session")
    return Response(status_code=204)

@router.get("/api/auth/me")
async def me(request: Request, db: Session = Depends(get_db)) -> dict:
    session_id = request.cookies.get("mrg_session")
    if not session_id:
        raise HTTPException(401)
    session = db.query(UserSession).filter_by(id=session_id).first()
    if not session or session.expires_at < datetime.utcnow():
        raise HTTPException(401)
    return {"username": session.username, "mode": settings.MODE}
```

### 4.6 Middleware — `auth.py`

```python
async def require_auth(request: Request) -> str:
    """Returns username. Raises 401 if no valid auth.

    Order: cookie first, Basic second. Both may be present; cookie wins.
    """
    # 1. Try cookie
    session_id = request.cookies.get("mrg_session")
    if session_id:
        session = db.query(UserSession).filter_by(id=session_id).first()
        if session and session.expires_at > datetime.utcnow():
            return session.username
        # else: stale cookie — fall through to Basic
    
    # 2. Try HTTP Basic
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Basic "):
        creds = base64.b64decode(auth[6:]).decode("utf-8", "ignore")
        if ":" in creds:
            u, p = creds.split(":", 1)
            if (u == settings.DASHBOARD_USERNAME 
                and p == settings.DASHBOARD_PASSWORD):
                return u
    
    raise HTTPException(401, "Authentication required",
                        headers={"WWW-Authenticate": 'Basic realm="MRG"'})
```

The middleware is mounted as a FastAPI dependency on all routes except `/api/health` and `/api/auth/login`.

### 4.6.1 CORS for cross-origin cookies

Phase 2's frontend (Next.js on `mrg.up.railway.app`) and backend (FastAPI on `mrg-backend.up.railway.app`) are on different Railway subdomains — the frontend's `NEXT_PUBLIC_API_URL` points to the backend. For the cookie to be sent on cross-origin requests:

- **Backend CORS middleware** in `main.py` must allow the frontend origin with credentials:
  ```python
  app.add_middleware(
      CORSMiddleware,
      allow_origins=[settings.FRONTEND_URL],   # e.g., "https://mrg.up.railway.app"
      allow_credentials=True,                 # required for cookies
      allow_methods=["*"],
      allow_headers=["*"],
  )
  ```
- **`FRONTEND_URL`** is a new env var (default empty in dev; set in Railway). Required for cookie auth to work in production.
- **`allow_origins` must list the specific origin**, not `["*"]`, when `allow_credentials=True` (browser spec).

In local dev (docker-compose), the frontend is at `http://localhost:3000` and the backend is at `http://localhost:8000` — also cross-origin. `FRONTEND_URL=http://localhost:3000` is set in `.env.example`.

### 4.7 `UserSession` table

```sql
CREATE TABLE user_sessions (
    id              TEXT PRIMARY KEY,     -- session token (32 bytes url-safe)
    username        TEXT NOT NULL,
    expires_at      TEXT NOT NULL,        -- ISO8601 UTC
    created_at      TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL
);
CREATE INDEX idx_user_sessions_expires ON user_sessions(expires_at);
```

A scheduled job (in Phase 4, or a simple cron in Phase 2) deletes sessions older than 30 days. For Phase 2, a simple cleanup-on-login kills older sessions when a new one is created.

### 4.8 Frontend `/login` page (updated)

The existing `/login` page (per UI_DESIGN §3) currently posts to `POST /api/auth/login` and stores credentials in `localStorage` if "Remember me" is checked. With the new cookie auth:

- **Always** POST to `/api/auth/login` (form-urlencoded, OAuth2PasswordRequestForm-compatible)
- Browser auto-stores the cookie returned via `Set-Cookie`
- `localStorage` stores only `username` (for display), never the password
- On 401 from any subsequent request, redirect to `/login`
- On page reload, `GET /api/auth/me` validates the cookie; if 200, user is logged in; if 401, redirect to `/login`

---

## 5. Dashboard pages + SSE client

### 5.1 Pages to build

| Route | Phase 2 scope | Components |
|---|---|---|
| `/login` | **Update** — POST to `/api/auth/login`, store cookie, validate via `/api/auth/me` on reload | Form, Button, error states |
| `/` (Overview) | **Update** — add P&L today/week/month, open positions, recent signals | Card, Badge, Table, Recharts sparkline |
| `/equity` | **Update** — add Live mode selector alongside Backtest mode | Tabs (Live \| Backtest \| Compare), Recharts line/area, custom heatmap |
| `/trades` | **New** — filterable trade log per UI_DESIGN §4.4 | TanStack Table, DateRangePicker, DropdownMenu, CSV export |
| `/signals` | **New** — signal log with full context per UI_DESIGN §4.5 | TanStack Table, `@uiw/react-json-view`, Badge |
| `/regime` | **New** — regime timeline + indicator overlays per UI_DESIGN §4.6 | Recharts BarChart (timeline), LineChart (TIPS/DXY/VIX), Tabs |
| `/backtest` | No change | — |
| `/live` | Phase 3 | — |
| `/settings` | Phase 3 (start paper button is Phase 3+) | — |

### 5.2 SSE client (`/lib/api/sse.ts`)

```typescript
type EventType = 'trades' | 'signals' | 'regime' | 'overview' | 'position' | 'snapshot' | 'dropped';

interface SSEOptions {
  types: EventType[];                         // which events to subscribe to
  onEvent: (type: EventType, data: any) => void;
  onSnapshot?: (data: any) => void;          // called once on connect
  onDropped?: () => void;                     // called when bus dropped events
  url?: string;                               // default '/api/events/stream'
}

export function createSSE(opts: SSEOptions): () => void {
  // Returns a cleanup function that closes the EventSource.
  const params = new URLSearchParams({ types: opts.types.join(',') });
  const url = `${opts.url ?? '/api/events/stream'}?${params}`;
  const es = new EventSource(url, { withCredentials: true });  // <-- cookie sent

  es.addEventListener('snapshot', e => {
    opts.onSnapshot?.(JSON.parse((e as MessageEvent).data));
  });
  for (const t of opts.types) {
    es.addEventListener(t, e => {
      opts.onEvent(t, JSON.parse((e as MessageEvent).data));
    });
  }
  es.addEventListener('dropped', () => opts.onDropped?.());

  // EventSource auto-reconnects on disconnect, but we add an explicit
  // reconnect-after-window-focus event handler too
  return () => es.close();
}
```

Usage (in a page component, e.g. `/trades/page.tsx`):
```typescript
useEffect(() => {
  const cleanup = createSSE({
    types: ['trades'],
    onSnapshot: (data) => queryClient.setQueryData(['trades'], data),
    onEvent: (type, data) => {
      queryClient.setQueryData(['trades'], (old: any) => ({
        ...old,
        trades: [...(old?.trades || []), ...data.trades],
      }));
    },
  });
  return cleanup;
}, [queryClient]);
```

### 5.3 Page-specific behavior

**`/trades` (NEW):**
- Default: Last 30 days of trades (configurable via date picker)
- Filters: date range, side, regime, exit reason
- Sort: any column
- Row click: expand inline to show the price chart around the trade (TradingView LWC, 60-day window centered on entry)
- CSV export button: `GET /api/trades?format=csv&...`
- SSE: subscribes to `trades` events; new trades appear at the top automatically

**`/signals` (NEW):**
- Default: Last 7 days of signals (signals are denser than trades)
- Filters: date range, type, side, fired/not-fired
- Row click: expand to show full context JSON (using `@uiw/react-json-view`)
- "Why didn't it fire?" highlighting for non-fired signals (red reason badge)
- SSE: subscribes to `signals` events

**`/regime` (NEW):**
- Default: Last 90 days
- Tabs: Timeline | TIPS | DXY | VIX
- Timeline: Recharts BarChart, one bar per day, colored by regime state
- TIPS: LineChart with 20-day change overlay band (gold line)
- DXY: LineChart with 50-day SMA overlay
- VIX: LineChart with 25-threshold reference line + 5-day-change sparkline
- SSE: subscribes to `regime` events; mainly refreshes indicator data

**`/overview` (UPDATE):**
- New cards: P&L today ($, %), P&L week, P&L month, YTD
- New: Open positions card (table of positions where `closed_at IS NULL`)
- New: Recent signals card (last 10 signals)
- Existing: Regime card, Last 4H close, System health
- SSE: subscribes to `overview` and `position` events; P&L updates in real-time

**`/equity` (UPDATE):**
- Mode selector: Live | Backtest | Compare (existing; just add Live data)
- Live mode: `GET /api/equity?mode=paper` — computes curve from live trades
- SSE: subscribes to `overview` events for live P&L updates on the equity curve endpoint as a refresh trigger

**`/login` (UPDATE):**
- POST to `/api/auth/login` (form-urlencoded, OAuth2PasswordRequestForm-compatible)
- On success: `Set-Cookie` automatically stored by browser; redirect to `/`
- On 401: show "Invalid credentials"
- On reload: `GET /api/auth/me` validates cookie; if 200, stay; if 401, redirect to `/login`
- localStorage stores only `username` (for display), never the password

### 5.4 Empty / loading / error states

Per UI_DESIGN §8:
- Loading: Skeleton placeholders
- Error: Inline error + Retry button
- Empty: Friendly message ("No trades yet — the strategy will log a trade when it enters the first position.")
- Stale: Yellow banner if last SSE event > 5 min ago

### 5.5 TanStack Query configuration

```typescript
const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 60_000,                     // 60s default
      gcTime: 5 * 60_000,                    // 5 min garbage collection
      refetchOnWindowFocus: true,
      retry: 1,
    },
  },
});
```

SSE updates mutate the Query cache (faster than refetching). On reconnect, `onSnapshot` replaces the cache; on `dropped`, invalidate the affected query to trigger a full refetch.

### 5.6 Component reuse

The chart components (`EquityCurve`, `DrawdownChart`, `MonthlyHeatmap`) live in `frontend/src/components/charts/` and are reused across `/equity` (Live + Backtest mode), `/backtest` (run detail), and `/overview` (sparkline). Phase 1's `/equity` already uses some of these — Phase 2 just makes them shared utilities rather than inline.

---

## 6. Testing strategy

### 6.1 Unit tests

| Layer | Tests | Approach |
|---|---|---|
| **Runner** | `test_runner_no_position_no_signal`, `test_runner_entry_signal_creates_pending_fill`, `test_runner_pending_fill_at_next_candle`, `test_runner_trim_closes_partial_position`, `test_runner_stop_closes_full_position`, `test_runner_time_exit_closes_full_position`, `test_runner_regime_exit_closes_full_position`, `test_runner_mixed_regime_halves_size`, `test_runner_sizing_rejected_emits_non_fired_signal`, `test_runner_persists_in_single_transaction` | Fixtures: 1-2 weeks of 4H candles + indicators; in-memory SQLite |
| **Replay** | `test_replay_no_missed_candles`, `test_replay_one_missed_candle`, `test_replay_24h_gap_replays_all`, `test_replay_72h_gap_truncates_to_24h_with_warning`, `test_replay_idempotent_no_duplicate_signals` | Mock DB; assert audit_log entries |
| **EventBus** | `test_bus_publishes_to_all_subscribers`, `test_bus_drops_oldest_on_overflow`, `test_bus_dropped_event_after_100_items` | In-memory asyncio |
| **Auth** | `test_login_valid_creds_sets_cookie`, `test_login_invalid_creds_returns_401`, `test_session_cookie_validates`, `test_session_cookie_expired_returns_401`, `test_logout_clears_session`, `test_basic_auth_still_works_as_fallback`, `test_sse_with_cookie_succeeds`, `test_sse_without_cookie_returns_401` | httpx.AsyncClient; TestClient |
| **API filters** | `test_trades_filter_by_date_range`, `test_trades_filter_by_regime`, `test_trades_csv_export`, `test_signals_filter_by_fired`, `test_signals_filter_by_type`, `test_regime_default_last_90_days`, `test_regime_returns_indicator_overlays` | In-memory SQLite with fixture data |
| **Live metrics** | `test_compute_equity_curve_walks_candles`, `test_compute_metrics_matches_backtest_metrics_on_identical_trades` | Same trade fixture used by Phase 1 backtest tests |
| **SSE endpoint** | `test_sse_sends_snapshot_on_connect`, `test_sse_filters_by_event_type`, `test_sse_heartbeat_every_15s`, `test_sse_publisher_pushes_to_subscribers`, `test_sse_reconnect_resends_snapshot` | httpx.AsyncClient with `stream()` |

### 6.2 Integration tests

| Test | Scope |
|---|---|
| `test_paper_pipeline_end_to_end_one_week` | Run ingestion → eval_signal → API endpoints → SSE events. Asserts trade/signal rows are created, positions update correctly, API returns expected data. Uses real OandaAdapter mock and in-memory SQLite. |
| `test_paper_pipeline_persists_across_restart` | Run runner for 3 candles, restart (new DB session), run replay → same final state. |
| `test_paper_pipeline_sse_drives_frontend_cache` | Subscribe to SSE, run runner, assert browser cache mutations land in correct order. |
| `test_paper_pipeline_regime_change_triggers_exit` | Force a regime flip, assert next eval emits REGIME_EXIT signal and closes position. |

### 6.3 Frontend tests

| Test | Approach |
|---|---|
| `test_login_form_submits_to_auth_endpoint` | vitest + @testing-library/react |
| `test_trades_page_renders_table_with_filters` | Mock `/api/trades` response; render page; assert filters/sorting |
| `test_sse_client_auto_reconnects` | Mock EventSource; simulate close; assert reconnect after backoff |
| `test_overview_pnl_updates_on_overview_event` | Mock SSE; trigger `overview` event; assert DOM updates |
| `test_equity_page_live_mode_loads_equity_curve` | Mock `/api/equity?mode=paper`; render; assert chart populated |

### 6.4 End-to-end verification (the Phase 2 gate)

This is the user-facing gate. Per PAPER_TRADING.md §8:

**Setup:**
1. `MODE=paper` in `.env`, `OANDA_API_KEY_PRACTICE` and `OANDA_ACCOUNT_ID_PRACTICE` set
2. `docker-compose up --build`
3. Verify `GET /api/health` returns `mode: paper`, `last_eval_at: <recent>`, `last_candle_at: <recent>`
4. Open `/login`, enter credentials, verify session cookie set, redirect to `/`

**Daily check (loop):**
1. Verify `/overview` shows current regime, last 4H close, open positions (if any), P&L today
2. Verify `/signals` accumulates entries at each 4H boundary
3. Verify `/trades` shows closed trades with regime context

**After 3 months AND ≥30 trades:**
1. Pull `/api/equity?mode=paper` — assert metrics match the go-live criteria
2. Check `STRATEGY.md` §14 gates:
   - Paper profit factor > 1.3 ✓ or ✗
   - Paper max drawdown < 10% ✓ or ✗
   - Paper Sharpe > 0.8 ✓ or ✗
   - Spread confirmed ≤ $0.30 on XAU/USD at typical hours ✓ or ✗
   - Manual kill switch tested (Practice the procedure before going live.) ✓ or ✗
   - No data outages > 1 trading day ✓ or ✗

**Pass:** Promote to Phase 3 (Live Trading) per PRD §5.
**Fail:** Iterate the spec (per BACKTEST.md §15.6 / PAPER_TRADING.md §8), not the project.

### 6.5 Risks & mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Backend restart during 4H boundary | Medium | Medium | Bounded replay (≤24h) on restart; gap > 24h logs warning |
| SSE client disconnects (browser tab background, network blip) | Medium | Low | EventSource auto-reconnects; `snapshot` event re-syncs on connect |
| Runner crashes mid-cycle | Low | Medium | DB transaction atomic; next eval re-evaluates idempotently |
| OANDA Practice rate limits during 4H peak | Low | Low | Existing 3-retry tenacity in OandaAdapter |
| Cookie session expires during long-running SSE | Low | Low | Server sends 401 mid-stream; client redirects to `/login` |
| Indicators lag (FRED TIPS 1-day lag is normal) | Low | Low | Documented in `daily_indicators.stale_since` |
| Live metrics diverge from backtest metrics | Low | High | Same `compute_metrics()` function on both; unit test asserts identical output for identical trade lists |

---

## 7. Out-of-scope (explicit deferrals)

- **Live trading, kill switch, broker reconciliation** — Phase 3
- **Telegram alerts, daily SQLite backups, structured logging** — Phase 4
- **Manual-fill tracking** (user's OANDA Practice fills) — deferred; see PAPER_TRADING.md §11 Q1
- **Real-time price streaming on dashboard** — SSE is for events, not tick-by-tick prices
- **TradingView LWC streaming chart** — not in v1; static chart with the day's candles is enough
- **TradingView LWC live indicator overlays** — not in v1
- **Multi-user auth** — single-user env-var auth; v1.3 adds multi-user
- **`/live` and `/settings` pages** — Phase 3
- **Optimization: pre-computed metrics cache** — on-demand is fast enough for 30+ trades over 3 months
- **SSE in live mode** — Phase 3 (live mode is more often checked, so polling is fine there)

---

## 8. Schema migrations

### 8.1 `pending_fills` and `paper_state` migrations

```python
# backend/alembic/versions/<rev>_add_pending_fills_and_paper_state.py
def upgrade():
    op.create_table(
        "pending_fills",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("schedule_ts", sa.Text, nullable=False),
        sa.Column("candle_id", sa.Text, nullable=False),
        sa.Column("side", sa.Text, nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("units", sa.Integer, nullable=False),
        sa.Column("expected_fill_price", sa.Float, nullable=True),
        sa.Column("parent_position_id", sa.Text, nullable=True),
        sa.Column("parent_signal_id", sa.Text, nullable=True),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("fired_at", sa.Text, nullable=True),
        sa.ForeignKeyConstraint(["parent_position_id"], ["positions.id"]),
        sa.ForeignKeyConstraint(["parent_signal_id"], ["signals.id"]),
    )
    op.create_index("idx_pending_fills_schedule", "pending_fills", ["schedule_ts", "fired_at"])

    op.create_table(
        "paper_state",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.CheckConstraint("id = 1", name="ck_paper_state_singleton"),
        sa.Column("cash_balance", sa.Float, nullable=False),
        sa.Column("initial_capital", sa.Float, nullable=False),
        sa.Column("start_date", sa.Text, nullable=False),
        sa.Column("last_eval_at", sa.Text, nullable=False),
        sa.Column("last_updated_at", sa.Text, nullable=False),
    )

def downgrade():
    op.drop_table("paper_state")
    op.drop_index("idx_pending_fills_schedule", "pending_fills")
    op.drop_table("pending_fills")
```

### 8.2 `user_sessions` migration

```python
def upgrade():
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("username", sa.Text, nullable=False),
        sa.Column("expires_at", sa.Text, nullable=False),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("last_seen_at", sa.Text, nullable=False),
    )
    op.create_index("idx_user_sessions_expires", "user_sessions", ["expires_at"])

def downgrade():
    op.drop_index("idx_user_sessions_expires", "user_sessions")
    op.drop_table("user_sessions")
```

`models.py` updated to add `PendingFill` and `UserSession` SQLAlchemy ORM classes.

---

## 9. References

- [`docs/STRATEGY.md`](../../STRATEGY.md) v1.4 §6 (execution semantics), §14 (go-live criteria)
- [`docs/PRD.md`](../../PRD.md) v0.5 §5 (Phase 2 deliverables + gate), §6.5 (UI pages), §11 (risk/safety)
- [`docs/ARCHITECTURE.md`](../../ARCHITECTURE.md) v0.4 §1 (module structure), §3 (canonical DDL), §6 (FastAPI endpoints), §7 (job scheduling), §11 (state machines), §14 (testing strategy)
- [`docs/PAPER_TRADING.md`](../../PAPER_TRADING.md) v0.4 (operations guide; this spec implements it)
- [`docs/BACKTEST.md`](../../BACKTEST.md) v0.4 §7 (metrics), §15.5/15.6 (small-account gates)
- [`docs/UI_DESIGN.md`](../../UI_DESIGN.md) v0.3 §4.4 (Trades), §4.5 (Signals), §4.6 (Regime), §3 (Login), §6.1 (PriceChart), §7 (state management)
- [`docs/DATA_PIPELINE.md`](../../DATA_PIPELINE.md) v0.3 §4 (TIPS), §7 (staleness), §9 (backfill)
- docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md (Phase 1 spec; same code path)

---

**End of Phase 2 Paper Trading Design.** Spec self-review complete (9 issues fixed inline: clarified pending_fills schedule semantics; bounded replay's max_gap_hours semantics; `forced_candle` distinguishes replay from live; `latest_equity` published in the `overview` event; "first startup, no replay" case; added `paper_state` singleton table for cash balance persistence; documented `SameSite=None; Secure` for cross-origin cookies on Railway; added CORS middleware + `FRONTEND_URL` env var; clarified SSE wire format (separate events per type, not bundled); detailed the snapshot payload). Ready for user review.
