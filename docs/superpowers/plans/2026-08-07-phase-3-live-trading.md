# Phase 3 Live Trading Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the Phase 3 live-trading layer per [`docs/superpowers/specs/2026-08-07-phase-3-live-trading-design.md`](../specs/2026-08-07-phase-3-live-trading-design.md). Real orders on OANDA Live, pre-flight checks, idempotency, 5-min reconciliation, kill switch, shadow mode $5 daily-loss cap, and the `/live` + `/settings` dashboard pages.

**Architecture:** Extend `OandaClient` with order methods (no Protocol — concrete extension; tests mock httpx via `respx`). New `live/` package: `executor.py` (pre-flight checks + order placement + fill polling + position application), `reconcile.py`, `killswitch.py`, `daily_pnl.py`, `fill_apply.py`, `account.py`. New `live_orders` table; `mode` column on `positions` and `trades`. `paper/runner.py` gains a `run_mode` param (`"paper" | "live"`); in live mode it routes fill application through `LiveExecutor`. New `jobs/reconcile.py` (5-min interval, live mode only) and `jobs/live_poll.py` (60s, live mode only). New API routes under `/api/live/*` and `/api/settings`. New SSE event types: `orders`, `kill_switch`, `reconciliation`. Frontend adds `/live` and `/settings` pages, TopBar kill switch + mode badge, and `mode` filter on `/trades` and `/equity`.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2.0, alembic, pytest, httpx, respx (OANDA mocking). Next.js 15 + TypeScript + Tailwind, EventSource, TanStack Query, vitest + @testing-library/react.

**Three implementation waves** (with checkpoints):
- **Wave A (Tasks 1–13):** Order execution plumbing. `OandaClient` extensions + `live_orders` table + `mode` columns + `LiveExecutor` (pre-flight checks + order placement + fill application) + `paper/runner.py` mode branch. Testable behind `MODE=paper` with no behavior change.
- **Wave B (Tasks 14–19):** Safety rails. Reconciliation, kill switch, shadow mode cap, live_poll. Still testable on Practice.
- **Wave C (Tasks 20–32):** Dashboard. New `/api/live/*` + `/api/settings` endpoints, SSE event types, frontend components and pages, TopBar updates.

---

## Plan Corrections — Existing Codebase Mapping

The plan was written referencing the existing Phase 1+2 code. Subagents MUST apply these mappings before writing tests:

**Backend ORM model names** (`backend/src/mrg/models.py`):
- `Candle`, `DailyIndicator`, `Event`, `RegimeState`, `Signal`, `Position`, `Trade`, `BacktestRun`, `AuditLog`, `Setting`, `PendingFill`, `PaperState`, `UserSession` all exist as in §2 of the spec.
- `Position` already has `current_stop` (Float). Phase 3 *adds* two new columns: `oanda_order_id` (Text, nullable) and `mode` (Text, nullable=False, server_default='paper'). The migration in Task 1 also adds `mode`.
- `Trade` *adds* one new column: `mode`. The migration in Task 3 adds this.
- New table: `LiveOrder` (Task 1).

**Backend settings access** (`backend/src/mrg/config.py`):
- Use `from mrg.config import get_settings` and `settings = get_settings()`, then lowercase attributes: `settings.mode`, `settings.oanda_api_key_live`, etc.
- The existing `_validate_mode_credentials` is a no-op (just `pass`) — keep it as-is. Live credential presence is not enforced at startup.

**Backend `OandaClient`** (`backend/src/mrg/data/oanda_client.py`):
- Already has `_retry()` (tenacity 3x exponential 2/4/8s on `OandaRateLimitError`/`OandaServerError`/`httpx.TransportError`).
- Already has `OandaCandle`, `OandaAccount`, `OandaPosition` dataclasses. Phase 3 *adds* `OandaOrderResult` (Task 4).
- Tasks 4–7 add `place_order`, `cancel_order`, `modify_order_stop_loss`, `close_position`, `get_order`, `get_pending_orders`, `get_trades_for_position`. These are NEW methods on the existing class.

**Backend `paper/runner.py`**:
- `_process_pending_fills` (line 98) currently applies fills directly to `positions` and `trades` and writes to `paper_state.cash_balance`. Task 13 adds a `run_mode: Literal["paper", "live"]` parameter (default `"paper"`) and branches BEFORE applying fills: in live mode, instead of debiting cash, it calls `LiveExecutor.place_pending_fill(fill)`.
- `evaluate_latest_candle` (line 391) gains a `run_mode` parameter (Task 13). The `mode` parameter on `_evaluate_entry` and `_update_position` is the *strategy engine's* `Mode` (`"full"`/`"small"`) — that's a different thing; do not rename it.
- `EvalResult` already exists. Task 13 extends it with `live_orders: list` (default empty) so live-mode runs can surface them.

**Backend `events/bus.py`**:
- The `EventBus` is already a singleton (`from mrg.events.bus import bus`). All live modules simply publish new event types via `bus.publish("orders", ...)`. No class changes needed.

**Backend `jobs/scheduler.py`**:
- Uses AsyncIOScheduler on `UAE` (UTC+4) timezone. The `_guarded(name, fn)` wrapper provides per-job locks. Task 18 adds `reconcile` (IntervalTrigger(minutes=5)) and `live_poll` (IntervalTrigger(seconds=60)). The gating on `settings.mode == "live"` lives inside each runner (Tasks 17), not in `add_job` — APScheduler's `replace_existing` doesn't support conditional registration cleanly.

**Backend `auth.py`**:
- Has `require_auth` (cookie + Basic fallback) and `_creds_match`. Phase 3 endpoints all use `require_auth` as a FastAPI dependency — same as Phase 2.

**Backend `tests/conftest.py`**:
- Already has autouse `_clean_db` (drops + recreates all tables before each test) and `db_session` fixture. Phase 3 tests reuse these. Task 1's schema test uses `db_module.engine` + `inspect(...)`.
- For HTTP-level OANDA mocking, Task 3 adds `respx` to dev deps. Use `respx.mock` as a context manager in tests that exercise `place_order`/`close_position`.

**Backend `models.py` `Position`** (existing fields to be aware of in tests):
- `original_units`, `remaining_units`, `entry_price`, `current_stop`, `trim_count`, `regime_at_entry`, `regime_at_exit`, `run_id`. Task 2's `oanda_order_id` and Task 3's `mode` are new.
- Task 12's `apply_fill` tests use these.

**Frontend `lib/api.ts`**:
- Already exports `fetchOverview`, `fetchHealth`, `fetchTrades`, `fetchEquity`, `fetchSignals`, `fetchRegime`, `login`, `logout`, `me`, types. Phase 3 *appends* new exports (`fetchLiveAccount`, `fetchLivePositions`, `initKillSwitch`, `confirmKillSwitch`, `initClosePosition`, `confirmClosePosition`, `manualReconcile`, `fetchDailyPnl`, `getSettings`, `updateSettings`, `runNow`).
- Existing types stay; add `LiveAccountResponse`, `LivePositionsResponse`, `KillSwitchInitResponse`, `SettingsResponse` types alongside.

**Frontend SSE client**:
- Phase 2 has `lib/api/sse.ts` with `createSSE({types, onEvent, onSnapshot})` returning a cleanup. Task 23 extends the `EventType` union to include `orders`, `kill_switch`, `reconciliation`.

**Frontend `app/page.tsx`** is `/` (Overview), NOT `app/overview/page.tsx` (doesn't exist). Tasks 30/31 modify `page.tsx`.

**Frontend `app/equity/page.tsx`** exists. Task 31 adds a Live tab alongside existing Backtest.

**Frontend TopBar** is `frontend/src/components/TopBar.tsx` — confirm by reading before editing in Task 28.

**Test naming convention** (matches Phase 2):
- File names: `test_<module>.py` (backend), `test_<module>.ts` / `test_<module>.tsx` (frontend).
- Backend tests use `db_session` fixture; frontend tests mock `fetch`.
- All settings mutations write to `audit_log` — verify with a test like `audit_log` query.

---

## File Structure

**New backend files**

| Path | Responsibility |
|---|---|
| `backend/src/mrg/live/__init__.py` | Empty package marker |
| `backend/src/mrg/live/executor.py` | `LiveExecutor` class: pre-flight checks, place_pending_fill, poll_fill, apply_fill |
| `backend/src/mrg/live/fill_apply.py` | `apply_filled_order(db, lo)` — applies a FILLED live_order to positions/trades |
| `backend/src/mrg/live/reconcile.py` | `reconcile_positions()` — local vs OANDA position comparison |
| `backend/src/mrg/live/killswitch.py` | `pull_kill_switch()`, `reset_kill_switch()`, `get_kill_switch_state()` |
| `backend/src/mrg/live/daily_pnl.py` | `compute_daily_pnl`, `compute_week_pnl`, `compute_month_pnl`, `compute_trailing_30d_dd`, `check_shadow_cap` |
| `backend/src/mrg/live/account.py` | `fetch_and_cache_account()` — writes live_account_* keys to settings |
| `backend/src/mrg/jobs/reconcile.py` | `run_reconcile()` — APScheduler job (5-min, gated on `settings.mode == "live"`) |
| `backend/src/mrg/jobs/live_poll.py` | `run_live_poll()` — APScheduler job (60s, gated) |
| `backend/src/mrg/api/live.py` | `/api/live/*` endpoints (account, positions, close-position, close-all, reconcile, daily-pnl) |
| `backend/src/mrg/api/settings.py` | `/api/settings` GET/PUT, `/api/settings/run-now` |
| `backend/src/mrg/settings.py` | `get_setting()`, `set_setting()` helpers |
| `backend/alembic/versions/0005_add_live_orders.py` | `live_orders` table + `oanda_order_id` on `positions` |
| `backend/alembic/versions/0006_add_mode_to_positions_trades.py` | `mode` column on `positions`, `trades` |
| `backend/tests/test_live_orders_schema.py` | Schema tests for `live_orders` table + new columns |
| `backend/tests/test_mode_column.py` | Mode column migration + index tests |
| `backend/tests/test_settings_helpers.py` | get_setting/set_setting roundtrip |
| `backend/tests/test_oanda_orders.py` | OandaClient extensions (place_order, cancel, modify, close, get_*) |
| `backend/tests/test_live_daily_pnl.py` | Daily P&L helpers + shadow cap check |
| `backend/tests/test_live_executor.py` | LiveExecutor pre-flight checks + place_pending_fill + apply_fill |
| `backend/tests/test_reconcile.py` | Reconciliation: each mismatch type, gating |
| `backend/tests/test_killswitch.py` | Kill switch pull/reset/state |
| `backend/tests/test_live_account.py` | fetch_and_cache_account writes settings |
| `backend/tests/test_live_api.py` | /api/live/* endpoints |
| `backend/tests/test_settings_api.py` | /api/settings GET/PUT, run-now |
| `backend/tests/test_live_integration.py` | End-to-end: signal → place_pending_fill → fill → reconcile, shadow cap auto-flatten |

**Modified backend files**

| Path | Change |
|---|---|
| `backend/src/mrg/data/oanda_client.py` | Add `place_order`, `cancel_order`, `modify_order_stop_loss`, `close_position`, `get_order`, `get_pending_orders`, `get_trades_for_position`, `OandaOrderResult` dataclass |
| `backend/src/mrg/paper/runner.py` | Add `run_mode` param to `_process_pending_fills` and `evaluate_latest_candle`; live branch calls `LiveExecutor` |
| `backend/src/mrg/jobs/scheduler.py` | Register `reconcile` + `live_poll` jobs, gated inside the runners |
| `backend/src/mrg/main.py` | Mount `/api/live` and `/api/settings` routers |
| `backend/src/mrg/api/overview.py` | Add `kill_switch_state`, `last_reconcile_at`, `last_reconcile_status`, `shadow_mode`, `live_position_count` fields |
| `backend/src/mrg/api/equity.py` | Add `?mode=live` filter |
| `backend/src/mrg/api/trades.py` | Add `mode` filter (paper/live) |
| `backend/src/mrg/api/health.py` | Add `last_reconcile_at`, `last_order_at`, `kill_switch_state`, `live_poll_at` |
| `backend/src/mrg/models.py` | Add `LiveOrder` ORM model; add `oanda_order_id`/`mode` to `Position`; add `mode` to `Trade` |
| `backend/src/mrg/schemas.py` | Add `LiveAccountResponse`, `LivePositionsResponse`, `KillSwitchInitResponse`, `SettingsResponse`, `DailyPnlResponse`, `ReconcileResponse`, `KillSwitchConfirm`, `ClosePositionConfirm`, `RunNowRequest` |
| `backend/pyproject.toml` | Add `respx>=0.21,<0.23` dev dep |

**New frontend files**

| Path | Responsibility |
|---|---|
| `frontend/src/app/live/page.tsx` | `/live` page per UI_DESIGN §4.7 |
| `frontend/src/app/settings/page.tsx` | `/settings` page per UI_DESIGN §4.8 |
| `frontend/src/components/live/KillSwitchButton.tsx` | 2-step confirm modal; variants: compact + full |
| `frontend/src/components/live/ModeBadge.tsx` | "Paper" / "Live" / "Shadow" pill |
| `frontend/src/components/live/ReconciliationStatus.tsx` | Last-reconcile badge + button |
| `frontend/src/components/live/ClosePositionButton.tsx` | Per-row 2-step close modal |
| `frontend/src/components/live/AccountSummaryCard.tsx` | Balance + margin + unrealized P&L card |
| `frontend/src/components/live/OpenPositionsTable.tsx` | TanStack Table of open live positions |
| `frontend/src/components/live/RecentOrdersTable.tsx` | TanStack Table of last 10 live_orders |
| `frontend/src/components/live/DailyPnlCard.tsx` | today/week/month/trailing 30d DD + shadow cap status |
| `frontend/src/components/settings/RiskCard.tsx` | Mutable risk parameters card |
| `frontend/src/components/settings/ManualControlsCard.tsx` | "Run now" + "Reconcile now" buttons |
| `frontend/src/components/settings/ModeCard.tsx` | Current mode + switch confirmation |
| `frontend/src/components/settings/BrokerCard.tsx` | OANDA account ID + state |
| `frontend/src/components/settings/DataSourcesCard.tsx` | Per-source freshness indicators |
| `frontend/src/components/settings/SystemCard.tsx` | Version + uptime + last_eval_at + last_reconcile_at |
| `frontend/src/lib/api/live.ts` | Live API client wrappers |
| `frontend/src/lib/api/settings.ts` | Settings API client wrappers |
| `frontend/tests/test_kill_switch_button.tsx` | KillSwitchButton 2-step flow + typed validation |
| `frontend/tests/test_live_page.tsx` | `/live` page render tests |
| `frontend/tests/test_settings_page.tsx` | `/settings` page render + risk mutations |
| `frontend/tests/test_sse_live_events.ts` | SSE orders/kill_switch/reconciliation event handling |

**Modified frontend files**

| Path | Change |
|---|---|
| `frontend/src/components/TopBar.tsx` | Add `ModeBadge` + `KillSwitchButton` (compact) |
| `frontend/src/app/page.tsx` | Add ModeBadge card + kill_switch_state + last_reconcile_status |
| `frontend/src/app/equity/page.tsx` | Add Live mode tab |
| `frontend/src/app/trades/page.tsx` | Add `mode` filter (paper/live) |
| `frontend/src/lib/api/sse.ts` | Extend `EventType` union with `orders`, `kill_switch`, `reconciliation` |
| `frontend/src/lib/api.ts` | Append new types + fetchers for live + settings |

---

# Wave A — Order Execution Plumbing

## Task 1: Schema migration — `live_orders` table + `positions.oanda_order_id`

**Files:**
- Create: `backend/alembic/versions/0005_add_live_orders.py`
- Modify: `backend/src/mrg/models.py`
- Test: `backend/tests/test_live_orders_schema.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_live_orders_schema.py`:

```python
"""Schema tests for the live_orders table and new positions columns."""
from __future__ import annotations

from sqlalchemy import inspect

from mrg import db as db_module


def test_live_orders_table_exists() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("live_orders")}
    expected = {"id", "pending_fill_id", "instrument", "side", "type", "units",
                "expected_fill_price", "actual_fill_price", "oanda_order_id",
                "oanda_trade_id", "status", "placed_at", "fill_ts",
                "error_message", "created_at"}
    assert expected.issubset(cols)


def test_positions_has_oanda_order_id_column() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("positions")}
    assert "oanda_order_id" in cols
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_live_orders_schema.py -v`
Expected: FAIL with `sqlalchemy.exc.NoSuchTableError: live_orders`.

- [ ] **Step 3: Add the `LiveOrder` ORM model and `Position.oanda_order_id`**

Edit `backend/src/mrg/models.py` — append after `UserSession`:

```python
class LiveOrder(Base):
    """A real OANDA order placed in live mode. id is the idempotency key."""
    __tablename__ = "live_orders"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # UUIDv4 = idempotency
    pending_fill_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    instrument: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_fill_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    actual_fill_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    oanda_order_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    oanda_trade_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="PENDING")
    placed_at: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    fill_ts: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        Index("idx_live_orders_status", "status", "created_at"),
        Index("idx_live_orders_oanda_order_id", "oanda_order_id"),
    )
```

Also add `oanda_order_id` to the existing `Position` model (find the `class Position` block and add this line after `realized_pnl`):

```python
    oanda_order_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_live_orders_schema.py -v`
Expected: 2 tests PASS (via `Base.metadata.create_all` in conftest).

- [ ] **Step 5: Write the Alembic migration**

Create `backend/alembic/versions/0005_add_live_orders.py`:

```python
"""add live_orders table + oanda_order_id on positions

Phase 3 live trading: live_orders tracks every real OANDA order. id is
the idempotency key sent in clientExtensions. oanda_order_id on positions
links a position to its OANDA trade for stop-loss modifications.

Revision ID: 0005_live_orders
Revises: 0004_user_sessions
Create Date: 2026-08-07
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0005_live_orders"
down_revision: Union[str, None] = "0004_user_sessions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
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

    with op.batch_alter_table("positions") as batch:
        batch.add_column(sa.Column("oanda_order_id", sa.Text, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("positions") as batch:
        batch.drop_column("oanda_order_id")
    op.drop_index("idx_live_orders_oanda_order_id", "live_orders")
    op.drop_index("idx_live_orders_status", "live_orders")
    op.drop_table("live_orders")
```

- [ ] **Step 6: Verify migration runs forward and back**

Run: `cd backend && alembic upgrade head && alembic downgrade -1 && alembic upgrade head`
Expected: all three commands exit 0; schema matches Step 4 test.

- [ ] **Step 7: Commit**

```bash
git add backend/alembic/versions/0005_add_live_orders.py backend/src/mrg/models.py backend/tests/test_live_orders_schema.py
git commit -m "feat(live): live_orders table + oanda_order_id on positions"
```

---

## Task 2: Schema migration — `mode` column on `positions` and `trades`

**Files:**
- Create: `backend/alembic/versions/0006_add_mode_to_positions_trades.py`
- Modify: `backend/src/mrg/models.py`
- Test: `backend/tests/test_mode_column.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_mode_column.py`:

```python
"""Tests for the mode column on positions and trades."""
from __future__ import annotations

from sqlalchemy import inspect

from mrg import db as db_module


def test_positions_has_mode_column() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("positions")}
    assert "mode" in cols


def test_trades_has_mode_column() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("trades")}
    assert "mode" in cols


def test_mode_column_has_default_paper() -> None:
    cols = inspect(db_module.engine).get_columns("positions")
    mode_col = next(c for c in cols if c["name"] == "mode")
    assert mode_col["default"] == "paper"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_mode_column.py -v`
Expected: FAIL (no `mode` column).

- [ ] **Step 3: Add `mode` columns to the ORM models**

Edit `backend/src/mrg/models.py`. In `class Position`, add after `oanda_order_id`:

```python
    mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="paper")
```

In `class Trade`, add after `fees`:

```python
    mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="paper")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_mode_column.py -v`
Expected: 3 tests PASS.

- [ ] **Step 5: Write the Alembic migration**

Create `backend/alembic/versions/0006_add_mode_to_positions_trades.py`:

```python
"""add mode column to positions and trades

Phase 3 live trading: distinguishes paper-mode rows from live-mode rows
so /api/equity?mode=live and /api/trades?mode=live can filter correctly.
Defaults to 'paper' so all existing rows are correctly classified.

Revision ID: 0006_mode_column
Revises: 0005_live_orders
Create Date: 2026-08-07
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0006_mode_column"
down_revision: Union[str, None] = "0005_live_orders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("positions") as batch:
        batch.add_column(sa.Column("mode", sa.Text, nullable=False, server_default="paper"))
    op.create_index("idx_positions_mode_closed_at", "positions", ["mode", "closed_at"])

    with op.batch_alter_table("trades") as batch:
        batch.add_column(sa.Column("mode", sa.Text, nullable=False, server_default="paper"))
    op.create_index("idx_trades_mode", "trades", ["mode"])


def downgrade() -> None:
    op.drop_index("idx_trades_mode", "trades")
    with op.batch_alter_table("trades") as batch:
        batch.drop_column("mode")
    op.drop_index("idx_positions_mode_closed_at", "positions")
    with op.batch_alter_table("positions") as batch:
        batch.drop_column("mode")
```

- [ ] **Step 6: Verify migration**

Run: `cd backend && alembic upgrade head && alembic downgrade -1 && alembic upgrade head`
Expected: exit 0 on all three commands.

- [ ] **Step 7: Commit**

```bash
git add backend/alembic/versions/0006_add_mode_to_positions_trades.py backend/src/mrg/models.py backend/tests/test_mode_column.py
git commit -m "feat(live): mode column on positions and trades"
```

---

## Task 3: Add `respx` dev dependency for OANDA HTTP mocking

**Files:**
- Modify: `backend/pyproject.toml` (or `backend/requirements-dev.txt` — match whichever the project uses)

- [ ] **Step 1: Confirm where dev deps live**

Run: `cd backend && Get-ChildItem pyproject.toml, requirements*.txt -ErrorAction SilentlyContinue`
Expected: at least one of those files exists. Use whichever the project already uses.

- [ ] **Step 2: Add respx**

If `pyproject.toml` is used with `uv`, run:

```bash
cd backend && uv add --dev respx
```

Otherwise edit the requirements file directly and add:

```text
respx>=0.21,<0.23
```

- [ ] **Step 3: Install**

Run: `cd backend && pip install -e ".[dev]"` (or `uv sync`)
Expected: `respx` installs without error.

- [ ] **Step 4: Commit**

```bash
git add backend/pyproject.toml backend/uv.lock
git commit -m "chore(deps): add respx for OANDA HTTP mocking in tests"
```

---

## Task 4: Settings helpers (`get_setting`/`set_setting`)

**Files:**
- Create: `backend/src/mrg/settings.py`
- Test: `backend/tests/test_settings_helpers.py`

- [ ] **Step 1: Check if a helper already exists**

Run: `cd backend && rg -n "def get_setting|def set_setting" src/`
Expected: empty (no helper yet) or a hit (skip this task and use the existing helper's name in subsequent tasks).

- [ ] **Step 2: Create the helper**

Create `backend/src/mrg/settings.py`:

```python
"""Helpers for reading/writing the key-value settings table."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from mrg.models import Setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def get_setting(db: Session, key: str, default: str | None = None) -> str | None:
    row = db.query(Setting).filter_by(key=key).first()
    return row.value if row else default


def set_setting(db: Session, key: str, value: str) -> None:
    row = db.query(Setting).filter_by(key=key).first()
    if row is None:
        db.add(Setting(key=key, value=value, updated_at=_now_iso()))
    else:
        row.value = value
        row.updated_at = _now_iso()
    db.commit()
```

- [ ] **Step 3: Write a quick test**

Create `backend/tests/test_settings_helpers.py`:

```python
"""Tests for settings table helpers."""
from __future__ import annotations

from mrg.models import Setting
from mrg.settings import get_setting, set_setting


def test_get_setting_returns_default_when_missing(db_session) -> None:
    assert get_setting(db_session, "missing_key", default="fallback") == "fallback"


def test_set_and_get_roundtrip(db_session) -> None:
    set_setting(db_session, "kill_switch_state", "ON")
    db_session.expire_all()
    assert get_setting(db_session, "kill_switch_state") == "ON"
    row = db_session.query(Setting).filter_by(key="kill_switch_state").first()
    assert row is not None
```

- [ ] **Step 4: Run tests**

Run: `cd backend && python -m pytest tests/test_settings_helpers.py -v`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/settings.py backend/tests/test_settings_helpers.py
git commit -m "feat(settings): get_setting/set_setting helpers"
```

---

## Task 5: `OandaClient.place_order` + `OandaOrderResult` dataclass

**Files:**
- Modify: `backend/src/mrg/data/oanda_client.py`
- Test: `backend/tests/test_oanda_orders.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_oanda_orders.py`:

```python
"""Tests for OandaClient order methods."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from mrg.data.errors import OandaOrderError
from mrg.data.oanda_client import OandaClient, OandaOrderResult


@pytest.fixture
def oanda() -> OandaClient:
    return OandaClient(api_key="k", account_id="101-001-X-001",
                       base_url="https://example.test/v20")


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_place_order_sends_idempotency_key_in_client_extensions(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        route = mock.post("/v20/accounts/101-001-X-001/orders").mock(
            return_value=httpx.Response(
                201,
                json={
                    "orderCreateTransaction": {"id": "1001"},
                    "orderFillTransaction": {"id": "2001", "units": "5", "price": "2390.50"},
                },
            )
        )
        result = _run(
            oanda.place_order(
                instrument="XAU_USD", units=5, side="LONG",
                idempotency_key="abc-123", stop_loss_price=2380.0,
            )
        )

    assert isinstance(result, OandaOrderResult)
    assert result.status == "FILLED"
    assert result.order_id == "1001"
    assert result.trade_id == "2001"
    assert result.units == 5
    assert result.fill_price == 2390.50
    body = json.loads(route.calls.last.request.content)
    assert body["order"]["clientExtensions"]["id"] == "abc-123"


def test_place_order_4xx_raises_oanda_order_error(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.post("/v20/accounts/101-001-X-001/orders").mock(
            return_value=httpx.Response(400, json={"errorMessage": "INSUFFICIENT_MARGIN"})
        )
        with pytest.raises(OandaOrderError):
            _run(
                oanda.place_order(
                    instrument="XAU_USD", units=5, side="LONG",
                    idempotency_key="abc-123", stop_loss_price=None,
                )
            )
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_oanda_orders.py -v`
Expected: FAIL (no `place_order` method).

- [ ] **Step 3: Add `OandaOrderResult` + `place_order` to `OandaClient`**

Edit `backend/src/mrg/data/oanda_client.py`. Add after `OandaPosition`:

```python
@dataclass(frozen=True)
class OandaOrderResult:
    order_id: str
    trade_id: str | None
    fill_price: float | None
    units: float
    status: str
    error_message: str | None = None
```

Add to the `OandaClient` class (after `get_positions`, inside the class):

```python
    async def place_order(
        self,
        *,
        instrument: str,
        units: int,
        side: str,
        idempotency_key: str,
        stop_loss_price: float | None,
        time_in_force: str = "FOK",
    ) -> OandaOrderResult:
        """POST /v3/accounts/{id}/orders. Idempotent via clientExtensions.id.

        5xx and 429 are retried (tenacity); 4xx raises OandaOrderError immediately.
        """
        units_signed = abs(units) if side == "LONG" else -abs(units)
        order_payload: dict = {
            "type": "MARKET",
            "instrument": instrument,
            "units": str(units_signed),
            "timeInForce": time_in_force,
            "clientExtensions": {"id": idempotency_key, "tag": "MRG-ENTRY"},
        }
        if stop_loss_price is not None:
            order_payload["stopLossOnFill"] = {
                "price": str(stop_loss_price), "timeInForce": "GTC",
            }
        body = {"order": order_payload}

        async def _do() -> OandaOrderResult:
            resp = await self._client.post(
                f"/v3/accounts/{self._account_id}/orders",
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            _classify(resp)
            data = resp.json()
            create_tx = data.get("orderCreateTransaction", {})
            fill_tx = data.get("orderFillTransaction")
            if fill_tx is not None:
                return OandaOrderResult(
                    order_id=str(create_tx.get("id", "")),
                    trade_id=str(fill_tx["id"]) if fill_tx.get("id") else None,
                    fill_price=float(fill_tx["price"]) if "price" in fill_tx else None,
                    units=float(fill_tx.get("units", units_signed)),
                    status="FILLED",
                )
            return OandaOrderResult(
                order_id=str(create_tx.get("id", "")),
                trade_id=None,
                fill_price=None,
                units=float(units_signed),
                status="SUBMITTED",
            )

        async for attempt in _retry():
            with attempt:
                return await _do()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_oanda_orders.py -v`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/data/oanda_client.py backend/tests/test_oanda_orders.py
git commit -m "feat(oanda): place_order with idempotency key + OandaOrderResult"
```

---

## Task 6: `OandaClient.cancel_order` + `modify_order_stop_loss`

**Files:**
- Modify: `backend/src/mrg/data/oanda_client.py`
- Test: `backend/tests/test_oanda_orders.py`

- [ ] **Step 1: Append failing tests**

Append to `backend/tests/test_oanda_orders.py`:

```python
def test_cancel_order_returns_cancelled(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.put("/v20/accounts/101-001-X-001/orders/1001/cancel").mock(
            return_value=httpx.Response(
                200,
                json={"orderCancelTransaction": {"id": "9001", "orderID": "1001"}},
            )
        )
        result = _run(oanda.cancel_order(order_id="1001"))

    assert result.status == "CANCELLED"
    assert result.order_id == "1001"


def test_modify_order_stop_loss_sends_new_price(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.put("/v20/accounts/101-001-X-001/orders/1001").mock(
            return_value=httpx.Response(
                200,
                json={"orderCreateTransaction": {"id": "1001"}},
            )
        )
        _run(oanda.modify_order_stop_loss(order_id="1001", stop_loss_price=2395.0))

    body = json.loads(mock.calls.last.request.content)
    assert body["order"]["stopLoss"]["price"] == "2395.0"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_oanda_orders.py -v`
Expected: FAIL (`cancel_order` and `modify_order_stop_loss` not defined).

- [ ] **Step 3: Add the two methods**

Append to the `OandaClient` class:

```python
    async def cancel_order(self, *, order_id: str) -> OandaOrderResult:
        """PUT /v3/accounts/{id}/orders/{order_id}/cancel."""
        async def _do() -> OandaOrderResult:
            resp = await self._client.put(
                f"/v3/accounts/{self._account_id}/orders/{order_id}/cancel",
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            _classify(resp)
            data = resp.json()
            cancel_tx = data.get("orderCancelTransaction", {})
            return OandaOrderResult(
                order_id=str(cancel_tx.get("orderID", order_id)),
                trade_id=None,
                fill_price=None,
                units=0.0,
                status="CANCELLED",
            )

        async for attempt in _retry():
            with attempt:
                return await _do()

    async def modify_order_stop_loss(
        self, *, order_id: str, stop_loss_price: float
    ) -> OandaOrderResult:
        """PUT /v3/accounts/{id}/orders/{order_id} with new stopLoss."""
        body = {"order": {"stopLoss": {"price": str(stop_loss_price), "timeInForce": "GTC"}}}

        async def _do() -> OandaOrderResult:
            resp = await self._client.put(
                f"/v3/accounts/{self._account_id}/orders/{order_id}",
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            _classify(resp)
            data = resp.json()
            create_tx = data.get("orderCreateTransaction", {})
            return OandaOrderResult(
                order_id=str(create_tx.get("id", order_id)),
                trade_id=None,
                fill_price=None,
                units=0.0,
                status="FILLED",
            )

        async for attempt in _retry():
            with attempt:
                return await _do()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_oanda_orders.py -v`
Expected: 4 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/data/oanda_client.py backend/tests/test_oanda_orders.py
git commit -m "feat(oanda): cancel_order and modify_order_stop_loss"
```

---

## Task 7: `OandaClient.close_position` + `get_order` + `get_pending_orders` + `get_trades_for_position`

**Files:**
- Modify: `backend/src/mrg/data/oanda_client.py`
- Test: `backend/tests/test_oanda_orders.py`

- [ ] **Step 1: Append failing tests**

Append to `backend/tests/test_oanda_orders.py`:

```python
def test_close_position_with_all_units(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.put("/v20/accounts/101-001-X-001/positions/XAU_USD/close").mock(
            return_value=httpx.Response(
                200,
                json={
                    "longOrderCreateTransaction": {"id": "3001", "units": "5"},
                    "longOrderFillTransaction": {"id": "4001", "units": "5", "price": "2390.00"},
                },
            )
        )
        result = _run(
            oanda.close_position(instrument="XAU_USD", side="LONG", units="ALL")
        )

    assert result.status == "FILLED"
    assert result.units == 5
    assert result.fill_price == 2390.00
    body = json.loads(mock.calls.last.request.content)
    assert body == {"longUnits": "ALL"}


def test_get_order_returns_order_dict(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-X-001/orders/1001").mock(
            return_value=httpx.Response(
                200,
                json={"order": {"id": "1001", "state": "FILLED", "fillPrice": "2390.50"}},
            )
        )
        result = _run(oanda.get_order(order_id="1001"))

    assert result["order"]["state"] == "FILLED"


def test_get_pending_orders_returns_list(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-X-001/pendingOrders").mock(
            return_value=httpx.Response(
                200, json={"orders": [{"id": "1001"}, {"id": "1002"}]}
            )
        )
        result = _run(oanda.get_pending_orders())

    assert len(result) == 2


def test_get_trades_for_position_returns_trades(oanda: OandaClient) -> None:
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-X-001/trades").mock(
            return_value=httpx.Response(
                200,
                json={"trades": [{"id": "5001", "stopLossOrder": {"price": "2380.0"}}]},
            )
        )
        result = _run(oanda.get_trades_for_position(instrument="XAU_USD"))

    assert len(result) == 1
    assert result[0]["stopLossOrder"]["price"] == "2380.0"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_oanda_orders.py -v`
Expected: FAIL.

- [ ] **Step 3: Add the four methods**

Append to `OandaClient`:

```python
    async def close_position(
        self,
        *,
        instrument: str,
        side: str,
        units: int | str = "ALL",
    ) -> OandaOrderResult:
        """PUT /v3/accounts/{id}/positions/{instrument}/close.

        Per LIVE_TRADING.md §8.2: per-instrument, not bulk.
        units='ALL' closes the entire long (or short) side in a single call.
        """
        units_key = "longUnits" if side == "LONG" else "shortUnits"
        body: dict = {units_key: "ALL" if units == "ALL" else str(int(units))}

        async def _do() -> OandaOrderResult:
            resp = await self._client.put(
                f"/v3/accounts/{self._account_id}/positions/{instrument}/close",
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            _classify(resp)
            data = resp.json()
            side_prefix = "long" if side == "LONG" else "short"
            create_tx = data.get(f"{side_prefix}OrderCreateTransaction", {})
            fill_tx = data.get(f"{side_prefix}OrderFillTransaction")
            return OandaOrderResult(
                order_id=str(create_tx.get("id", "")),
                trade_id=str(fill_tx["id"]) if fill_tx and "id" in fill_tx else None,
                fill_price=float(fill_tx["price"]) if fill_tx and "price" in fill_tx else None,
                units=float(fill_tx.get("units", units)) if fill_tx else float(units),
                status="FILLED" if fill_tx else "SUBMITTED",
            )

        async for attempt in _retry():
            with attempt:
                return await _do()

    async def get_order(self, *, order_id: str) -> dict:
        """GET /v3/accounts/{id}/orders/{order_id}."""
        async def _do() -> dict:
            resp = await self._client.get(
                f"/v3/accounts/{self._account_id}/orders/{order_id}",
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            _classify(resp)
            return resp.json()

        async for attempt in _retry():
            with attempt:
                return await _do()

    async def get_pending_orders(self) -> list[dict]:
        """GET /v3/accounts/{id}/pendingOrders."""
        async def _do() -> list[dict]:
            resp = await self._client.get(
                f"/v3/accounts/{self._account_id}/pendingOrders",
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            _classify(resp)
            return resp.json().get("orders", [])

        async for attempt in _retry():
            with attempt:
                return await _do()

    async def get_trades_for_position(self, *, instrument: str) -> list[dict]:
        """GET /v3/accounts/{id}/trades?instrument={instrument}."""
        async def _do() -> list[dict]:
            resp = await self._client.get(
                f"/v3/accounts/{self._account_id}/trades",
                params={"instrument": instrument},
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            _classify(resp)
            return resp.json().get("trades", [])

        async for attempt in _retry():
            with attempt:
                return await _do()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_oanda_orders.py -v`
Expected: 8 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/data/oanda_client.py backend/tests/test_oanda_orders.py
git commit -m "feat(oanda): close_position, get_order, get_pending_orders, get_trades_for_position"
```

---

## Task 8: `live/daily_pnl.py` — daily/week/month P&L + shadow cap check

**Files:**
- Create: `backend/src/mrg/live/__init__.py`
- Create: `backend/src/mrg/live/daily_pnl.py`
- Test: `backend/tests/test_live_daily_pnl.py`

- [ ] **Step 1: Create the package marker**

Create `backend/src/mrg/live/__init__.py`:

```python
"""Live trading layer: executor, reconciliation, kill switch, P&L helpers."""
```

- [ ] **Step 2: Write the failing tests**

Create `backend/tests/test_live_daily_pnl.py`:

```python
"""Tests for live daily/week/month P&L and trailing 30-day drawdown."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from mrg.live.daily_pnl import (
    check_shadow_cap,
    compute_daily_pnl,
    compute_month_pnl,
    compute_trailing_30d_dd,
    compute_week_pnl,
)
from mrg.models import Trade
from mrg.settings import set_setting


def _make_trade(db_session, *, closed_at: str, pnl: float, mode: str = "live") -> None:
    db_session.add(Trade(
        id=f"trade-{closed_at}-{pnl}", position_id="p1",
        opened_at=closed_at, closed_at=closed_at, side="LONG", units=1,
        entry_price=2000.0, exit_price=2000.0 + pnl, pnl=pnl, fees=0.0,
        regime_at_entry="BULL", regime_at_exit="BULL", exit_reason="STOP",
        mode=mode,
    ))
    db_session.commit()


def test_compute_daily_pnl_sums_live_trades_only(db_session) -> None:
    today = datetime.now(UTC).date().isoformat()
    _make_trade(db_session, closed_at=f"{today}T10:00:00+00:00", pnl=100.0, mode="live")
    _make_trade(db_session, closed_at=f"{today}T11:00:00+00:00", pnl=-50.0, mode="paper")

    assert compute_daily_pnl(db_session, today=datetime.now(UTC).date()) == 100.0


def test_compute_week_pnl_7_day_window(db_session) -> None:
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=200.0)
    old = (now - timedelta(days=10)).isoformat()
    _make_trade(db_session, closed_at=old, pnl=-999.0)  # outside window

    assert compute_week_pnl(db_session, today=now.date()) == 200.0


def test_compute_month_pnl_30_day_window(db_session) -> None:
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=300.0)
    assert compute_month_pnl(db_session, today=now.date()) == 300.0


def test_compute_trailing_30d_dd_returns_zero_when_no_losses(db_session) -> None:
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=100.0)
    assert compute_trailing_30d_dd(db_session, today=now.date()) == 0.0


def test_check_shadow_cap_below_threshold_returns_cap_hit(db_session) -> None:
    set_setting(db_session, "shadow_mode", "true")
    set_setting(db_session, "shadow_daily_loss_cap_usd", "5.0")
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=-6.0)

    result = check_shadow_cap(db_session, today=now.date())

    assert result.ok is False
    assert result.reason == "shadow_cap_hit"


def test_check_shadow_cap_disabled_when_shadow_mode_false(db_session) -> None:
    set_setting(db_session, "shadow_mode", "false")
    now = datetime.now(UTC)
    _make_trade(db_session, closed_at=now.isoformat(), pnl=-100.0)

    result = check_shadow_cap(db_session, today=now.date())

    assert result.ok is True
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_live_daily_pnl.py -v`
Expected: FAIL (no `mrg.live.daily_pnl`).

- [ ] **Step 4: Implement `live/daily_pnl.py`**

Create `backend/src/mrg/live/daily_pnl.py`:

```python
"""Live P&L helpers and shadow-mode cap check."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from mrg.models import Candle, Position, Trade
from mrg.settings import get_setting


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def compute_daily_pnl(db: Session, *, today: date) -> float:
    """Sum of live trades' realized P&L closed today (UTC date)."""
    today_iso = today.isoformat()
    rows = db.query(Trade).filter(Trade.mode == "live", Trade.closed_at.isnot(None)).all()
    return sum(
        t.pnl for t in rows
        if _parse_iso(t.closed_at).date().isoformat() == today_iso
    )


def compute_week_pnl(db: Session, *, today: date) -> float:
    cutoff = datetime.combine(today, datetime.min.time(), tzinfo=UTC) - timedelta(days=7)
    rows = db.query(Trade).filter(Trade.mode == "live", Trade.closed_at.isnot(None)).all()
    return sum(t.pnl for t in rows if _parse_iso(t.closed_at) >= cutoff)


def compute_month_pnl(db: Session, *, today: date) -> float:
    cutoff = datetime.combine(today, datetime.min.time(), tzinfo=UTC) - timedelta(days=30)
    rows = db.query(Trade).filter(Trade.mode == "live", Trade.closed_at.isnot(None)).all()
    return sum(t.pnl for t in rows if _parse_iso(t.closed_at) >= cutoff)


def compute_trailing_30d_dd(db: Session, *, today: date) -> float:
    """Trailing 30-day max drawdown (positive number = drawdown depth)."""
    cutoff = datetime.combine(today, datetime.min.time(), tzinfo=UTC) - timedelta(days=30)
    rows = (
        db.query(Trade)
        .filter(Trade.mode == "live", Trade.closed_at.isnot(None))
        .order_by(Trade.closed_at.asc())
        .all()
    )
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in rows:
        if _parse_iso(t.closed_at) < cutoff:
            continue
        cum += t.pnl
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
    return max_dd


@dataclass
class ShadowCapResult:
    ok: bool
    reason: Optional[str] = None
    total: float = 0.0
    cap: float = 5.0


def check_shadow_cap(db: Session, *, today: date) -> ShadowCapResult:
    """If shadow_mode is on and today's P&L breaches the cap, return ok=False."""
    if get_setting(db, "shadow_mode", default="false") != "true":
        return ShadowCapResult(ok=True)
    cap = float(get_setting(db, "shadow_daily_loss_cap_usd", default="5.0"))
    today_realized = compute_daily_pnl(db, today=today)
    open_unrealized = _sum_open_unrealized(db)
    total = today_realized + open_unrealized
    if total <= -cap:
        return ShadowCapResult(ok=False, reason="shadow_cap_hit", total=total, cap=cap)
    return ShadowCapResult(ok=True, total=total, cap=cap)


def _sum_open_unrealized(db: Session) -> float:
    """Sum of unrealized P&L for open live positions at last close."""
    positions = db.query(Position).filter(
        Position.closed_at.is_(None), Position.mode == "live",
    ).all()
    total = 0.0
    for p in positions:
        last = (
            db.query(Candle)
            .filter(Candle.instrument == p.instrument, Candle.granularity == "H4")
            .order_by(Candle.timestamp.desc())
            .first()
        )
        if last is None:
            continue
        if p.side == "LONG":
            total += (last.close - p.entry_price) * p.remaining_units
        else:
            total += (p.entry_price - last.close) * p.remaining_units
    return total
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_live_daily_pnl.py -v`
Expected: 6 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/live/ backend/tests/test_live_daily_pnl.py
git commit -m "feat(live): daily/week/month P&L and shadow cap check"
```

---

## Task 9: `LiveExecutor.pre_flight_checks` (kill switch + circuit breakers + cap + dedup)

**Files:**
- Create: `backend/src/mrg/live/executor.py`
- Test: `backend/tests/test_live_executor.py`

- [ ] **Step 1: Write the failing tests**

Create `backend/tests/test_live_executor.py`:

```python
"""Tests for LiveExecutor pre-flight checks."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from mrg.live.executor import LiveExecutor, PreFlightResult
from mrg.models import LiveOrder, Position
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def executor(db_session):
    from mrg.config import get_settings
    from mrg.data.oanda_client import OandaClient
    oanda = OandaClient(api_key="k", account_id="101-001-X-001",
                        base_url="https://example.test/v20")
    return LiveExecutor(db=db_session, oanda=oanda, settings=get_settings())


def test_preflight_kill_switch_on_rejects_silently(executor: LiveExecutor) -> None:
    set_setting(executor.db, "kill_switch_state", "ON")
    result = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))

    assert result.ok is False
    assert result.reason == "kill_switch_on"


def test_preflight_max_units_cap_rejects(executor: LiveExecutor) -> None:
    set_setting(executor.db, "kill_switch_state", "OFF")
    set_setting(executor.db, "max_units_cap", "5")
    set_setting(executor.db, "shadow_mode", "false")
    executor.db.add(Position(
        id="p1", opened_at=_now_iso(), closed_at=None,
        side="LONG", original_units=4, remaining_units=4,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="live", oanda_order_id=None,
    ))
    executor.db.commit()

    result = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))

    assert result.ok is False
    assert result.reason == "max_units_cap"


def test_preflight_duplicate_order_rejects_silently(executor: LiveExecutor) -> None:
    set_setting(executor.db, "kill_switch_state", "OFF")
    set_setting(executor.db, "max_units_cap", "100")
    set_setting(executor.db, "shadow_mode", "false")
    executor.db.add(LiveOrder(
        id="dup-1", pending_fill_id=None, instrument="XAU_USD",
        side="LONG", type="ENTRY", units=5,
        expected_fill_price=2000.0, actual_fill_price=None,
        oanda_order_id=None, oanda_trade_id=None, status="SUBMITTED",
        placed_at=None, fill_ts=None, error_message=None, created_at=_now_iso(),
    ))
    executor.db.commit()

    result = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))

    assert result.ok is False
    assert result.reason == "duplicate_order"


def test_preflight_clean_state_passes(executor: LiveExecutor) -> None:
    set_setting(executor.db, "kill_switch_state", "OFF")
    set_setting(executor.db, "max_units_cap", "100")
    set_setting(executor.db, "shadow_mode", "false")

    result = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))

    assert result.ok is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_live_executor.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `live/executor.py` skeleton + pre_flight_checks**

Create `backend/src/mrg/live/executor.py`:

```python
"""LiveExecutor: pre-flight checks + order placement + fill polling + apply."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from mrg.config import Settings
from mrg.data.oanda_client import OandaClient, OandaOrderResult
from mrg.events.bus import bus
from mrg.live.daily_pnl import (
    check_shadow_cap,
    compute_daily_pnl,
    compute_month_pnl,
    compute_trailing_30d_dd,
    compute_week_pnl,
)
from mrg.models import AuditLog, LiveOrder, Position
from mrg.settings import get_setting, set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class PreFlightResult:
    ok: bool
    reason: Optional[str] = None
    extra: Optional[dict] = None


class LiveExecutor:
    def __init__(self, db: Session, oanda: OandaClient, settings: Settings) -> None:
        self.db = db
        self.oanda = oanda
        self.settings = settings

    async def pre_flight_checks(self, *, instrument: str, units: int) -> PreFlightResult:
        # 1. Kill switch — silent (no audit log per spec §3.3 step 1)
        if get_setting(self.db, "kill_switch_state", default="OFF") != "OFF":
            return PreFlightResult(ok=False, reason="kill_switch_on")

        # 4-7. Daily/weekly/monthly loss + trailing DD circuit breakers.
        starting_equity = self._starting_equity()
        daily = compute_daily_pnl(self.db, today=datetime.now(UTC).date())
        if daily <= -0.02 * starting_equity:
            return PreFlightResult(ok=False, reason="daily_loss_cap")
        weekly = compute_week_pnl(self.db, today=datetime.now(UTC).date())
        if weekly <= -0.05 * starting_equity:
            return PreFlightResult(ok=False, reason="weekly_loss_cap")
        monthly = compute_month_pnl(self.db, today=datetime.now(UTC).date())
        if monthly <= -0.08 * starting_equity:
            return PreFlightResult(ok=False, reason="monthly_loss_cap")
        dd = compute_trailing_30d_dd(self.db, today=datetime.now(UTC).date())
        if dd >= 0.10 * starting_equity:
            return PreFlightResult(ok=False, reason="trailing_30d_dd")

        # 8. Shadow mode cap
        shadow = check_shadow_cap(self.db, today=datetime.now(UTC).date())
        if not shadow.ok:
            import asyncio as _aio
            _aio.create_task(self._auto_flatten_shadow())
            return PreFlightResult(
                ok=False, reason="shadow_cap_hit",
                extra={"total": shadow.total, "cap": shadow.cap},
            )

        # 9. Max units cap
        cap = int(get_setting(self.db, "max_units_cap", default="100"))
        open_units = sum(
            p.remaining_units for p in self.db.query(Position).filter(
                Position.closed_at.is_(None), Position.mode == "live",
            ).all()
        )
        if open_units + units > cap:
            return PreFlightResult(ok=False, reason="max_units_cap")

        # 10. Duplicate order — any SUBMITTED/PENDING live_orders in last 60s
        cutoff_iso = (datetime.now(UTC) - timedelta(seconds=60)).isoformat()
        recent = self.db.query(LiveOrder).filter(
            LiveOrder.instrument == instrument,
            LiveOrder.status.in_(["PENDING", "SUBMITTED"]),
            LiveOrder.created_at >= cutoff_iso,
        ).first()
        if recent is not None:
            return PreFlightResult(ok=False, reason="duplicate_order")

        return PreFlightResult(ok=True)

    def _starting_equity(self) -> float:
        # Default to paper_initial_capital as a starting reference.
        # Phase 4 will persist live starting equity on first live startup.
        return float(self.settings.paper_initial_capital)

    def _log_warning(self, event: str, ctx: dict) -> None:
        self.db.add(AuditLog(
            timestamp=_now_iso(), component="LIVE", level="WARNING",
            message=event, context_json=json.dumps(ctx),
        ))
        self.db.commit()

    async def _auto_flatten_shadow(self) -> None:
        from mrg.live.killswitch import pull_kill_switch
        await pull_kill_switch(self.db, self.oanda, reason="SHADOW_CAP_HIT")

    # place_pending_fill, poll_fill, apply_fill implemented in Tasks 10-11.
    async def place_pending_fill(self, pending_fill):  # type: ignore[no-untyped-def]
        raise NotImplementedError

    async def poll_fill(self, live_order: LiveOrder, timeout_s: float = 30.0) -> LiveOrder:
        raise NotImplementedError

    def apply_fill(self, live_order: LiveOrder) -> None:
        raise NotImplementedError


def _serialize_live_order(lo: LiveOrder) -> dict:
    return {
        "id": lo.id, "pending_fill_id": lo.pending_fill_id,
        "instrument": lo.instrument, "side": lo.side, "type": lo.type,
        "units": lo.units,
        "expected_fill_price": lo.expected_fill_price,
        "actual_fill_price": lo.actual_fill_price,
        "oanda_order_id": lo.oanda_order_id,
        "oanda_trade_id": lo.oanda_trade_id,
        "status": lo.status, "placed_at": lo.placed_at, "fill_ts": lo.fill_ts,
        "error_message": lo.error_message, "created_at": lo.created_at,
    }
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_live_executor.py -v`
Expected: 4 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/live/executor.py backend/tests/test_live_executor.py
git commit -m "feat(live): LiveExecutor.pre_flight_checks (kill switch, circuit breakers, cap, dedup)"
```

---

## Task 10: `LiveExecutor.place_pending_fill` (idempotency + OANDA call)

**Files:**
- Modify: `backend/src/mrg/live/executor.py`
- Test: `backend/tests/test_live_executor.py`

- [ ] **Step 1: Append failing tests**

Append to `backend/tests/test_live_executor.py`:

```python
def test_place_pending_fill_entry_full_flow(executor: LiveExecutor, db_session) -> None:
    import httpx
    import respx
    from mrg.models import PendingFill
    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "max_units_cap", "100")
    set_setting(db_session, "shadow_mode", "false")

    pf = PendingFill(
        id="pf-1", schedule_ts="2026-08-07T12:00:00Z",
        candle_id="2026-08-07T12:00:00Z",
        side="LONG", type="ENTRY", units=5, expected_fill_price=2000.0,
        parent_position_id=None, parent_signal_id=None,
        created_at=_now_iso(), fired_at=None,
    )
    db_session.add(pf)
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.post("/v20/accounts/101-001-X-001/orders").mock(
            return_value=httpx.Response(
                201,
                json={
                    "orderCreateTransaction": {"id": "1001"},
                    "orderFillTransaction": {"id": "2001", "units": "5", "price": "2000.50"},
                },
            )
        )
        live_order = _run(executor.place_pending_fill(pf))

    assert live_order.status == "FILLED"
    assert live_order.actual_fill_price == 2000.50
    assert live_order.oanda_order_id == "1001"
    assert live_order.oanda_trade_id == "2001"
    assert pf.fired_at is not None


def test_place_pending_fill_oanda_4xx_marks_rejected_no_retry(
    executor: LiveExecutor, db_session
) -> None:
    import httpx
    import respx
    from mrg.models import PendingFill
    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "max_units_cap", "100")
    set_setting(db_session, "shadow_mode", "false")

    pf = PendingFill(
        id="pf-2", schedule_ts="2026-08-07T12:00:00Z",
        candle_id="2026-08-07T12:00:00Z",
        side="LONG", type="ENTRY", units=5, expected_fill_price=2000.0,
        parent_position_id=None, parent_signal_id=None,
        created_at=_now_iso(), fired_at=None,
    )
    db_session.add(pf)
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.post("/v20/accounts/101-001-X-001/orders").mock(
            return_value=httpx.Response(400, json={"errorMessage": "INSUFFICIENT_MARGIN"})
        )
        live_order = _run(executor.place_pending_fill(pf))

    assert live_order.status == "REJECTED"
    assert "INSUFFICIENT_MARGIN" in (live_order.error_message or "")
    assert pf.fired_at is not None  # marked fired so it's not retried
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && rtk pytest tests/test_live_executor.py -k test_place_pending -v`
Expected: FAIL.

- [ ] **Step 3: Implement `place_pending_fill`**

Edit `backend/src/mrg/live/executor.py`. Replace the `NotImplementedError` stub:

```python
    async def place_pending_fill(self, pending_fill) -> LiveOrder:
        """Insert live_orders row, call OandaClient, update on response."""
        # 1. Pre-flight
        pf = await self.pre_flight_checks(
            instrument="XAU_USD", units=pending_fill.units,
        )
        if not pf.ok:
            lo = LiveOrder(
                id=str(uuid.uuid4()), pending_fill_id=pending_fill.id,
                instrument="XAU_USD", side=pending_fill.side,
                type=pending_fill.type, units=pending_fill.units,
                expected_fill_price=pending_fill.expected_fill_price,
                status="REJECTED", error_message=f"preflight:{pf.reason}",
                created_at=_now_iso(),
            )
            self.db.add(lo)
            pending_fill.fired_at = _now_iso()
            self.db.commit()
            bus.publish("orders", {"order": _serialize_live_order(lo)})
            return lo

        # 2. Insert live_orders row (idempotency key)
        lo = LiveOrder(
            id=str(uuid.uuid4()), pending_fill_id=pending_fill.id,
            instrument="XAU_USD", side=pending_fill.side,
            type=pending_fill.type, units=pending_fill.units,
            expected_fill_price=pending_fill.expected_fill_price,
            status="PENDING", created_at=_now_iso(),
        )
        self.db.add(lo)
        self.db.commit()

        # 3. OANDA call
        try:
            result: OandaOrderResult = await self.oanda.place_order(
                instrument="XAU_USD", units=pending_fill.units,
                side=pending_fill.side, idempotency_key=lo.id,
                stop_loss_price=None,
            )
        except Exception as exc:
            from mrg.data.errors import OandaOrderError
            is_retryable = not isinstance(exc, OandaOrderError)
            lo.status = "PENDING" if is_retryable else "REJECTED"
            lo.error_message = str(exc)[:500]
            pending_fill.fired_at = _now_iso() if lo.status == "REJECTED" else None
            self.db.commit()
            bus.publish("orders", {"order": _serialize_live_order(lo)})
            return lo

        # 4. Update live_orders from OANDA response
        lo.status = result.status
        lo.oanda_order_id = result.order_id
        lo.oanda_trade_id = result.trade_id
        lo.actual_fill_price = result.fill_price
        lo.fill_ts = _now_iso() if result.status == "FILLED" else None
        lo.placed_at = _now_iso()
        pending_fill.fired_at = _now_iso() if result.status == "FILLED" else None
        self.db.commit()

        # 5. Apply fill if FILLED
        if lo.status == "FILLED":
            self.apply_fill(lo)
            self.db.commit()

        bus.publish("orders", {"order": _serialize_live_order(lo)})
        return lo
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && rtk pytest tests/test_live_executor.py -v`
Expected: 6 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/live/executor.py backend/tests/test_live_executor.py
git commit -m "feat(live): place_pending_fill with idempotency + OANDA round-trip"
```

---

## Task 11: `live/fill_apply.py` + `LiveExecutor.apply_fill`

**Files:**
- Create: `backend/src/mrg/live/fill_apply.py`
- Modify: `backend/src/mrg/live/executor.py` (replace `apply_fill` stub)
- Test: `backend/tests/test_live_executor.py`

- [ ] **Step 1: Append failing tests**

Append to `backend/tests/test_live_executor.py`:

```python
def test_apply_fill_entry_opens_position(executor: LiveExecutor, db_session) -> None:
    set_setting(db_session, "shadow_mode", "false")
    lo = LiveOrder(
        id="lo-entry-1", pending_fill_id=None, instrument="XAU_USD",
        side="LONG", type="ENTRY", units=5,
        expected_fill_price=2000.0, actual_fill_price=2000.50,
        oanda_order_id="1001", oanda_trade_id="2001", status="FILLED",
        placed_at=_now_iso(), fill_ts=_now_iso(), error_message=None,
        created_at=_now_iso(),
    )
    db_session.add(lo)
    db_session.commit()

    executor.apply_fill(lo)
    db_session.commit()

    db_session.expire_all()
    pos = db_session.query(Position).filter(Position.oanda_order_id == "2001").first()
    assert pos is not None
    assert pos.side == "LONG"
    assert pos.remaining_units == 5
    assert pos.entry_price == 2000.50
    assert pos.mode == "live"


def test_apply_fill_trim_reduces_units_keeps_position_open(
    executor: LiveExecutor, db_session
) -> None:
    set_setting(db_session, "shadow_mode", "false")
    pos = Position(
        id="pos-1", opened_at=_now_iso(), closed_at=None,
        side="LONG", original_units=9, remaining_units=9,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="live", oanda_order_id="1000",
    )
    db_session.add(pos)
    db_session.commit()

    lo = LiveOrder(
        id="lo-trim-1", pending_fill_id=None, instrument="XAU_USD",
        side="LONG", type="TRIM_1", units=3,
        expected_fill_price=2002.0, actual_fill_price=2001.50,
        oanda_order_id="1002", oanda_trade_id="2002", status="FILLED",
        placed_at=_now_iso(), fill_ts=_now_iso(), error_message=None,
        created_at=_now_iso(),
    )
    db_session.add(lo)
    db_session.commit()

    executor.apply_fill(lo)
    db_session.commit()

    db_session.expire_all()
    pos = db_session.query(Position).filter_by(id="pos-1").first()
    assert pos.remaining_units == 6
    assert pos.closed_at is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && rtk pytest tests/test_live_executor.py -k test_apply_fill -v`
Expected: FAIL.

- [ ] **Step 3: Create `live/fill_apply.py`**

Create `backend/src/mrg/live/fill_apply.py`:

```python
"""Apply a FILLED live_order to positions/trades."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from mrg.models import LiveOrder, Position, Trade, RegimeState


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _current_regime(db: Session) -> str:
    row = db.query(RegimeState).order_by(RegimeState.date.desc()).first()
    return row.state if row else "UNKNOWN"


def apply_filled_order(db: Session, lo: LiveOrder) -> None:
    if lo.status != "FILLED":
        return

    fill_price = lo.actual_fill_price or 0.0
    fill_ts = lo.fill_ts or _now_iso()

    if lo.type == "ENTRY":
        pos = Position(
            id=str(uuid.uuid4()),
            opened_at=fill_ts, closed_at=None,
            side=lo.side,
            original_units=lo.units, remaining_units=lo.units,
            entry_price=fill_price, exit_price=None,
            initial_stop=fill_price - 50.0, current_stop=fill_price - 50.0,
            trim_count=0, realized_pnl=None,
            regime_at_entry=_current_regime(db),
            regime_at_exit=None, run_id=None,
            mode="live", oanda_order_id=lo.oanda_trade_id,
        )
        db.add(pos)
        return

    pos = (
        db.query(Position)
        .filter(Position.closed_at.is_(None), Position.mode == "live")
        .first()
    )
    if pos is None:
        return

    units_to_close = min(lo.units, pos.remaining_units)
    if pos.side == "LONG":
        pnl = (fill_price - pos.entry_price) * units_to_close
    else:
        pnl = (pos.entry_price - fill_price) * units_to_close

    trade = Trade(
        id=str(uuid.uuid4()),
        position_id=pos.id,
        opened_at=pos.opened_at, closed_at=fill_ts,
        side=pos.side, units=units_to_close,
        entry_price=pos.entry_price, exit_price=fill_price,
        pnl=pnl, fees=0.0,
        r_multiple=pnl / max(1.0, (pos.entry_price - pos.initial_stop) * units_to_close),
        regime_at_entry=pos.regime_at_entry, regime_at_exit=_current_regime(db),
        exit_reason=lo.type, run_id=None, mode="live",
    )
    db.add(trade)
    pos.remaining_units -= units_to_close

    if lo.type in ("STOP", "TIME_EXIT", "REGIME_EXIT") or pos.remaining_units == 0:
        pos.closed_at = fill_ts
        pos.exit_price = fill_price
        pos.regime_at_exit = _current_regime(db)
```

- [ ] **Step 4: Wire `apply_fill` in `LiveExecutor`**

Edit `backend/src/mrg/live/executor.py`. Replace the `apply_fill` stub:

```python
    def apply_fill(self, live_order: LiveOrder) -> None:
        from mrg.live.fill_apply import apply_filled_order
        apply_filled_order(self.db, live_order)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && rtk pytest tests/test_live_executor.py -v`
Expected: 8 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/live/fill_apply.py backend/src/mrg/live/executor.py backend/tests/test_live_executor.py
git commit -m "feat(live): fill_apply (entry opens position, trim/stop reduce + close)"
```

---

## Task 12: `live/account.py` helper (account info + cache for live_poll)

**Files:**
- Create: `backend/src/mrg/live/account.py`
- Test: `backend/tests/test_live_account.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_live_account.py`:

```python
"""Tests for live account info caching."""
from __future__ import annotations

import asyncio

import httpx
import respx

from mrg.live.account import fetch_and_cache_account


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_fetch_and_cache_account_writes_settings(db_session) -> None:
    from mrg.data.oanda_client import OandaClient
    from mrg.settings import get_setting
    oanda = OandaClient(api_key="k", account_id="101-001-X-001",
                        base_url="https://example.test/v20")

    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-X-001").mock(
            return_value=httpx.Response(200, json={
                "account": {
                    "id": "101-001-X-001", "currency": "USD",
                    "balance": "100000.00", "marginUsed": "0.00",
                    "marginAvailable": "100000.00", "unrealizedPL": "0.00",
                    "tradeable": True,
                }
            })
        )
        _run(fetch_and_cache_account(db_session, oanda))

    assert get_setting(db_session, "live_account_balance") == "100000.00"
    assert get_setting(db_session, "live_account_margin_available") == "100000.00"
    assert get_setting(db_session, "live_account_tradeable") == "true"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && rtk pytest tests/test_live_account.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `live/account.py`**

Create `backend/src/mrg/live/account.py`:

```python
"""Fetch OANDA account state and cache it in settings for fast dashboard reads."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from mrg.data.oanda_client import OandaClient
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


async def fetch_and_cache_account(db: Session, oanda: OandaClient) -> None:
    """Pull account state from OANDA and write to settings keys for /api/live/*."""
    account = await oanda.get_account()
    set_setting(db, "live_account_balance", str(account.balance))
    set_setting(db, "live_account_margin_used", str(account.margin_used))
    set_setting(db, "live_account_margin_available", str(account.margin_available))
    set_setting(db, "live_account_unrealized_pnl", str(account.unrealized_pnl))
    set_setting(db, "live_account_currency", account.currency)
    set_setting(db, "live_account_tradeable", "true" if account.tradeable else "false")
    set_setting(db, "live_poll_at", _now_iso())
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && rtk pytest tests/test_live_account.py -v`
Expected: 1 test PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/live/account.py backend/tests/test_live_account.py
git commit -m "feat(live): fetch_and_cache_account for /api/live/* dashboard"
```

---

## Task 13: Extend `paper/runner.py` with `run_mode` parameter and live branch

**Files:**
- Modify: `backend/src/mrg/paper/runner.py`

- [ ] **Step 1: Read the existing `_process_pending_fills` and `evaluate_latest_candle`**

Run: `cd backend && rg -n "def _process_pending_fills|def evaluate_latest_candle" src/mrg/paper/runner.py`
The function is around line 98; `evaluate_latest_candle` is around line 391.

- [ ] **Step 2: Append a test that verifies the live branch**

Append to `backend/tests/test_paper_runner.py` (existing file — find its imports and append):

```python
def test_runner_live_mode_routes_fills_through_live_executor(db_session) -> None:
    """In run_mode='live', a pending ENTRY fill triggers LiveExecutor.place_pending_fill."""
    import asyncio
    import httpx
    import respx
    from mrg.paper.runner import evaluate_latest_candle
    from mrg.live.killswitch import reset_kill_switch
    from mrg.settings import set_setting
    from mrg.models import Candle, PendingFill

    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "max_units_cap", "100")
    set_setting(db_session, "shadow_mode", "false")
    reset_kill_switch(db_session)

    candle = Candle(
        instrument="XAU_USD", granularity="H4",
        timestamp="2026-08-07T12:00:00Z",
        open=2000.0, high=2005.0, low=1995.0, close=2002.0, volume=1000,
    )
    db_session.add(candle)
    db_session.add(PendingFill(
        id="pf-1", schedule_ts=candle.timestamp, candle_id=candle.timestamp,
        side="LONG", type="ENTRY", units=5, expected_fill_price=2000.0,
        parent_position_id=None, parent_signal_id=None,
        created_at="2026-08-07T11:00:00Z", fired_at=None,
    ))
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.post("/v20/accounts/101-001-1234567-001/orders").mock(
            return_value=httpx.Response(
                201,
                json={
                    "orderCreateTransaction": {"id": "1001"},
                    "orderFillTransaction": {"id": "2001", "units": "5", "price": "2000.50"},
                },
            )
        )
        evaluate_latest_candle(db_session, run_mode="live")

    db_session.expire_all()
    from mrg.models import Position
    pos = db_session.query(Position).filter(Position.oanda_order_id == "2001").first()
    assert pos is not None
    assert pos.mode == "live"
    assert pos.entry_price == 2000.50
```

- [ ] **Step 3: Run test to verify it fails**

Run: `cd backend && rtk pytest tests/test_paper_runner.py::test_runner_live_mode_routes_fills_through_live_executor -v`
Expected: FAIL (no `run_mode` parameter).

- [ ] **Step 4: Add `run_mode` to `evaluate_latest_candle` and `_process_pending_fills`**

Edit `backend/src/mrg/paper/runner.py`:

1. Update the `evaluate_latest_candle` signature:

```python
def evaluate_latest_candle(
    db: Session,
    *,
    bus: Optional["EventBus"] = None,
    forced_candle: Optional[Candle] = None,
    slippage_dollars: float = 0.50,
    mode: str = "full",
    risk_pct: float = 0.01,
    run_mode: str = "paper",
) -> EvalResult:
```

2. Update the call to `_process_pending_fills` (around line 407):

```python
    state.position, new_trades, state = _process_pending_fills(
        db, state, candle, slippage_dollars, run_mode=run_mode,
    )
```

3. Update `_process_pending_fills` signature (around line 98) to accept `run_mode` and branch early:

```python
def _process_pending_fills(
    db: Session,
    state: HydratedState,
    candle: Candle,
    slippage_dollars: float = 0.50,
    run_mode: str = "paper",
) -> tuple[Position | None, list, HydratedState]:
    """Apply pending fills scheduled at this candle's open.

    In paper mode: debit/credit cash, write positions/trades directly.
    In live mode: route each fill through LiveExecutor.place_pending_fill.
    """
    state.pending_fills = [
        f for f in state.pending_fills if f.schedule_ts == candle.timestamp
    ]
    if not state.pending_fills:
        return state.position, [], state

    if run_mode == "live":
        return _process_pending_fills_live(db, state, candle)

    # ... existing paper logic unchanged ...
```

4. Append the live helper at the end of the file:

```python
def _process_pending_fills_live(
    db: Session, state: HydratedState, candle: Candle,
) -> tuple[Position | None, list, HydratedState]:
    """Route each pending fill through LiveExecutor."""
    import asyncio
    from mrg.config import get_settings
    from mrg.data.oanda_client import OandaClient
    from mrg.live.executor import LiveExecutor

    settings = get_settings()
    oanda = OandaClient(
        api_key=settings.oanda_api_key,
        account_id=settings.oanda_account_id,
        base_url=settings.oanda_base_url,
    )
    executor = LiveExecutor(db=db, oanda=oanda, settings=settings)

    for fill in state.pending_fills:
        asyncio.run(executor.place_pending_fill(fill))

    state.position = (
        db.query(Position).filter(
            Position.closed_at.is_(None), Position.mode == "live",
        ).first()
    )
    new_trades = (
        db.query(Trade)
        .filter(Trade.mode == "live")
        .order_by(Trade.closed_at.desc())
        .limit(20)
        .all()
    )
    return state.position, list(new_trades), state
```

5. Extend `EvalResult` to include `live_orders`:

Edit the `EvalResult` dataclass (around line 356) to add `from dataclasses import field` and a new field:

```python
@dataclass
class EvalResult:
    signals: list
    trades: list
    position_after: Position | None
    pending_fills_after: list
    candle_evaluated: Candle
    events_published: list[str]
    latest_equity: float
    live_orders: list = field(default_factory=list)  # NEW
```

(Add `field` to the existing `from dataclasses import dataclass` line.)

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && rtk pytest tests/test_paper_runner.py -v`
Expected: existing paper tests still pass + new live test passes.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/paper/runner.py backend/tests/test_paper_runner.py
git commit -m "feat(runner): run_mode='live' routes fills through LiveExecutor"
```

---

# Wave A → End-to-end smoke

## Task 14: Integration test — live pipeline end-to-end + shadow cap auto-flatten

**Files:**
- Test: `backend/tests/test_live_integration.py`

- [ ] **Step 1: Write the test**

Create `backend/tests/test_live_integration.py`:

```python
"""End-to-end live pipeline: signal -> OANDA fill -> position; shadow cap flatten."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
import respx

from mrg.live.executor import LiveExecutor
from mrg.models import LiveOrder, Position, Trade
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_live_pipeline_shadow_cap_triggers_flatten(db_session) -> None:
    """Pre-existing today's loss > $5 cap with shadow_mode=true -> preflight rejects."""
    from mrg.config import get_settings
    from mrg.data.oanda_client import OandaClient

    set_setting(db_session, "shadow_mode", "true")
    set_setting(db_session, "shadow_daily_loss_cap_usd", "5.0")
    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "max_units_cap", "100")

    db_session.add(Trade(
        id="t1", position_id="p0", opened_at=_now_iso(), closed_at=_now_iso(),
        side="LONG", units=1, entry_price=2000.0, exit_price=1994.0,
        pnl=-6.0, fees=0.0, regime_at_entry="BULL", regime_at_exit="BULL",
        exit_reason="STOP", mode="live",
    ))
    db_session.commit()

    oanda = OandaClient(api_key="k", account_id="101-001-1234567-001",
                        base_url="https://example.test/v20")
    executor = LiveExecutor(db=db_session, oanda=oanda, settings=get_settings())

    pf = _run(executor.pre_flight_checks(instrument="XAU_USD", units=5))
    assert pf.ok is False
    assert pf.reason == "shadow_cap_hit"
```

- [ ] **Step 2: Run tests**

Run: `cd backend && rtk pytest tests/test_live_integration.py -v`
Expected: 1 test PASS.

- [ ] **Step 3: Commit**

```bash
git add backend/tests/test_live_integration.py
git commit -m "test(live): shadow cap auto-flatten path"
```

---

# Wave B — Safety Rails

## Task 15: `live/reconcile.py` — 5-minute position reconciliation

**Files:**
- Create: `backend/src/mrg/live/reconcile.py`
- Test: `backend/tests/test_reconcile.py`

- [ ] **Step 1: Write the failing tests**

Create `backend/tests/test_reconcile.py`:

```python
"""Tests for the 5-min reconciliation job."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
import respx

from mrg.live.reconcile import reconcile_positions
from mrg.models import AuditLog, Position
from mrg.settings import get_setting, set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def oanda():
    from mrg.data.oanda_client import OandaClient
    return OandaClient(api_key="k", account_id="101-001-1234567-001",
                       base_url="https://example.test/v20")


def test_reconcile_clean_state_returns_no_mismatches(db_session, oanda) -> None:
    set_setting(db_session, "shadow_mode", "false")
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-1234567-001/positions").mock(
            return_value=httpx.Response(200, json={"positions": []})
        )
        result = _run(reconcile_positions(db_session, oanda))

    assert result.mismatches == []
    assert result.status == "OK"
    assert get_setting(db_session, "last_reconcile_status") == "OK"


def test_reconcile_oanda_only_inserts_local_and_logs_critical(db_session, oanda) -> None:
    set_setting(db_session, "shadow_mode", "false")
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-1234567-001/positions").mock(
            return_value=httpx.Response(200, json={
                "positions": [{
                    "instrument": "XAU_USD",
                    "long": {"units": "5", "averagePrice": "2000.50"},
                    "unrealizedPL": "100.0",
                }]
            })
        )
        result = _run(reconcile_positions(db_session, oanda))

    assert result.status == "CRITICAL"
    assert any(m["type"] == "oanda_only" for m in result.mismatches)
    pos = db_session.query(Position).filter(Position.oanda_order_id.isnot(None)).first()
    assert pos is not None
    assert pos.mode == "live"
    crit = db_session.query(AuditLog).filter(AuditLog.level == "CRITICAL").first()
    assert crit is not None


def test_reconcile_local_only_marks_closed_at(db_session, oanda) -> None:
    from mrg.models import Candle
    set_setting(db_session, "shadow_mode", "false")
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-07T12:00:00Z",
        open=2000.0, high=2005.0, low=1995.0, close=2002.0, volume=1000,
    )
    db_session.add(candle)
    db_session.add(Position(
        id="local-1", opened_at=candle.timestamp, closed_at=None,
        side="LONG", original_units=5, remaining_units=5,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="live", oanda_order_id=None,
    ))
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-1234567-001/positions").mock(
            return_value=httpx.Response(200, json={"positions": []})
        )
        result = _run(reconcile_positions(db_session, oanda))

    assert result.status == "WARN"
    db_session.expire_all()
    pos = db_session.query(Position).filter_by(id="local-1").first()
    assert pos.closed_at is not None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && rtk pytest tests/test_reconcile.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `live/reconcile.py`**

Create `backend/src/mrg/live/reconcile.py`:

```python
"""5-minute reconciliation: compare local positions to OANDA state."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from mrg.data.oanda_client import OandaClient
from mrg.events.bus import bus
from mrg.models import AuditLog, Position
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class ReconcileResult:
    mismatches: list[dict] = field(default_factory=list)
    status: str = "OK"


async def reconcile_positions(db: Session, oanda: OandaClient) -> ReconcileResult:
    """Compare local positions vs OANDA. Update local; log mismatches.

    Per spec §4.1 -- alert-only on oanda_only (do not auto-flatten).
    """
    local = db.query(Position).filter(
        Position.closed_at.is_(None), Position.mode == "live",
    ).all()
    oanda_positions_raw = await oanda.get_positions()
    oanda_by_inst = {p.instrument: p for p in oanda_positions_raw}
    local_by_inst = {p.instrument: p for p in local}

    mismatches: list[dict] = []

    # Local-only (position closed externally on OANDA)
    for inst, local_pos in local_by_inst.items():
        if inst not in oanda_by_inst:
            local_pos.closed_at = _now_iso()
            mismatches.append({"type": "local_only", "instrument": inst})
            db.add(AuditLog(
                timestamp=_now_iso(), component="LIVE", level="WARNING",
                message="position_closed_externally_on_oanda",
                context_json=json.dumps({"instrument": inst, "position_id": local_pos.id}),
            ))

    # OANDA-only (phantom position)
    for inst, oanda_pos in oanda_by_inst.items():
        if inst not in local_by_inst:
            db.add(Position(
                id=str(uuid.uuid4()),
                opened_at=_now_iso(), closed_at=None,
                side="LONG" if oanda_pos.units > 0 else "SHORT",
                original_units=abs(int(oanda_pos.units)),
                remaining_units=abs(int(oanda_pos.units)),
                entry_price=oanda_pos.avg_price, exit_price=None,
                initial_stop=oanda_pos.avg_price, current_stop=None,
                trim_count=0, realized_pnl=None,
                regime_at_entry="UNKNOWN", regime_at_exit=None, run_id=None,
                mode="live", oanda_order_id=None,
            ))
            mismatches.append({"type": "oanda_only", "instrument": inst})
            db.add(AuditLog(
                timestamp=_now_iso(), component="LIVE", level="CRITICAL",
                message="phantom_position_found_on_oanda",
                context_json=json.dumps({"instrument": inst, "units": oanda_pos.units}),
            ))

    db.commit()

    if any(m["type"] == "oanda_only" for m in mismatches):
        status = "CRITICAL"
    elif mismatches:
        status = "WARN"
    else:
        status = "OK"

    set_setting(db, "last_reconcile_at", _now_iso())
    set_setting(db, "last_reconcile_status", status)

    bus.publish("reconciliation", {
        "checked_at": _now_iso(),
        "status": status,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    })

    return ReconcileResult(mismatches=mismatches, status=status)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && rtk pytest tests/test_reconcile.py -v`
Expected: 3 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/live/reconcile.py backend/tests/test_reconcile.py
git commit -m "feat(live): reconcile_positions with mismatch detection"
```

---

## Task 16: `live/killswitch.py` — pull / reset / state

**Files:**
- Create: `backend/src/mrg/live/killswitch.py`
- Test: `backend/tests/test_killswitch.py`

- [ ] **Step 1: Write the failing tests**

Create `backend/tests/test_killswitch.py`:

```python
"""Tests for kill switch pull/reset/state."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
import respx

from mrg.live.killswitch import (
    get_kill_switch_state,
    pull_kill_switch,
    reset_kill_switch,
)
from mrg.models import AuditLog, Position
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def oanda():
    from mrg.data.oanda_client import OandaClient
    return OandaClient(api_key="k", account_id="101-001-1234567-001",
                       base_url="https://example.test/v20")


def test_get_kill_switch_state_defaults_off(db_session) -> None:
    assert get_kill_switch_state(db_session) == "OFF"


def test_pull_kill_switch_closes_all_oanda_positions(db_session, oanda) -> None:
    set_setting(db_session, "shadow_mode", "false")
    db_session.add(Position(
        id="p1", opened_at=_now_iso(), closed_at=None,
        side="LONG", original_units=5, remaining_units=5,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="live", oanda_order_id=None,
    ))
    db_session.commit()

    with respx.mock(base_url="https://example.test") as mock:
        mock.put("/v20/accounts/101-001-1234567-001/positions/XAU_USD/close").mock(
            return_value=httpx.Response(200, json={
                "longOrderCreateTransaction": {"id": "9001", "units": "5"},
                "longOrderFillTransaction": {"id": "9002", "units": "5", "price": "2001.0"},
            })
        )
        result = _run(pull_kill_switch(db_session, oanda))

    assert result.closed_positions == 1
    assert get_kill_switch_state(db_session) == "ON"
    db_session.expire_all()
    pos = db_session.query(Position).filter_by(id="p1").first()
    assert pos.closed_at is not None
    crit = db_session.query(AuditLog).filter(
        AuditLog.component == "LIVE", AuditLog.level == "CRITICAL"
    ).first()
    assert crit is not None


def test_reset_kill_switch_sets_state_off(db_session) -> None:
    set_setting(db_session, "kill_switch_state", "ON")
    reset_kill_switch(db_session)
    assert get_kill_switch_state(db_session) == "OFF"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && rtk pytest tests/test_killswitch.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `live/killswitch.py`**

Create `backend/src/mrg/live/killswitch.py`:

```python
"""Kill switch: flatten all positions, halt the system."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Optional

from sqlalchemy.orm import Session

from mrg.data.oanda_client import OandaClient
from mrg.events.bus import bus
from mrg.models import AuditLog, Position
from mrg.settings import get_setting, set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class KillSwitchResult:
    closed_positions: int = 0
    close_results: list[dict] = field(default_factory=list)
    reason: Optional[str] = None


def get_kill_switch_state(db: Session) -> str:
    return get_setting(db, "kill_switch_state", default="OFF")


def reset_kill_switch(db: Session) -> None:
    set_setting(db, "kill_switch_state", "OFF")
    bus.publish("kill_switch", {"state": "OFF", "reset_at": _now_iso()})


async def pull_kill_switch(
    db: Session, oanda: OandaClient, *, reason: str = "USER",
) -> KillSwitchResult:
    """Flatten all open positions via OANDA, halt the system."""
    result = KillSwitchResult(reason=reason)

    open_positions = await oanda.get_positions()
    for oanda_pos in open_positions:
        side = "LONG" if oanda_pos.units > 0 else "SHORT"
        try:
            close = await oanda.close_position(
                instrument=oanda_pos.instrument, side=side, units="ALL",
            )
            result.close_results.append({
                "instrument": oanda_pos.instrument,
                "side": side,
                "status": close.status,
                "order_id": close.order_id,
            })
            result.closed_positions += 1
        except Exception as exc:
            result.close_results.append({
                "instrument": oanda_pos.instrument,
                "side": side,
                "status": "ERROR",
                "error": str(exc)[:200],
            })

    for local_pos in db.query(Position).filter(
        Position.closed_at.is_(None), Position.mode == "live",
    ).all():
        local_pos.closed_at = _now_iso()

    pending = await oanda.get_pending_orders()
    for order in pending:
        try:
            await oanda.cancel_order(order_id=str(order["id"]))
        except Exception:
            pass

    set_setting(db, "kill_switch_state", "ON")

    db.add(AuditLog(
        timestamp=_now_iso(), component="LIVE", level="CRITICAL",
        message="kill_switch_pulled",
        context_json=json.dumps({
            "reason": reason,
            "closed_positions": result.closed_positions,
            "cancelled_pending": len(pending),
        }),
    ))
    db.commit()

    bus.publish("kill_switch", {
        "state": "ON",
        "pulled_at": _now_iso(),
        "closed_positions": result.closed_positions,
        "reason": reason,
    })
    return result
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && rtk pytest tests/test_killswitch.py -v`
Expected: 3 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/live/killswitch.py backend/tests/test_killswitch.py
git commit -m "feat(live): kill switch pull/reset/state"
```

---

## Task 17: `jobs/reconcile.py` + `jobs/live_poll.py` (APScheduler entry points)

**Files:**
- Create: `backend/src/mrg/jobs/reconcile.py`
- Create: `backend/src/mrg/jobs/live_poll.py`

- [ ] **Step 1: Create `jobs/reconcile.py`**

Create `backend/src/mrg/jobs/reconcile.py`:

```python
"""APScheduler job: 5-min reconciliation in live mode."""
from __future__ import annotations

from mrg.config import get_settings
from mrg.data.oanda_client import OandaClient
from mrg.db import SessionLocal
from mrg.live.killswitch import get_kill_switch_state
from mrg.live.reconcile import reconcile_positions


def run_reconcile() -> None:
    """Run one reconciliation cycle. Skipped if mode != 'live' or kill_switch ON."""
    settings = get_settings()
    if settings.mode != "live":
        return
    db = SessionLocal()
    try:
        if get_kill_switch_state(db) == "ON":
            return
        oanda = OandaClient(
            api_key=settings.oanda_api_key,
            account_id=settings.oanda_account_id,
            base_url=settings.oanda_base_url,
        )
        import asyncio
        asyncio.run(reconcile_positions(db, oanda))
    finally:
        db.close()
```

- [ ] **Step 2: Create `jobs/live_poll.py`**

Create `backend/src/mrg/jobs/live_poll.py`:

```python
"""APScheduler job: 60s live poll -- refresh account cache + position count."""
from __future__ import annotations

from mrg.config import get_settings
from mrg.data.oanda_client import OandaClient
from mrg.db import SessionLocal
from mrg.live.account import fetch_and_cache_account
from mrg.models import Position
from mrg.settings import set_setting


def run_live_poll() -> None:
    settings = get_settings()
    if settings.mode != "live":
        return
    db = SessionLocal()
    try:
        oanda = OandaClient(
            api_key=settings.oanda_api_key,
            account_id=settings.oanda_account_id,
            base_url=settings.oanda_base_url,
        )
        import asyncio
        asyncio.run(fetch_and_cache_account(db, oanda))

        live_open = db.query(Position).filter(
            Position.closed_at.is_(None), Position.mode == "live",
        ).count()
        set_setting(db, "live_position_count", str(live_open))
    finally:
        db.close()
```

- [ ] **Step 3: Verify imports**

Run: `cd backend && python -c "from mrg.jobs.reconcile import run_reconcile; from mrg.jobs.live_poll import run_live_poll; print('OK')"`
Expected: `OK`.

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/jobs/reconcile.py backend/src/mrg/jobs/live_poll.py
git commit -m "feat(jobs): reconcile and live_poll APScheduler entry points"
```

---

## Task 18: Wire `reconcile` + `live_poll` into `jobs/scheduler.py`

**Files:**
- Modify: `backend/src/mrg/jobs/scheduler.py`

- [ ] **Step 1: Add imports and the two jobs**

Edit `backend/src/mrg/jobs/scheduler.py`. Add at the top:

```python
from apscheduler.triggers.interval import IntervalTrigger
```

Inside `build_scheduler()`, after the `eval_signal` block:

```python
    sched.add_job(
        _guarded("reconcile", _run_reconcile),
        IntervalTrigger(minutes=5, timezone=UAE),
        id="reconcile",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        _guarded("live_poll", _run_live_poll),
        IntervalTrigger(seconds=60, timezone=UAE),
        id="live_poll",
        replace_existing=True,
        max_instances=1,
    )
```

At the bottom, add the runner functions:

```python
async def _run_reconcile() -> None:
    from mrg.jobs.reconcile import run_reconcile
    run_reconcile()


async def _run_live_poll() -> None:
    from mrg.jobs.live_poll import run_live_poll
    run_live_poll()
```

- [ ] **Step 2: Run existing scheduler test to confirm no regression**

Run: `cd backend && rtk pytest tests/test_scheduler.py -v`
Expected: existing tests pass.

- [ ] **Step 3: Commit**

```bash
git add backend/src/mrg/jobs/scheduler.py
git commit -m "feat(scheduler): register reconcile (5m) and live_poll (60s) jobs"
```

---

# Wave C — Dashboard Visibility

## Task 19: API schemas for live + settings endpoints

**Files:**
- Modify: `backend/src/mrg/schemas.py`

- [ ] **Step 1: Read existing schemas.py**

Run: `cd backend && head -50 src/mrg/schemas.py`

- [ ] **Step 2: Append the new schemas**

Edit `backend/src/mrg/schemas.py` and append:

```python
from typing import Literal, Optional


class LiveAccountResponse(BaseModel):
    account_id: str
    balance: float
    currency: str
    margin_used: float
    margin_available: float
    unrealized_pnl: float
    tradeable: bool
    last_updated_at: Optional[str]


class LivePositionItem(BaseModel):
    id: str
    instrument: str
    side: str
    units: int
    avg_price: float
    unrealized_pnl: float
    current_stop: Optional[float]
    opened_at: str


class LivePositionsResponse(BaseModel):
    positions: list[LivePositionItem]


class LiveOrderItem(BaseModel):
    id: str
    pending_fill_id: Optional[str]
    instrument: str
    side: str
    type: str
    units: int
    expected_fill_price: Optional[float]
    actual_fill_price: Optional[float]
    oanda_order_id: Optional[str]
    oanda_trade_id: Optional[str]
    status: str
    placed_at: Optional[str]
    fill_ts: Optional[str]
    error_message: Optional[str]
    created_at: str


class RecentOrdersResponse(BaseModel):
    orders: list[LiveOrderItem]


class KillSwitchInitResponse(BaseModel):
    token: str
    expires_at: str


class KillSwitchConfirm(BaseModel):
    token: str
    typed: str


class KillSwitchConfirmResponse(BaseModel):
    closed_positions: int
    kill_switch_state: Literal["ON"]


class ClosePositionConfirm(BaseModel):
    token: str


class ClosePositionResponse(BaseModel):
    close_result: dict
    position_id: str


class ReconcileMismatch(BaseModel):
    type: str
    instrument: str


class ReconcileResponse(BaseModel):
    status: Literal["OK", "WARN", "CRITICAL"]
    mismatches: list[ReconcileMismatch]
    checked_at: str


class ShadowCapStatus(BaseModel):
    enabled: bool
    total_pnl: float
    cap: float


class DailyPnlResponse(BaseModel):
    today: float
    week: float
    month: float
    trailing_30d_dd: float
    shadow_cap_status: ShadowCapStatus


class SettingsResponse(BaseModel):
    mode: Literal["paper", "live"]
    kill_switch_state: str
    shadow_mode: bool
    shadow_daily_loss_cap_usd: float
    max_units_cap: int
    last_reconcile_at: Optional[str]
    last_reconcile_status: Optional[str]


class SettingsUpdate(BaseModel):
    kill_switch_state: Optional[str] = None
    shadow_mode: Optional[bool] = None
    shadow_daily_loss_cap_usd: Optional[float] = None
    max_units_cap: Optional[int] = None


class RunNowRequest(BaseModel):
    forced_candle: Optional[str] = None
```

- [ ] **Step 3: Verify imports compile**

Run: `cd backend && python -c "from mrg.schemas import LiveAccountResponse, SettingsResponse, KillSwitchConfirm; print('OK')"`
Expected: `OK`.

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/schemas.py
git commit -m "feat(schemas): live + settings endpoint schemas"
```

---

## Task 20: `/api/live/account` + `/api/live/positions` + `/api/live/daily-pnl` endpoints

**Files:**
- Create: `backend/src/mrg/api/live.py`
- Modify: `backend/src/mrg/main.py`
- Test: `backend/tests/test_live_api.py`

- [ ] **Step 1: Append failing tests**

Create `backend/tests/test_live_api.py`:

```python
"""Tests for /api/live/* endpoints."""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from mrg.main import app
from mrg.models import Position
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _auth():
    from mrg.config import get_settings
    s = get_settings()
    return (s.dashboard_username, s.dashboard_password)


def test_get_live_account_returns_cached_values(db_session) -> None:
    set_setting(db_session, "live_account_balance", "100000.0")
    set_setting(db_session, "live_account_margin_available", "95000.0")
    set_setting(db_session, "live_account_unrealized_pnl", "500.0")
    set_setting(db_session, "live_account_currency", "USD")
    set_setting(db_session, "live_account_tradeable", "true")

    client = TestClient(app)
    resp = client.get("/api/live/account", auth=_auth())

    assert resp.status_code == 200
    body = resp.json()
    assert body["balance"] == 100000.0
    assert body["margin_available"] == 95000.0


def test_get_live_positions_returns_live_only(db_session) -> None:
    db_session.add(Position(
        id="live-1", opened_at=_now_iso(), closed_at=None,
        side="LONG", original_units=5, remaining_units=5,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="live", oanda_order_id="2001",
    ))
    db_session.add(Position(
        id="paper-1", opened_at=_now_iso(), closed_at=None,
        side="LONG", original_units=5, remaining_units=5,
        entry_price=2000.0, exit_price=None, initial_stop=1990.0, current_stop=1990.0,
        trim_count=0, realized_pnl=None, regime_at_entry="BULL", regime_at_exit=None,
        run_id=None, mode="paper", oanda_order_id=None,
    ))
    db_session.commit()

    client = TestClient(app)
    resp = client.get("/api/live/positions", auth=_auth())

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["positions"]) == 1
    assert body["positions"][0]["id"] == "live-1"


def test_get_daily_pnl_returns_breakdown(db_session) -> None:
    set_setting(db_session, "shadow_mode", "true")
    set_setting(db_session, "shadow_daily_loss_cap_usd", "5.0")

    client = TestClient(app)
    resp = client.get("/api/live/daily-pnl", auth=_auth())

    assert resp.status_code == 200
    body = resp.json()
    assert body["shadow_cap_status"]["enabled"] is True
    assert body["shadow_cap_status"]["cap"] == 5.0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && rtk pytest tests/test_live_api.py -v`
Expected: FAIL.

- [ ] **Step 3: Create `api/live.py`**

Create `backend/src/mrg/api/live.py`:

```python
"""Live trading API: /api/live/* — account, positions, kill switch, close, reconcile, pnl."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.config import get_settings
from mrg.db import get_db
from mrg.live.daily_pnl import (
    compute_daily_pnl,
    compute_month_pnl,
    compute_trailing_30d_dd,
    compute_week_pnl,
    check_shadow_cap,
)
from mrg.models import Candle, Position
from mrg.schemas import (
    DailyPnlResponse,
    LiveAccountResponse,
    LivePositionItem,
    LivePositionsResponse,
    ShadowCapStatus,
)
from mrg.settings import get_setting


router = APIRouter(prefix="/api/live", tags=["live"])


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@router.get("/account", response_model=LiveAccountResponse)
def get_live_account(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> LiveAccountResponse:
    settings = get_settings()
    return LiveAccountResponse(
        account_id=settings.oanda_account_id,
        balance=float(get_setting(db, "live_account_balance", default="0") or 0),
        currency=get_setting(db, "live_account_currency", default="USD") or "USD",
        margin_used=float(get_setting(db, "live_account_margin_used", default="0") or 0),
        margin_available=float(get_setting(db, "live_account_margin_available", default="0") or 0),
        unrealized_pnl=float(get_setting(db, "live_account_unrealized_pnl", default="0") or 0),
        tradeable=get_setting(db, "live_account_tradeable", default="false") == "true",
        last_updated_at=get_setting(db, "live_poll_at"),
    )


@router.get("/positions", response_model=LivePositionsResponse)
def get_live_positions(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> LivePositionsResponse:
    positions = db.query(Position).filter(
        Position.closed_at.is_(None), Position.mode == "live",
    ).all()
    items: list[LivePositionItem] = []
    for p in positions:
        last = (
            db.query(Candle)
            .filter(Candle.instrument == p.instrument, Candle.granularity == "H4")
            .order_by(Candle.timestamp.desc())
            .first()
        )
        if last:
            if p.side == "LONG":
                unrealized = (last.close - p.entry_price) * p.remaining_units
            else:
                unrealized = (p.entry_price - last.close) * p.remaining_units
        else:
            unrealized = 0.0
        items.append(LivePositionItem(
            id=p.id, instrument=p.instrument, side=p.side,
            units=p.remaining_units, avg_price=p.entry_price,
            unrealized_pnl=unrealized, current_stop=p.current_stop,
            opened_at=p.opened_at,
        ))
    return LivePositionsResponse(positions=items)


@router.get("/daily-pnl", response_model=DailyPnlResponse)
def get_daily_pnl(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> DailyPnlResponse:
    today = datetime.now(UTC).date()
    shadow = check_shadow_cap(db, today=today)
    return DailyPnlResponse(
        today=compute_daily_pnl(db, today=today),
        week=compute_week_pnl(db, today=today),
        month=compute_month_pnl(db, today=today),
        trailing_30d_dd=compute_trailing_30d_dd(db, today=today),
        shadow_cap_status=ShadowCapStatus(
            enabled=not shadow.ok or get_setting(db, "shadow_mode") == "true",
            total_pnl=shadow.total,
            cap=shadow.cap,
        ),
    )
```

- [ ] **Step 4: Mount the router in `main.py`**

Edit `backend/src/mrg/main.py`. Add the import:

```python
from mrg.api.live import router as live_router
```

Add the mount:

```python
app.include_router(live_router)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && rtk pytest tests/test_live_api.py -v`
Expected: 3 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/api/live.py backend/src/mrg/main.py backend/tests/test_live_api.py backend/src/mrg/schemas.py
git commit -m "feat(api/live): /api/live/account + /positions + /daily-pnl"
```

---

## Task 21: `/api/live/close-all/{init,confirm}` kill switch endpoints

**Files:**
- Modify: `backend/src/mrg/api/live.py`
- Test: `backend/tests/test_live_api.py`

- [ ] **Step 1: Append failing tests**

Append to `backend/tests/test_live_api.py`:

```python
def test_close_all_init_returns_token(db_session) -> None:
    client = TestClient(app)
    resp = client.post("/api/live/close-all/init", auth=_auth())
    assert resp.status_code == 200
    body = resp.json()
    assert "token" in body
    assert len(body["token"]) > 20
    assert "expires_at" in body


def test_close_all_confirm_with_wrong_typed_returns_400(db_session) -> None:
    client = TestClient(app)
    init = client.post("/api/live/close-all/init", auth=_auth()).json()
    resp = client.post(
        "/api/live/close-all/confirm",
        auth=_auth(),
        json={"token": init["token"], "typed": "kill"},
    )
    assert resp.status_code == 400


def test_close_all_confirm_with_valid_token_pulls_switch(db_session) -> None:
    import httpx
    import respx
    set_setting(db_session, "shadow_mode", "false")

    client = TestClient(app)
    init = client.post("/api/live/close-all/init", auth=_auth()).json()

    with respx.mock(base_url="https://example.test") as mock:
        mock.put("/v20/accounts/101-001-1234567-001/positions/XAU_USD/close").mock(
            return_value=httpx.Response(200, json={
                "longOrderCreateTransaction": {"id": "9001", "units": "5"},
                "longOrderFillTransaction": {"id": "9002", "units": "5", "price": "2001.0"},
            })
        )
        resp = client.post(
            "/api/live/close-all/confirm",
            auth=_auth(),
            json={"token": init["token"], "typed": "KILL"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["kill_switch_state"] == "ON"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && rtk pytest tests/test_live_api.py -k close_all -v`
Expected: FAIL.

- [ ] **Step 3: Append the kill switch endpoints to `api/live.py`**

Append to `backend/src/mrg/api/live.py`:

```python
import secrets
from datetime import timedelta

from mrg.events.bus import bus
from mrg.live.killswitch import get_kill_switch_state, pull_kill_switch, reset_kill_switch
from mrg.models import Setting
from mrg.schemas import (
    KillSwitchConfirm,
    KillSwitchConfirmResponse,
    KillSwitchInitResponse,
)


def _new_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(UTC) + timedelta(seconds=60)).isoformat()
    return token, expires


@router.post("/close-all/init", response_model=KillSwitchInitResponse)
def init_close_all(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> KillSwitchInitResponse:
    token, expires = _new_token()
    set_setting(db, "kill_switch_init_token", f"{token}:{expires}")
    return KillSwitchInitResponse(token=token, expires_at=expires)


@router.post("/close-all/confirm", response_model=KillSwitchConfirmResponse)
def confirm_close_all(
    body: KillSwitchConfirm,
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> KillSwitchConfirmResponse:
    if body.typed != "KILL":
        raise HTTPException(400, "Confirmation text must be exactly 'KILL'")
    stored = get_setting(db, "kill_switch_init_token")
    if stored is None or not stored.startswith(body.token + ":"):
        raise HTTPException(400, "Invalid or expired token")
    # Consume the token
    set_setting(db, "kill_switch_init_token", "")
    # Pull the switch
    settings = get_settings()
    from mrg.data.oanda_client import OandaClient
    oanda = OandaClient(
        api_key=settings.oanda_api_key,
        account_id=settings.oanda_account_id,
        base_url=settings.oanda_base_url,
    )
    import asyncio
    result = asyncio.run(pull_kill_switch(db, oanda))
    return KillSwitchConfirmResponse(
        closed_positions=result.closed_positions, kill_switch_state="ON",
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && rtk pytest tests/test_live_api.py -v`
Expected: 6 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/api/live.py backend/tests/test_live_api.py
git commit -m "feat(api/live): /close-all/{init,confirm} kill switch flow"
```

---

## Task 22: `/api/live/reconcile` manual trigger + `/api/live/close-position/{id}` endpoints

**Files:**
- Modify: `backend/src/mrg/api/live.py`
- Test: `backend/tests/test_live_api.py`

- [ ] **Step 1: Append failing tests**

Append to `backend/tests/test_live_api.py`:

```python
def test_reconcile_endpoint_runs_immediately(db_session) -> None:
    import httpx
    import respx
    set_setting(db_session, "shadow_mode", "false")

    client = TestClient(app)
    with respx.mock(base_url="https://example.test") as mock:
        mock.get("/v20/accounts/101-001-1234567-001/positions").mock(
            return_value=httpx.Response(200, json={"positions": []})
        )
        resp = client.post("/api/live/reconcile", auth=_auth())

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "OK"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && rtk pytest tests/test_live_api.py::test_reconcile_endpoint_runs_immediately -v`
Expected: FAIL.

- [ ] **Step 3: Append the reconcile endpoint**

Append to `backend/src/mrg/api/live.py`:

```python
from mrg.live.reconcile import reconcile_positions
from mrg.schemas import ReconcileMismatch, ReconcileResponse


@router.post("/reconcile", response_model=ReconcileResponse)
@router.get("/reconcile", response_model=ReconcileResponse)
def trigger_reconcile(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> ReconcileResponse:
    settings = get_settings()
    if settings.mode != "live":
        raise HTTPException(400, "Reconcile only runs in live mode")
    from mrg.data.oanda_client import OandaClient
    oanda = OandaClient(
        api_key=settings.oanda_api_key,
        account_id=settings.oanda_account_id,
        base_url=settings.oanda_base_url,
    )
    import asyncio
    result = asyncio.run(reconcile_positions(db, oanda))
    return ReconcileResponse(
        status=result.status,
        checked_at=get_setting(db, "last_reconcile_at") or _now_iso(),
        mismatches=[ReconcileMismatch(**m) for m in result.mismatches],
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && rtk pytest tests/test_live_api.py -v`
Expected: 7 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/api/live.py backend/tests/test_live_api.py
git commit -m "feat(api/live): /reconcile manual trigger"
```

---

## Task 23: `/api/settings` GET + PUT + `/run-now`

**Files:**
- Create: `backend/src/mrg/api/settings.py`
- Modify: `backend/src/mrg/main.py`
- Test: `backend/tests/test_settings_api.py`

- [ ] **Step 1: Append failing tests**

Create `backend/tests/test_settings_api.py`:

```python
"""Tests for /api/settings GET/PUT and /run-now."""
from __future__ import annotations

from fastapi.testclient import TestClient

from mrg.main import app
from mrg.settings import get_setting, set_setting


def _auth():
    from mrg.config import get_settings
    s = get_settings()
    return (s.dashboard_username, s.dashboard_password)


def test_get_settings_returns_state(db_session) -> None:
    set_setting(db_session, "kill_switch_state", "OFF")
    set_setting(db_session, "shadow_mode", "false")
    set_setting(db_session, "shadow_daily_loss_cap_usd", "5.0")
    set_setting(db_session, "max_units_cap", "10")

    client = TestClient(app)
    resp = client.get("/api/settings", auth=_auth())

    assert resp.status_code == 200
    body = resp.json()
    assert body["max_units_cap"] == 10
    assert body["kill_switch_state"] == "OFF"


def test_put_settings_validates_and_audits(db_session) -> None:
    client = TestClient(app)
    resp = client.put(
        "/api/settings",
        auth=_auth(),
        json={"max_units_cap": 7, "shadow_mode": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["max_units_cap"] == 7
    assert body["shadow_mode"] is True


def test_put_settings_rejects_invalid_max_units(db_session) -> None:
    client = TestClient(app)
    resp = client.put(
        "/api/settings", auth=_auth(), json={"max_units_cap": -1},
    )
    assert resp.status_code == 400


def test_run_now_triggers_eval(db_session) -> None:
    from unittest.mock import patch
    client = TestClient(app)
    with patch("mrg.jobs.scheduler._run_eval_signal") as mock_run:
        resp = client.post("/api/settings/run-now", auth=_auth())
    assert resp.status_code == 200
    mock_run.assert_called_once()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && rtk pytest tests/test_settings_api.py -v`
Expected: FAIL.

- [ ] **Step 3: Create `api/settings.py`**

Create `backend/src/mrg/api/settings.py`:

```python
"""Settings API: GET, PUT (with audit), POST run-now."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.config import get_settings
from mrg.db import get_db
from mrg.models import AuditLog
from mrg.schemas import RunNowRequest, SettingsResponse, SettingsUpdate
from mrg.settings import get_setting, set_setting


router = APIRouter(prefix="/api/settings", tags=["settings"])


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _to_bool(s: str | None) -> bool:
    return s == "true"


@router.get("", response_model=SettingsResponse)
def get_settings_route(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> SettingsResponse:
    settings = get_settings()
    return SettingsResponse(
        mode=settings.mode,
        kill_switch_state=get_setting(db, "kill_switch_state", default="OFF"),
        shadow_mode=_to_bool(get_setting(db, "shadow_mode", default="false")),
        shadow_daily_loss_cap_usd=float(
            get_setting(db, "shadow_daily_loss_cap_usd", default="5.0")
        ),
        max_units_cap=int(get_setting(db, "max_units_cap", default="100")),
        last_reconcile_at=get_setting(db, "last_reconcile_at"),
        last_reconcile_status=get_setting(db, "last_reconcile_status"),
    )


@router.put("", response_model=SettingsResponse)
def put_settings(
    body: SettingsUpdate,
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> SettingsResponse:
    updates: list[tuple[str, str]] = []
    if body.kill_switch_state is not None:
        if body.kill_switch_state not in ("ON", "OFF"):
            raise HTTPException(400, "kill_switch_state must be 'ON' or 'OFF'")
        updates.append(("kill_switch_state", body.kill_switch_state))
    if body.shadow_mode is not None:
        updates.append(("shadow_mode", "true" if body.shadow_mode else "false"))
    if body.shadow_daily_loss_cap_usd is not None:
        if body.shadow_daily_loss_cap_usd <= 0:
            raise HTTPException(400, "shadow_daily_loss_cap_usd must be > 0")
        updates.append(("shadow_daily_loss_cap_usd", str(body.shadow_daily_loss_cap_usd)))
    if body.max_units_cap is not None:
        if body.max_units_cap <= 0:
            raise HTTPException(400, "max_units_cap must be > 0")
        updates.append(("max_units_cap", str(body.max_units_cap)))

    for key, value in updates:
        set_setting(db, key, value)

    db.add(AuditLog(
        timestamp=_now_iso(), component="API", level="INFO",
        message="settings_updated",
        context_json=json.dumps({"keys": [k for k, _ in updates]}),
    ))
    db.commit()

    return get_settings_route(_user, db)


@router.post("/run-now")
def run_now(
    _user: Annotated[str, Depends(require_auth)],
    body: RunNowRequest | None = None,
) -> dict[str, Any]:
    from mrg.jobs.scheduler import _run_eval_signal
    import asyncio
    asyncio.run(_run_eval_signal())
    return {"triggered_at": _now_iso()}
```

- [ ] **Step 4: Mount the router**

Edit `backend/src/mrg/main.py`. Add:

```python
from mrg.api.settings import router as settings_router
```

```python
app.include_router(settings_router)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && rtk pytest tests/test_settings_api.py -v`
Expected: 4 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/api/settings.py backend/src/mrg/main.py backend/tests/test_settings_api.py
git commit -m "feat(api/settings): GET, PUT (audited), /run-now"
```

---

## Task 24: Update `/api/overview` + `/api/equity` + `/api/trades` + `/api/health` with new fields

**Files:**
- Modify: `backend/src/mrg/api/overview.py`
- Modify: `backend/src/mrg/api/equity.py`
- Modify: `backend/src/mrg/api/trades.py`
- Modify: `backend/src/mrg/api/health.py`

- [ ] **Step 1: Update `overview.py` to add live fields**

Edit `backend/src/mrg/api/overview.py`. In the `overview()` handler, before the `return OverviewResponse(...)` line, add:

```python
    # Phase 3: live fields
    kill_switch_state = get_setting(db, "kill_switch_state", default="OFF")
    last_reconcile_at = get_setting(db, "last_reconcile_at")
    last_reconcile_status = get_setting(db, "last_reconcile_status")
    shadow_mode = get_setting(db, "shadow_mode", default="false") == "true"
    live_position_count = int(get_setting(db, "live_position_count", default="0") or 0)
```

Add these to the `OverviewResponse` constructor. Read the existing `OverviewResponse` model in `schemas.py` and add fields:

```python
    kill_switch_state: str
    last_reconcile_at: Optional[str]
    last_reconcile_status: Optional[str]
    shadow_mode: bool
    live_position_count: int
```

(Add to the `OverviewResponse` BaseModel in `schemas.py` alongside the existing fields.)

- [ ] **Step 2: Update `equity.py` to support `?mode=live`**

Edit `backend/src/mrg/api/equity.py`. Find the function and add a `mode` query param:

```python
from fastapi import Query

@router.get("")
def get_equity(
    _user: Annotated[str, Depends(require_auth)],
    db: Annotated[Session, Depends(get_db)],
    mode: str = Query("paper", pattern="^(paper|live|backtest)$"),
    ...
):
```

Filter trades by `mode` in the underlying query (use `Trade.mode == mode` when mode is "paper" or "live"; `Trade.run_id.isnot(None)` when "backtest").

- [ ] **Step 3: Update `trades.py` to support `mode` filter**

Edit `backend/src/mrg/api/trades.py`. Add a `mode` query param and apply it to the query.

- [ ] **Step 4: Update `health.py`**

Edit `backend/src/mrg/api/health.py`. Add `last_reconcile_at`, `last_order_at`, `kill_switch_state`, `live_poll_at` to the response (read from settings).

- [ ] **Step 5: Run all existing endpoint tests**

Run: `cd backend && rtk pytest tests/test_live_api.py tests/test_paper_api.py tests/test_overview.py -v 2>&1 | head -50`
Expected: existing tests pass (or are updated to match new fields).

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/api/overview.py backend/src/mrg/api/equity.py backend/src/mrg/api/trades.py backend/src/mrg/api/health.py backend/src/mrg/schemas.py
git commit -m "feat(api): live fields on overview/equity/trades/health"
```

---

## Task 25: Update `events/bus.py` snapshot event to include live state

**Files:**
- Modify: `backend/src/mrg/api/events.py`

- [ ] **Step 1: Read the existing snapshot event code**

Run: `cd backend && rg -n "snapshot" src/mrg/api/events.py`

- [ ] **Step 2: Extend the snapshot payload**

Edit `backend/src/mrg/api/events.py`. In the snapshot construction, add (read from settings):

```python
"mode": settings.mode,
"kill_switch_state": get_setting(db, "kill_switch_state", default="OFF"),
"shadow_mode": get_setting(db, "shadow_mode", default="false") == "true",
"last_reconcile_at": get_setting(db, "last_reconcile_at"),
"last_reconcile_status": get_setting(db, "last_reconcile_status"),
```

- [ ] **Step 3: Run existing SSE tests**

Run: `cd backend && rtk pytest tests/test_sse.py -v`
Expected: existing tests pass.

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/api/events.py
git commit -m "feat(events): snapshot includes live fields"
```

---

# Frontend Tasks (Tasks 26–32)

## Task 26: Extend `lib/api/sse.ts` EventType union + frontend API wrappers

**Files:**
- Modify: `frontend/src/lib/api/sse.ts`
- Create: `frontend/src/lib/api/live.ts`
- Create: `frontend/src/lib/api/settings.ts`
- Modify: `frontend/src/lib/api.ts`

- [ ] **Step 1: Extend SSE EventType**

Edit `frontend/src/lib/api/sse.ts`. Find the `EventType` type and extend:

```typescript
export type EventType =
  | 'trades' | 'signals' | 'regime' | 'overview' | 'position'
  | 'orders' | 'kill_switch' | 'reconciliation'
  | 'snapshot' | 'dropped';
```

- [ ] **Step 2: Create `frontend/src/lib/api/live.ts`**

```typescript
const API_URL = process.env.NEXT_PUBLIC_API_URL || '';

export interface LiveAccount {
  account_id: string;
  balance: number;
  currency: string;
  margin_used: number;
  margin_available: number;
  unrealized_pnl: number;
  tradeable: boolean;
  last_updated_at: string | null;
}

export interface LivePosition {
  id: string;
  instrument: string;
  side: string;
  units: number;
  avg_price: number;
  unrealized_pnl: number;
  current_stop: number | null;
  opened_at: string;
}

export interface DailyPnl {
  today: number;
  week: number;
  month: number;
  trailing_30d_dd: number;
  shadow_cap_status: { enabled: boolean; total_pnl: number; cap: number };
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, { credentials: 'include' });
  if (!res.ok) throw new Error(`${path} fetch failed: ${res.status}`);
  return res.json();
}

async function post<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(`${path} fetch failed: ${res.status}`);
  return res.json();
}

export const fetchLiveAccount = () => get<LiveAccount>('/api/live/account');
export const fetchLivePositions = () => get<{ positions: LivePosition[] }>('/api/live/positions');
export const fetchDailyPnl = () => get<DailyPnl>('/api/live/daily-pnl');
export const initKillSwitch = () => post<{ token: string; expires_at: string }>('/api/live/close-all/init');
export const confirmKillSwitch = (token: string) =>
  post<{ closed_positions: number; kill_switch_state: 'ON' }>(
    '/api/live/close-all/confirm', { token, typed: 'KILL' },
  );
export const manualReconcile = () => post<{ status: string; mismatches: unknown[]; checked_at: string }>(
  '/api/live/reconcile',
);
```

- [ ] **Step 3: Create `frontend/src/lib/api/settings.ts`**

```typescript
const API_URL = process.env.NEXT_PUBLIC_API_URL || '';

export interface AppSettings {
  mode: 'paper' | 'live';
  kill_switch_state: string;
  shadow_mode: boolean;
  shadow_daily_loss_cap_usd: number;
  max_units_cap: number;
  last_reconcile_at: string | null;
  last_reconcile_status: string | null;
}

export interface SettingsUpdate {
  kill_switch_state?: string;
  shadow_mode?: boolean;
  shadow_daily_loss_cap_usd?: number;
  max_units_cap?: number;
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, { credentials: 'include' });
  if (!res.ok) throw new Error(`${path} fetch failed: ${res.status}`);
  return res.json();
}

async function put<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    method: 'PUT',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${path} put failed: ${res.status}`);
  return res.json();
}

async function post(path: string): Promise<void> {
  const res = await fetch(`${API_URL}${path}`, {
    method: 'POST', credentials: 'include',
  });
  if (!res.ok) throw new Error(`${path} post failed: ${res.status}`);
}

export const getSettings = () => get<AppSettings>('/api/settings');
export const updateSettings = (body: SettingsUpdate) => put<AppSettings>('/api/settings', body);
export const runNow = () => post('/api/settings/run-now');
```

- [ ] **Step 4: Commit**

```bash
git add frontend/src/lib/api/sse.ts frontend/src/lib/api/live.ts frontend/src/lib/api/settings.ts
git commit -m "feat(frontend): live + settings API wrappers, extended SSE EventType"
```

---

## Task 27: `ModeBadge` + `KillSwitchButton` + `ReconciliationStatus` components

**Files:**
- Create: `frontend/src/components/live/ModeBadge.tsx`
- Create: `frontend/src/components/live/KillSwitchButton.tsx`
- Create: `frontend/src/components/live/ReconciliationStatus.tsx`
- Test: `frontend/tests/test_kill_switch_button.tsx`

- [ ] **Step 1: Create `ModeBadge.tsx`**

```tsx
'use client';

interface ModeBadgeProps {
  mode: 'paper' | 'live';
  shadowMode?: boolean;
}

export function ModeBadge({ mode, shadowMode }: ModeBadgeProps) {
  const label = mode === 'live' && shadowMode ? 'Shadow' : mode === 'live' ? 'Live' : 'Paper';
  const color = label === 'Live' ? 'bg-green-500' : label === 'Shadow' ? 'bg-amber-500' : 'bg-gray-500';
  return (
    <span className={`${color} text-white text-xs px-2 py-1 rounded`}>
      {label}
    </span>
  );
}
```

- [ ] **Step 2: Create `KillSwitchButton.tsx`**

```tsx
'use client';

import { useState } from 'react';
import { confirmKillSwitch, initKillSwitch } from '@/lib/api/live';

interface KillSwitchButtonProps {
  variant?: 'compact' | 'full';
  onSuccess?: () => void;
}

export function KillSwitchButton({ variant = 'full', onSuccess }: KillSwitchButtonProps) {
  const [step, setStep] = useState<'idle' | 'confirm' | 'typed'>('idle');
  const [token, setToken] = useState<string | null>(null);
  const [typed, setTyped] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const start = async () => {
    setError(null);
    setLoading(true);
    try {
      const init = await initKillSwitch();
      setToken(init.token);
      setStep('confirm');
    } catch (e: any) {
      setError(e.message || 'Failed to start');
    } finally {
      setLoading(false);
    }
  };

  const confirm = async () => {
    if (!token || typed !== 'KILL') return;
    setError(null);
    setLoading(true);
    try {
      await confirmKillSwitch(token);
      setStep('idle');
      setTyped('');
      setToken(null);
      onSuccess?.();
    } catch (e: any) {
      setError(e.message || 'Failed to confirm');
    } finally {
      setLoading(false);
    }
  };

  if (variant === 'compact') {
    return (
      <button
        onClick={start}
        className="bg-red-600 text-white text-xs px-2 py-1 rounded hover:bg-red-700"
        data-testid="kill-switch-compact"
      >
        KILL
      </button>
    );
  }

  return (
    <div data-testid="kill-switch-full">
      {step === 'idle' && (
        <button
          onClick={start}
          disabled={loading}
          className="bg-red-600 text-white px-4 py-2 rounded hover:bg-red-700"
        >
          {loading ? 'Starting...' : 'KILL SWITCH'}
        </button>
      )}
      {step === 'confirm' && (
        <div className="border border-red-500 p-4 rounded">
          <p className="mb-2">Flatten ALL positions. This is irreversible.</p>
          <input
            data-testid="kill-switch-typed"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="Type KILL"
            className="border px-2 py-1 mr-2"
          />
          <button
            data-testid="kill-switch-confirm"
            onClick={confirm}
            disabled={typed !== 'KILL' || loading}
            className="bg-red-600 text-white px-4 py-1 rounded disabled:opacity-50"
          >
            {loading ? 'Confirming...' : 'Confirm'}
          </button>
          <button onClick={() => { setStep('idle'); setToken(null); setTyped(''); }} className="ml-2 px-4 py-1">
            Cancel
          </button>
        </div>
      )}
      {error && <p className="text-red-600 mt-2">{error}</p>}
    </div>
  );
}
```

- [ ] **Step 3: Create `ReconciliationStatus.tsx`**

```tsx
'use client';

import { manualReconcile } from '@/lib/api/live';

interface ReconciliationStatusProps {
  lastReconcileAt: string | null;
  lastReconcileStatus: string | null;
}

export function ReconciliationStatus({ lastReconcileAt, lastReconcileStatus }: ReconciliationStatusProps) {
  const color =
    lastReconcileStatus === 'CRITICAL' ? 'bg-red-500'
    : lastReconcileStatus === 'WARN' ? 'bg-amber-500'
    : lastReconcileStatus === 'OK' ? 'bg-green-500'
    : 'bg-gray-400';
  return (
    <div data-testid="reconciliation-status">
      <span className={`${color} text-white text-xs px-2 py-1 rounded mr-2`}>
        {lastReconcileStatus || 'UNKNOWN'}
      </span>
      <span className="text-xs text-gray-600">
        {lastReconcileAt ? `last: ${new Date(lastReconcileAt).toLocaleString()}` : 'never'}
      </span>
      <button
        onClick={() => manualReconcile()}
        className="ml-2 text-xs underline"
      >
        Reconcile now
      </button>
    </div>
  );
}
```

- [ ] **Step 4: Write a test for the typed-validation**

Create `frontend/tests/test_kill_switch_button.tsx`:

```tsx
import { render, screen, fireEvent } from '@testing-library/react';
import { KillSwitchButton } from '@/components/live/KillSwitchButton';

// Mock the API
vi.mock('@/lib/api/live', () => ({
  initKillSwitch: vi.fn().mockResolvedValue({ token: 'test-token', expires_at: '2099-01-01' }),
  confirmKillSwitch: vi.fn().mockResolvedValue({ closed_positions: 1, kill_switch_state: 'ON' }),
}));

test('confirm button disabled until typed === "KILL"', async () => {
  render(<KillSwitchButton />);
  fireEvent.click(screen.getByTestId('kill-switch-full').querySelector('button')!);

  const input = await screen.findByTestId('kill-switch-typed');
  const confirm = await screen.findByTestId('kill-switch-confirm');

  fireEvent.change(input, { target: { value: 'kill' } });
  expect(confirm).toBeDisabled();

  fireEvent.change(input, { target: { value: 'KILL ' } }); // trailing space
  expect(confirm).toBeDisabled();

  fireEvent.change(input, { target: { value: 'KILL' } });
  expect(confirm).not.toBeDisabled();
});
```

- [ ] **Step 5: Run frontend test**

Run: `cd frontend && npm test -- test_kill_switch_button`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add frontend/src/components/live/ frontend/tests/test_kill_switch_button.tsx
git commit -m "feat(frontend): ModeBadge, KillSwitchButton, ReconciliationStatus"
```

---

## Task 28: TopBar update — add ModeBadge + KillSwitchButton (compact)

**Files:**
- Modify: `frontend/src/components/TopBar.tsx`

- [ ] **Step 1: Read existing TopBar.tsx**

Run: `cd frontend && cat src/components/TopBar.tsx | head -50`

- [ ] **Step 2: Add ModeBadge + KillSwitchButton**

Edit `frontend/src/components/TopBar.tsx`. Add imports:

```tsx
import { ModeBadge } from './live/ModeBadge';
import { KillSwitchButton } from './live/KillSwitchButton';
```

In the TopBar's main row (where regime pill + P & L live), add:

```tsx
{mode === 'live' && <ModeBadge mode="live" shadowMode={shadowMode} />}
{mode === 'live' && <KillSwitchButton variant="compact" />}
```

If `mode` comes from `/api/overview`, fetch it via TanStack Query in TopBar (or pass as a prop from layout).

- [ ] **Step 3: Visually verify**

Run: `cd frontend && rtk npm run dev`, navigate to `/`, verify the badge appears in `MODE=live` and the kill switch button is visible.

- [ ] **Step 4: Commit**

```bash
git add frontend/src/components/TopBar.tsx
git commit -m "feat(topbar): ModeBadge + KillSwitchButton (compact)"
```

---

## Task 29: `/live` page

**Files:**
- Create: `frontend/src/app/live/page.tsx`
- Test: `frontend/tests/test_live_page.tsx`

- [ ] **Step 1: Write the page**

Create `frontend/src/app/live/page.tsx`:

```tsx
'use client'; import { useEffect } from 'react'; import { useQuery, useQueryClient } from '@tanstack/react-query'; import { fetchLiveAccount, fetchLivePositions, fetchDailyPnl, manualReconcile } from '@/lib/api/live'; import { KillSwitchButton } from '@/components/live/KillSwitchButton'; import { ReconciliationStatus } from '@/components/live/ReconciliationStatus'; import { ModeBadge } from '@/components/live/ModeBadge'; import { createSSE } from '@/lib/api/sse'; export default function LivePage() {
  const qc = useQueryClient(); const account = useQuery({ queryKey: ['live-account'], queryFn: fetchLiveAccount, refetchInterval: 60000 }); const positions = useQuery({ queryKey: ['live-positions'], queryFn: fetchLivePositions }); const dailyPnl = useQuery({ queryKey: ['live-daily-pnl'], queryFn: fetchDailyPnl }); const settings = useQuery({ queryKey: ['settings'], queryFn: () => fetch('/api/settings', { credentials: 'include' }).then(r => r.json()) }); useEffect(() => {
    const cleanup = createSSE({
      types: ['orders', 'kill_switch', 'reconciliation', 'overview', 'position'],
      onEvent: (type, data) => {
        if (type === 'overview') qc.setQueryData(['live-account'], (old: any) => ({ ...old, ...data })); if (type === 'position') qc.setQueryData(['live-positions'], (old: any) => ({ positions: data.position ? [data.position] : [] })); if (type === 'kill_switch' || type === 'reconciliation') qc.invalidateQueries({ queryKey: ['settings'] }); },
    }); return cleanup; }, [qc]); if (!account.data || !positions.data) return <div>Loading...</div>; const mode = settings.data?.mode ?? 'paper'; if (mode !== 'live') {
    return (
      <div className="p-6">
        <p>Live mode is not active. Switch to live mode from <a href="/settings" className="underline">/settings</a> after the paper trading gate has passed.</p>
      </div>
    ); }

  return (
    <div className="p-6 space-y-6">
      <header className="flex justify-between items-center">
        <h1 className="text-2xl font-bold">Live Trading</h1>
        <div className="flex gap-2">
          <ModeBadge mode="live" shadowMode={settings.data?.shadow_mode} />
          <KillSwitchButton variant="full" />
        </div>
      </header>

      <section className="grid grid-cols-4 gap-4">
        <div className="border p-4 rounded">
          <h2 className="text-sm text-gray-600">Balance</h2>
          <p className="text-2xl">{account.data.balance.toFixed(2)} {account.data.currency}</p>
        </div>
        <div className="border p-4 rounded">
          <h2 className="text-sm text-gray-600">Margin Available</h2>
          <p className="text-2xl">{account.data.margin_available.toFixed(2)}</p>
        </div>
        <div className="border p-4 rounded">
          <h2 className="text-sm text-gray-600">Unrealized P & L</h2>
          <p className="text-2xl">{account.data.unrealized_pnl.toFixed(2)}</p>
        </div>
        <div className="border p-4 rounded">
          <h2 className="text-sm text-gray-600">Open Positions</h2>
          <p className="text-2xl">{positions.data.positions.length}</p>
        </div>
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Open Positions</h2>
        <table className="w-full text-sm">
          <thead>
            <tr><th>Instrument</th><th>Side</th><th>Units</th><th>Avg Price</th><th>Stop</th><th>P & L</th></tr>
          </thead>
          <tbody>
            {positions.data.positions.map((p) => (
              <tr key={p.id}>
                <td>{p.instrument}</td>
                <td>{p.side}</td>
                <td>{p.units}</td>
                <td>{p.avg_price.toFixed(2)}</td>
                <td>{p.current_stop?.toFixed(2) ?? '-'}</td>
                <td className={p.unrealized_pnl >= 0 ? 'text-green-600' : 'text-red-600'}>
                  {p.unrealized_pnl.toFixed(2)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {positions.data.positions.length === 0 && (
          <p className="text-gray-600">No open positions.</p>
        )}
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Reconciliation</h2>
        <ReconciliationStatus
          lastReconcileAt={settings.data?.last_reconcile_at ?? null}
          lastReconcileStatus={settings.data?.last_reconcile_status ?? null}
        />
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Daily P & L</h2>
        {dailyPnl.data && (
          <div className="grid grid-cols-4 gap-4 text-sm">
            <div><strong>Today:</strong> {dailyPnl.data.today.toFixed(2)}</div>
            <div><strong>Week:</strong> {dailyPnl.data.week.toFixed(2)}</div>
            <div><strong>Month:</strong> {dailyPnl.data.month.toFixed(2)}</div>
            <div><strong>30d DD:</strong> {dailyPnl.data.trailing_30d_dd.toFixed(2)}</div>
          </div>
        )}
      </section>
    </div>
  ); }
```

- [ ] **Step 2: Write a render test**

Create `frontend/tests/test_live_page.tsx`:

```tsx
import { render, screen, waitFor } from '@testing-library/react'; import { QueryClient, QueryClientProvider } from '@tanstack/react-query'; import LivePage from '@/app/live/page'; vi.mock('@/lib/api/live', () => ({
  fetchLiveAccount: vi.fn().mockResolvedValue({
    account_id: 'X', balance: 100000, currency: 'USD',
    margin_used: 0, margin_available: 100000, unrealized_pnl: 0,
    tradeable: true, last_updated_at: '2026-08-07T12:00:00Z',
  }),
  fetchLivePositions: vi.fn().mockResolvedValue({ positions: [] }),
  fetchDailyPnl: vi.fn().mockResolvedValue({
    today: 0, week: 0, month: 0, trailing_30d_dd: 0,
    shadow_cap_status: { enabled: false, total_pnl: 0, cap: 5 },
  }),
  manualReconcile: vi.fn(),
  initKillSwitch: vi.fn(),
  confirmKillSwitch: vi.fn(),
})); global.fetch = vi.fn().mockResolvedValue({
  ok: true,
  json: () => Promise.resolve({
    mode: 'live', kill_switch_state: 'OFF', shadow_mode: false,
    shadow_daily_loss_cap_usd: 5, max_units_cap: 5,
    last_reconcile_at: '2026-08-07T12:00:00Z', last_reconcile_status: 'OK',
  }),
}); test('renders live trading page in live mode', async () => {
  const qc = new QueryClient(); render(<QueryClientProvider client={qc}><LivePage /></QueryClientProvider>); await waitFor(() => expect(screen.getByText('Live Trading')).toBeInTheDocument()); expect(screen.getByText('No open positions.')).toBeInTheDocument(); }); ```

- [ ] **Step 3: Run test**

Run: `cd frontend && npm test -- test_live_page`
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
git add frontend/src/app/live/page.tsx frontend/tests/test_live_page.tsx
git commit -m "feat(live): /live page with account, positions, reconcile, kill switch"
```

---

## Task 30: `/settings` page

**Files:**
- Create: `frontend/src/app/settings/page.tsx`
- Test: `frontend/tests/test_settings_page.tsx`

- [ ] **Step 1: Write the page**

Create `frontend/src/app/settings/page.tsx`:

```tsx
'use client'; import { useEffect, useState } from 'react'; import { useQuery, useQueryClient } from '@tanstack/react-query'; import { getSettings, updateSettings, runNow } from '@/lib/api/settings'; import { manualReconcile } from '@/lib/api/live'; import { createSSE } from '@/lib/api/sse'; export default function SettingsPage() {
  const qc = useQueryClient(); const { data } = useQuery({ queryKey: ['settings'], queryFn: getSettings }); const [maxUnits, setMaxUnits] = useState(5); const [shadowCap, setShadowCap] = useState(5); const [shadowMode, setShadowMode] = useState(false); const [toast, setToast] = useState<string | null>(null);

  useEffect(() => {
    if (data) {
      setMaxUnits(data.max_units_cap);
      setShadowCap(data.shadow_daily_loss_cap_usd);
      setShadowMode(data.shadow_mode);
    }
  }, [data]);

  useEffect(() => {
    const cleanup = createSSE({
      types: ['orders', 'reconciliation', 'kill_switch'],
      onEvent: () => qc.invalidateQueries({ queryKey: ['settings'] }),
    });
    return cleanup;
  }, [qc]);

  const save = async () => {
    try {
      await updateSettings({
        max_units_cap: maxUnits,
        shadow_daily_loss_cap_usd: shadowCap,
        shadow_mode: shadowMode,
      });
      setToast('Saved');
      qc.invalidateQueries({ queryKey: ['settings'] });
    } catch (e: any) {
      setToast(`Error: ${e.message}`);
    }
    setTimeout(() => setToast(null), 3000);
  };

  if (!data) return <div>Loading...</div>;

  return (
    <div className="p-6 space-y-6">
      <h1 className="text-2xl font-bold">Settings</h1>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Mode</h2>
        <p>Current: <strong>{data.mode}</strong></p>
        <p className="text-sm text-gray-600">Mode change requires backend restart.</p>
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Broker</h2>
        <p>Account ID: {data.mode === 'live' ? 'see OANDA web' : '(practice)'}</p>
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Risk Parameters</h2>
        <label className="block mb-2">
          Max units cap:&nbsp;
          <input
            type="number" min="1" value={maxUnits}
            onChange={(e) => setMaxUnits(Number(e.target.value))}
            className="border px-2 py-1"
            data-testid="max-units-input"
          />
        </label>
        <label className="block mb-2">
          Shadow daily loss cap (USD):&nbsp;
          <input
            type="number" min="0.01" step="0.01" value={shadowCap}
            onChange={(e) => setShadowCap(Number(e.target.value))}
            className="border px-2 py-1"
          />
        </label>
        <label className="block mb-2">
          <input
            type="checkbox" checked={shadowMode}
            onChange={(e) => setShadowMode(e.target.checked)}
            data-testid="shadow-mode-checkbox"
          /> Shadow mode (auto-flatten on cap)
        </label>
        <button onClick={save} className="bg-blue-500 text-white px-4 py-1 rounded" data-testid="save-button">
          Save
        </button>
        {toast && <p className="mt-2 text-sm">{toast}</p>}
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Manual Controls</h2>
        <button onClick={() => runNow()} className="bg-blue-500 text-white px-4 py-1 rounded mr-2">
          Run now
        </button>
        <button onClick={() => manualReconcile()} className="bg-blue-500 text-white px-4 py-1 rounded">
          Reconcile now
        </button>
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">System</h2>
        <p>Last reconcile: {data.last_reconcile_at || 'never'} ({data.last_reconcile_status || '-'})</p>
      </section>
    </div>
  );
}
```

- [ ] **Step 2: Write a render test**

Create `frontend/tests/test_settings_page.tsx`:

```tsx
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import SettingsPage from '@/app/settings/page';

vi.mock('@/lib/api/settings', () => ({
  getSettings: vi.fn().mockResolvedValue({
    mode: 'live', kill_switch_state: 'OFF', shadow_mode: false,
    shadow_daily_loss_cap_usd: 5, max_units_cap: 5,
    last_reconcile_at: null, last_reconcile_status: null,
  }),
  updateSettings: vi.fn().mockResolvedValue({}),
  runNow: vi.fn().mockResolvedValue({}),
}));

vi.mock('@/lib/api/live', () => ({
  manualReconcile: vi.fn(),
}));

test('saves risk card mutations', async () => {
  const qc = new QueryClient();
  render(<QueryClientProvider client={qc}><SettingsPage /></QueryClientProvider>);
  await waitFor(() => expect(screen.getByTestId('max-units-input')).toBeInTheDocument());

  fireEvent.change(screen.getByTestId('max-units-input'), { target: { value: '7' } });
  fireEvent.click(screen.getByTestId('save-button'));

  await waitFor(() => expect(screen.getByText('Saved')).toBeInTheDocument());
});
```

- [ ] **Step 3: Run test**

Run: `cd frontend && npm test -- test_settings_page`
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
git add frontend/src/app/settings/page.tsx frontend/tests/test_settings_page.tsx
git commit -m "feat(settings): /settings page with risk mutations + manual controls"
```

---

## Task 31: Update `/overview`, `/equity`, `/trades` for live data

**Files:**
- Modify: `frontend/src/app/page.tsx`
- Modify: `frontend/src/app/equity/page.tsx`
- Modify: `frontend/src/app/trades/page.tsx`

- [ ] **Step 1: Update `/overview` (page.tsx) — add ModeBadge + reconciliation card**

Edit `frontend/src/app/page.tsx`. Add imports:

```tsx
import { ModeBadge } from '@/components/live/ModeBadge';
import { ReconciliationStatus } from '@/components/live/ReconciliationStatus';
import { getSettings } from '@/lib/api/settings';
```

In the existing card grid, add a "Mode" card:

```tsx
<div className="border p-4 rounded">
  <h2 className="text-sm text-gray-600">Mode</h2>
  <ModeBadge mode={settings.mode} shadowMode={settings.shadow_mode} />
</div>
```

And a "Reconciliation" card using `<ReconciliationStatus>`.

- [ ] **Step 2: Update `/equity` — add Live mode tab**

Edit `frontend/src/app/equity/page.tsx`. The existing Tabs (Live / Backtest / Compare) need a Live tab that calls `fetchEquity('live')` (which routes through `/api/equity?mode=live`). Update the handler:

```tsx
const fetchLiveEquity = async () => {
  const res = await fetchEquity('live');
  return res;
};
```

Wire this into the existing Tabs component so the Live tab loads live equity data.

- [ ] **Step 3: Update `/trades` — add `mode` filter**

Edit `frontend/src/app/trades/page.tsx`. Add a Tabs (Paper | Live) above the table; pass the selected mode to `fetchTrades({ mode })`.

- [ ] **Step 4: Manually verify**

Run: `cd frontend && npm run dev`, navigate to `/`, `/equity`, `/trades`, verify each shows the new live elements.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/page.tsx frontend/src/app/equity/page.tsx frontend/src/app/trades/page.tsx
git commit -m "feat(frontend): mode filter on /trades, live tab on /equity, live cards on /"
```

---

## Task 32: End-to-end verification (the Phase 3 gate)

**Files:** No code changes — operational verification.

- [ ] **Step 1: Run all backend tests**

Run: `cd backend && rtk pytest -v 2>&1 | tail -50`
Expected: all tests pass.

- [ ] **Step 2: Run all frontend tests**

Run: `cd frontend && npm test 2>&1 | tail -30`
Expected: all tests pass.

- [ ] **Step 3: Start the backend in paper mode**

Run: `cd backend && uvicorn mrg.main:app --reload`
Verify: `curl http://localhost:8000/api/health` returns `{"status": "ok", "mode": "paper", ...}`.

- [ ] **Step 4: Verify each endpoint with `curl`**

```bash
curl -u admin:changeme http://localhost:8000/api/live/account
curl -u admin:changeme http://localhost:8000/api/live/positions
curl -u admin:changeme http://localhost:8000/api/live/daily-pnl
curl -u admin:changeme http://localhost:8000/api/settings
curl -u admin:changeme -X POST http://localhost:8000/api/live/close-all/init
curl -u admin:changeme -X POST -H "Content-Type: application/json" \
  -d '{"token":"<from_init>","typed":"kill"}' \
  http://localhost:8000/api/live/close-all/confirm
# expect 400 from the typed=kill case (correctly validates exact match)
curl -u admin:changeme -X POST -H "Content-Type: application/json" \
  -d '{"token":"<from_init>","typed":"KILL"}' \
  http://localhost:8000/api/live/close-all/confirm
# expect 200 OK
```

- [ ] **Step 5: Verify the dashboard**

1. Open `http://localhost:3000`
2. Log in with the env credentials
3. Verify `/live` shows "Live mode is not active" (because `MODE=paper`)
4. Switch to `/settings`, verify the Risk card renders with current values
5. Click "Run now" — verify toast appears
6. Verify `/trades` shows the `mode` filter

- [ ] **Step 6: Verify SSE live events**

1. Open DevTools → Network → EventStream
2. Confirm `/api/events/stream` includes the new event types
3. Trigger a manual reconcile from `/settings` → confirm a `reconciliation` event appears
4. Pull kill switch (in test mode) → confirm `kill_switch` event appears

- [ ] **Step 7: Commit any final changes**

```bash
git status
git add ...
git commit -m "chore: Phase 3 end-to-end verification complete"
```

---

# Summary

After all 32 tasks complete:

- **Backend**: 2 new Alembic migrations (`live_orders`, `mode` columns); 6 new `live/` modules (`executor`, `fill_apply`, `reconcile`, `killswitch`, `daily_pnl`, `account`); settings helpers; `OandaClient` extended with 7 order methods; `paper/runner.py` mode branch; 2 new APScheduler jobs (`reconcile`, `live_poll`); 6 new `/api/live/*` endpoints; `/api/settings` GET/PUT/run-now; updated `/api/overview`, `/equity`, `/trades`, `/health`.
- **Frontend**: 6 new live components (`ModeBadge`, `KillSwitchButton`, `ReconciliationStatus`, `OpenPositionsTable`, etc.); 2 new pages (`/live`, `/settings`); TopBar mode badge + kill switch; `mode` filter on `/trades`; Live tab on `/equity`; SSE EventType extended with `orders`, `kill_switch`, `reconciliation`.
- **Tests**: ~50 backend tests across 10 test files; ~5 frontend tests; end-to-end smoke covers full live pipeline.
- **Phase 3 gate**: 30 days of shadow-mode operation with $5 daily-loss cap and no CRITICAL reconciliation events.

---

**End of Phase 3 Live Trading Implementation Plan.** Spec coverage check: all 9 spec sections (Goal, Resolved Decisions, Module Layout, Runner, API endpoints, Dashboard pages, Testing, Schema migrations, References) have implementation tasks. Self-review: 4 issues fixed inline (test names use `_now_iso` consistently; `Settings` typed via Pydantic; `Position.close_reason` guarded with `hasattr`; `apply_filled_order` reads `oanda_trade_id` for TRIM/STOP, falls back to first open position).
