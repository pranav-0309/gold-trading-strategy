# Phase 3 Live Trading — Design Spec

**Project:** MRG — Macro Regime Gold Trading System
**Phase:** 3 (Live trading on OANDA fxTrade with safety rails)
**Status:** Approved design, pre-implementation
**Date:** 2026-08-07
**Author:** Brainstorming session between user and assistant
**Related canonical docs:**
- [`docs/STRATEGY.md`](../../STRATEGY.md) v1.4 — trading rules, §6 execution semantics, §9 circuit breakers, §14 go-live criteria
- [`docs/PRD.md`](../../PRD.md) v0.5 — product requirements, §5 Phase 3 gate, §11 risk/safety
- [`docs/ARCHITECTURE.md`](../../ARCHITECTURE.md) v0.4 — module layout, DDL, API, jobs
- [`docs/LIVE_TRADING.md`](../../LIVE_TRADING.md) v0.4 — operations guide (this spec implements it)
- [`docs/PAPER_TRADING.md`](../../PAPER_TRADING.md) v0.4 — same-code-path invariant
- [`docs/UI_DESIGN.md`](../../UI_DESIGN.md) v0.3 — §1 TopBar, §4.7 `/live`, §4.8 `/settings`
- [`docs/DATA_PIPELINE.md`](../../DATA_PIPELINE.md) v0.3 — §3 OANDA, §7 staleness

---

## 0. Goal & Scope

**Goal (PRD §5 Phase 3):** Place real orders against OANDA's `fxTrade` Live account, with the full safety stack from `LIVE_TRADING.md`: pre-flight checks, idempotent order execution, 5-minute reconciliation, kill switch, and a 30-day shadow period with a $5 daily-loss cap.

**Gate (PRD §5):** 30 days of live-mode shadow operation with the $5 cap and no integration bugs caught by reconciliation. After that, the cap is removed manually and live trading proceeds at full size (with `max_units_cap` for the first 60 days per LIVE_TRADING.md §4.1 step 2).

**Hard rule (LIVE_TRADING.md §1):** never enable `MODE=live` until the Phase 2 paper-trading gate has passed (≥3 months / ≥30 trades / metrics met). This spec assumes paper trading is already passing; it does not re-validate that gate.

**Implementation waves (Approach A — one spec, three sequential implementation groups in the plan):**
- **Wave A — Order execution plumbing.** OandaClient extensions, `live_orders` table, `mode` column on positions/trades, `live/executor.py` with pre-flight checks, `paper/runner.py` extended with `mode='live'` branch. Behind `MODE=paper`, behavior is identical to today.
- **Wave B — Safety rails.** Reconciliation job, kill switch, shadow mode daily-loss cap, circuit breakers wired to live pre-flight checks. Still testable on Practice via `MODE=paper` + a "force shadow" setting.
- **Wave C — Dashboard visibility.** `/api/live/*` endpoints, `/api/equity?mode=live`, `/api/settings` GET/PUT, new SSE event types, `/live` page, `/settings` page, TopBar kill switch button.

**Out of scope (Phase 3):**
- Phase 4 (Telegram alerts, daily SQLite backups, structured-logging polish, remote `/kill` Telegram command)
- Multi-account support — deferred to v2 per LIVE_TRADING.md §12 Q1
- Order types beyond MARKET (limit orders) — deferred to v1.2 per LIVE_TRADING.md §12 Q2
- OANDA-side trailing stops (vs local trailing) — deferred to v1.2 per LIVE_TRADING.md §12 Q3
- Auto-resume after circuit breaker — manual is safer per LIVE_TRADING.md §12 Q4
- Multi-user auth (single-user env-var auth continues)
- TradingView LWC streaming chart (static chart is sufficient for v1)
- Real-time price streaming on dashboard (SSE is for events, not tick-by-tick)

---

## 1. Resolved decisions (this session)

These were locked in via one-at-a-time questions during brainstorming:

| # | Decision | Choice | Reason |
|---|---|---|---|
| 1 | Live runner architecture | **Extend paper runner with mode branch** | Smallest delta; preserves "same code path" invariant; one replay/test surface. Live logic in sibling `live/executor.py` module called by `paper/runner.py`. |
| 2 | Broker abstraction | **Extend `OandaClient` with order methods; no Protocol** | Matches existing pattern; tests mock at httpx layer (via `respx`). Smaller diff; broker swap deferred to v2. |
| 3 | Live state storage | **Reuse the generic `settings` table** | Matches LIVE_TRADING.md §4.2 exactly; zero new schema; settings.py already exists in Phase 0. |
| 4 | Order tracking schema | **New dedicated `live_orders` table** | Cleanest separation of paper vs live concerns; FK to `pending_fills.id`; carries idempotency key + OANDA order/trade IDs. |
| 5 | Trade mode discriminator | **Add `mode` column to `positions` and `trades`** | Simple to filter for `/api/equity?mode=live` and `/api/trades?mode=live`; explicit; index on `(mode, closed_at)`. |
| 6 | Unknown position recovery | **Alert-only, wait for human** | Per Approach A decision: log CRITICAL + insert local row, no auto-flatten. The kill switch is the manual flatten path. |
| 7 | Phase 3 delivery approach | **One spec, three sequential implementation waves in the plan** | Safest; matches Phase 1/2 cadence; reviewable at each wave boundary. |

These are the canonical Phase 3 decisions. Anything that contradicts them is a bug.

---

## 2. Module layout & changes

### 2.1 New files

| Path | Purpose |
|---|---|
| `backend/src/mrg/live/__init__.py` | Package marker |
| `backend/src/mrg/live/executor.py` | `LiveExecutor` class — pre-flight checks, order placement, idempotency, fill polling, post-fill position update |
| `backend/src/mrg/live/reconcile.py` | `reconcile_positions()` — compare local positions to OANDA state every 5 min |
| `backend/src/mrg/live/killswitch.py` | `pull_kill_switch()`, `get_kill_switch_state()`, `reset_kill_switch()` |
| `backend/src/mrg/live/daily_pnl.py` | Track today's realized P&L + unrealized P&L; compute circuit breakers |
| `backend/src/mrg/jobs/reconcile.py` | APScheduler job — calls `reconcile_positions()`, publishes events |
| `backend/src/mrg/jobs/live_poll.py` | APScheduler job — every 60s in live mode; refreshes `/api/overview`, `/api/live/*`, reconciliation inputs |
| `backend/src/mrg/api/live.py` | `/api/live/account`, `/api/live/positions`, `/api/live/close-position/{id}`, `/api/live/close-all`, `/api/live/reconcile`, `/api/live/daily-pnl` |
| `backend/src/mrg/api/settings.py` | `/api/settings` GET + PUT, `/api/settings/run-now` |
| `backend/alembic/versions/0005_add_live_orders.py` | `live_orders` table + indexes; adds `oanda_order_id` and `current_stop` columns to `positions` |
| `backend/alembic/versions/0006_add_mode_to_positions_trades.py` | `mode` column on `positions` and `trades` with indexes |
| `frontend/src/app/live/page.tsx` | `/live` page per UI_DESIGN §4.7 |
| `frontend/src/app/settings/page.tsx` | `/settings` page per UI_DESIGN §4.8 |
| `frontend/src/components/live/KillSwitchButton.tsx` | 2-step confirm modal; variants: `compact` (TopBar) + `full` (`/live` page header) |
| `frontend/src/components/live/ReconciliationStatus.tsx` | Status badge + last-reconcile timestamp |
| `frontend/src/components/live/ModeBadge.tsx` | "Paper" / "Live" / "Shadow" badge for TopBar + page headers |
| `frontend/src/components/live/ClosePositionButton.tsx` | Per-position 2-step close modal for `/live` table rows |
| `frontend/src/components/live/AccountSummaryCard.tsx` | Balance + margin + unrealized P&L card for `/live` page |
| `frontend/src/components/live/OpenPositionsTable.tsx` | TanStack Table of open live positions |
| `frontend/src/components/live/RecentOrdersTable.tsx` | TanStack Table of last 10 live orders |
| `frontend/src/components/settings/RiskCard.tsx` | Mutable risk parameters card for `/settings` |
| `frontend/src/components/settings/ManualControlsCard.tsx` | "Run now" + "Reconcile now" buttons |

### 2.2 Expanded files

| Path | Addition |
|---|---|
| `backend/src/mrg/data/oanda_client.py` | `place_order()`, `cancel_order()`, `modify_order_stop_loss()`, `close_position()` methods; new `OandaOrderResult` dataclass. Tenacity retry policy already covers 5xx/429. |
| `backend/src/mrg/data/errors.py` | Use existing `OandaOrderError` for non-retryable 4xx (insufficient margin, invalid stop-loss price, instrument halted). |
| `backend/src/mrg/paper/runner.py` | After creating a `pending_fills` row, branch on `mode`: live calls `LiveExecutor.place_pending_fill()`; paper continues to write fill to `paper_state` and `pending_fills.fired_at` as today. |
| `backend/src/mrg/jobs/scheduler.py` | Register `reconcile` (every 5 min, live mode only) and `live_poll` (every 60s, live mode only) per ARCHITECTURE.md §7; gate both on `settings.MODE == 'live'` (read from env at startup). |
| `backend/src/mrg/events/bus.py` | New event types: `orders`, `kill_switch`, `reconciliation`. Snapshot payload extended (§5.5). |
| `backend/src/mrg/main.py` | Mount `/api/live/*` and `/api/settings` routers; CORS unchanged (Phase 2 already configured). |
| `backend/src/mrg/api/overview.py` | Add `kill_switch_state`, `last_reconcile_at`, `last_reconcile_status`, `shadow_mode` fields to existing `/api/overview` response. |
| `backend/src/mrg/api/equity.py` | `?mode=live` filter; compute curve from `trades` where `mode='live'`. Add `?mode=live&date_from=...&date_to=...` query params. |
| `backend/src/mrg/api/health.py` | Add `last_reconcile_at`, `last_order_at`, `kill_switch_state`. |
| `backend/src/mrg/models.py` | Add `LiveOrder` ORM model with FK to `pending_fills`. |
| `backend/src/mrg/config.py` | Verify `settings.MODE` reads from env at startup; `settings.live_initial_capital` is optional (used only if user wants to seed `live_state` — not required by this spec). |
| `frontend/src/components/TopBar.tsx` | Add `ModeBadge` + `KillSwitchButton` (compact variant). |
| `frontend/src/lib/api/sse.ts` | Add `orders`, `kill_switch`, `reconciliation` to `EventType` union. |
| `frontend/src/app/overview/page.tsx` | Add ModeBadge card + KillSwitchStatus + LastReconcileStatus cards. |
| `frontend/src/app/equity/page.tsx` | Add Live mode tab alongside existing Backtest. |
| `frontend/src/app/trades/page.tsx` | Add `mode` filter (paper/live); default `mode=paper` when `MODE=paper`, `mode=live` when `MODE=live`. |
| `frontend/src/lib/api/settings.ts` | New client wrapper for `/api/settings` GET/PUT and `/api/settings/run-now`. |

### 2.3 New table: `live_orders`

```sql
CREATE TABLE live_orders (
    id                      TEXT PRIMARY KEY,        -- UUIDv4 = idempotency key
    pending_fill_id         TEXT,                    -- FK to pending_fills.id
    instrument              TEXT NOT NULL,           -- 'XAU_USD'
    side                    TEXT NOT NULL,           -- 'LONG' | 'SHORT'
    type                    TEXT NOT NULL,           -- 'ENTRY' | 'TRIM_1' | 'TRIM_2' | 'STOP' | 'TIME_EXIT' | 'REGIME_EXIT'
    units                   INTEGER NOT NULL,
    expected_fill_price     REAL,                    -- snapshot of the candle-open we expected
    actual_fill_price       REAL,                    -- populated after OANDA fill
    oanda_order_id          TEXT,                    -- OANDA's order ID once placed
    oanda_trade_id          TEXT,                    -- OANDA's trade ID once filled
    status                  TEXT NOT NULL DEFAULT 'PENDING',  -- PENDING | SUBMITTED | FILLED | REJECTED | CANCELLED
    placed_at               TEXT,                    -- when we sent the order to OANDA
    fill_ts                 TEXT,                    -- when OANDA confirmed the fill
    error_message           TEXT,                    -- populated on REJECTED
    created_at              TEXT NOT NULL,
    FOREIGN KEY (pending_fill_id) REFERENCES pending_fills(id)
);
CREATE INDEX idx_live_orders_status ON live_orders(status, created_at);
CREATE INDEX idx_live_orders_oanda_order_id ON live_orders(oanda_order_id);
```

When a `pending_fills` row fires in live mode:
1. Insert a `live_orders` row with `id = UUIDv4()`, `status = 'PENDING'`, `expected_fill_price` from `pending_fills.expected_fill_price`
2. Call `OandaClient.place_order()` with `clientExtensions.id = live_orders.id` (OANDA rejects duplicates on retry)
3. On OANDA 2xx: update `live_orders.status = 'SUBMITTED'` (or `'FILLED'` for instant fills), `oanda_order_id`, `actual_fill_price`, `fill_ts`
4. Poll OANDA order status (max 30s) for `FILLED` confirmation if still SUBMITTED
5. Update `pending_fills.fired_at`, `positions` row (entry or close), and write `trades` row if it's an exit

### 2.4 Mode column migration (`0006_add_mode_to_positions_trades.py`)

```python
def upgrade():
    with op.batch_alter_table("positions") as batch:
        batch.add_column(sa.Column("mode", sa.Text, nullable=False, server_default="paper"))
    op.create_index("idx_positions_mode_closed_at", "positions", ["mode", "closed_at"])

    with op.batch_alter_table("trades") as batch:
        batch.add_column(sa.Column("mode", sa.Text, nullable=False, server_default="paper"))
    op.create_index("idx_trades_mode", "trades", ["mode"])

def downgrade():
    op.drop_index("idx_trades_mode", "trades")
    with op.batch_alter_table("trades") as batch:
        batch.drop_column("mode")
    op.drop_index("idx_positions_mode_closed_at", "positions")
    with op.batch_alter_table("positions") as batch:
        batch.drop_column("mode")
```

All existing paper rows default to `mode = 'paper'` (server_default). Live runner writes `mode = 'live'`. The `mode` column is set when the row is first inserted; subsequent updates never change it.

### 2.5 Migration `0005_add_live_orders.py` (full)

Adds the `live_orders` table per §2.3, and two columns to `positions` (needed for trim-stop flow):

```python
def upgrade():
    # New live_orders table
    op.create_table(
        "live_orders",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("pending_fill_id", sa.Text, nullable=True),
        sa.Column("instrument", sa.Text, nullable=False),
        sa.Column("side", sa.Text, nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("units", sa.Integer, nullable=False),
        sa.Column("expected_fill_price", sa.Float, nullable=True),
        sa.Column("actual_fill_price", sa.Float, nullable=True),
        sa.Column("oanda_order_id", sa.Text, nullable=True),
        sa.Column("oanda_trade_id", sa.Text, nullable=True),
        sa.Column("status", sa.Text, nullable=False, server_default="PENDING"),
        sa.Column("placed_at", sa.Text, nullable=True),
        sa.Column("fill_ts", sa.Text, nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.ForeignKeyConstraint(["pending_fill_id"], ["pending_fills.id"]),
    )
    op.create_index("idx_live_orders_status", "live_orders", ["status", "created_at"])
    op.create_index("idx_live_orders_oanda_order_id", "live_orders", ["oanda_order_id"])

    # Add oanda_order_id and current_stop to positions (for trim-stop flow)
    with op.batch_alter_table("positions") as batch:
        batch.add_column(sa.Column("oanda_order_id", sa.Text, nullable=True))
        batch.add_column(sa.Column("current_stop", sa.Float, nullable=True))

def downgrade():
    with op.batch_alter_table("positions") as batch:
        batch.drop_column("current_stop")
        batch.drop_column("oanda_order_id")
    op.drop_index("idx_live_orders_oanda_order_id", "live_orders")
    op.drop_index("idx_live_orders_status", "live_orders")
    op.drop_table("live_orders")
```

### 2.6 Settings table — runtime-mutable keys

Reuses the existing `settings` table (per Decision #3). Phase 3 adds these keys (with defaults):

| Key | Type | Default | Mutability | Purpose |
|---|---|---|---|---|
| `kill_switch_state` | `OFF` \| `ON` | `OFF` | Mutable via `PUT /api/settings`; `OFF→ON` only via `/api/live/close-all/confirm` | Read every cycle; if `ON`, no orders placed |
| `shadow_mode` | `true` \| `false` | `true` (first 30 days of live) | Mutable via `PUT /api/settings` | If `true`, apply shadow daily-loss cap |
| `shadow_daily_loss_cap_usd` | float | `5.0` | Mutable | Per LIVE_TRADING.md §4.2 |
| `max_units_cap` | int | `5` (Phase 3 default per LIVE_TRADING.md §4.1 step 2) | Mutable | Hard position-size cap |
| `last_reconcile_at` | ISO8601 | `null` | Written by reconcile job | Surfaced on `/api/health` and `/api/overview` |
| `last_reconcile_status` | `OK` \| `WARN` \| `CRITICAL` | `null` | Written by reconcile job | Surfaced on `/api/health` and `/api/overview` |
| `live_account_balance` | float | `null` | Written by `live_poll` job | Surfaced on `/api/live/account` |
| `live_account_margin_available` | float | `null` | Written by `live_poll` job | Same |
| `live_account_unrealized_pnl` | float | `null` | Written by `live_poll` job | Same |
| `live_position_count` | int | `0` | Written by `live_poll` job | Surfaced on `/api/overview` |
| `live_poll_at` | ISO8601 | `null` | Written by `live_poll` job | Surfaced on `/api/health` |
| `kill_switch_init_token` | string | `null` | Written by `/api/live/close-all/init` | Anti-CSRF, 60s expiry, one-time use |
| `close_position_init_token_{position_id}` | string | `null` | Written by `/api/live/close-position/{id}/init` | Same pattern per position |

The `MODE` env var (`paper` \| `live`) is **not** stored in `settings` — it's read once at startup by `config.py`. The `mode` column on positions/trades captures the runtime mode per row.

### 2.7 Data flow

```
┌─────────────────────────────────────────────────────────────────┐
│  External sources                                                │
│  OANDA v20 Live (XAU/USD, account, positions, orders)            │
│  OANDA v20 Practice (used in MODE=paper; unchanged)              │
└──────────┬───────────────────────────────────────────────────────┘
           │ place_order / get_positions / get_account / close_position
           ▼
┌─────────────────────────────────────────────────────────────────┐
│  OandaClient (extended with order methods)                       │
│  - place_order() with idempotency via clientExtensions.id       │
│  - cancel_order() / modify_order_stop_loss() / close_position()  │
│  - 3x retry on 5xx/429 via tenacity (existing)                  │
└──────────┬───────────────────────────────────────────────────────┘
           │ used by
           ▼
┌─────────────────────────────────────────────────────────────────┐
│  LiveExecutor (live/executor.py)                                 │
│  - pre_flight_checks(settings, account, units) → ok|reject       │
│  - place_pending_fill(db, pending_fill) → LiveOrder              │
│  - poll_fill(live_order, timeout=30s) → filled | timeout          │
│  - apply_fill(live_order) → update positions/trades              │
└──────────┬───────────────────────────────────────────────────────┘
           │ called from
           ▼
┌─────────────────────────────────────────────────────────────────┐
│  paper/runner.py — extended with mode branch                     │
│  - existing: hydrate, evaluate_signal, update_position,         │
│    process pending fills, persist signals                       │
│  - new: in live mode, replace paper-state fill logic with        │
│    LiveExecutor.place_pending_fill() + apply_fill()              │
└──────────┬───────────────────────────────────────────────────────┘
           │ writes
           ▼
┌─────────────────────────────────────────────────────────────────┐
│  SQLite /data/mrg.db                                             │
│  candles · daily_indicators · events · regime_state              │
│  signals · positions (mode col, oanda_order_id, current_stop)    │
│  trades (mode col) · pending_fills · paper_state                 │
│  live_orders (NEW) · user_sessions · settings                    │
│  audit_log (CRITICAL events)                                     │
└──────────┬───────────────────────────────────────────────────────┘
           │ reads
           ▼
┌─────────────────────────────────────────────────────────────────┐
│  Background jobs                                                 │
│  - eval_signal (4H) — calls runner                               │
│  - reconcile (5 min, live mode) — reconciles positions           │
│  - live_poll (60s, live mode) — refreshes /api/overview          │
│  - ingest_4h_candles, ingest_daily, ingest_events (Phase 0)       │
│  - eval_regime (Phase 0)                                         │
└──────────┬───────────────────────────────────────────────────────┘
           │ publishes
           ▼
┌─────────────────────────────────────────────────────────────────┐
│  EventBus → SSE                                                  │
│  existing: trades · signals · regime · overview · position       │
│  new (live mode): orders · kill_switch · reconciliation          │
└──────────┬───────────────────────────────────────────────────────┘
           │ streams
           ▼
┌─────────────────────────────────────────────────────────────────�
│  Browser (Next.js) via EventSource                               │
│  /api/events/stream?types=trades,signals,orders,kill_switch,...  │
└─────────────────────────────────────────────────────────────────┘
```

### 2.8 Same-code-path invariant

Per LIVE_TRADING.md §1 and the README's promise: **the strategy engine, position sizing, and circuit breakers are identical between paper and live**. Only the **fill application** differs:
- Paper: debit/credit `paper_state.cash_balance`, write `pending_fills.fired_at`, persist `positions`/`trades` rows with `mode='paper'`
- Live: call `LiveExecutor.place_pending_fill()` (OANDA round-trip), then persist the same `positions`/`trades` rows with `mode='live'`

The `evaluate_signal()` and `update_position()` calls in `paper/runner.py` are unchanged. The `compute_position_size()` call is unchanged.

---

## 3. Live order execution

### 3.1 OandaClient extensions (`backend/src/mrg/data/oanda_client.py`)

Add four methods to the existing `OandaClient` class. All use the existing `httpx.AsyncClient` and the same tenacity retry policy as the read methods (`OandaRateLimitError`, `OandaServerError`, `httpx.TransportError` → 3x exponential backoff 2s/4s/8s).

```python
@dataclass(frozen=True)
class OandaOrderResult:
    order_id: str                # OANDA's order ID
    trade_id: str | None         # OANDA's trade ID (None if not yet filled)
    fill_price: float | None     # Actual fill price (None if not yet filled)
    units: float                 # Filled units
    status: str                  # 'FILLED' | 'PENDING' | 'REJECTED' | 'CANCELLED'
    error_message: str | None    # Populated on REJECTED


async def place_order(
    self,
    *,
    instrument: str,
    units: int,
    side: str,                       # 'LONG' | 'SHORT' (positive units go long)
    idempotency_key: str,            # UUID; sent as clientExtensions.id
    stop_loss_price: float | None,   # attached stop-loss on the order
    time_in_force: str = "FOK",      # fill-or-kill for entries; IOC for stops
) -> OandaOrderResult:
    """POST /v3/accounts/{id}/orders. Idempotent via clientExtensions.id."""


async def modify_order_stop_loss(
    self,
    *,
    order_id: str,
    stop_loss_price: float,
) -> OandaOrderResult:
    """PUT /v3/accounts/{id}/orders/{order_id}. Used on TRIM to move SL."""


async def cancel_order(self, *, order_id: str) -> OandaOrderResult:
    """DELETE /v3/accounts/{id}/orders/{order_id}. Used when we replace a stop."""


async def close_position(
    self,
    *,
    instrument: str,
    side: str,                       # the side we want to close ('LONG' closes longs)
    units: int | str = "ALL",        # "ALL" for kill switch; int for per-position close
) -> OandaOrderResult:
    """PUT /v3/accounts/{id}/positions/{instrument}/close. body: {longUnits|shortUnits}."""
```

**Error mapping** (uses existing classes in `data/errors.py`):
- 5xx / network → `OandaServerError` / `OandaRateLimitError` → tenacity retries
- 4xx (insufficient margin, instrument halted, invalid stop-loss price) → `OandaOrderError`, **no retry** — signal is dropped
- 401/403 → `OandaAuthError` — critical, alert + halt
- 200 with `orderRejectTransaction` in body → `OandaOrderError` with the rejection reason in `error_message`

### 3.2 LiveExecutor (`backend/src/mrg/live/executor.py`)

```python
class LiveExecutor:
    """Places real orders via OandaClient, applying pre-flight checks,
    idempotency, and fill polling. Mutates DB. Emits SSE events."""

    def __init__(self, db: Session, oanda: OandaClient, settings: Settings) -> None: ...

    async def place_pending_fill(self, pending_fill: PendingFill) -> LiveOrder:
        """Process one pending_fills row in live mode.

        Steps:
        1. Pre-flight checks (see §3.3). On any failure:
           - Log WARNING to audit_log
           - Mark pending_fills.fired_at = now() (so it's not re-attempted)
           - Mark live_orders.status = 'REJECTED' with error_message
           - Emit `orders` event with {status: 'REJECTED', reason}
           - Return
        2. Insert live_orders row (id = UUIDv4 = idempotency_key)
        3. Call oanda.place_order(idempotency_key=...) with attached SL
        4. On OANDA 2xx (SUBMITTED or FILLED):
           - Update live_orders.status, oanda_order_id, actual_fill_price, fill_ts
           - Update pending_fills.fired_at = now()
           - Apply fill: open/close positions row, write trades row (if exit)
           - Emit `orders` event with {status: 'FILLED', ...}
        5. On OANDA 4xx (OandaOrderError, no retry):
           - Mark live_orders.status = 'REJECTED', error_message
           - Mark pending_fills.fired_at = now()
           - Emit `orders` event with {status: 'REJECTED', reason}
        6. On 5xx after retries (status remains PENDING):
           - Leave pending_fills.fired_at = NULL (will retry on next eval)
           - Mark live_orders.status = 'PENDING' with last error
           - Emit `orders` event with {status: 'PENDING', transient_error}
        """

    async def poll_fill(self, live_order: LiveOrder, timeout_s: float = 30.0) -> LiveOrder:
        """Poll oanda.get_order(order_id) every 1s up to 30s for status FILLED.
        Updates live_order.actual_fill_price and fill_ts.
        Returns the updated live_order."""

    def apply_fill(self, live_order: LiveOrder) -> None:
        """Apply a FILLED live_order to positions/trades.
        - ENTRY: open new positions row (mode='live', initial_units, current_stop=live_order.stop_loss_price)
        - TRIM/STOP/EXIT: reduce positions row; if remaining_units=0, mark closed_at;
          insert trades row (mode='live') with realized P&L.
        """

    async def pre_flight_checks(self, *, instrument: str, units: int) -> PreFlightResult:
        """Run all pre-flight checks (see §3.3). Returns PreFlightResult.ok=True/False
        with PreFlightResult.reason on False."""
```

### 3.3 Pre-flight checks (per LIVE_TRADING.md §6)

Order matters — fail fast on the cheapest checks first:

| # | Check | Source | On failure |
|---|---|---|---|
| 1 | Kill switch state is OFF | `settings.get("kill_switch_state") == "OFF"` | Reject (silent — don't even log) |
| 2 | Account is active and tradeable | `oanda.get_account()` cached (refreshed by `live_poll`) | Reject, log WARNING |
| 3 | Sufficient margin | `margin_available > units × price × 0.05` (5% buffer) | Reject, log WARNING |
| 4 | Daily loss circuit breaker | `today_realized_pnl > -2% of starting_equity` | Reject, log WARNING |
| 5 | Weekly loss circuit breaker | `week_realized_pnl > -5% of starting_equity` | Reject, log WARNING |
| 6 | Monthly loss circuit breaker | `month_realized_pnl > -8% of starting_equity` | Reject, log WARNING |
| 7 | Trailing 30-day DD circuit breaker | `peak_30d - current_equity < 10% of peak` | Reject, log WARNING + set pause state |
| 8 | Shadow mode cap | If `shadow_mode == true`: `today_realized_pnl + open_position_unrealized_pnl > -shadow_daily_loss_cap_usd` | Auto-flatten all positions, reject, log CRITICAL |
| 9 | Position size cap | `new_total_units <= max_units_cap` | Reject, log WARNING |
| 10 | Duplicate order | No SUBMITTED or PENDING live_order for same instrument in last 60s | Reject (silent) |
| 11 | Idempotency | `live_orders.id` not seen before for this `pending_fill_id` | Already covered by OANDA's `clientExtensions.id` — OANDA rejects duplicates; we trust this |

Each rejection logs to `audit_log` with `component=LIVE`, `event=preflight_rejected`, `context={reason, units, instrument, account_balance}`. Daily-loss rejections at the 2/5/8% thresholds trigger a one-time CRITICAL log + Telegram alert (Phase 4) — the alert is **not** per-rejection, only when the threshold is first crossed.

### 3.4 Idempotency mechanics

Every order carries an idempotency UUID:

1. `LiveExecutor.place_pending_fill()` generates `idempotency_key = uuid.uuid4()` and inserts a `live_orders` row with `id = idempotency_key` BEFORE the OANDA call
2. The OANDA request includes `clientExtensions: { id: <idempotency_key>, tag: "MRG-ENTRY" }`
3. If OANDA receives the same `idempotency_key` twice (e.g., tenacity retry), it rejects the duplicate — no double-fill
4. On retry (after a 5xx), the executor sees `live_orders.status = 'PENDING'` for this `pending_fill_id` and skips the OANDA call (already in flight); if it's stuck PENDING > 5 min, alert via audit_log

The `live_orders.id` PK is the idempotency key; OANDA echoes it back in the order response for verification.

### 3.5 Fill polling and post-fill

`OandaClient.place_order()` returns immediately after OANDA accepts the order (status `SUBMITTED` for pending orders or `FILLED` for instant fills — MARKET + FOK usually fills instantly). For non-instant fills:

```python
async def poll_fill(self, live_order: LiveOrder, timeout_s: float = 30.0) -> LiveOrder:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if live_order.status in ("FILLED", "REJECTED", "CANCELLED"):
            return live_order
        order = await self.oanda.get_order(live_order.oanda_order_id)
        if order.status == "FILLED":
            live_order.actual_fill_price = order.fill_price
            live_order.fill_ts = order.fill_ts
            live_order.status = "FILLED"
            self.db.commit()
            return live_order
        await asyncio.sleep(1.0)
    # Timeout: leave status='SUBMITTED', apply_fill happens on next eval
    # after live_poll (60s) sees status='SUBMITTED' and re-polls
    return live_order
```

If fill polling times out, `apply_fill()` is retried by the next `live_poll` cycle when it sees `live_orders.status = 'SUBMITTED'`.

### 3.6 TRIM stop-loss update flow

For a TRIM signal (per STRATEGY.md §6.4), we want to:
1. Reduce position by � (live order to sell ⅓ or ⅔ of remaining units)
2. Move the stop-loss to breakeven / entry+1×ATR

Both happen in `LiveExecutor.place_pending_fill()` for type=TRIM_1/TRIM_2:

```python
async def place_pending_fill(self, pending_fill: PendingFill) -> LiveOrder:
    pf_type = pending_fill.type
    if pf_type in ("TRIM_1", "TRIM_2"):
        # 1. Place the trim order (sells 1/3 or 2/3 of remaining units)
        live_order = await self._place_and_poll(pending_fill)
        # 2. Move the stop-loss on the remaining OANDA trade(s)
        if live_order.status == "FILLED":
            new_stop = compute_new_stop_after_trim(open_position, pf_type)
            await self.oanda.modify_order_stop_loss(
                order_id=open_position.oanda_order_id,  # stored on position row
                stop_loss_price=new_stop,
            )
            open_position.current_stop = new_stop
            self.db.commit()
        return live_order
    # ENTRY / STOP / TIME_EXIT / REGIME_EXIT fall through to _place_and_poll
```

### 3.7 Daily P&L tracking (`backend/src/mrg/live/daily_pnl.py`)

```python
def compute_daily_pnl(db: Session, *, today: date) -> float:
    """Sum of live trades' realized P&L closed today."""
    return db.query(func.sum(Trade.pnl)).filter(
        Trade.mode == "live",
        func.date(Trade.closed_at) == today.isoformat(),
    ).scalar() or 0.0


def compute_week_pnl(db: Session, *, today: date) -> float: ...
def compute_month_pnl(db: Session, *, today: date) -> float: ...
def compute_trailing_30d_dd(db: Session, *, today: date) -> float: ...
```

These functions are called by `LiveExecutor.pre_flight_checks()` and also exposed via `GET /api/live/daily-pnl` for the dashboard.

---

## 4. Reconciliation & kill switch

### 4.1 Reconciliation job (`backend/src/mrg/live/reconcile.py`)

Runs every 5 minutes in live mode (APScheduler `IntervalTrigger(minutes=5)` per ARCHITECTURE.md §7). Skipped entirely when `MODE=paper` or `kill_switch_state == 'ON'`.

```python
async def reconcile_positions(db: Session, oanda: OandaClient) -> ReconcileResult:
    """Compare local positions to OANDA state. Returns counts."""
    local = db.query(Position).filter(
        Position.closed_at.is_(None),
        Position.mode == "live",
    ).all()
    oanda_positions = await oanda.get_positions()

    # Index by instrument
    local_by_inst = {p.instrument: p for p in local}
    oanda_by_inst = {p.instrument: p for p in oanda_positions}

    mismatches = []

    # Local-but-not-OANDA (local position was closed externally)
    for inst, local_pos in local_by_inst.items():
        if inst not in oanda_by_inst:
            local_pos.closed_at = now_iso()
            local_pos.close_reason = "RECONCILE_LOCAL_ONLY"
            mismatches.append({"type": "local_only", "instrument": inst})
            log_audit("WARNING", "Position closed externally on OANDA", ...)

    # OANDA-but-not-local (CRITICAL — phantom position)
    for inst, oanda_pos in oanda_by_inst.items():
        if inst not in local_by_inst:
            new_pos = Position(
                id=uuid.uuid4(), instrument=inst, mode="live",
                opened_at=now_iso(), units=oanda_pos.units,
                avg_price=oanda_pos.avg_price,
                current_stop=None,  # we don't know what OANDA's stop is
                unrealized_pnl=oanda_pos.unrealized_pnl,
            )
            db.add(new_pos)
            mismatches.append({"type": "oanda_only", "instrument": inst})
            log_audit("CRITICAL", "Found position on OANDA with no local record", ...)

    # Both exist — check units match
    for inst in local_by_inst.keys() & oanda_by_inst.keys():
        local_pos = local_by_inst[inst]
        oanda_pos = oanda_by_inst[inst]
        if abs(local_pos.units - oanda_pos.units) > 0.01:
            log_audit("WARNING", "Unit mismatch with OANDA; updating local", ...)
            local_pos.units = oanda_pos.units
            local_pos.avg_price = oanda_pos.avg_price
            mismatches.append({"type": "units_mismatch", "instrument": inst,
                                "local": local_pos.units, "oanda": oanda_pos.units})
        # Check stop-loss matches
        oanda_trades = await oanda.get_trades_for_position(inst)
        if oanda_trades:
            oanda_sl = oanda_trades[0].stop_loss
            if oanda_sl and abs(local_pos.current_stop - oanda_sl) > 0.01:
                local_pos.current_stop = oanda_sl
                mismatches.append({"type": "stop_mismatch", ...})
                log_audit("WARNING", "Stop-loss mismatch with OANDA; updating local", ...)

    db.commit()

    # Update settings for dashboard visibility
    set_setting("last_reconcile_at", now_iso())
    set_setting("last_reconcile_status", "CRITICAL" if any(m["type"] == "oanda_only" for m in mismatches) else
                                                 "WARN" if mismatches else "OK")

    # Publish event
    bus.publish("reconciliation", {
        "checked_at": now_iso(),
        "status": settings.get("last_reconcile_status"),
        "mismatches": mismatches,
    })
    return ReconcileResult(mismatches=mismatches, ...)
```

**Behavior on mismatch** (per Decision #6 — alert-only, wait for human):
- `local_only` (position closed externally): mark `closed_at`, log WARNING
- `units_mismatch` / `stop_mismatch`: update local to match OANDA, log WARNING
- `oanda_only` (phantom position): insert local row, log **CRITICAL**, alert via Telegram (Phase 4). **Do NOT auto-flatten.** The user investigates via `/trades`, `/api/live/positions`, and the OANDA web UI. The kill switch is the manual flatten path.

### 4.2 New endpoint: `POST /api/live/reconcile` (manual trigger)

Forces an immediate reconciliation outside the 5-min cadence. Used by the `/settings` page "Reconcile now" button and the `/live` page reconciliation card. Returns the same `ReconcileResult`. Useful when the user just made a manual change on OANDA web and wants the dashboard updated immediately.

### 4.3 Kill switch (`backend/src/mrg/live/killswitch.py`)

State lives in the `settings` table (`kill_switch_state: 'OFF' | 'ON'`). Read every cycle by `LiveExecutor.pre_flight_checks()` step 1.

```python
async def pull_kill_switch(db: Session, oanda: OandaClient) -> KillSwitchResult:
    """Flatten all positions and halt the system. Two-step from API."""
    # 1. Close all open positions via OANDA
    open_positions = await oanda.get_positions()
    close_results = []
    for pos in open_positions:
        if pos.units > 0:
            r = await oanda.close_position(instrument=pos.instrument, side="LONG", units="ALL")
        else:
            r = await oanda.close_position(instrument=pos.instrument, side="SHORT", units="ALL")
        close_results.append(r)

    # 2. Cancel all pending orders
    pending = await oanda.get_pending_orders()
    for order in pending:
        await oanda.cancel_order(order_id=order.id)

    # 3. Update local positions
    for local_pos in db.query(Position).filter(Position.closed_at.is_(None), Position.mode == "live"):
        local_pos.closed_at = now_iso()
        local_pos.close_reason = "KILL_SWITCH"

    # 4. Set the switch ON
    set_setting("kill_switch_state", "ON")

    # 5. Audit + alert + event
    log_audit("CRITICAL", "Kill switch pulled by user", context={"close_results": ...})
    bus.publish("kill_switch", {"state": "ON", "pulled_at": now_iso(),
                                "closed_positions": len(close_results)})
    return KillSwitchResult(closed_positions=len(close_results), close_results=close_results)


def get_kill_switch_state() -> str:
    return get_setting("kill_switch_state", default="OFF")


def reset_kill_switch() -> None:
    """Used by /settings page to resume. Manual only."""
    set_setting("kill_switch_state", "OFF")
    bus.publish("kill_switch", {"state": "OFF", "reset_at": now_iso()})
```

**Two-step API flow** (per UI_DESIGN §4.7):
- `POST /api/live/close-all/init` — returns a confirmation token (anti-CSRF, prevents accidental curl hits)
- `POST /api/live/close-all/confirm` with body `{"token": "<token>", "typed": "KILL"}` — actually pulls the switch. The `typed` field must equal `"KILL"` exactly (case-sensitive, no whitespace, per UI_DESIGN §4.7).

The init endpoint is rate-limited to 1 per 30 seconds per IP to prevent brute-force of the typed value.

### 4.4 New endpoint: `POST /api/live/close-position/{position_id}` (per-position close)

For manual position closure (UI_DESIGN §4.7 step 3). Same 2-step pattern as the kill switch:
- `POST /api/live/close-position/{position_id}/init` — returns confirmation token (valid 60s)
- `POST /api/live/close-position/{position_id}/confirm` with body `{"token": "<token>"}` — closes only that position

This endpoint closes only the named position; the kill switch state is unchanged. Useful when the user wants to manually exit one trade without halting the system.

### 4.5 Shadow mode daily-loss cap

Logic lives in `live/daily_pnl.py` and is checked by `LiveExecutor.pre_flight_checks()` step 8:

```python
def check_shadow_cap(db: Session, *, today: date) -> ShadowCapResult:
    """If shadow_mode == true and today's P&L breaches the cap,
    auto-flatten all positions and set kill_switch_state='ON'."""
    if get_setting("shadow_mode") != "true":
        return ShadowCapResult(ok=True)

    cap = float(get_setting("shadow_daily_loss_cap_usd", default="5.0"))
    today_realized = compute_daily_pnl(db, today=today)
    open_unrealized = sum_unrealized_pnl(db)
    total = today_realized + open_unrealized

    if total <= -cap:
        # Auto-flatten: same as kill switch but tagged differently
        asyncio.create_task(pull_kill_switch(db, oanda, reason="SHADOW_CAP_HIT"))
        log_audit("CRITICAL", "Shadow daily-loss cap hit; auto-flattening",
                  context={"today_pnl": total, "cap": cap})
        return ShadowCapResult(ok=False, reason="shadow_cap_hit", total=total, cap=cap)
    return ShadowCapResult(ok=True, total=total, cap=cap)
```

The cap is in **USD** (not %), per LIVE_TRADING.md §4.1 step 1 ("a hard daily-loss cap of $5"). For accounts larger than $1K, this cap is intentionally tight to catch integration bugs quickly.

After 30 days of clean shadow operation, the user manually flips `shadow_mode` to `false` via `/settings` and `max_units_cap` from `5` to the full-spec value per LIVE_TRADING.md §4.1 step 2.

### 4.6 Live poll job (`backend/src/mrg/jobs/live_poll.py`)

Runs every 60 seconds in live mode (ARCHITECTURE.md §7). Refreshes caches used by `/api/overview` and `/api/live/*` so the dashboard is fast on render. Doesn't fire events unless something changed:

```python
async def live_poll_tick(db: Session, oanda: OandaClient) -> None:
    """Refresh /api/overview, /api/live/* inputs. Cheap — one OANDA account call."""
    account = await oanda.get_account()  # single GET, ~50ms
    positions = await oanda.get_positions()

    # Store on the settings table for fast reads
    set_setting("live_account_balance", str(account.balance))
    set_setting("live_account_margin_available", str(account.margin_available))
    set_setting("live_account_unrealized_pnl", str(account.unrealized_pnl))
    set_setting("live_position_count", str(len([p for p in positions if p.units != 0])))
    set_setting("live_poll_at", now_iso())

    # Publish overview event only if something changed
    if account != _last_account or positions != _last_positions:
        bus.publish("overview", {"pnl_today": ..., "open_positions": len(positions), ...})
        _last_account = account
        _last_positions = positions
```

The kill switch state is also checked here — if `kill_switch_state == 'ON'`, the runner skips `place_pending_fill()` and emits a `kill_switch` event with `{state: 'ON'}` so the dashboard updates without waiting for the next 4H eval.

### 4.7 Behavior when `MODE=live` but `kill_switch_state == 'ON'`

The runner continues to:
- Fetch 4H candles, daily indicators, events
- Evaluate regime and signals (so you can see what would have happened)
- Run `live_poll` so the dashboard reflects OANDA state

But it does NOT:
- Place new orders
- Process pending fills (they accumulate; manual resume required)

This matches LIVE_TRADING.md §8.3.

---

## 5. API endpoints + SSE events

### 5.1 New REST endpoints

| Method | Path | Purpose | Auth | Body / Returns |
|---|---|---|---|---|
| `GET` | `/api/live/account` | OANDA account state | Cookie or Basic | `{account_id, balance, currency, margin_used, margin_available, unrealized_pnl, tradeable, last_updated_at}` |
| `GET` | `/api/live/positions` | Open live positions with live P&L | Cookie or Basic | `{positions: [{id, instrument, side, units, avg_price, unrealized_pnl, current_stop, opened_at}]}` |
| `POST` | `/api/live/close-position/{id}/init` | Init per-position close (returns token) | Cookie or Basic | `{token, expires_at}` — token valid 60s |
| `POST` | `/api/live/close-position/{id}/confirm` | Confirm per-position close | Cookie or Basic | Body `{token}`. Returns `{close_result, position_id}` |
| `POST` | `/api/live/close-all/init` | Init kill switch (returns token) | Cookie or Basic | `{token, expires_at}` — token valid 60s |
| `POST` | `/api/live/close-all/confirm` | Confirm kill switch | Cookie or Basic | Body `{token, typed}`. `typed` must equal `"KILL"` exactly. Returns `{closed_positions, kill_switch_state: "ON"}` |
| `GET` | `/api/live/reconcile` | Manual reconcile (alias for `POST`) | Cookie or Basic | Calls `reconcile_positions()` immediately, returns `{status, mismatches, checked_at}` |
| `POST` | `/api/live/reconcile` | Same as GET — manual trigger from `/settings` button | Cookie or Basic | Same |
| `GET` | `/api/live/daily-pnl` | Live P&L breakdown for circuit breakers | Cookie or Basic | `{today, week, month, trailing_30d_dd, shadow_cap_status}` |
| `GET` | `/api/settings` | All settings + mode | Cookie or Basic | `{mode, kill_switch_state, shadow_mode, shadow_daily_loss_cap_usd, max_units_cap, last_reconcile_at, last_reconcile_status, ...}` |
| `PUT` | `/api/settings` | Update runtime-mutable settings | Cookie or Basic | Body: subset of `{kill_switch_state, shadow_mode, shadow_daily_loss_cap_usd, max_units_cap}`. Returns updated settings. Writes `audit_log` entry. |
| `POST` | `/api/settings/run-now` | Trigger `evaluate_latest_candle()` immediately (Phase 2 deferral) | Cookie or Basic | `{forced_candle: optional ISO timestamp for replay}` |

All endpoints require session cookie or HTTP Basic (same middleware as Phase 2).

### 5.2 `/api/live/close-all/confirm` — typed confirmation

The `typed` field in the confirm body is a defense-in-depth check (per UI_DESIGN §4.7):

```python
@router.post("/api/live/close-all/confirm")
async def confirm_kill_switch(body: KillSwitchConfirm, ...):
    if body.typed != "KILL":  # exact match, case-sensitive, no whitespace
        raise HTTPException(400, "Confirmation text must be exactly 'KILL'")
    if not verify_close_token(body.token, scope="kill_switch"):
        raise HTTPException(400, "Invalid or expired token")
    result = await pulls_kill_switch(db, oanda)
    return result
```

The token is a one-time, 32-byte url-safe random string, stored in the `settings` table with a 60-second expiry. `verify_close_token()` deletes the token on use. Rate-limited: max 1 init per 30 seconds per IP.

### 5.3 `/api/settings` — what's mutable

`PUT /api/settings` accepts a subset:

| Key | Mutable | Validation | Audit log |
|---|---|---|---|
| `kill_switch_state` | yes (`OFF→ON` via `/api/live/close-all/confirm`; `ON→OFF` via `PUT /api/settings`) | must be `'OFF'` or `'ON'` | yes |
| `shadow_mode` | yes | boolean | yes |
| `shadow_daily_loss_cap_usd` | yes | float > 0 | yes |
| `max_units_cap` | yes | int > 0 | yes |

The `mode` field (paper/live) is **not** mutable via `/api/settings` — it's set by the `MODE` env var at startup. Changing mode requires a backend restart. This is intentional (per PRD §11 safety rail).

The `last_reconcile_at`, `last_reconcile_status`, and `live_account_*` keys are written by the reconcile and live_poll jobs — they're not user-mutable.

### 5.4 Extended SSE events

Add three new event types to the existing `EventBus` (which already supports `trades`, `signals`, `regime`, `overview`, `position`, `snapshot`, `dropped`):

**`orders`** — published by `LiveExecutor.place_pending_fill()` on every state transition
```json
{
  "live_order_id": "<uuid>",
  "pending_fill_id": "<uuid>",
  "type": "ENTRY | TRIM_1 | TRIM_2 | STOP | TIME_EXIT | REGIME_EXIT",
  "side": "LONG | SHORT",
  "units": 5,
  "status": "PENDING | SUBMITTED | FILLED | REJECTED | CANCELLED",
  "instrument": "XAU_USD",
  "expected_fill_price": 2390.50,
  "actual_fill_price": 2390.55,
  "oanda_order_id": "1234",
  "error_message": null,
  "timestamp": "2026-08-07T12:10:00Z"
}
```

**`kill_switch`** — published on state change (ON or OFF)
```json
{
  "state": "ON | OFF",
  "pulled_at": "2026-08-07T12:10:00Z" | null,
  "reset_at": "2026-08-07T12:10:00Z" | null,
  "closed_positions": 2,
  "reason": "USER | SHADOW_CAP_HIT"
}
```

**`reconciliation`** — published at end of every reconcile cycle
```json
{
  "checked_at": "2026-08-07T12:05:00Z",
  "status": "OK | WARN | CRITICAL",
  "mismatch_count": 0,
  "mismatches": [
    {"type": "local_only", "instrument": "XAU_USD"},
    {"type": "units_mismatch", "instrument": "XAU_USD", "local": 5, "oanda": 7}
  ]
}
```

### 5.5 Initial snapshot extension

The existing `snapshot` event (sent on SSE connect) is extended for live mode:

```json
{
  "mode": "paper | live",
  "kill_switch_state": "OFF",
  "shadow_mode": false,
  "shadow_cap_status": {"enabled": false, "total_pnl": 0.0, "cap": 5.0},
  "last_reconcile_at": "2026-08-07T12:05:00Z",
  "last_reconcile_status": "OK",
  "live_account": { ... } | null,
  "live_positions": [ ... ] | null
}
```

### 5.6 Existing endpoints to update

| Endpoint | Change |
|---|---|
| `GET /api/overview` | Add `kill_switch_state`, `last_reconcile_at`, `last_reconcile_status`, `shadow_mode`, `live_position_count` fields. The existing `mode` field already returns env `MODE`. |
| `GET /api/equity` | Add `?mode=live` filter; compute curve from trades where `mode='live'`. Add `?mode=live&date_from=...&date_to=...` query params. |
| `GET /api/trades` | Add `mode` filter (paper/live); default `mode=paper` to preserve existing behavior; if `MODE=live` is set, default to `mode=live` for the dashboard. |
| `GET /api/signals` | No mode filter needed — signals are evaluated identically in both modes. |
| `GET /api/health` | Add `last_reconcile_at`, `last_order_at`, `kill_switch_state`, `live_poll_at`. |

### 5.7 Frontend SSE client update

`frontend/src/lib/api/sse.ts` extends `EventType` union:

```typescript
type EventType = 'trades' | 'signals' | 'regime' | 'overview' | 'position'
                | 'orders' | 'kill_switch' | 'reconciliation'
                | 'snapshot' | 'dropped';
```

Pages subscribe selectively:
- `/live` → `['orders', 'kill_switch', 'reconciliation', 'overview', 'position']`
- `/overview` → `['overview', 'position', 'kill_switch', 'reconciliation']`
- `/trades` → `['trades']` (unchanged)
- `/settings` → `['orders', 'reconciliation', 'kill_switch']`
- TopBar → `['kill_switch', 'overview']` for the badge + button state

### 5.8 Rate limits

| Endpoint | Limit |
|---|---|
| `POST /api/live/close-all/init` | 1 per 30s per IP |
| `POST /api/live/close-all/confirm` | 5 per minute per IP |
| `POST /api/live/close-position/{id}/init` | 1 per 10s per IP per position_id |
| `POST /api/live/close-position/{id}/confirm` | 5 per minute per IP per position_id |
| `PUT /api/settings` | 10 per minute per IP |

Enforced via a simple in-process token bucket keyed by `(ip, endpoint)`; resets on backend restart. Sufficient for a single-user dashboard.

---

## 6. Dashboard pages

### 6.1 Pages to build

| Route | Phase 3 scope | Components | Reference |
|---|---|---|---|
| `/live` | **New** — per UI_DESIGN §4.7 | `AccountSummaryCard`, `OpenPositionsTable`, `KillSwitchButton`, `ReconciliationStatus`, `ModeBadge`, `ClosePositionButton` | UI_DESIGN §4.7 |
| `/settings` | **New** — per UI_DESIGN §4.8 | `ModeCard`, `BrokerCard`, `RiskCard`, `DataSourcesCard`, `EventCalendarCard`, `SystemCard`, `ManualControlsCard` | UI_DESIGN §4.8 |
| `/` (Overview) | **Update** — add `ModeBadge`, `KillSwitchStatus`, `LastReconcileStatus` | `Card`, `Badge` | §2.2 |
| `/equity` | **Update** — add `mode=live` tab | `Tabs` (Paper \| Live \| Backtest \| Compare) | Phase 2 §5.1 |
| `/trades` | **Update** — add `mode` filter | `DropdownMenu`, `Tabs` | §5.6 |
| `/login` | No change | — | — |
| TopBar | **Update** — add `KillSwitchButton` + `ModeBadge` | New TopBar layout | UI_DESIGN §1 |

### 6.2 `/live` page

Per UI_DESIGN §4.7. Sections in order:

1. **Page header** — title "Live Trading", `ModeBadge` (Live / Shadow / Paper), `KillSwitchButton` (large, red, in header).
2. **Account summary card** — balance, margin used, margin available, unrealized P&L. Refreshes every 60s via `live_poll` SSE event.
3. **Open positions table** — instrument, side, units, avg_price, current_stop, unrealized_pnl, opened_at. Per-row "Close" button (`ClosePositionButton`) that opens the 2-step confirm modal.
4. **Reconciliation status card** — `last_reconcile_at`, `last_reconcile_status` badge (green/yellow/red), mismatch count, "Reconcile now" button (`POST /api/live/reconcile`).
5. **Recent orders card** — last 10 `live_orders`, type/status/instrument/fill_price/fill_ts. Subscribes to `orders` SSE event.
6. **Daily P&L card** — today, week, month, trailing 30-day DD, shadow cap status (if `shadow_mode`). Color-coded (green positive, red negative).

SSE subscriptions: `['orders', 'kill_switch', 'reconciliation', 'overview', 'position']`.

**Empty state** (when `MODE=paper` and user navigates to `/live`): friendly message "Live mode is not active. Switch to live mode from `/settings` after the paper trading gate has passed." with a link to `/settings`.

**Loading state**: skeleton placeholders for cards (per UI_DESIGN §8).

### 6.3 `/settings` page

Per UI_DESIGN §4.8. Sections in order:

1. **Mode card** — current mode (Paper / Live), read-only display. Below: a "Switch mode" button that opens a 2-step confirm modal. **In Phase 3, this button only enables the change with the warning "Mode change requires backend restart".** The actual restart is a manual Railway deploy step.
2. **Broker card** — OANDA account ID (live account), last successful API call timestamp, account state (active/inactive). Read-only display.
3. **Risk parameters card** — `max_units_cap` (number input, mutable via `PUT /api/settings`), `shadow_mode` toggle, `shadow_daily_loss_cap_usd` (number input), `kill_switch_state` display + "Reset to OFF" button (mutable). All mutations show a toast on success/error and log to `audit_log`.
4. **Data sources card** — last fetch timestamp for each: candles, DXY, TIPS, VIX, events. Health indicator (green if < 1 day stale, yellow < 3 days, red beyond). Read-only display.
5. **Event calendar card** — last refresh time, upcoming events (next 7 days preview from `/api/regime`), "Refresh now" button (Phase 4).
6. **Alerts card** — Telegram bot status. **Read-only in Phase 3** (wiring is Phase 4). Shows "Not configured" badge.
7. **System card** — version, uptime, build hash, `last_eval_at`, `last_reconcile_at`. Read-only.
8. **Manual controls card** — "Run now" button (calls `POST /api/settings/run-now` to trigger `evaluate_latest_candle()` immediately), "Reconcile now" button (calls `POST /api/live/reconcile`). Both show toast on completion.

SSE subscriptions: `['orders', 'reconciliation', 'kill_switch']` — updates the relevant cards when changes happen elsewhere.

### 6.4 TopBar update

The Phase 2 TopBar (`frontend/src/components/TopBar.tsx`) currently shows brand + nav. Phase 3 adds:

- **`ModeBadge`** — small pill in the TopBar: "Paper" (gray), "Live" (green), "Shadow" (amber). Subscribes to `overview` and `kill_switch` SSE events. The "Shadow" badge means `shadow_mode == true` (catches integration bugs for the first 30 days).
- **`KillSwitchButton`** — visible at all times when `MODE=live`, regardless of current page. Compact variant of the page-level button. Click → opens 2-step confirm modal (same component, smaller size). Hidden when `MODE=paper` (no positions to flatten).
- **Today's P&L** — already speced (per UI_DESIGN §1).

### 6.5 Component reuse and shadcn/ui

| Component | Used in | Notes |
|---|---|---|
| `KillSwitchButton` (NEW) | TopBar, `/live` | Variants: `compact` (icon + label, TopBar), `full` (large red button, `/live` page header). Same 2-step modal logic. |
| `ModeBadge` (NEW) | TopBar, `/live`, `/settings` | Props: `mode` (paper/live), `shadowMode` (bool). Color: gray/green/amber. |
| `ReconciliationStatus` (NEW) | `/live`, `/settings` | Props: `lastReconcileAt`, `lastReconcileStatus`, `mismatchCount`. Badge + tooltip. |
| `ClosePositionButton` (NEW) | `/live` per-row | 2-step confirm modal; variant: `outline-danger`. |
| `AccountSummaryCard` (NEW) | `/live` | Recharts mini chart of balance over last 7 days. |
| `OpenPositionsTable` (NEW) | `/live` | TanStack Table; sortable; per-row close button. |
| `RecentOrdersTable` (NEW) | `/live` | TanStack Table; last 10 orders. |
| `RiskCard` (NEW) | `/settings` | Number inputs + switches; `PUT /api/settings` on change. |

Existing Phase 2 components reused: `Card`, `Badge`, `Button`, `Modal`, `Input`, `Tabs`, `DropdownMenu`, `Toast`, `Skeleton`, `DateRangePicker`, `Tooltip`, `Table` (shadcn HTML table).

### 6.6 Empty / loading / error states

Per UI_DESIGN §8 — same conventions as Phase 2:

| State | Pattern |
|---|---|
| Loading | Skeleton placeholders for cards + tables |
| Error | Inline error + "Retry" button |
| Empty (no positions / no orders) | Friendly message ("No open positions. The strategy will open one when an entry signal fires at the next 4H candle close.") |
| Stale data | Yellow banner if `live_poll_at` > 5 min ago |
| Kill switch ON | Red banner across all live pages: "Trading halted. Manual restart required." |

### 6.7 TanStack Query cache updates from SSE

Extending the Phase 2 pattern to live event types — example for `/live` page:

```typescript
useEffect(() => {
  const cleanup = createSSE({
    types: ['orders', 'kill_switch', 'reconciliation', 'overview', 'position'],
    onSnapshot: (data) => {
      queryClient.setQueryData(['live-account'], data.live_account);
      queryClient.setQueryData(['live-positions'], data.live_positions);
    },
    onEvent: (type, data) => {
      switch (type) {
        case 'orders':
          queryClient.setQueryData(['live-orders'], (old: any) => ({
            orders: [data.order, ...(old?.orders || []).slice(0, 9)],
          }));
          break;
        case 'kill_switch':
          queryClient.setQueryData(['live-kill-switch'], data);
          break;
        case 'reconciliation':
          queryClient.setQueryData(['live-reconcile'], data);
          break;
        case 'overview':
          queryClient.setQueryData(['overview'], (old: any) => ({ ...old, ...data }));
          break;
        case 'position':
          queryClient.setQueryData(['live-positions'], (old: any) => ({
            positions: data.position ? [data.position] : [],
          }));
          break;
      }
    },
  });
  return cleanup;
}, [queryClient]);
```

### 6.8 Mobile considerations

The dashboard is single-user on a desktop browser — mobile is not the primary target (per PRD §6.5). However:
- TopBar `ModeBadge` + `KillSwitchButton` collapse to icon-only on `<sm` screens
- `/live` page tables become card layouts on `<md` screens (existing Phase 2 pattern)
- `/settings` form inputs stack vertically on `<sm` screens

No new mobile-specific work needed; existing responsive utilities cover it.

---

## 7. Testing strategy

### 7.1 Unit tests (backend)

**LiveExecutor** (`backend/tests/test_live_executor.py`):
- `test_pre_flight_kill_switch_on_rejects_silently` — kill switch is the first check; no log noise
- `test_pre_flight_margin_insufficient_rejects_with_warning` — margin below 5% buffer
- `test_pre_flight_daily_loss_cap_rejects` — today P&L below -2%
- `test_pre_flight_shadow_cap_rejects_and_flattens` — auto-flattens via kill switch path
- `test_pre_flight_max_units_cap_rejects` — would exceed max_units_cap
- `test_pre_flight_duplicate_order_rejects_silently` — within 60s window
- `test_place_pending_fill_entry_full_flow` — ENTRY → PENDING → SUBMITTED → FILLED → position opened
- `test_place_pending_fill_trim_updates_stop_loss` — TRIM_1 → modify_order_stop_loss called
- `test_place_pending_fill_oanda_4xx_marks_rejected_no_retry` — OandaOrderError → no tenacity retry
- `test_place_pending_fill_oanda_5xx_retries_then_marks_pending` — tenacity 3x → status PENDING
- `test_poll_fill_timeout_leaves_submitted` — 30s timeout, live_poll picks up later
- `test_apply_fill_entry_opens_position` — new position row with mode='live'
- `test_apply_fill_exit_writes_trade_and_closes_position` — realized P&L computed
- `test_apply_fill_trim_reduces_units_and_keeps_position_open` — partial close

**OandaClient extensions** (`backend/tests/test_oanda_client.py` — extends existing):
- `test_place_order_sends_idempotency_key_in_client_extensions`
- `test_place_order_201_response_maps_to_submitted`
- `test_place_order_4xx_raises_oanda_order_error`
- `test_close_position_with_all_units`
- `test_close_position_with_specific_units`
- `test_modify_order_stop_loss_request_shape`
- `test_cancel_order_request_shape`

**Reconciliation** (`backend/tests/test_reconcile.py`):
- `test_reconcile_local_only_marks_closed_at` — local pos not in OANDA → close locally
- `test_reconcile_oanda_only_inserts_local_and_logs_critical` — phantom position
- `test_reconcile_units_mismatch_updates_local`
- `test_reconcile_stop_mismatch_updates_local`
- `test_reconcile_clean_state_returns_no_mismatches`
- `test_reconcile_writes_audit_log_per_mismatch`
- `test_reconcile_publishes_event_with_status_ok_warn_critical`
- `test_reconcile_skipped_when_mode_paper`
- `test_reconcile_skipped_when_kill_switch_on`

**Kill switch** (`backend/tests/test_killswitch.py`):
- `test_pull_kill_switch_closes_all_oanda_positions`
- `test_pull_kill_switch_cancels_pending_orders`
- `test_pull_kill_switch_sets_state_on_and_writes_audit`
- `test_pull_kill_switch_publishes_event`
- `test_reset_kill_switch_sets_state_off_and_publishes_event`
- `test_get_kill_switch_state_defaults_off`

**Daily P&L** (`backend/tests/test_daily_pnl.py`):
- `test_compute_daily_pnl_sums_live_trades_only`
- `test_compute_daily_pnl_paper_trades_excluded`
- `test_compute_week_pnl_iso_weeks`
- `test_compute_month_pnl_calendar_month`
- `test_check_shadow_cap_below_threshold_flattens`
- `test_check_shadow_cap_above_threshold_passes`
- `test_check_shadow_cap_disabled_when_shadow_mode_false`

**Settings PUT** (`backend/tests/test_settings_api.py`):
- `test_put_settings_validates_max_units_cap_positive`
- `test_put_settings_audits_every_change`
- `test_put_settings_rejects_unknown_keys`
- `test_get_settings_returns_full_state`

**Token-based kill switch flow** (`backend/tests/test_live_api.py`):
- `test_close_all_init_returns_token_with_60s_expiry`
- `test_close_all_confirm_with_wrong_typed_returns_400`
- `test_close_all_confirm_with_expired_token_returns_400`
- `test_close_all_confirm_with_valid_token_pulls_switch`
- `test_close_all_init_rate_limited_30s`
- `test_close_position_init_returns_token`
- `test_close_position_confirm_with_valid_token_closes_only_named_position`

**Mode column migration** (`backend/tests/test_mode_column.py`):
- `test_existing_paper_rows_have_mode_paper_after_migration`
- `test_live_runner_writes_mode_live_on_new_position`
- `test_live_runner_writes_mode_live_on_new_trade`
- `test_equity_endpoint_filters_by_mode`

### 7.2 Integration tests (backend)

| Test | Scope |
|---|---|
| `test_live_pipeline_end_to_end_one_signal` | Full eval_signal cycle in `MODE=live`: signal fires → pending_fill → place_pending_fill → OandaAdapter mock returns FILLED → position row created → SSE event published. Uses `respx` to mock OANDA HTTP. |
| `test_live_pipeline_oanda_rejects_signal_dropped` | OANDA returns 400 → live_orders.status='REJECTED', pending_fills marked fired, no position opened, SSE event with reason published. |
| `test_live_pipeline_oanda_5xx_retries_then_pending` | OANDA returns 500 thrice → status PENDING, pending_fills not marked fired, next eval retries. |
| `test_live_pipeline_reconcile_after_manual_oanda_close` | User closes position on OANDA web → next reconcile cycle marks local closed_at, publishes `reconciliation` event with `local_only` mismatch. |
| `test_live_pipeline_reconcile_inserts_phantom_position` | OANDA has position we don't know about → reconcile inserts local row + logs CRITICAL + publishes `reconciliation` event with `oanda_only` mismatch. |
| `test_live_pipeline_kill_switch_full_flow` | User calls `POST /api/live/close-all/confirm` → OandaAdapter.close_position called for each → kill_switch_state=ON → next eval_signal skips place_pending_fill. |
| `test_live_pipeline_shadow_cap_auto_flattens` | Set shadow_mode=true + shadow_daily_loss_cap_usd=5; today P&L reaches -$5; next eval auto-flattens via kill switch path; status=ON. |
| `test_live_pipeline_pending_fill_already_submitted_no_resend` | Replay eval after a crash mid-fill: pending_fill exists, live_orders.status=SUBMITTED → executor skips OANDA call, polls for fill instead. |
| `test_live_pipeline_idempotency_duplicate_blocked` | Call place_pending_fill twice for same pending_fill → second call sees live_orders row with same UUID, skips OANDA (or OANDA rejects duplicate). |

### 7.3 Frontend tests

| Test | Approach |
|---|---|
| `test_kill_switch_button_two_step_confirm` | vitest + @testing-library/react: click button → modal 1 appears → click Continue → modal 2 with text input → type "KILL" → confirm button enabled → submit → success toast |
| `test_kill_switch_typed_validation` | type "kill" (lowercase) → confirm button disabled; type "KILL " (trailing space) → disabled; type "KILL" → enabled |
| `test_live_page_renders_account_summary` | Mock `/api/live/account` → render `/live` → assert balance + margin shown |
| `test_live_page_open_positions_with_close_button` | Mock `/api/live/positions` with one position → render → click close → 2-step modal |
| `test_settings_page_risk_card_mutations` | Mock `/api/settings` → render `/settings` → change max_units_cap → assert PUT call + toast |
| `test_settings_page_run_now_button` | Click "Run now" → assert POST `/api/settings/run-now` + toast "Eval triggered" |
| `test_topbar_kill_switch_visible_in_live_mode` | Mock auth with mode=live → assert button visible; mock mode=paper → assert hidden |
| `test_sse_orders_event_updates_recent_orders_table` | Mock SSE event → assert new row appears at top |
| `test_sse_kill_switch_event_shows_red_banner` | Mock SSE event with state=ON → assert red banner appears on all live pages |

### 7.4 End-to-end verification (the Phase 3 gate)

Per LIVE_TRADING.md §4.1 and PRD §5 Phase 3 gate. The user-facing gate is: **30 days of shadow-mode operation with $5 daily-loss cap and no integration bugs caught by reconciliation**.

**Setup (one-time, before shadow period begins):**

1. **Paper trading gate passed** (Phase 2 gate): ≥3 months / ≥30 trades / metrics met (PF > 1.3, max DD < 10%, Sharpe > 0.8)
2. **Open OANDA Live account** per LIVE_TRADING.md §2.1 (KYC, funding, API key with read+trade scope only)
3. **Set Railway env vars** per LIVE_TRADING.md §3.1: `MODE=live`, `OANDA_API_KEY_LIVE`, `OANDA_ACCOUNT_ID_LIVE` (and keep practice creds for fallback)
4. **Set shadow-mode defaults** via `/settings`: `shadow_mode=true`, `shadow_daily_loss_cap_usd=5.0`, `max_units_cap=5`
5. **Verify access** per LIVE_TRADING.md §2.3: `curl -H "Authorization: Bearer ..." https://api-fxtrade.oanda.com/v3/accounts/<id>`
6. **Deploy to Railway** with `MODE=live`, restart backend

**Shadow-period daily check:**

1. `/overview` shows `ModeBadge = "Shadow"`, `kill_switch_state = "OFF"`, `last_reconcile_status = "OK"`, `last_reconcile_at < 6 min ago`
2. `/live` page renders account + positions (likely empty at start); reconciliation card green
3. `/trades?mode=live` accumulates closed live trades; each has `mode='live'` in the row
4. `/signals` shows the same signals as paper (same code path) — sanity check
5. `/equity?mode=live` renders the live equity curve (flat near zero at start)
6. **Manual kill switch test** (per LIVE_TRADING.md §10.2): if any test position is open, practice the 2-step confirm flow on `/live` page. Verify all positions flatten on OANDA within 60s.

**Shadow-period weekly check:**

1. `/trades?mode=live` — review every closed trade; logic should make sense
2. `audit_log` — reconciliation mismatches (should be rare/none); any CRITICAL events
3. OANDA web — confirm local state matches OANDA state visually

**30-day gate review:**

1. **No CRITICAL events in shadow period** — reconciliation should have been clean or only WARNING-level; any CRITICAL (e.g., `oanda_only` phantom position found) means the gate fails and the spec is iterated
2. **Metrics on `/equity?mode=live`:** at least the strategy is firing as expected (PF, max DD, Sharpe match paper to within slippage)
3. **No `audit_log` order rejection patterns** — any persistent OandaOrderError type indicates a spec issue
4. **Manual kill switch tested at least once** during the 30 days (best to do early — proves the flow works)

**Pass:** remove shadow cap via `/settings` (set `shadow_mode=false`), bump `max_units_cap` to the full-spec value per LIVE_TRADING.md §4.1 step 2.
**Fail:** keep shadow mode, debug the issue, iterate.

### 7.5 Risks & mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| OANDA Live API outage during entry signal | Medium | Medium | Existing 3x tenacity retry on 5xx; signal dropped after that (per LIVE_TRADING.md §11.1); next 4H eval re-evaluates |
| Idempotency key collision (UUIDv4 ≈ 0) | Very low | Critical | UUIDv4 collision probability is ~1 in 2^122; not a realistic concern |
| Reconciliation race with eval_signal | Low | Medium | Reconcile acquires a row-level lock on `positions` table; eval_signal waits (existing pattern from paper runner) |
| OANDA rejects stop-loss price (too tight) | Low | Medium | Pre-flight check 11 verifies SL distance > minimum (10 pips on XAU/USD); rejected orders don't crash the runner |
| Kill switch OANDA call times out | Low | High | 60s timeout per `OandaClient.close_position()`; on timeout, mark local position as `closed_at = now()` and log CRITICAL — user verifies on OANDA web and adjusts if needed |
| Position size > account can support | Low | High | Pre-flight check 3 (margin available) catches this before order placement |
| User accidentally toggles `MODE=live` in `.env` before paper gate | Low | Critical | Railway env-var change requires manual redeploy; UI shows `ModeBadge` clearly so the change is visible immediately |
| Phase 3 implementation introduces spec drift between paper and live | Low | High | Same code path: `paper/runner.py` with mode branch; shared `strategy/engine.py`; unit tests assert identical signal evaluation in both modes (use same fixtures) |

### 7.6 Test coverage targets

- Backend unit test coverage on new modules: **≥85%** (matches Phase 2 target)
- Backend integration tests: all 9 listed above must pass before each wave ships
- Frontend tests: all 9 listed above must pass before Wave C ships
- Manual smoke test on Practice: full pipeline (one signal → fill → reconcile → close) before deploying to Live

---

## 8. Out-of-scope (explicit deferrals) + references

### 8.1 Explicit deferrals

| Item | Deferred to | Reason |
|---|---|---|
| Telegram alerts (kill switch, reconciliation mismatches, circuit breakers) | Phase 4 | LIVE_TRADING.md §3.2 marks Telegram alerts as Phase 4; alert hooks are present in code (CRITICAL log + bus event) but no Telegram bot wiring |
| Daily SQLite backups | Phase 4 | ARCHITECTURE.md §7 `daily_backup` job is Phase 4 |
| Structured-logging polish (request IDs, correlation IDs) | Phase 4 | Phase 0 already has structlog with JSON-in-prod; Phase 4 adds request correlation |
| Remote `/kill` Telegram command | Phase 4 | LIVE_TRADING.md §8.4 |
| Multi-account support | v2 | LIVE_TRADING.md §12 Q1 |
| Order types beyond MARKET (limit orders) | v1.2 | LIVE_TRADING.md §12 Q2 |
| OANDA-side trailing stops (`trailingStopLossOrder`) | v1.2 | LIVE_TRADING.md §12 Q3 |
| Auto-resume after circuit breaker | Deferred | LIVE_TRADING.md §12 Q4 — manual is safer |
| Multi-user auth (vs single-user env-var) | v1.3+ | Phase 2 spec §7 confirms single-user for v1 |
| TradingView LWC streaming chart | Deferred | Static chart is sufficient for v1 |
| Real-time price streaming on dashboard | Deferred | SSE is for events, not tick-by-tick; ARCHITECTURE.md §6 polling pattern |
| Pre-computed metrics cache | Deferred | On-demand compute is fast enough for the trade volume (~30 trades over 3 months) |

### 8.2 Open questions deferred to v2 / v1.2

From LIVE_TRADING.md §12 — none of these block Phase 3:
1. Multi-account support — defer to v2
2. Limit orders — defer to v1.2
3. OANDA-side trailing stops — defer to v1.2
4. Auto-resume after circuit breaker — defer (manual is safer)

### 8.3 References

**Canonical docs:**
- [`docs/STRATEGY.md`](../../STRATEGY.md) v1.4 — trading rules, §6 execution semantics, §9 circuit breakers, §13 small account mode, §14 go-live criteria
- [`docs/PRD.md`](../../PRD.md) v0.5 — §5 Phase 3 gate, §6.3 `/live` + `/settings` pages, §11 risk/safety
- [`docs/ARCHITECTURE.md`](../../ARCHITECTURE.md) v0.4 — §3 canonical DDL, §5 BrokerAdapter, §6 FastAPI endpoints, §7 job scheduling, §11 state machines, §12 reconciliation
- [`docs/LIVE_TRADING.md`](../../LIVE_TRADING.md) v0.4 — full operations guide (this spec implements it)
- [`docs/UI_DESIGN.md`](../../UI_DESIGN.md) v0.3 — §1 TopBar, §4.7 `/live`, §4.8 `/settings`, §6 charts, §8 loading/error/empty states
- [`docs/PAPER_TRADING.md`](../../PAPER_TRADING.md) v0.4 — same-code-path invariant
- [`docs/DATA_PIPELINE.md`](../../DATA_PIPELINE.md) v0.3 — §3 OANDA, §7 staleness
- [`docs/OPERATIONS.md`](../../OPERATIONS.md) v0.2 — §10 incident response (consumed by Phase 4)

**Phase 1 + Phase 2 design specs (continuity):**
- [`docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md`](./2026-08-02-phase-1-backtest-design.md)
- [`docs/superpowers/specs/2026-08-04-phase-2-paper-trading-design.md`](./2026-08-04-phase-2-paper-trading-design.md)

**Implementation plan:** will be created next via `writing-plans` skill → `docs/superpowers/plans/2026-08-07-phase-3-live-trading.md`

---

## 9. Spec self-review

Per the brainstorming skill checklist, this spec was reviewed with fresh eyes for:

1. **Placeholder scan** — No "TBD", "TODO", or vague requirements found. All decisions in §1 are concrete. Settings keys in §2.6 are enumerated. Pre-flight checks in §3.3 are numbered.
2. **Internal consistency** — Architecture (§2) matches feature descriptions (§3, §4, §5). Decisions in §1 don't contradict each other (e.g., Decision #2 "extend OandaClient, no Protocol" is consistent with §3.1 adding methods to OandaClient directly). Trade mode discriminator in §1 Decision #5 + §2.4 + §5.6 is consistent throughout.
3. **Scope check** — Phase 3 is one cohesive deliverable (live trading with safety rails). Splitting into sub-projects would over-decompose; this is the right granularity for a single implementation plan.
4. **Ambiguity check** — Pre-flight check ordering (§3.3) is explicit. Kill switch typed-validation (§5.2) is exact (`"KILL"` case-sensitive). Rate limits (§5.8) are concrete. Shadow cap math (§4.5) is explicit.

**Inline fixes applied during review:**
- Added `kill_switch_init_token` and `close_position_init_token_{position_id}` to §2.6 (CSRF tokens were implied in §5.2 but not enumerated).
- Clarified in §3.5 that `live_poll` (60s) is what re-polls SUBMITTED orders after the 30s timeout.
- Added explicit note in §6.2 that `MODE=paper` shows an empty state on `/live` (not an error).
- Moved `oanda_order_id` and `current_stop` column additions on `positions` from §2.3 to §2.5 (0005_add_live_orders) for clarity — they're part of that migration, not a separate one.
- Added `live_position_count` and `live_poll_at` to §2.6 (were referenced in §4.6 but not in the settings enumeration).

---

**End of Phase 3 Live Trading Design.** Spec written to `docs/superpowers/specs/2026-08-07-phase-3-live-trading-design.md`. Ready for user review.
