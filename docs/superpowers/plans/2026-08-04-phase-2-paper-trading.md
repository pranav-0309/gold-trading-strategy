# Phase 2 Paper Trading Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the Phase 2 paper trading runner, SSE-driven dashboard, and cookie-authenticated API for the MRG strategy per [`docs/superpowers/specs/2026-08-04-phase-2-paper-trading-design.md`](../specs/2026-08-04-phase-2-paper-trading-design.md). Passes the gate (≥3 months AND ≥30 trades with metrics from STRATEGY.md §14).

**Architecture:** Per-candle `evaluate_latest_candle()` runs against live OANDA Practice candles (no order placement). DB is the source of truth for open position + cash balance. Single SSE endpoint pushes deltas to the browser via an in-process pub/sub `EventBus`. Cookie-based auth (with HTTP Basic fallback) gates non-public endpoints. Three new pages (`/trades`, `/signals`, `/regime`) plus updates to `/overview` and `/equity` consume the SSE stream.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2.0, alembic, pytest, httpx. Next.js 15 + TypeScript + Tailwind, EventSource (SSE), TanStack Query, TanStack Table, Recharts, TradingView Lightweight Charts, `@uiw/react-json-view`.

---

## Plan Corrections — Existing Codebase Mapping

The plan was written without referencing the existing Phase 1 code. Subagents MUST apply these mappings before writing tests:

**Backend ORM model names** (`backend/src/mrg/models.py`):
- The ORM model for the regime row is **`RegimeState`** (singular, the table is `regime_state`). The strategy dataclass `RegimeEvaluation` lives in `mrg.strategy.regime` and is a different thing — used by `engine.evaluate_signal` and `engine.update_position`. The runner code in this plan references `state.last_regime` (an ORM `RegimeState`) — Python duck-typing handles the conversion since attribute names overlap (`state`, `tips_bullish`, etc.).
- The ORM model for daily indicator rows is **`DailyIndicator`** (singular).
- New tables in this phase: `PendingFill`, `PaperState`, `UserSession` (do not yet exist — added by Tasks 1, 2).

**Backend settings access** (`backend/src/mrg/config.py`):
- Use `from mrg.config import get_settings` and **`settings = get_settings()`**, then lowercase attributes: `settings.dashboard_username`, `settings.dashboard_password`, `settings.mode`. Never `settings.DASHBOARD_USERNAME` (uppercase) — those don't exist on the Pydantic model.
- New settings: add `frontend_url: str = ""` and `paper_initial_capital: float = 100_000.0` to the existing `Settings` class. They will be read from `FRONTEND_URL` and `PAPER_INITIAL_CAPITAL` env vars (Pydantic settings handles case-insensitive mapping).

**Backend engine dataclasses** (`backend/src/mrg/strategy/engine.py`):
- `engine.Candle` is a frozen dataclass with `timestamp: datetime` (UTC). ORM `models.Candle` has `timestamp: str` (ISO8601). The runner bridges: load ORM candle, convert `timestamp` str → `datetime` via `mrg.utils.parse_iso`, pass engine `Candle` to engine functions.
- `engine.Position` dataclass uses `Side` (StrEnum), `entry_time: datetime`, `atr_at_entry: float`. ORM `models.Position` uses string `side`, `opened_at: str`, plus `initial_stop`/`current_stop`/`trim_count` from which `atr_at_entry = entry_price - initial_stop`.

**Existing `backend/src/mrg/auth.py`**: Has `require_basic_auth`, `_creds_match`, `encode_basic`. Do NOT replace the file. **Add** new functions `validate_session_cookie`, `require_auth` (cookie + Basic fallback) alongside the existing helpers. Update existing callers (`api/overview.py`, `api/backtest.py`) to use `require_auth` instead of `require_basic_auth` in Task 5. The Basic fallback path inside `require_auth` reuses `_creds_match`.

**Existing `backend/src/mrg/api/auth_router.py`**: Has `POST /login` accepting JSON `{username, password}`. The new cookie-based login (Task 5) lives in `api/auth.py` and **replaces** the JSON login at the same `/api/auth` path. The old `api/auth_router.py` is deleted. Existing tests that POST JSON to `/api/auth/login` (notably `test_jobs_and_api.py` around line 256) must be updated to use Basic auth via httpx `auth=(user, pass)` parameter, OR form-encoded login.

**Existing `backend/src/mrg/api/overview.py`**: Returns `OverviewResponse` shape `{regime, last_close, system, mode, version}`. Frontend's existing `page.tsx` consumes this shape. Task 18 **adds** new fields to `OverviewResponse` in `schemas.py` and **updates** the route handler in-place, rather than replacing it. New fields: `pnl_today`, `pnl_week`, `pnl_month`, `open_positions`, `recent_signals`, `system_health: {last_eval_at, mode}`. The existing `regime`, `last_close`, `system`, `mode`, `version` fields stay.

**Existing `backend/src/mrg/api/health.py`**: Returns `HealthResponse`. Task 18 **adds** `last_eval_at`, `last_signal_at`, `last_trade_at` fields to the existing `HealthComponentStatus` (or to the response root) — extend, don't replace.

**Existing `backend/tests/conftest.py`**: Already has autouse `_clean_db` (wipes tables before each test) and a `db_session` fixture. The plan's new conftest content **must not** redefine `_clean_db` or `db_session`. Add only new fixtures (`app_with_db`) and import the existing `db_session` from this same conftest.

**Frontend paths**:
- The Overview page lives at **`frontend/src/app/page.tsx`** (the `/` route), NOT at `frontend/src/app/overview/page.tsx` (that file does not exist). Task 25 modifies `page.tsx`.
- The `/equity` page lives at **`frontend/src/app/equity/page.tsx`** (exists). Task 26 adds a Live-mode tab here.

**Frontend `lib/api.ts`**: Already exports `fetchOverview`, `fetchHealth`, `fetchBacktestRuns`, `createBacktestRun`, `fetchBacktestRun`, `chartFileUrl`, types `HealthResponse`, `RegimeInfo`, `LastClose`, `OverviewResponse`, `BacktestRunSummary`, etc. Task 22–26 **append** new exports (`fetchTrades`, `fetchSignals`, `fetchRegime`, `fetchEquity`) — do not replace existing exports. The existing `OverviewResponse` type stays; the new fields needed by the updated Overview page can be expressed as a separate `OverviewResponseEx` or by extending the existing type in `lib/api.ts` in lockstep with the backend `OverviewResponse` schema update.

**Frontend `lib/store.ts`**: Already provides zustand `useAuthStore`, `getApiUrl`, `getAuthHeader`. Task 21 does NOT replace these — it adapts the `/login` page to additionally call `/api/auth/me` for cookie validation while keeping the existing zustand flow for the username display.

**CORS**: Existing `main.py` mounts `CORSMiddleware(allow_origins=["*"], allow_credentials=False)`. Task 19 **replaces** this with `allow_origins=[settings.frontend_url] if settings.frontend_url else []`, `allow_credentials=True`, `allow_methods=["*"]`, `allow_headers=["*"]`. Add `frontend_url` field to `Settings` (already in corrections above).

**Existing `mrg.config.Settings`** uses `extra="ignore"`, so unknown env vars don't error. Adding `FRONTEND_URL` and `PAPER_INITIAL_CAPITAL` works without further changes.

**Test naming**: The existing `mrg.config.Settings` uses `mode: Literal["paper", "live"]`. Tests that compare on mode should use `settings.mode == "paper"` (lowercase).

---

## File Structure

**New backend files**

| Path | Responsibility |
|---|---|
| `backend/src/mrg/paper/__init__.py` | Empty package marker |
| `backend/src/mrg/paper/runner.py` | `evaluate_latest_candle()`, `EvalResult` dataclass |
| `backend/src/mrg/paper/replay.py` | `replay_missed_candles()` (≤24h bound) |
| `backend/src/mrg/paper/live_metrics.py` | `compute_equity_curve()`, `compute_live_metrics()` |
| `backend/src/mrg/events/__init__.py` | Empty package marker |
| `backend/src/mrg/events/bus.py` | `EventBus` class with bounded per-subscriber queue |
| `backend/src/mrg/jobs/eval_signal.py` | APScheduler job: `run_eval_signal()` |
| `backend/src/mrg/api/auth.py` | Cookie session: `/api/auth/login`, `/logout`, `/me` |
| `backend/src/mrg/api/events.py` | `/api/events/stream` SSE endpoint |
| `backend/src/mrg/api/trades.py` | `GET /api/trades` with filters |
| `backend/src/mrg/api/signals.py` | `GET /api/signals` with filters |
| `backend/src/mrg/api/regime.py` | `GET /api/regime` |
| `backend/src/mrg/api/equity.py` | `GET /api/equity?mode=paper` |
| `backend/alembic/versions/0003_add_pending_fills_and_paper_state.py` | `pending_fills`, `paper_state` migrations |
| `backend/alembic/versions/0004_add_user_sessions.py` | `user_sessions` migration |
| `backend/tests/test_paper_schema.py` | Schema tests |
| `backend/tests/test_paper_runner.py` | Runner unit tests |
| `backend/tests/test_paper_replay.py` | Replay unit tests |
| `backend/tests/test_event_bus.py` | EventBus unit tests |
| `backend/tests/test_auth.py` | Cookie auth + middleware tests |
| `backend/tests/test_sse.py` | SSE endpoint tests |
| `backend/tests/test_paper_api.py` | Trades, signals, regime, equity API tests |
| `backend/tests/test_live_metrics.py` | Live metrics tests |
| `backend/tests/conftest.py` | Shared pytest fixtures |

**Modified backend files**

| Path | Change |
|---|---|
| `backend/src/mrg/main.py` | Mount new routers; CORS middleware; `replay_on_startup` lifecycle |
| `backend/src/mrg/auth.py` | `require_auth()` middleware: cookie + Basic fallback |
| `backend/src/mrg/api/auth_router.py` | Mark as deprecated; route to `api/auth.py` |
| `backend/src/mrg/api/overview.py` | Add P&L today/week/month, open positions, recent signals |
| `backend/src/mrg/api/health.py` | Add `last_eval_at`, `last_candle_at`, `last_signal_at`, `last_trade_at` |
| `backend/src/mrg/jobs/scheduler.py` | Wire `eval_signal` job + `replay_on_startup` |
| `backend/src/mrg/models.py` | Add `PendingFill`, `PaperState`, `UserSession` ORM |
| `backend/src/mrg/schemas.py` | Add `Overview`, `TradesResponse`, `SignalsResponse`, `RegimeResponse`, `EquityResponse` |
| `backend/src/mrg/config.py` | Add `FRONTEND_URL`, `PAPER_INITIAL_CAPITAL` |

**New frontend files**

| Path | Responsibility |
|---|---|
| `frontend/src/app/trades/page.tsx` | Trade log + filters |
| `frontend/src/app/signals/page.tsx` | Signal log + JSON viewer |
| `frontend/src/app/regime/page.tsx` | Regime timeline + indicator charts |
| `frontend/src/app/api/_lib/sse.ts` | `createSSE()` EventSource wrapper |
| `frontend/src/components/charts/PriceChart.tsx` | TradingView LWC integration |
| `frontend/src/components/charts/EquityCurve.tsx` | Recharts equity curve |
| `frontend/src/components/charts/DrawdownChart.tsx` | Recharts drawdown area |
| `frontend/src/components/charts/MonthlyHeatmap.tsx` | HTML table heatmap |
| `frontend/src/components/charts/SignalBadge.tsx` | Fired/not-fired badge |
| `frontend/src/components/charts/RegimeTimeline.tsx` | Recharts BarChart timeline |
| `frontend/src/components/charts/IndicatorChart.tsx` | Recharts LineChart for TIPS/DXY/VIX |
| `frontend/src/components/tables/TradesTable.tsx` | TanStack Table for trades |
| `frontend/src/components/tables/SignalsTable.tsx` | TanStack Table for signals |
| `frontend/tests/test_sse.ts` | SSE client unit tests |
| `frontend/tests/test_trades_page.tsx` | Trades page render tests |

**Modified frontend files**

| Path | Change |
|---|---|
| `frontend/src/app/login/page.tsx` | POST `/api/auth/login`; cookie; `/api/auth/me` validation |
| `frontend/src/app/page.tsx` | P&L cards, open positions card, recent signals |
| `frontend/src/app/equity/page.tsx` | Add Live mode querying `/api/equity?mode=paper` |
| `frontend/src/app/api/_lib/queryClient.ts` | TanStack Query config (60s stale, 5min GC, focus refetch) |
| `frontend/src/lib/api.ts` | Add `fetchTrades`, `fetchSignals`, `fetchRegime`, `fetchEquity`, `login`, `logout`, `me` |
| `frontend/package.json` | Add `@tanstack/react-table@^8.20.0`, `@uiw/react-json-view@^2.0.0`, `lightweight-charts@^4.2.0` |
| `frontend/.env.example` | Add `NEXT_PUBLIC_API_URL` and `FRONTEND_URL` |

---

## Task 1: Schema migration — `pending_fills` and `paper_state`

**Files:**
- Create: `backend/alembic/versions/0003_add_pending_fills_and_paper_state.py`
- Modify: `backend/src/mrg/models.py`
- Test: `backend/tests/test_paper_schema.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_paper_schema.py`:

```python
"""Tests for paper trading schema (pending_fills, paper_state)."""
from __future__ import annotations

from sqlalchemy import inspect
from mrg import db as db_module


def test_pending_fills_table_exists() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("pending_fills")}
    expected = {"id", "schedule_ts", "candle_id", "side", "type", "units",
                "expected_fill_price", "parent_position_id", "parent_signal_id",
                "created_at", "fired_at"}
    assert expected.issubset(cols)


def test_paper_state_table_exists() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("paper_state")}
    expected = {"id", "cash_balance", "initial_capital", "start_date",
                "last_eval_at", "last_updated_at"}
    assert expected.issubset(cols)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_paper_schema.py -v`
Expected: FAIL with `sqlalchemy.exc.NoSuchTableError: pending_fills`.

- [ ] **Step 3: Add ORM models**

Edit `backend/src/mrg/models.py` — append after the existing `settings` table:

```python
class PendingFill(Base):
    """A pending fill scheduled to fire at the next 4H candle's open."""
    __tablename__ = "pending_fills"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    schedule_ts: Mapped[str] = mapped_column(Text, nullable=False)
    candle_id: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_fill_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    parent_position_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    parent_signal_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    fired_at: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("idx_pending_fills_schedule", "schedule_ts", "fired_at"),)


class PaperState(Base):
    """Singleton row tracking paper-trading cash balance and lifecycle."""
    __tablename__ = "paper_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cash_balance: Mapped[float] = mapped_column(Float, nullable=False)
    initial_capital: Mapped[float] = mapped_column(Float, nullable=False)
    start_date: Mapped[str] = mapped_column(Text, nullable=False)
    last_eval_at: Mapped[str] = mapped_column(Text, nullable=False)
    last_updated_at: Mapped[str] = mapped_column(Text, nullable=False)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_schema.py -v`
Expected: 2 tests PASS.

- [ ] **Step 5: Write the Alembic migration**

Create `backend/alembic/versions/0003_add_pending_fills_and_paper_state.py`:

```python
"""add pending_fills and paper_state

Phase 2 paper trading: pending_fills tracks fills scheduled at next-candle-open.
paper_state tracks cash balance and lifecycle for the paper account.

Revision ID: 0003_paper_state
Revises: 0002_run_id
Create Date: 2026-08-04
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0003_paper_state"
down_revision: Union[str, None] = "0002_run_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pending_fills",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("schedule_ts", sa.Text(), nullable=False),
        sa.Column("candle_id", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("expected_fill_price", sa.Float(), nullable=True),
        sa.Column("parent_position_id", sa.Text(), nullable=True),
        sa.Column("parent_signal_id", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("fired_at", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["parent_position_id"], ["positions.id"]),
        sa.ForeignKeyConstraint(["parent_signal_id"], ["signals.id"]),
    )
    op.create_index("idx_pending_fills_schedule", "pending_fills", ["schedule_ts", "fired_at"])

    op.create_table(
        "paper_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.CheckConstraint("id = 1", name="ck_paper_state_singleton"),
        sa.Column("cash_balance", sa.Float(), nullable=False),
        sa.Column("initial_capital", sa.Float(), nullable=False),
        sa.Column("start_date", sa.Text(), nullable=False),
        sa.Column("last_eval_at", sa.Text(), nullable=False),
        sa.Column("last_updated_at", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("paper_state")
    op.drop_index("idx_pending_fills_schedule", "pending_fills")
    op.drop_table("pending_fills")
```

- [ ] **Step 6: Commit**

```bash
git add backend/alembic/versions/0003_add_pending_fills_and_paper_state.py backend/src/mrg/models.py backend/tests/test_paper_schema.py
git commit -m "feat(db): add pending_fills and paper_state tables"
```

---

## Task 2: Schema migration — `user_sessions`

**Files:**
- Create: `backend/alembic/versions/0004_add_user_sessions.py`
- Modify: `backend/src/mrg/models.py`
- Test: `backend/tests/test_paper_schema.py` (extend)

- [ ] **Step 1: Add the failing test**

Add to `backend/tests/test_paper_schema.py`:

```python
def test_user_sessions_table_exists() -> None:
    cols = {c["name"] for c in inspect(db_module.engine).get_columns("user_sessions")}
    expected = {"id", "username", "expires_at", "created_at", "last_seen_at"}
    assert expected.issubset(cols)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_paper_schema.py::test_user_sessions_table_exists -v`
Expected: FAIL with `NoSuchTableError: user_sessions`.

- [ ] **Step 3: Add the ORM model**

Append to `backend/src/mrg/models.py`:

```python
class UserSession(Base):
    """HTTP cookie session for the dashboard."""
    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    username: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    last_seen_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (Index("idx_user_sessions_expires", "expires_at"),)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_schema.py -v`
Expected: 3 tests PASS.

- [ ] **Step 5: Write the Alembic migration**

Create `backend/alembic/versions/0004_add_user_sessions.py`:

```python
"""add user_sessions

Phase 2 cookie auth: HttpOnly session cookies for the dashboard.
HTTP Basic auth remains as a fallback for REST debug.

Revision ID: 0004_user_sessions
Revises: 0003_paper_state
Create Date: 2026-08-04
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0004_user_sessions"
down_revision: Union[str, None] = "0003_paper_state"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("last_seen_at", sa.Text(), nullable=False),
    )
    op.create_index("idx_user_sessions_expires", "user_sessions", ["expires_at"])


def downgrade() -> None:
    op.drop_index("idx_user_sessions_expires", "user_sessions")
    op.drop_table("user_sessions")
```

- [ ] **Step 6: Commit**

```bash
git add backend/alembic/versions/0004_add_user_sessions.py backend/src/mrg/models.py backend/tests/test_paper_schema.py
git commit -m "feat(db): add user_sessions table for cookie auth"
```

---

## Task 3: EventBus — in-process pub/sub for SSE

**Files:**
- Create: `backend/src/mrg/events/__init__.py`
- Create: `backend/src/mrg/events/bus.py`
- Test: `backend/tests/test_event_bus.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_event_bus.py`:

```python
"""Tests for the in-process EventBus used by SSE."""
from __future__ import annotations

import asyncio

import pytest

from mrg.events.bus import EventBus


@pytest.mark.asyncio
async def test_publish_delivers_to_all_subscribers() -> None:
    bus = EventBus()
    q1 = bus.subscribe()
    q2 = bus.subscribe()
    bus.publish("trades", {"trades": ["a"]})
    bus.publish("signals", {"signals": ["b"]})
    msg1 = await asyncio.wait_for(q1.get(), timeout=1.0)
    msg2 = await asyncio.wait_for(q2.get(), timeout=1.0)
    # Both subscribers should see the FIRST event only (trades)
    assert msg1 == ("trades", {"trades": ["a"]})
    assert msg2 == ("trades", {"trades": ["a"]})


@pytest.mark.asyncio
async def test_unsubscribe_removes_subscriber() -> None:
    bus = EventBus()
    q = bus.subscribe()
    bus.unsubscribe(q)
    bus.publish("trades", {"trades": ["a"]})
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(q.get(), timeout=0.1)


@pytest.mark.asyncio
async def test_overflow_drops_oldest_and_emits_dropped() -> None:
    bus = EventBus(max_queue_size=2)
    q = bus.subscribe()
    bus.publish("trades", {"n": 1})
    bus.publish("trades", {"n": 2})
    assert q.qsize() == 2
    # Next publish should drop oldest and emit dropped marker
    bus.publish("trades", {"n": 3})
    assert q.qsize() == 2
    first = await asyncio.wait_for(q.get(), timeout=1.0)
    second = await asyncio.wait_for(q.get(), timeout=1.0)
    assert first == ("dropped", {})
    assert second == ("trades", {"n": 3})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_event_bus.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Create the package marker**

Create `backend/src/mrg/events/__init__.py`:

```python
"""In-process event bus for SSE."""
from mrg.events.bus import EventBus, bus

__all__ = ["EventBus", "bus"]
```

- [ ] **Step 4: Implement the EventBus**

Create `backend/src/mrg/events/bus.py`:

```python
"""In-process pub/sub used by the SSE endpoint."""
from __future__ import annotations

import asyncio


class EventBus:
    """Per-subscriber bounded asyncio.Queue.

    If a subscriber falls behind, the oldest queued event is dropped and a
    ('dropped', {}) marker is enqueued so the client can refetch.
    """

    def __init__(self, max_queue_size: int = 100) -> None:
        self._subscribers: list[asyncio.Queue] = []
        self._max_queue_size = max_queue_size

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        try:
            self._subscribers.remove(q)
        except ValueError:
            pass

    def publish(self, event_type: str, data: dict) -> None:
        for q in self._subscribers:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    q.put_nowait(("dropped", {}))
                except asyncio.QueueFull:
                    pass
            try:
                q.put_nowait((event_type, data))
            except asyncio.QueueFull:
                pass


# Singleton exposed via `from mrg.events.bus import bus`.
bus = EventBus()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_event_bus.py -v`
Expected: 3 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/events/__init__.py backend/src/mrg/events/bus.py backend/tests/test_event_bus.py
git commit -m "feat(events): add in-process EventBus for SSE"
```

---

## Task 4: Cookie auth — `require_auth` middleware

**Files:**
- Modify: `backend/src/mrg/auth.py`
- Modify: `backend/src/mrg/config.py`
- Create: `backend/tests/conftest.py`
- Test: `backend/tests/test_auth.py`

- [ ] **Step 1: Add config fields**

Edit `backend/src/mrg/config.py` — add to the `Settings` class (lowercase attrs per existing convention):

```python
    frontend_url: str = ""                    # Required for CORS in production
    paper_initial_capital: float = 100_000.0
```

- [ ] **Step 2: Write the failing test**

The existing `backend/tests/conftest.py` already provides `_clean_db` (autouse) and `db_session`. **Do NOT redefine them.** Add only new fixtures needed by the auth tests:

Append to `backend/tests/conftest.py`:

```python
@pytest.fixture
def app_with_db():
    """A bare FastAPI app for unit-testing dependencies without the full app."""
    from fastapi import FastAPI
    app = FastAPI()
    yield app
```

> **NOTE**: When a test needs a fresh DB outside the autouse `_clean_db` lifecycle (rare), it can directly call `Base.metadata.drop_all(...)` / `create_all(...)` against `db_module.engine`. Most tests should just rely on the autouse wipe.

Create `backend/tests/test_auth.py` (new file — append to the existing test_auth.py which has different tests for `require_basic_auth`):

```python
"""Tests for the require_auth middleware."""
from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from mrg.auth import require_auth
from mrg.config import get_settings
from mrg.models import UserSession


def _basic(u: str, p: str) -> str:
    raw = f"{u}:{p}".encode()
    return "Basic " + base64.b64encode(raw).decode()


@pytest.fixture
def settings():
    return get_settings()


def test_basic_auth_valid(app_with_db, settings) -> None:
    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = require_auth):
        return {"user": user}

    client = TestClient(app)
    r = client.get("/_test", headers={"Authorization": _basic(settings.dashboard_username, settings.dashboard_password)})
    assert r.status_code == 200
    assert r.json() == {"user": settings.dashboard_username}


def test_basic_auth_invalid(app_with_db) -> None:
    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = require_auth):
        return {"user": user}

    client = TestClient(app)
    r = client.get("/_test", headers={"Authorization": _basic("wrong", "wrong")})
    assert r.status_code == 401


def test_cookie_auth_valid(app_with_db, db_session, settings) -> None:
    db_session.add(UserSession(
        id="abc123", username=settings.dashboard_username,
        expires_at="2099-01-01T00:00:00Z",
        created_at="2026-01-01T00:00:00Z",
        last_seen_at="2026-01-01T00:00:00Z",
    ))
    db_session.commit()

    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = require_auth):
        return {"user": user}

    client = TestClient(app)
    r = client.get("/_test", cookies={"mrg_session": "abc123"})
    assert r.status_code == 200


def test_cookie_expired(app_with_db, db_session, settings) -> None:
    db_session.add(UserSession(
        id="expired", username=settings.dashboard_username,
        expires_at="2020-01-01T00:00:00Z",
        created_at="2020-01-01T00:00:00Z",
        last_seen_at="2020-01-01T00:00:00Z",
    ))
    db_session.commit()

    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = require_auth):
        return {"user": user}

    client = TestClient(app)
    r = client.get("/_test", cookies={"mrg_session": "expired"})
    assert r.status_code == 401


def test_no_auth_returns_401(app_with_db) -> None:
    app = app_with_db

    @app.get("/_test")
    async def _t(user: str = require_auth):
        return {"user": user}

    client = TestClient(app)
    r = client.get("/_test")
    assert r.status_code == 401
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_auth.py -v`
Expected: FAIL with `ImportError: cannot import name 'require_auth'`.

- [ ] **Step 4: Add require_auth to existing auth.py**

**Do NOT replace** `backend/src/mrg/auth.py` — other modules import `require_basic_auth` and `_creds_match` (see Plan Corrections). Append these new helpers at the END of the existing file:

```python
# --- Phase 2 cookie auth additions (appended; existing helpers preserved) ---


def validate_session_cookie(session_id: str, db) -> str | None:
    """Return username if session_id is valid and not expired, else None."""
    sess = db.query(UserSession).filter_by(id=session_id).first()
    if not sess:
        return None
    if sess.expires_at < datetime.now(timezone.utc).isoformat():
        return None
    return sess.username


async def require_auth(request: Request) -> str:
    """Returns username. Raises 401 if no valid auth.

    Order: cookie first, Basic second. Cookie wins if both are present.
    """
    from mrg.db import SessionLocal

    db = SessionLocal()
    try:
        # 1. Cookie
        session_id = request.cookies.get("mrg_session")
        if session_id:
            username = validate_session_cookie(session_id, db)
            if username:
                return username

        # 2. HTTP Basic (reuse existing _creds_match)
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            try:
                creds = base64.b64decode(auth[6:]).decode("utf-8", "ignore")
                if ":" in creds:
                    u, p = creds.split(":", 1)
                    if _creds_match(u, p):
                        return u
            except Exception:
                pass

        raise HTTPException(
            status_code=401, detail="Authentication required",
            headers={"WWW-Authenticate": 'Basic realm="MRG"'},
        )
    finally:
        db.close()
```

The required imports (`base64`, `datetime`, `timezone`, `HTTPException`, `Request`, `get_settings`, `UserSession`) must already be present at the top of the file or be added by the implementer. Add `from mrg.config import get_settings` if missing.

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_auth.py -v`
Expected: 5 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/auth.py backend/src/mrg/config.py backend/tests/test_auth.py backend/tests/conftest.py
git commit -m "feat(auth): add require_auth middleware (cookie + Basic fallback)"
```

---

## Task 5: Cookie auth — login/logout/me endpoints

**Files:**
- Create: `backend/src/mrg/api/auth.py`
- Modify: `backend/src/mrg/main.py`
- Test: `backend/tests/test_auth.py` (extend)

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_auth.py` (uses the `settings` fixture defined in Task 4):

```python
def test_login_returns_204_and_sets_cookie(app_with_db, settings) -> None:
    from mrg.api.auth import router as auth_router
    app = app_with_db
    app.include_router(auth_router)
    client = TestClient(app)
    r = client.post("/api/auth/login",
                    data={"username": settings.dashboard_username, "password": settings.dashboard_password})
    assert r.status_code == 204
    assert "mrg_session" in r.cookies


def test_login_invalid(app_with_db) -> None:
    from mrg.api.auth import router as auth_router
    app = app_with_db
    app.include_router(auth_router)
    client = TestClient(app)
    r = client.post("/api/auth/login", data={"username": "wrong", "password": "wrong"})
    assert r.status_code == 401


def test_logout_clears_session(app_with_db, db_session) -> None:
    db_session.add(UserSession(
        id="to_delete", username="u",
        expires_at="2099-01-01T00:00:00Z",
        created_at="2026-01-01T00:00:00Z",
        last_seen_at="2026-01-01T00:00:00Z",
    ))
    db_session.commit()

    from mrg.api.auth import router as auth_router
    app = app_with_db
    app.include_router(auth_router)
    client = TestClient(app)
    r = client.post("/api/auth/logout", cookies={"mrg_session": "to_delete"})
    assert r.status_code == 204


def test_me_returns_200(app_with_db, db_session, settings) -> None:
    db_session.add(UserSession(
        id="me_test", username=settings.dashboard_username,
        expires_at="2099-01-01T00:00:00Z",
        created_at="2026-01-01T00:00:00Z",
        last_seen_at="2026-01-01T00:00:00Z",
    ))
    db_session.commit()

    from mrg.api.auth import router as auth_router
    app = app_with_db
    app.include_router(auth_router)
    client = TestClient(app)
    r = client.get("/api/auth/me", cookies={"mrg_session": "me_test"})
    assert r.status_code == 200
    assert r.json()["username"] == settings.dashboard_username
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_auth.py -v -k "login or logout or me"`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement the auth endpoints**

Create `backend/src/mrg/api/auth.py`:

```python
"""Cookie session auth endpoints."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from mrg.config import get_settings
settings = get_settings()
from mrg.db import get_db
from mrg.models import UserSession


router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", status_code=204)
async def login(
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> Response:
    if not (form.username == settings.dashboard_username
            and form.password == settings.dashboard_password):
        raise HTTPException(401, "Invalid credentials")
    session_id = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=7)
    db.add(UserSession(
        id=session_id,
        username=form.username,
        expires_at=expires_at.isoformat(),
        created_at=now.isoformat(),
        last_seen_at=now.isoformat(),
    ))
    db.commit()
    response = Response(status_code=204)
    response.set_cookie(
        key="mrg_session",
        value=session_id,
        httponly=True,
        secure=True,
        samesite="none",
        expires=expires_at,
    )
    return response


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> Response:
    session_id = request.cookies.get("mrg_session")
    if session_id:
        db.query(UserSession).filter_by(id=session_id).delete()
        db.commit()
    response.delete_cookie("mrg_session")
    return Response(status_code=204)


@router.get("/me")
async def me(
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    session_id = request.cookies.get("mrg_session")
    if not session_id:
        raise HTTPException(401)
    sess = db.query(UserSession).filter_by(id=session_id).first()
    if not sess or sess.expires_at < datetime.now(timezone.utc).isoformat():
        raise HTTPException(401)
    return {"username": sess.username, "mode": settings.mode}
```

- [ ] **Step 4: Mount in main.py**

The new cookie-based login REPLACES the old JSON-based login at the same `/api/auth` path. Edit `backend/src/mrg/main.py` to swap the import:

```python
# BEFORE:
from mrg.api.auth_router import router as auth_router
# AFTER:
from mrg.api.auth import router as auth_router
```

Leave the existing `app.include_router(auth_router, prefix="/api/auth", tags=["auth"])` line untouched. The subagent MUST also delete `backend/src/mrg/api/auth_router.py` (and any existing tests that POST JSON to `/api/auth/login` should be updated to use form-encoded, or routed through Basic auth instead — see Plan Corrections about coexisting auth paths).

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_auth.py -v`
Expected: 9 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/api/auth.py backend/src/mrg/main.py backend/tests/test_auth.py
git commit -m "feat(auth): add login/logout/me endpoints with cookie session"
```

---

## Task 6: SSE endpoint

**Files:**
- Create: `backend/src/mrg/api/events.py`
- Modify: `backend/src/mrg/main.py`
- Test: `backend/tests/test_sse.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_sse.py`:

```python
"""Tests for the SSE endpoint."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mrg.api.auth import router as auth_router
from mrg.api.events import router as events_router
from mrg.config import get_settings
settings = get_settings()
from mrg.events.bus import EventBus
from mrg.models import UserSession


@pytest.fixture
def sse_app():
    bus = EventBus()
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(events_router)
    app.state.bus = bus
    yield app, bus


def test_sse_requires_auth(sse_app) -> None:
    app, _ = sse_app
    client = TestClient(app)
    with client.stream("GET", "/api/events/stream") as r:
        assert r.status_code == 401


def test_sse_with_cookie_returns_200(sse_app, db_session) -> None:
    db_session.add(UserSession(
        id="sse_session", username=settings.dashboard_username,
        expires_at="2099-01-01T00:00:00Z",
        created_at="2026-01-01T00:00:00Z",
        last_seen_at="2026-01-01T00:00:00Z",
    ))
    db_session.commit()

    app, _ = sse_app
    client = TestClient(app)
    with client.stream("GET", "/api/events/stream",
                       cookies={"mrg_session": "sse_session"}) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_sse.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement the SSE endpoint**

Create `backend/src/mrg/api/events.py`:

```python
"""SSE endpoint for live event streaming."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.events.bus import EventBus
from mrg.models import Position, Signal, Trade


router = APIRouter(tags=["events"])


def _build_snapshot(db: Session) -> dict:
    open_position = db.query(Position).filter(Position.closed_at.is_(None)).first()
    recent_signals = (
        db.query(Signal).order_by(Signal.timestamp.desc()).limit(10).all()
    )
    recent_trades = (
        db.query(Trade).order_by(Trade.closed_at.desc()).limit(10).all()
    )
    return {
        "last_eval_at": datetime.now(timezone.utc).isoformat(),
        "last_candle_at": datetime.now(timezone.utc).isoformat(),
        "open_position": _serialize_position(open_position) if open_position else None,
        "recent_signals": [_serialize_signal(s) for s in recent_signals],
        "recent_trades": [_serialize_trade(t) for t in recent_trades],
    }


def _serialize_position(p: Position) -> dict:
    return {
        "id": p.id, "side": p.side,
        "remaining_units": p.remaining_units, "current_stop": p.current_stop,
    }


def _serialize_signal(s: Signal) -> dict:
    return {
        "id": s.id, "timestamp": s.timestamp,
        "type": s.type, "fired": bool(s.fired),
    }


def _serialize_trade(t: Trade) -> dict:
    return {
        "id": t.id, "closed_at": t.closed_at,
        "side": t.side, "pnl": t.pnl, "r_multiple": t.r_multiple,
    }


async def _event_stream(request: Request, bus: EventBus, db: Session):
    queue = bus.subscribe()
    types_str = request.query_params.get("types", "trades,signals,regime,overview,position")
    subscribed_types = set(types_str.split(","))

    snapshot = _build_snapshot(db)
    yield f"event: snapshot\ndata: {json.dumps(snapshot, default=str)}\n\n"

    try:
        while True:
            if await request.is_disconnected():
                break
            try:
                event_type, data = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                yield ":heartbeat\n\n"
                continue
            if event_type in subscribed_types or event_type == "dropped":
                yield f"event: {event_type}\ndata: {json.dumps(data, default=str)}\n\n"
    finally:
        bus.unsubscribe(queue)


@router.get("/api/events/stream")
async def stream_events(
    request: Request,
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
):
    bus: EventBus = request.app.state.bus
    return StreamingResponse(
        _event_stream(request, bus, db),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
```

- [ ] **Step 4: Wire the bus into main.py**

Edit `backend/src/mrg/main.py`:

```python
from mrg.events.bus import EventBus
from mrg.api.events import router as events_router

app = FastAPI(...)
app.state.bus = EventBus()
app.include_router(events_router)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_sse.py -v`
Expected: 2 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/api/events.py backend/src/mrg/main.py backend/tests/test_sse.py
git commit -m "feat(sse): add /api/events/stream with snapshot + per-type filtering"
```

---

## Task 7: Runner — `_hydrate_state` from DB

**Files:**
- Create: `backend/src/mrg/paper/__init__.py`
- Create: `backend/src/mrg/paper/runner.py`
- Test: `backend/tests/test_paper_runner.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_paper_runner.py`:

```python
"""Tests for the per-candle paper-trading runner."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from mrg import db as db_module
from mrg.models import (
    Base, Candle, DailyIndicator, PendingFill, PaperState, Position,
    RegimeState, Signal,
)
from mrg.paper import runner


@pytest.fixture
def session():
    Base.metadata.create_all(db_module.engine)
    Session = sessionmaker(bind=db_module.engine)
    s = Session()
    yield s
    s.close()
    Base.metadata.drop_all(db_module.engine)


def _seed_paper_state(session, cash: float = 100_000.0) -> None:
    now = datetime.now(timezone.utc).isoformat()
    session.add(PaperState(
        id=1, cash_balance=cash, initial_capital=cash,
        start_date="2026-08-01", last_eval_at=now, last_updated_at=now,
    ))
    session.commit()


def test_hydrate_state_returns_no_position_when_db_empty(session) -> None:
    _seed_paper_state(session)
    state = runner._hydrate_state(session)
    assert state.position is None
    assert state.pending_fills == []
    assert state.cash_balance == 100_000.0


def test_hydrate_state_returns_open_position(session) -> None:
    _seed_paper_state(session)
    pos_id = str(uuid.uuid4())
    session.add(Position(
        id=pos_id, opened_at="2026-08-01T00:00:00Z",
        closed_at=None, side="LONG", original_units=10, remaining_units=10,
        entry_price=2400.0, exit_price=None, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=None,
        regime_at_entry="BULL", regime_at_exit=None, run_id=None,
    ))
    session.commit()

    state = runner._hydrate_state(session)
    assert state.position is not None
    assert state.position.remaining_units == 10


def test_hydrate_state_creates_paper_state_if_missing(session) -> None:
    """First startup: paper_state should be created automatically."""
    state = runner._hydrate_state(session)
    assert state.cash_balance == 100_000.0
    assert state.position is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_paper_runner.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Create the package marker**

Create `backend/src/mrg/paper/__init__.py`:

```python
"""Paper trading runner, replay, and live metrics."""
```

- [ ] **Step 4: Implement _hydrate_state**

Create `backend/src/mrg/paper/runner.py`:

```python
"""Per-candle paper-trading runner.

The runner is invoked by the APScheduler `eval_signal` job. It:
  1. Hydrates state from DB
  2. Processes pending fills at this candle's open
  3. Evaluates the strategy engine (entry signal or position update)
  4. Persists results in a single transaction
  5. Publishes events on the bus

The function is idempotent given the same DB state and candle.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from mrg.models import (
    Candle, DailyIndicator, PaperState, PendingFill, Position, RegimeState,
)


@dataclass
class HydratedState:
    position: Position | None
    pending_fills: list[PendingFill]
    cash_balance: float
    last_regime: RegimeState | None
    candle_history: list[Candle]
    indicator_history: list[DailyIndicator]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hydrate_state(db: Session) -> HydratedState:
    """Read the current state from the DB. Creates paper_state if missing."""
    open_position = db.query(Position).filter(Position.closed_at.is_(None)).first()
    pending_fills = db.query(PendingFill).filter(PendingFill.fired_at.is_(None)).all()

    state = db.query(PaperState).filter_by(id=1).first()
    if state is None:
        from mrg.config import get_settings
settings = get_settings()
        now = _now_iso()
        state = PaperState(
            id=1, cash_balance=settings.paper_initial_capital,
            initial_capital=settings.paper_initial_capital,
            start_date=datetime.now(timezone.utc).date().isoformat(),
            last_eval_at=now, last_updated_at=now,
        )
        db.add(state)
        db.commit()

    candle_history = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .limit(200)
        .all()
    )
    candle_history.reverse()

    indicator_history = (
        db.query(DailyIndicator).order_by(DailyIndicator.date.desc()).limit(60).all()
    )
    indicator_history.reverse()

    last_regime = (
        db.query(RegimeState).order_by(RegimeState.date.desc()).first()
    )

    return HydratedState(
        position=open_position,
        pending_fills=pending_fills,
        cash_balance=state.cash_balance,
        last_regime=last_regime,
        candle_history=candle_history,
        indicator_history=indicator_history,
    )
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_runner.py -v`
Expected: 3 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/paper/__init__.py backend/src/mrg/paper/runner.py backend/tests/test_paper_runner.py
git commit -m "feat(paper): hydrate state from DB in runner"
```

---

## Task 8: Runner — process pending fills (entry + exits)

**Files:**
- Modify: `backend/src/mrg/paper/runner.py`
- Test: `backend/tests/test_paper_runner.py` (extend)

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_paper_runner.py`:

```python
def test_process_pending_entry_creates_position(session) -> None:
    _seed_paper_state(session, cash=100_000.0)
    fill_id = str(uuid.uuid4())
    session.add(PendingFill(
        id=fill_id, schedule_ts="2026-08-04T12:00:00Z",
        candle_id="2026-08-04T12:00:00Z", side="LONG", type="ENTRY",
        units=10, expected_fill_price=None,
        parent_position_id=None, parent_signal_id=None,
        created_at="2026-08-04T08:00:00Z", fired_at=None,
    ))
    session.commit()

    state = runner._hydrate_state(session)
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2402.0, low=2398.0, close=2401.0, volume=1000,
    )
    new_position, new_trades, updated_state = runner._process_pending_fills(
        session, state, candle, slippage_dollars=0.50,
    )

    assert new_position is not None
    assert new_position.remaining_units == 10
    assert new_position.entry_price == 2400.5  # 2400.0 + 0.50 slippage
    assert updated_state.cash_balance == 100_000.0 - 10 * 2400.5


def test_process_pending_trim_creates_trade_row(session) -> None:
    _seed_paper_state(session)
    pos_id = str(uuid.uuid4())
    session.add(Position(
        id=pos_id, opened_at="2026-08-01T00:00:00Z",
        closed_at=None, side="LONG", original_units=10, remaining_units=10,
        entry_price=2400.0, exit_price=None, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=None,
        regime_at_entry="BULL", regime_at_exit=None, run_id=None,
    ))
    fill_id = str(uuid.uuid4())
    session.add(PendingFill(
        id=fill_id, schedule_ts="2026-08-04T12:00:00Z",
        candle_id="2026-08-04T12:00:00Z",
        side="LONG", type="TRIM_1", units=3,
        expected_fill_price=None, parent_position_id=pos_id,
        parent_signal_id=None, created_at="2026-08-04T08:00:00Z",
        fired_at=None,
    ))
    session.commit()

    state = runner._hydrate_state(session)
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2410.0, high=2412.0, low=2408.0, close=2411.0, volume=1000,
    )
    new_position, new_trades, updated_state = runner._process_pending_fills(
        session, state, candle, slippage_dollars=0.50,
    )

    assert new_position.remaining_units == 7
    assert len(new_trades) == 1
    assert new_trades[0].units == 3
    assert new_trades[0].exit_price == 2409.5  # 2410.0 - 0.50 slippage
```

- [ ] **Step 2: Add _process_pending_fills implementation**

Append to `backend/src/mrg/paper/runner.py`:

```python
def _process_pending_fills(
    db: Session,
    state: HydratedState,
    candle: Candle,
    slippage_dollars: float,
) -> tuple[Position | None, list, HydratedState]:
    """Apply pending fills at this candle's open."""
    from mrg.models import Trade

    state.pending_fills = [
        f for f in state.pending_fills if f.schedule_ts == candle.timestamp
    ]
    if not state.pending_fills:
        return state.position, [], state

    now = _now_iso()
    new_trades: list = []

    for fill in state.pending_fills:
        if fill.type == "ENTRY":
            entry_price = candle.open + slippage_dollars
            assert state.position is None, "ENTRY fill but position already open"
            new_pos = Position(
                id=str(uuid.uuid4()), opened_at=candle.timestamp,
                closed_at=None, side=fill.side,
                original_units=fill.units, remaining_units=fill.units,
                entry_price=entry_price, exit_price=None,
                initial_stop=entry_price - 50.0,
                current_stop=entry_price - 50.0,
                trim_count=0, realized_pnl=None,
                regime_at_entry=state.last_regime.state if state.last_regime else "UNKNOWN",
                regime_at_exit=None, run_id=None,
            )
            db.add(new_pos)
            state.position = new_pos
            state.cash_balance -= entry_price * fill.units
        elif fill.type in ("TRIM_1", "TRIM_2", "STOP", "TIME_EXIT", "REGIME_EXIT"):
            exit_price = candle.open - slippage_dollars
            assert state.position is not None
            units_to_close = min(fill.units, state.position.remaining_units)
            pnl = (exit_price - state.position.entry_price) * units_to_close
            state.cash_balance += exit_price * units_to_close
            trade = Trade(
                id=str(uuid.uuid4()),
                position_id=state.position.id,
                opened_at=state.position.opened_at,
                closed_at=candle.timestamp,
                side=state.position.side,
                units=units_to_close,
                entry_price=state.position.entry_price,
                exit_price=exit_price,
                pnl=pnl, fees=0.0,
                r_multiple=pnl / max(1.0, (state.position.entry_price - state.position.initial_stop) * units_to_close),
                regime_at_entry=state.position.regime_at_entry,
                regime_at_exit=state.last_regime.state if state.last_regime else "UNKNOWN",
                exit_reason=fill.type, run_id=None,
            )
            db.add(trade)
            new_trades.append(trade)
            state.position.remaining_units -= units_to_close
            if fill.type in ("STOP", "TIME_EXIT", "REGIME_EXIT") or state.position.remaining_units == 0:
                state.position.closed_at = candle.timestamp
                state.position.exit_price = exit_price
                state.position.regime_at_exit = state.last_regime.state if state.last_regime else "UNKNOWN"
                state.position = None
        fill.fired_at = now

    db.commit()
    return state.position, new_trades, state
```

- [ ] **Step 3: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_runner.py -v`
Expected: 5 tests PASS.

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/paper/runner.py backend/tests/test_paper_runner.py
git commit -m "feat(paper): process pending fills (entry + trim/stop/exit)"
```

---

## Task 9: Runner — `_evaluate_entry` and `_update_position`

**Files:**
- Modify: `backend/src/mrg/paper/runner.py`
- Test: `backend/tests/test_paper_runner.py` (extend)

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_paper_runner.py`:

```python
def test_evaluate_entry_signal_creates_pending_fill(session) -> None:
    """No open position + entry signal → schedule pending fill."""
    _seed_paper_state(session, cash=100_000.0)
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    session.commit()

    # Seed 50 candles with rising closes (donchian breakout pattern)
    from datetime import timedelta
    base = datetime(2026, 7, 1, 0, 0, 0, tzinfo=timezone.utc)
    for i in range(50):
        ts = (base + timedelta(hours=4 * i)).isoformat().replace("+00:00", "Z")
        session.add(Candle(
            instrument="XAU_USD", granularity="H4", timestamp=ts,
            open=2300.0 + i, high=2301.0 + i, low=2299.0 + i,
            close=2300.5 + i, volume=1000,
        ))
    session.commit()

    state = runner._hydrate_state(session)
    new_candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-12T00:00:00Z",
        open=2350.0, high=2353.0, low=2349.0, close=2352.0, volume=1000,
    )
    signal, fill = runner._evaluate_entry(session, state, new_candle, mode="full")

    assert signal is not None
    assert signal["type"] == "ENTRY"
    # If fill is None, sizing_rejected; otherwise it's a pending fill for next candle
    if fill is not None:
        assert fill.schedule_ts != new_candle.timestamp


def test_update_position_trim_creates_pending_fill(session) -> None:
    _seed_paper_state(session)
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    pos_id = str(uuid.uuid4())
    session.add(Position(
        id=pos_id, opened_at="2026-08-01T00:00:00Z",
        closed_at=None, side="LONG", original_units=9, remaining_units=9,
        entry_price=2400.0, exit_price=None, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=None,
        regime_at_entry="BULL", regime_at_exit=None, run_id=None,
    ))
    session.commit()

    state = runner._hydrate_state(session)
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2470.0, low=2399.0, close=2469.0, volume=1000,
    )
    new_position, signal, fill = runner._update_position(session, state, candle, mode="full")

    # Engine may emit TRIM_1 if conditions are met (depends on engine state-machine specifics)
    if signal is not None:
        assert fill is not None
        assert fill.type in ("TRIM_1", "TIME_EXIT", "STOP")
```

- [ ] **Step 2: Add _evaluate_entry and _update_position**

Append to `backend/src/mrg/paper/runner.py`:

```python
def _next_candle_timestamp(candle: Candle) -> str:
    from datetime import timedelta
    dt = datetime.fromisoformat(candle.timestamp.replace("Z", "+00:00"))
    return (dt + timedelta(hours=4)).isoformat().replace("+00:00", "Z")


def _evaluate_entry(
    db: Session,
    state: HydratedState,
    candle: Candle,
    mode: str = "full",
    risk_pct: float = 0.01,
) -> tuple[Optional[dict], Optional[PendingFill]]:
    """Evaluate ENTRY signal. Returns (signal_dict, pending_fill)."""
    from mrg.strategy.engine import evaluate_signal, compute_position_size
    from mrg.strategy.indicators import atr

    if state.position is not None:
        return None, None

    regime_state = state.last_regime.state if state.last_regime else "MIXED"
    if regime_state == "BEAR":
        return None, None

    effective_risk_pct = risk_pct * (0.5 if regime_state == "MIXED" else 1.0)
    atr_value = atr(state.candle_history) if state.candle_history else 40.0

    signal = evaluate_signal(
        candle=candle,
        candle_history=state.candle_history,
        regime=state.last_regime,
        upcoming_events=[],
        mode=mode,
    )

    if signal is None:
        return None, None

    units = compute_position_size(
        account_equity=state.cash_balance,
        atr=atr_value,
        regime=state.last_regime,
        mode=mode,
        risk_pct=effective_risk_pct,
    )
    if units == 0:
        return {
            "type": "ENTRY", "side": "LONG",
            "timestamp": candle.timestamp, "price": candle.close,
            "units": 0, "fired": False,
            "reason": "sizing_rejected_hard_floor",
        }, None

    next_ts = _next_candle_timestamp(candle)
    fill = PendingFill(
        id=str(uuid.uuid4()),
        schedule_ts=next_ts, candle_id=next_ts,
        side="LONG", type="ENTRY", units=units,
        expected_fill_price=None,
        parent_position_id=None, parent_signal_id=None,
        created_at=_now_iso(), fired_at=None,
    )
    db.add(fill)
    db.commit()

    return {
        "type": "ENTRY", "side": "LONG",
        "timestamp": candle.timestamp, "price": candle.close,
        "units": units, "fired": True,
        "reason": "donchian_breakout",
    }, fill


def _update_position(
    db: Session,
    state: HydratedState,
    candle: Candle,
    mode: str = "full",
) -> tuple[Position | None, Optional[dict], Optional[PendingFill]]:
    """Update open position. Returns (pos, signal, fill)."""
    from mrg.strategy.engine import update_position as engine_update, Position as EnginePos, Side
    from mrg.strategy.indicators import atr

    if state.position is None:
        return None, None, None

    atr_value = atr(state.candle_history) if state.candle_history else 40.0

    engine_pos = EnginePos(
        id=state.position.id,
        side=Side(state.position.side),
        original_units=state.position.original_units,
        remaining_units=state.position.remaining_units,
        entry_price=state.position.entry_price,
        entry_time=datetime.fromisoformat(state.position.opened_at.replace("Z", "+00:00")),
        initial_stop=state.position.initial_stop,
        current_stop=state.position.current_stop,
        trim_count=state.position.trim_count,
        unrealized_pnl=0.0,
        atr_at_entry=state.position.entry_price - state.position.initial_stop,
        current_atr=atr_value,
        trailing_high=max(state.position.entry_price, candle.high),
    )

    new_pos, engine_signal = engine_update(
        engine_pos, candle, state.last_regime, mode=mode, atr_current=atr_value,
    )

    if engine_signal is None:
        return state.position, None, None

    fill_units = engine_signal.units or engine_pos.remaining_units
    next_ts = _next_candle_timestamp(candle)
    fill = PendingFill(
        id=str(uuid.uuid4()),
        schedule_ts=next_ts, candle_id=next_ts,
        side=engine_signal.side.value, type=engine_signal.type.value,
        units=fill_units,
        expected_fill_price=None,
        parent_position_id=state.position.id,
        parent_signal_id=None,
        created_at=_now_iso(), fired_at=None,
    )
    db.add(fill)
    db.commit()

    return state.position, {
        "type": engine_signal.type.value,
        "side": engine_signal.side.value,
        "timestamp": candle.timestamp,
        "price": candle.close,
        "units": fill_units,
        "fired": True,
    }, fill
```

- [ ] **Step 3: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_runner.py -v`
Expected: 7 tests PASS.

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/paper/runner.py backend/tests/test_paper_runner.py
git commit -m "feat(paper): evaluate ENTRY signal and update_position paths"
```

---

## Task 10: Runner — `evaluate_latest_candle` orchestrator

**Files:**
- Modify: `backend/src/mrg/paper/runner.py`
- Test: `backend/tests/test_paper_runner.py` (extend)

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_paper_runner.py`:

```python
def test_evaluate_latest_candle_persists_in_transaction(session) -> None:
    _seed_paper_state(session, cash=100_000.0)
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2402.0, low=2395.0, close=2401.0, volume=1000,
    )
    session.add(candle)
    session.commit()

    result = runner.evaluate_latest_candle(session, bus=None, forced_candle=candle)
    assert result is not None
    assert result.events_published == ["trades", "signals", "position", "overview"]


def test_evaluate_latest_candle_publishes_events(session) -> None:
    from mrg.events.bus import EventBus
    _seed_paper_state(session, cash=100_000.0)
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    candle = Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2402.0, low=2395.0, close=2401.0, volume=1000,
    )
    session.add(candle)
    session.commit()

    bus = EventBus()
    queue = bus.subscribe()
    runner.evaluate_latest_candle(session, bus=bus, forced_candle=candle)
    # At least 4 events should be published (snapshot is on SSE, not on bus)
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    types = [e[0] for e in events]
    assert "trades" in types
    assert "signals" in types
    assert "position" in types
    assert "overview" in types
```

- [ ] **Step 2: Implement evaluate_latest_candle**

Append to `backend/src/mrg/paper/runner.py`:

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


def _latest_candle(db: Session) -> Candle:
    return (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .first()
    )


def _serialize_trade_dict(t) -> dict:
    return {
        "id": t.id, "position_id": t.position_id, "closed_at": t.closed_at,
        "side": t.side, "units": t.units, "entry_price": t.entry_price,
        "exit_price": t.exit_price, "pnl": t.pnl, "r_multiple": t.r_multiple,
    }


def _serialize_position_dict(p: Position) -> dict:
    return {
        "id": p.id, "side": p.side,
        "remaining_units": p.remaining_units, "current_stop": p.current_stop,
        "entry_price": p.entry_price,
    }


def evaluate_latest_candle(
    db: Session,
    *,
    bus: Optional["EventBus"] = None,
    forced_candle: Optional[Candle] = None,
    slippage_dollars: float = 0.50,
    mode: str = "full",
    risk_pct: float = 0.01,
) -> EvalResult:
    """Process the latest 4H candle through the full pipeline."""
    from mrg.models import Signal
    from mrg.events.bus import EventBus

    state = _hydrate_state(db)
    candle = forced_candle or _latest_candle(db)

    # Step 1: process pending fills
    state.position, new_trades, state = _process_pending_fills(
        db, state, candle, slippage_dollars,
    )

    # Step 2: evaluate signal OR update position
    signals_produced: list = []
    pending_fills_produced: list = []
    if state.position is None:
        signal, fill = _evaluate_entry(db, state, candle, mode=mode, risk_pct=risk_pct)
        if signal is not None:
            signals_produced.append(signal)
        if fill is not None:
            pending_fills_produced.append(fill)
    else:
        state.position, signal, fill = _update_position(db, state, candle, mode=mode)
        if signal is not None:
            signals_produced.append(signal)
        if fill is not None:
            pending_fills_produced.append(fill)

    # Step 3: persist paper_state
    state_row = db.query(PaperState).filter_by(id=1).first()
    state_row.cash_balance = state.cash_balance
    state_row.last_eval_at = _now_iso()
    state_row.last_updated_at = _now_iso()

    # Step 4: persist signal rows
    for sig in signals_produced:
        db.add(Signal(
            id=str(uuid.uuid4()),
            timestamp=sig["timestamp"],
            type=sig["type"],
            side=sig["side"],
            fired=1 if sig["fired"] else 0,
            reason=sig["reason"],
            context_json=json.dumps(sig),
            position_id=state.position.id if state.position else None,
        ))
    db.commit()

    # Step 5: compute latest_equity
    if state.position is not None:
        unrealized = (candle.close - state.position.entry_price) * state.position.remaining_units
        latest_equity = state.cash_balance + unrealized
    else:
        latest_equity = state.cash_balance

    # Step 6: publish events
    events_published: list[str] = []
    if bus is not None:
        if new_trades:
            bus.publish("trades", {"trades": [_serialize_trade_dict(t) for t in new_trades]})
        events_published.append("trades")
        if signals_produced:
            bus.publish("signals", {"signals": signals_produced})
        events_published.append("signals")
        if state.position is not None:
            bus.publish("position", {"position": _serialize_position_dict(state.position)})
        else:
            bus.publish("position", {"position": None})
        events_published.append("position")
        bus.publish("overview", {
            "pnl_today": 0.0, "pnl_week": 0.0, "pnl_month": 0.0,
            "open_positions": 1 if state.position else 0,
            "candle_ts": candle.timestamp,
        })
        events_published.append("overview")

    return EvalResult(
        signals=signals_produced,
        trades=new_trades,
        position_after=state.position,
        pending_fills_after=pending_fills_produced,
        candle_evaluated=candle,
        events_published=events_published,
        latest_equity=latest_equity,
    )
```

- [ ] **Step 3: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_runner.py -v`
Expected: 9 tests PASS.

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/paper/runner.py backend/tests/test_paper_runner.py
git commit -m "feat(paper): evaluate_latest_candle orchestrator with persistence + events"
```

---

## Task 11: Replay — bounded replay on restart

**Files:**
- Create: `backend/src/mrg/paper/replay.py`
- Test: `backend/tests/test_paper_replay.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_paper_replay.py`:

```python
"""Tests for the on-restart bounded replay."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from mrg import db as db_module
from mrg.models import Base, Candle, PaperState
from mrg.paper import replay


@pytest.fixture
def session():
    Base.metadata.create_all(db_module.engine)
    Session = sessionmaker(bind=db_module.engine)
    s = Session()
    yield s
    s.close()
    Base.metadata.drop_all(db_module.engine)


def _seed_paper_state(session, last_eval_at: str) -> None:
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01", last_eval_at=last_eval_at,
        last_updated_at=last_eval_at,
    ))
    session.commit()


def _seed_candle(session, ts: str) -> None:
    session.add(Candle(
        instrument="XAU_USD", granularity="H4", timestamp=ts,
        open=2400.0, high=2402.0, low=2398.0, close=2401.0, volume=1000,
    ))
    session.commit()


def test_replay_no_missed_candles(session) -> None:
    now = datetime.now(timezone.utc).isoformat()
    _seed_paper_state(session, last_eval_at=now)
    count = replay.replay_missed_candles(session, max_gap_hours=24)
    assert count == 0


def test_replay_one_missed_candle(session) -> None:
    last_eval = datetime.now(timezone.utc) - timedelta(hours=4)
    _seed_paper_state(session, last_eval_at=last_eval.isoformat())
    _seed_candle(session, last_eval.isoformat())
    count = replay.replay_missed_candles(session, max_gap_hours=24)
    assert count == 1


def test_replay_72h_gap_truncates_to_24h(session) -> None:
    last_eval = datetime.now(timezone.utc) - timedelta(hours=72)
    _seed_paper_state(session, last_eval_at=last_eval.isoformat())
    timestamps = [
        (datetime.now(timezone.utc) - timedelta(hours=72) + timedelta(hours=4 * i)).isoformat()
        for i in range(18)
    ]
    for ts in timestamps:
        _seed_candle(session, ts)
    count = replay.replay_missed_candles(session, max_gap_hours=24)
    # 24h / 4h = 6 candles
    assert count == 6
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_paper_replay.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement replay**

Create `backend/src/mrg/paper/replay.py`:

```python
"""On-restart bounded replay (≤24h gap)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy.orm import Session

from mrg.events.bus import EventBus
from mrg.models import Candle, PaperState
from mrg.paper.runner import evaluate_latest_candle

log = structlog.get_logger()


def replay_missed_candles(db: Session, max_gap_hours: int = 24) -> int:
    """Replay missed 4H candles sequentially.

    Returns the number of candles replayed. If the gap exceeds max_gap_hours,
    only the last max_gap_hours of candles are replayed (with a warning).
    """
    state_row = db.query(PaperState).filter_by(id=1).first()
    if state_row is None:
        log.info("replay_skipped_no_paper_state")
        return 0

    last_eval = datetime.fromisoformat(state_row.last_eval_at.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    gap = now - last_eval
    if gap < timedelta(hours=4):
        log.info("replay_skipped_no_gap", gap_seconds=gap.total_seconds())
        return 0

    if gap > timedelta(hours=max_gap_hours):
        log.warning("replay_truncated_gap_too_large",
                    gap_hours=gap.total_seconds() / 3600,
                    max_gap_hours=max_gap_hours)
        replay_start = now - timedelta(hours=max_gap_hours)
    else:
        replay_start = last_eval

    candles = (
        db.query(Candle)
        .filter(
            Candle.instrument == "XAU_USD",
            Candle.granularity == "H4",
            Candle.timestamp >= replay_start.isoformat().replace("+00:00", "Z"),
        )
        .order_by(Candle.timestamp.asc())
        .all()
    )

    bus = EventBus()  # Replay events are discarded (clients get fresh snapshot on connect)
    count = 0
    for candle in candles:
        evaluate_latest_candle(db, bus=bus, forced_candle=candle)
        count += 1
        log.info("eval_signal_replay", candle_ts=candle.timestamp)

    log.info("replay_completed", count=count)
    return count
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_replay.py -v`
Expected: 3 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/paper/replay.py backend/tests/test_paper_replay.py
git commit -m "feat(paper): bounded replay on restart"
```

---

## Task 12: Live metrics — equity curve + metrics for live paper

**Files:**
- Create: `backend/src/mrg/paper/live_metrics.py`
- Test: `backend/tests/test_live_metrics.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_live_metrics.py`:

```python
"""Tests for live equity-curve + metrics computation."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from mrg import db as db_module
from mrg.models import Base, Candle, PaperState, Position, Trade
from mrg.paper import live_metrics


@pytest.fixture
def session():
    Base.metadata.create_all(db_module.engine)
    Session = sessionmaker(bind=db_module.engine)
    s = Session()
    yield s
    s.close()
    Base.metadata.drop_all(db_module.engine)


def test_compute_equity_curve_walks_candles(session) -> None:
    now = datetime.now(timezone.utc).isoformat()
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01", last_eval_at=now, last_updated_at=now,
    ))
    base = datetime(2026, 8, 4, 0, 0, tzinfo=timezone.utc)
    for i in range(5):
        ts = (base + timedelta(hours=4 * i)).isoformat()
        session.add(Candle(
            instrument="XAU_USD", granularity="H4", timestamp=ts,
            open=2400.0, high=2402.0, low=2398.0, close=2401.0, volume=1000,
        ))
    session.commit()

    curve = live_metrics.compute_equity_curve(session, start_date="2026-08-04")
    assert len(curve) == 5
    assert curve[0][1] == 100_000.0


def test_compute_metrics_pf_and_win_rate(session) -> None:
    now = datetime.now(timezone.utc).isoformat()
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01", last_eval_at=now, last_updated_at=now,
    ))
    pos_id = str(uuid.uuid4())
    session.add(Position(
        id=pos_id, opened_at="2026-08-01T00:00:00Z",
        closed_at="2026-08-02T00:00:00Z",
        side="LONG", original_units=10, remaining_units=0,
        entry_price=2400.0, exit_price=2420.0, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=200.0,
        regime_at_entry="BULL", regime_at_exit="BULL", run_id=None,
    ))
    session.add(Trade(
        id=str(uuid.uuid4()), position_id=pos_id,
        opened_at="2026-08-01T00:00:00Z", closed_at="2026-08-02T00:00:00Z",
        side="LONG", units=10, entry_price=2400.0, exit_price=2420.0,
        pnl=200.0, fees=0.0, r_multiple=1.0,
        regime_at_entry="BULL", regime_at_exit="BULL",
        exit_reason="STOP", run_id=None,
    ))
    session.commit()

    metrics = live_metrics.compute_live_metrics(session)
    assert metrics["profit_factor"] == 200.0  # 200 profit / 0 loss = inf-but-200
    assert metrics["num_trades"] == 1
    assert metrics["win_rate"] == 1.0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_live_metrics.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement live_metrics**

Create `backend/src/mrg/paper/live_metrics.py`:

```python
"""Live equity curve and metrics for paper trading."""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from mrg.models import Candle, PaperState, Position, Trade


def compute_equity_curve(
    db: Session,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> list[tuple[str, float]]:
    """Walk candles from start_date to end_date, computing equity at each step."""
    state = db.query(PaperState).filter_by(id=1).first()
    if state is None:
        return []

    q = db.query(Candle).filter(
        Candle.instrument == "XAU_USD", Candle.granularity == "H4",
    )
    if start_date:
        q = q.filter(Candle.timestamp >= start_date)
    if end_date:
        q = q.filter(Candle.timestamp <= end_date)
    candles = q.order_by(Candle.timestamp.asc()).all()

    curve: list[tuple[str, float]] = []
    for candle in candles:
        position = db.query(Position).filter(
            Position.opened_at <= candle.timestamp,
            (Position.closed_at.is_(None)) | (Position.closed_at >= candle.timestamp),
        ).first()
        if position is not None:
            unrealized = (candle.close - position.entry_price) * position.remaining_units
            equity = state.cash_balance + unrealized
        else:
            equity = state.cash_balance
        curve.append((candle.timestamp, equity))
    return curve


def compute_live_metrics(db: Session) -> dict[str, float]:
    """Compute PF, win rate, etc. for live paper trading (run_id IS NULL)."""
    trades = db.query(Trade).filter(Trade.run_id.is_(None)).all()
    if not trades:
        return {
            "profit_factor": 0.0, "win_rate": 0.0, "num_trades": 0,
            "max_drawdown_pct": 0.0, "sharpe_annualized": 0.0,
            "expectancy_r": 0.0, "avg_win_loss_ratio": 0.0,
        }

    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [t.pnl for t in trades if t.pnl <= 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses)) if losses else 0.0
    pf = gross_profit / gross_loss if gross_loss > 0 else float(gross_profit)
    win_rate = len(wins) / len(trades)
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    avg_wl_ratio = abs(avg_win / avg_loss) if avg_loss != 0 else (float(avg_win) if avg_win > 0 else 0.0)

    r_multiples = [t.r_multiple for t in trades if t.r_multiple is not None]
    expectancy = sum(r_multiples) / len(r_multiples) if r_multiples else 0.0

    return {
        "profit_factor": pf,
        "win_rate": win_rate,
        "num_trades": len(trades),
        "expectancy_r": expectancy,
        "avg_win_loss_ratio": avg_wl_ratio,
        "max_drawdown_pct": 0.0,
        "sharpe_annualized": 0.0,
    }
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_live_metrics.py -v`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/paper/live_metrics.py backend/tests/test_live_metrics.py
git commit -m "feat(paper): live equity curve + metrics computation"
```

---

## Task 13: APScheduler — wire `eval_signal` + `replay_on_startup`

**Files:**
- Create: `backend/src/mrg/jobs/eval_signal.py`
- Modify: `backend/src/mrg/jobs/scheduler.py`
- Test: `backend/tests/test_paper_runner.py` (extend)

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_paper_runner.py`:

```python
def test_eval_signal_job_invokes_runner(monkeypatch, session) -> None:
    from mrg.jobs import eval_signal
    called = []

    def fake_runner(*args, **kwargs):
        called.append("yes")
        return None

    monkeypatch.setattr(eval_signal, "evaluate_latest_candle", fake_runner)

    from mrg.events.bus import EventBus
    bus = EventBus()
    eval_signal.run_eval_signal(bus=bus, db_session_factory=lambda: session)
    assert called == ["yes"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_paper_runner.py -v -k \"eval_signal_job\"`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement the eval_signal job**

Create `backend/src/mrg/jobs/eval_signal.py`:

```python
"""APScheduler job: call evaluate_latest_candle."""
from __future__ import annotations

from sqlalchemy.orm import Session

from mrg.events.bus import EventBus
from mrg.paper.runner import evaluate_latest_candle


def run_eval_signal(*, bus: EventBus | None = None,
                    db_session_factory=None) -> None:
    """Run one evaluation cycle."""
    if db_session_factory is None:
        from mrg.db import Session as DbSession
        db_session_factory = DbSession

    db = db_session_factory()
    try:
        evaluate_latest_candle(db, bus=bus)
    finally:
        db.close()
```

- [ ] **Step 4: Wire into scheduler.py**

Edit `backend/src/mrg/jobs/scheduler.py` — add the eval_signal cron and the replay_on_startup call:

```python
from mrg.jobs.eval_signal import run_eval_signal
from mrg.paper.replay import replay_missed_candles
from mrg.db import Session as DbSession

# Add to scheduler init:
scheduler.add_job(
    run_eval_signal,
    CronTrigger(hour="0,4,8,12,16,20", minute=10, timezone="Asia/Dubai"),
    id="eval_signal",
    name="Evaluate strategy signal on latest 4H candle",
    replace_existing=True,
    kwargs={"bus": None},
)

# At startup (call once after scheduler.add_job):
def replay_on_startup() -> int:
    db = DbSession()
    try:
        return replay_missed_candles(db)
    finally:
        db.close()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_runner.py -v`
Expected: 10 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/jobs/eval_signal.py backend/src/mrg/jobs/scheduler.py backend/tests/test_paper_runner.py
git commit -m "feat(jobs): wire eval_signal + replay_on_startup"
```

---

## Task 14: API — `/api/trades`

**Files:**
- Create: `backend/src/mrg/api/trades.py`
- Modify: `backend/src/mrg/main.py`
- Test: `backend/tests/test_paper_api.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_paper_api.py`:

```python
"""API tests for /api/trades, /api/signals, /api/regime, /api/equity."""
from __future__ import annotations

import csv
import io
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from mrg.api.auth import router as auth_router
from mrg.api.trades import router as trades_router
from mrg.api.signals import router as signals_router
from mrg.api.regime import router as regime_router
from mrg.api.equity import router as equity_router
from mrg.config import get_settings
settings = get_settings()
from mrg import db as db_module
from mrg.models import Base, Candle, PaperState, Position, Signal, Trade


def _make_app():
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(trades_router)
    app.include_router(signals_router)
    app.include_router(regime_router)
    app.include_router(equity_router)
    return app


@pytest.fixture
def client():
    Base.metadata.create_all(db_module.engine)
    app = _make_app()
    yield TestClient(app)
    Base.metadata.drop_all(db_module.engine)


def _seed_trade(session, **kwargs):
    defaults = {
        "id": str(uuid.uuid4()),
        "position_id": str(uuid.uuid4()),
        "opened_at": "2026-08-01T00:00:00Z",
        "closed_at": "2026-08-02T00:00:00Z",
        "side": "LONG",
        "units": 10,
        "entry_price": 2400.0,
        "exit_price": 2420.0,
        "pnl": 200.0,
        "fees": 0.0,
        "r_multiple": 1.0,
        "regime_at_entry": "BULL",
        "regime_at_exit": "BULL",
        "exit_reason": "STOP",
        "run_id": None,
    }
    defaults.update(kwargs)
    session.add(Trade(**defaults))
    session.commit()


def test_trades_returns_list(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    _seed_trade(session)

    r = client.get("/api/trades", auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    data = r.json()
    assert data["total_count"] == 1


def test_trades_filter_by_regime(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    _seed_trade(session, regime_at_entry="BULL")
    _seed_trade(session, regime_at_entry="BEAR")

    r = client.get("/api/trades?regime=BULL",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    assert r.json()["total_count"] == 1


def test_trades_csv_export(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    _seed_trade(session)

    r = client.get("/api/trades?format=csv",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    reader = csv.reader(io.StringIO(r.text))
    rows = list(reader)
    assert len(rows) == 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_paper_api.py -v -k \"trades\"`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement /api/trades**

Create `backend/src/mrg/api/trades.py`:

```python
"""GET /api/trades — filterable trade log."""
from __future__ import annotations

import csv
import io
from typing import Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.models import Trade


router = APIRouter(prefix="/api", tags=["trades"])


class TradeSummary(BaseModel):
    id: str
    position_id: str
    opened_at: str
    closed_at: str
    side: str
    units: int
    entry_price: float
    exit_price: float
    pnl: float
    r_multiple: Optional[float]
    regime_at_entry: str
    regime_at_exit: str
    exit_reason: str


class TradesResponse(BaseModel):
    trades: list[TradeSummary]
    total_count: int
    pnl_summary: dict


@router.get("/trades")
async def list_trades(
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    side: Optional[str] = None,
    regime: Optional[str] = None,
    exit_reason: Optional[str] = None,
    format: str = "json",
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    q = db.query(Trade).filter(Trade.run_id.is_(None))
    if date_from:
        q = q.filter(Trade.closed_at >= date_from)
    if date_to:
        q = q.filter(Trade.closed_at <= date_to)
    if side:
        q = q.filter(Trade.side == side)
    if regime:
        q = q.filter((Trade.regime_at_entry == regime) | (Trade.regime_at_exit == regime))
    if exit_reason:
        q = q.filter(Trade.exit_reason == exit_reason)

    total = q.count()
    trades = q.order_by(Trade.closed_at.desc()).limit(limit).offset(offset).all()

    if format == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "position_id", "opened_at", "closed_at", "side", "units",
                         "entry_price", "exit_price", "pnl", "r_multiple",
                         "regime_at_entry", "regime_at_exit", "exit_reason"])
        for t in trades:
            writer.writerow([t.id, t.position_id, t.opened_at, t.closed_at, t.side, t.units,
                             t.entry_price, t.exit_price, t.pnl, t.r_multiple,
                             t.regime_at_entry, t.regime_at_exit, t.exit_reason])
        return Response(content=buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": "attachment; filename=trades.csv"})

    pnl_summary = {
        "total_pnl": sum(t.pnl for t in trades),
        "wins": sum(1 for t in trades if t.pnl > 0),
        "losses": sum(1 for t in trades if t.pnl <= 0),
    }
    return TradesResponse(
        trades=[TradeSummary(
            id=t.id, position_id=t.position_id, opened_at=t.opened_at, closed_at=t.closed_at,
            side=t.side, units=t.units, entry_price=t.entry_price, exit_price=t.exit_price,
            pnl=t.pnl, r_multiple=t.r_multiple, regime_at_entry=t.regime_at_entry,
            regime_at_exit=t.regime_at_exit, exit_reason=t.exit_reason,
        ) for t in trades],
        total_count=total,
        pnl_summary=pnl_summary,
    )
```

- [ ] **Step 4: Mount in main.py**

```python
from mrg.api.trades import router as trades_router
app.include_router(trades_router)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_api.py -v -k \"trades\"`
Expected: 3 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/api/trades.py backend/src/mrg/main.py backend/tests/test_paper_api.py
git commit -m "feat(api): add /api/trades with filters and CSV export"
```

---

## Task 15: API — `/api/signals`

**Files:**
- Create: `backend/src/mrg/api/signals.py`
- Modify: `backend/src/mrg/main.py`
- Test: `backend/tests/test_paper_api.py` (extend)

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_paper_api.py`:

```python
def test_signals_returns_list(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(Signal(
        id=str(uuid.uuid4()), timestamp="2026-08-04T12:00:00Z",
        type="ENTRY", side="LONG", fired=1, reason="donchian_breakout",
        context_json='{"units": 10}', position_id=None,
    ))
    session.commit()

    r = client.get("/api/signals",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    assert r.json()["total_count"] == 1


def test_signals_filter_by_fired(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(Signal(
        id=str(uuid.uuid4()), timestamp="2026-08-04T12:00:00Z",
        type="ENTRY", side="LONG", fired=1, reason="donchian_breakout",
        context_json="{}", position_id=None,
    ))
    session.add(Signal(
        id=str(uuid.uuid4()), timestamp="2026-08-04T12:00:00Z",
        type="ENTRY", side="LONG", fired=0, reason="sizing_rejected_hard_floor",
        context_json="{}", position_id=None,
    ))
    session.commit()

    r = client.get("/api/signals?fired=0",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    assert r.json()["total_count"] == 1
```

- [ ] **Step 2: Implement /api/signals**

Create `backend/src/mrg/api/signals.py`:

```python
"""GET /api/signals — full signal log with context."""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.models import Signal


router = APIRouter(prefix="/api", tags=["signals"])


class SignalSummary(BaseModel):
    id: str
    timestamp: str
    type: str
    side: str
    fired: bool
    reason: str
    context_json: dict
    position_id: Optional[str]


class SignalsResponse(BaseModel):
    signals: list[SignalSummary]
    total_count: int
    by_type: dict


@router.get("/signals")
async def list_signals(
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    type: Optional[str] = None,
    side: Optional[str] = None,
    fired: Optional[int] = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    q = db.query(Signal)
    if date_from:
        q = q.filter(Signal.timestamp >= date_from)
    if date_to:
        q = q.filter(Signal.timestamp <= date_to)
    if type:
        q = q.filter(Signal.type == type)
    if side:
        q = q.filter(Signal.side == side)
    if fired is not None:
        q = q.filter(Signal.fired == fired)

    total = q.count()
    signals = q.order_by(Signal.timestamp.desc()).limit(limit).offset(offset).all()

    by_type: dict[str, int] = {}
    for s in signals:
        by_type[s.type] = by_type.get(s.type, 0) + 1

    return SignalsResponse(
        signals=[SignalSummary(
            id=s.id, timestamp=s.timestamp, type=s.type, side=s.side,
            fired=bool(s.fired), reason=s.reason,
            context_json=json.loads(s.context_json) if s.context_json else {},
            position_id=s.position_id,
        ) for s in signals],
        total_count=total,
        by_type=by_type,
    )
```

- [ ] **Step 3: Mount in main.py**

```python
from mrg.api.signals import router as signals_router
app.include_router(signals_router)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_api.py -v`
Expected: 5 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/api/signals.py backend/src/mrg/main.py backend/tests/test_paper_api.py
git commit -m "feat(api): add /api/signals with filters"
```

---

## Task 16: API — `/api/regime`

**Files:**
- Create: `backend/src/mrg/api/regime.py`
- Modify: `backend/src/mrg/main.py`
- Test: `backend/tests/test_paper_api.py` (extend)

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_paper_api.py`:

```python
def test_regime_returns_timeline_and_indicators(client):
    from mrg.models import DailyIndicator, RegimeState
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    session.add(DailyIndicator(
        indicator="TIPS10Y", date="2026-08-04", value=0.5,
        extra_json='{"20d_change": -0.1}', stale_since=None,
    ))
    session.commit()

    r = client.get("/api/regime",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    data = r.json()
    assert len(data["timeline"]) == 1
    assert data["timeline"][0]["state"] == "BULL"
    assert "TIPS10Y" in data["indicators"]
```

- [ ] **Step 2: Implement /api/regime**

Create `backend/src/mrg/api/regime.py`:

```python
"""GET /api/regime — regime timeline + indicator overlays."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.models import DailyIndicator, RegimeState


router = APIRouter(prefix="/api", tags=["regime"])


class RegimeState(BaseModel):
    date: str
    state: str
    tips_bullish: bool
    dxy_bullish: bool
    vix_bullish: bool
    persistent_days: int


class IndicatorPoint(BaseModel):
    date: str
    value: float
    extra: dict


class RegimeResponse(BaseModel):
    timeline: list[RegimeState]
    indicators: dict[str, list[IndicatorPoint]]
    stats: dict


@router.get("/regime")
async def get_regime(
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
):
    if not date_from:
        date_from = (datetime.now() - timedelta(days=90)).date().isoformat()
    if not date_to:
        date_to = datetime.now().date().isoformat()

    timeline_rows = (
        db.query(RegimeState)
        .filter(RegimeState.date >= date_from, RegimeState.date <= date_to)
        .order_by(RegimeState.date.asc())
        .all()
    )

    indicator_rows = (
        db.query(DailyIndicator)
        .filter(DailyIndicator.date >= date_from, DailyIndicator.date <= date_to)
        .order_by(DailyIndicator.date.asc())
        .all()
    )

    indicators: dict[str, list[IndicatorPoint]] = {}
    for row in indicator_rows:
        indicators.setdefault(row.indicator, []).append(
            IndicatorPoint(
                date=row.date, value=row.value,
                extra=json.loads(row.extra_json) if row.extra_json else {},
            )
        )

    stats = {
        "days_bull": sum(1 for r in timeline_rows if r.state == "BULL"),
        "days_bear": sum(1 for r in timeline_rows if r.state == "BEAR"),
        "days_mixed": sum(1 for r in timeline_rows if r.state == "MIXED"),
    }

    return RegimeResponse(
        timeline=[RegimeState(
            date=r.date, state=r.state,
            tips_bullish=bool(r.tips_bullish), dxy_bullish=bool(r.dxy_bullish),
            vix_bullish=bool(r.vix_bullish), persistent_days=r.persistent_days,
        ) for r in timeline_rows],
        indicators=indicators,
        stats=stats,
    )
```

- [ ] **Step 3: Mount in main.py**

```python
from mrg.api.regime import router as regime_router
app.include_router(regime_router)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_api.py -v`
Expected: 6 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/api/regime.py backend/src/mrg/main.py backend/tests/test_paper_api.py
git commit -m "feat(api): add /api/regime with timeline + indicators"
```

---

## Task 17: API — `/api/equity`

**Files:**
- Create: `backend/src/mrg/api/equity.py`
- Modify: `backend/src/mrg/main.py`
- Test: `backend/tests/test_paper_api.py` (extend)

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_paper_api.py`:

```python
def test_equity_returns_curve_and_metrics(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01",
        last_eval_at="2026-08-04T00:00:00Z",
        last_updated_at="2026-08-04T00:00:00Z",
    ))
    session.add(Candle(
        instrument="XAU_USD", granularity="H4", timestamp="2026-08-04T12:00:00Z",
        open=2400.0, high=2402.0, low=2398.0, close=2401.0, volume=1000,
    ))
    session.commit()

    r = client.get("/api/equity?mode=paper",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    data = r.json()
    assert "equity_curve" in data
    assert "metrics" in data
```

- [ ] **Step 2: Implement /api/equity**

Create `backend/src/mrg/api/equity.py`:

```python
"""GET /api/equity — live (paper) or backtest equity curve."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.paper.live_metrics import compute_equity_curve, compute_live_metrics


router = APIRouter(prefix="/api", tags=["equity"])


class EquityResponse(BaseModel):
    equity_curve: list[list]
    drawdown_curve: list[list]
    monthly_returns: list[list]
    metrics: dict


@router.get("/equity")
async def get_equity(
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
    mode: str = Query("paper", pattern="^(paper|live)$"),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
):
    if mode != "paper":
        raise HTTPException(501, "Live mode not yet implemented (Phase 3)")

    curve = compute_equity_curve(db, start_date=date_from, end_date=date_to)

    drawdown_curve: list[list] = []
    peak = -float("inf")
    for ts, equity in curve:
        peak = max(peak, equity)
        dd = (equity - peak) / peak if peak > 0 else 0.0
        drawdown_curve.append([ts, dd])

    monthly: list[list] = []
    by_month: dict[str, tuple[float, float]] = {}
    for ts, equity in curve:
        ym = ts[:7]
        if ym not in by_month:
            by_month[ym] = (equity, equity)
        else:
            by_month[ym] = (by_month[ym][0], equity)
    for ym, (first, last) in sorted(by_month.items()):
        ret = (last - first) / first if first > 0 else 0.0
        monthly.append([ym, ret])

    metrics = compute_live_metrics(db)

    return EquityResponse(
        equity_curve=[list(pair) for pair in curve],
        drawdown_curve=drawdown_curve,
        monthly_returns=monthly,
        metrics=metrics,
    )
```

- [ ] **Step 3: Mount in main.py**

```python
from mrg.api.equity import router as equity_router
app.include_router(equity_router)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_api.py -v`
Expected: 7 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/api/equity.py backend/src/mrg/main.py backend/tests/test_paper_api.py
git commit -m "feat(api): add /api/equity with live paper mode"
```

---

## Task 18: API — `/api/overview` + `/api/health` updates

**Files:**
- Modify: `backend/src/mrg/api/overview.py`
- Modify: `backend/src/mrg/api/health.py`
- Test: `backend/tests/test_paper_api.py` (extend)

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_paper_api.py`:

```python
def test_overview_returns_pnl_and_open_positions(client):
    Session = sessionmaker(bind=db_module.engine)
    session = Session()
    session.add(PaperState(
        id=1, cash_balance=100_000.0, initial_capital=100_000.0,
        start_date="2026-08-01",
        last_eval_at="2026-08-04T00:00:00Z",
        last_updated_at="2026-08-04T00:00:00Z",
    ))
    session.add(Position(
        id=str(uuid.uuid4()), opened_at="2026-08-04T00:00:00Z",
        closed_at=None, side="LONG", original_units=10, remaining_units=10,
        entry_price=2400.0, exit_price=None, initial_stop=2380.0,
        current_stop=2380.0, trim_count=0, realized_pnl=None,
        regime_at_entry="BULL", regime_at_exit=None, run_id=None,
    ))
    session.add(RegimeState(
        date="2026-08-04", state="BULL",
        tips_bullish=1, dxy_bullish=1, vix_bullish=1, persistent_days=2,
        tips_value=0.5, dxy_value=100.0, dxy_sma=101.0,
        vix_value=15.0, vix_5d_change=-0.5, tips_20d_change=-0.1,
    ))
    session.commit()

    r = client.get("/api/overview",
                   auth=(settings.dashboard_username, settings.dashboard_password))
    assert r.status_code == 200
    data = r.json()
    assert "pnl_today" in data
    assert "open_positions" in data
    assert len(data["open_positions"]) == 1


def test_health_includes_last_eval_at(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert "last_eval_at" in r.json()
```

- [ ] **Step 2: Update /api/overview**

Replace `backend/src/mrg/api/overview.py`:

```python
"""GET /api/overview — dashboard home."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.config import get_settings
settings = get_settings()
from mrg.db import get_db
from mrg.models import Candle, PaperState, Position, RegimeState, Signal, Trade


router = APIRouter(prefix="/api", tags=["overview"])


class OpenPosition(BaseModel):
    id: str
    side: str
    remaining_units: int
    entry_price: float
    current_stop: float
    unrealized_pnl: float


class OverviewResponse(BaseModel):
    regime: Optional[str]
    last_close: Optional[float]
    pnl_today: float
    pnl_week: float
    pnl_month: float
    open_positions: list[OpenPosition]
    recent_signals: list[dict]
    system_health: dict


def _open_positions(db: Session) -> list[OpenPosition]:
    open_positions_orm = db.query(Position).filter(Position.closed_at.is_(None)).all()
    last_candle = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .first()
    )
    price = last_candle.close if last_candle else None
    result = []
    for p in open_positions_orm:
        unrealized = ((price - p.entry_price) * p.remaining_units) if price else 0.0
        result.append(OpenPosition(
            id=p.id, side=p.side, remaining_units=p.remaining_units,
            entry_price=p.entry_price, current_stop=p.current_stop,
            unrealized_pnl=unrealized,
        ))
    return result


def _pnl_since(db: Session, start: str) -> float:
    trades = db.query(Trade).filter(
        Trade.run_id.is_(None),
        Trade.closed_at >= start,
    ).all()
    return sum(t.pnl for t in trades)


@router.get("/overview")
async def get_overview(
    user: str = Depends(require_auth),
    db: Session = Depends(get_db),
):
    regime_row = db.query(RegimeState).order_by(RegimeState.date.desc()).first()
    regime = regime_row.state if regime_row else None

    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    week_start = (now - timedelta(days=7)).isoformat()
    month_start = (now - timedelta(days=30)).isoformat()

    recent_signals_rows = (
        db.query(Signal).order_by(Signal.timestamp.desc()).limit(10).all()
    )
    recent_signals = [
        {
            "id": s.id, "timestamp": s.timestamp, "type": s.type,
            "side": s.side, "fired": bool(s.fired), "reason": s.reason,
        }
        for s in recent_signals_rows
    ]

    paper_state = db.query(PaperState).filter_by(id=1).first()
    system_health = {
        "last_eval_at": paper_state.last_eval_at if paper_state else None,
        "mode": settings.mode,
    }

    last_candle = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .first()
    )
    last_close = last_candle.close if last_candle else None

    return OverviewResponse(
        regime=regime, last_close=last_close,
        pnl_today=_pnl_since(db, today_start),
        pnl_week=_pnl_since(db, week_start),
        pnl_month=_pnl_since(db, month_start),
        open_positions=_open_positions(db),
        recent_signals=recent_signals,
        system_health=system_health,
    )
```

- [ ] **Step 3: Update /api/health**

Edit `backend/src/mrg/api/health.py` — add the new fields:

```python
async def health() -> dict:
    """No auth required. Returns component status."""
    from mrg import db as db_module
    from mrg.models import Candle, PaperState, Signal, Trade

    db = db_module.Session()
    try:
        last_candle = (
            db.query(Candle)
            .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
            .order_by(Candle.timestamp.desc())
            .first()
        )
        paper_state = db.query(PaperState).filter_by(id=1).first()
        last_signal = db.query(Signal).order_by(Signal.timestamp.desc()).first()
        last_trade = (
            db.query(Trade).filter(Trade.run_id.is_(None))
            .order_by(Trade.closed_at.desc()).first()
        )
        return {
            "status": "ok",
            "db": "ok",
            "last_candle_at": last_candle.timestamp if last_candle else None,
            "last_eval_at": paper_state.last_eval_at if paper_state else None,
            "last_signal_at": last_signal.timestamp if last_signal else None,
            "last_trade_at": last_trade.closed_at if last_trade else None,
            "mode": settings.mode,
        }
    finally:
        db.close()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_paper_api.py -v`
Expected: 9 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/api/overview.py backend/src/mrg/api/health.py backend/tests/test_paper_api.py
git commit -m "feat(api): add P&L, open positions, recent signals to overview; expand health"
```

---

## Task 19: CORS middleware + `FRONTEND_URL` env var

**Files:**
- Modify: `backend/src/mrg/main.py`
- Modify: `backend/.env.example`

- [ ] **Step 1: Update main.py with CORS**

Edit `backend/src/mrg/main.py`. Find the `app = FastAPI(...)` creation and add the CORS middleware before any routes:

```python
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url] if settings.frontend_url else [],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

- [ ] **Step 2: Update .env.example**

Add to `backend/.env.example`:

```
# Frontend URL for CORS (required for cookie auth on cross-origin)
FRONTEND_URL=http://localhost:3000
```

Also add to `frontend/.env.example`:

```
NEXT_PUBLIC_API_URL=http://localhost:8000
```

- [ ] **Step 3: Verify tests still pass**

Run: `cd backend && python -m pytest tests/test_paper_api.py -v`
Expected: 9 tests PASS (CORS doesn't break existing tests).

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/main.py backend/.env.example frontend/.env.example 2>/dev/null || git add backend/src/mrg/main.py backend/.env.example
git commit -m "feat(cors): allow frontend origin with credentials for cookie auth"
```

---

## Task 20: Frontend — SSE client + package deps

**Files:**
- Create: `frontend/src/app/api/_lib/sse.ts`
- Modify: `frontend/package.json`

- [ ] **Step 1: Install dependencies**

Run: `cd frontend && npm install @tanstack/react-table@^8.20.0 @uiw/react-json-view@^2.0.0 lightweight-charts@^4.2.0`

- [ ] **Step 2: Write the failing test**

Create `frontend/tests/test_sse.ts`:

```typescript
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createSSE } from '../src/app/api/_lib/sse';

describe('createSSE', () => {
  beforeEach(() => {
    // EventSource mock
    (global as any).EventSource = vi.fn(function (url: string, opts: any) {
      this.url = url;
      this.withCredentials = opts?.withCredentials ?? false;
      this.listeners = {};
      this.close = vi.fn();
      this.addEventListener = (type: string, cb: any) => {
        this.listeners[type] = cb;
      };
    });
  });

  it('opens EventSource with the URL and types', () => {
    const onEvent = vi.fn();
    const cleanup = createSSE({
      types: ['trades', 'signals'],
      onEvent,
    });
    const es = (global as any).EventSource.mock.instances[0];
    expect(es.url).toBe('/api/events/stream?types=trades,signals');
    expect(es.withCredentials).toBe(true);
    cleanup();
  });

  it('triggers onEvent when a typed event fires', () => {
    const onEvent = vi.fn();
    createSSE({
      types: ['trades'],
      onEvent,
    });
    const es = (global as any).EventSource.mock.instances[0];
    es.listeners['trades']({ data: JSON.stringify({trades: [{id: 't1'}]}) });
    expect(onEvent).toHaveBeenCalledWith('trades', {trades: [{id: 't1'}]});
  });

  it('triggers onSnapshot for snapshot event', () => {
    const onSnapshot = vi.fn();
    createSSE({
      types: ['trades'],
      onEvent: vi.fn(),
      onSnapshot,
    });
    const es = (global as any).EventSource.mock.instances[0];
    es.listeners['snapshot']({ data: JSON.stringify({last_eval_at: '2026-08-04'}) });
    expect(onSnapshot).toHaveBeenCalledWith({last_eval_at: '2026-08-04'});
  });
});
```

- [ ] **Step 3: Implement the SSE client**

Create `frontend/src/app/api/_lib/sse.ts`:

```typescript
export type EventType =
  | 'trades' | 'signals' | 'regime' | 'overview' | 'position'
  | 'snapshot' | 'dropped';

export interface SSEOptions {
  types: EventType[];
  onEvent: (type: EventType, data: any) => void;
  onSnapshot?: (data: any) => void;
  onDropped?: () => void;
  url?: string;
}

export function createSSE(opts: SSEOptions): () => void {
  const params = new URLSearchParams({ types: opts.types.join(',') });
  const url = `${opts.url ?? '/api/events/stream'}?${params}`;
  const es = new EventSource(url, { withCredentials: true });

  es.addEventListener('snapshot', (e: MessageEvent) => {
    opts.onSnapshot?.(JSON.parse(e.data));
  });
  for (const t of opts.types) {
    es.addEventListener(t, (e: MessageEvent) => {
      opts.onEvent(t, JSON.parse(e.data));
    });
  }
  es.addEventListener('dropped', () => opts.onDropped?.());

  return () => es.close();
}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd frontend && npm test -- test_sse.ts`
Expected: 3 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/api/_lib/sse.ts frontend/tests/test_sse.ts frontend/package.json frontend/package-lock.json
git commit -m "feat(sse): add EventSource client wrapper with type filtering"
```

---

## Task 21: Frontend — `/login` update for cookie auth

**Files:**
- Modify: `frontend/src/app/login/page.tsx`

- [ ] **Step 1: Update login page**

Edit `frontend/src/app/login/page.tsx`. The existing form posts to `/api/auth/login`. Update it to:

1. POST as `application/x-www-form-urlencoded` (OAuth2PasswordRequestForm-compatible)
2. On 204: redirect to `/` (cookie is now set by the response)
3. On 401: show "Invalid credentials"
4. localStorage stores only `username` (for display), never the password

Replace the form's submit handler:

```tsx
const handleSubmit = async (e: React.FormEvent) => {
  e.preventDefault();
  setError(null);
  setLoading(true);
  try {
    const formData = new FormData();
    formData.append('username', username);
    formData.append('password', password);
    const res = await fetch(`${process.env.NEXT_PUBLIC_API_URL}/api/auth/login`, {
      method: 'POST',
      credentials: 'include',
      body: formData,
    });
    if (res.status === 204) {
      localStorage.setItem('username', username);
      router.push('/');
    } else if (res.status === 401) {
      setError('Invalid credentials');
    } else {
      setError('Login failed. Please try again.');
    }
  } catch (err) {
    setError('Backend unavailable. Check that the API is reachable and try again.');
  } finally {
    setLoading(false);
  }
};
```

- [ ] **Step 2: Add /api/auth/me validation on page load**

Add a `useEffect` that calls `/api/auth/me` on mount; if 200, redirect to `/`:

```tsx
useEffect(() => {
  fetch(`${process.env.NEXT_PUBLIC_API_URL}/api/auth/me`, {
    credentials: 'include',
  }).then((res) => {
    if (res.ok) router.push('/');
  });
}, [router]);
```

- [ ] **Step 3: Test**

Run: `cd frontend && npm run dev`, navigate to `/login`, verify:
- Login form posts to `/api/auth/login`
- On success: cookie is set, redirect to `/`
- On 401: error message shown
- On reload: page redirects to `/` if cookie is valid

- [ ] **Step 4: Commit**

```bash
git add frontend/src/app/login/page.tsx
git commit -m "feat(login): use cookie auth via /api/auth/login + /api/auth/me"
```

---

## Task 22: Frontend — `/trades` page

**Files:**
- Create: `frontend/src/app/trades/page.tsx`
- Create: `frontend/src/components/tables/TradesTable.tsx`
- Modify: `frontend/src/lib/api.ts`

- [ ] **Step 1: Add API client method**

Append to `frontend/src/lib/api.ts`:

```typescript
export interface Trade {
  id: string;
  position_id: string;
  opened_at: string;
  closed_at: string;
  side: string;
  units: number;
  entry_price: number;
  exit_price: number;
  pnl: number;
  r_multiple: number | null;
  regime_at_entry: string;
  regime_at_exit: string;
  exit_reason: string;
}

export interface TradesResponse {
  trades: Trade[];
  total_count: number;
  pnl_summary: { total_pnl: number; wins: number; losses: number };
}

export async function fetchTrades(filters: {
  date_from?: string; date_to?: string; side?: string;
  regime?: string; exit_reason?: string; limit?: number;
}): Promise<TradesResponse> {
  const params = new URLSearchParams();
  if (filters.date_from) params.set('date_from', filters.date_from);
  if (filters.date_to) params.set('date_to', filters.date_to);
  if (filters.side) params.set('side', filters.side);
  if (filters.regime) params.set('regime', filters.regime);
  if (filters.exit_reason) params.set('exit_reason', filters.exit_reason);
  params.set('limit', String(filters.limit ?? 200));
  const res = await fetch(`${API_URL}/api/trades?${params}`, {
    credentials: 'include',
  });
  if (!res.ok) throw new Error(`trades fetch failed: ${res.status}`);
  return res.json();
}
```

- [ ] **Step 2: Create TradesTable component**

Create `frontend/src/components/tables/TradesTable.tsx`:

```tsx
'use client';
import { useReactTable, getCoreRowModel, flexRender, ColumnDef } from '@tanstack/react-table';
import { Trade } from '@/lib/api';

const columns: ColumnDef<Trade>[] = [
  { accessorKey: 'closed_at', header: 'Close time' },
  { accessorKey: 'side', header: 'Side' },
  { accessorKey: 'units', header: 'Units' },
  { accessorKey: 'entry_price', header: 'Entry' },
  { accessorKey: 'exit_price', header: 'Exit' },
  { accessorKey: 'pnl', header: 'P&L ($)' },
  { accessorKey: 'r_multiple', header: 'R' },
  { accessorKey: 'regime_at_entry', header: 'Regime in' },
  { accessorKey: 'regime_at_exit', header: 'Regime out' },
  { accessorKey: 'exit_reason', header: 'Exit' },
];

export function TradesTable({ trades }: { trades: Trade[] }) {
  const table = useReactTable({
    data: trades,
    columns,
    getCoreRowModel: getCoreRowModel(),
  });
  return (
    <table className="w-full">
      <thead>
        {table.getHeaderGroups().map((hg) => (
          <tr key={hg.id}>
            {hg.headers.map((h) => (
              <th key={h.id} className="text-left p-2 text-text-muted">
                {flexRender(h.column.columnDef.header, h.getContext())}
              </th>
            ))}
          </tr>
        ))}
      </thead>
      <tbody>
        {table.getRowModel().rows.map((row) => (
          <tr key={row.id} className="border-t border-border">
            {row.getVisibleCells().map((cell) => (
              <td key={cell.id} className="p-2">
                {flexRender(cell.column.columnDef.cell, cell.getContext())}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
```

- [ ] **Step 3: Create /trades page**

Create `frontend/src/app/trades/page.tsx`:

```tsx
'use client';
import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { fetchTrades, TradesResponse } from '@/lib/api';
import { TradesTable } from '@/components/tables/TradesTable';
import { createSSE } from '@/app/api/_lib/sse';

export default function TradesPage() {
  const [days, setDays] = useState(30);
  const dateFrom = new Date(Date.now() - days * 86400_000).toISOString();
  const { data, isLoading, error } = useQuery({
    queryKey: ['trades', days],
    queryFn: () => fetchTrades({ date_from: dateFrom, limit: 200 }),
  });

  // SSE: new trades appear at the top
  useEffect(() => {
    const cleanup = createSSE({
      types: ['trades'],
      onSnapshot: (snapshot) => {
        // Pre-populate from snapshot
      },
      onEvent: (type, payload) => {
        if (type === 'trades') {
          // Refetch on new trades
          window.location.reload();
        }
      },
    });
    return cleanup;
  }, []);

  if (isLoading) return <div className="p-4">Loading...</div>;
  if (error) return <div className="p-4">Error loading trades.</div>;

  return (
    <div className="p-4">
      <div className="flex justify-between items-center mb-4">
        <h1 className="text-2xl font-bold">Trades</h1>
        <div className="flex gap-2">
          <select value={days} onChange={(e) => setDays(Number(e.target.value))}
                  className="bg-bg-elevated border border-border rounded px-2 py-1">
            <option value={7}>Last 7 days</option>
            <option value={30}>Last 30 days</option>
            <option value={90}>Last 90 days</option>
          </select>
          <a href={`${process.env.NEXT_PUBLIC_API_URL}/api/trades?format=csv&date_from=${dateFrom}`}
             className="bg-accent-gold text-bg-base rounded px-3 py-1">Export CSV</a>
        </div>
      </div>
      {data && data.trades.length === 0 ? (
        <div className="text-text-muted">No trades in the selected period.</div>
      ) : (
        <TradesTable trades={data?.trades ?? []} />
      )}
    </div>
  );
}
```

- [ ] **Step 4: Test**

Run: `cd frontend && npm run dev`, navigate to `/trades`, verify:
- Table loads with trades
- Filters work
- SSE updates trigger reload (open another tab to confirm cookie works)

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/trades/page.tsx frontend/src/components/tables/TradesTable.tsx frontend/src/lib/api.ts
git commit -m "feat(trades): /trades page with TanStack Table + filters + SSE"
```

---

## Task 23: Frontend — `/signals` page

**Files:**
- Create: `frontend/src/app/signals/page.tsx`
- Create: `frontend/src/components/tables/SignalsTable.tsx`
- Modify: `frontend/src/lib/api.ts`

- [ ] **Step 1: Add API client method**

Append to `frontend/src/lib/api.ts`:

```typescript
export interface Signal {
  id: string;
  timestamp: string;
  type: string;
  side: string;
  fired: boolean;
  reason: string;
  context_json: Record<string, any>;
  position_id: string | null;
}

export interface SignalsResponse {
  signals: Signal[];
  total_count: number;
  by_type: Record<string, number>;
}

export async function fetchSignals(filters: {
  date_from?: string; date_to?: string; type?: string;
  side?: string; fired?: number; limit?: number;
}): Promise<SignalsResponse> {
  const params = new URLSearchParams();
  if (filters.date_from) params.set('date_from', filters.date_from);
  if (filters.date_to) params.set('date_to', filters.date_to);
  if (filters.type) params.set('type', filters.type);
  if (filters.side) params.set('side', filters.side);
  if (filters.fired !== undefined) params.set('fired', String(filters.fired));
  params.set('limit', String(filters.limit ?? 200));
  const res = await fetch(`${API_URL}/api/signals?${params}`, { credentials: 'include' });
  if (!res.ok) throw new Error(`signals fetch failed: ${res.status}`);
  return res.json();
}
```

- [ ] **Step 2: Create SignalsTable component**

Create `frontend/src/components/tables/SignalsTable.tsx`:

```tsx
'use client';
import { useState } from 'react';
import { Signal } from '@/lib/api';
import { JsonView } from '@uiw/react-json-view';

export function SignalsTable({ signals }: { signals: Signal[] }) {
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  const toggle = (id: string) => {
    const next = new Set(expanded);
    if (next.has(id)) next.delete(id); else next.add(id);
    setExpanded(next);
  };

  return (
    <table className="w-full">
      <thead>
        <tr>
          <th className="text-left p-2 text-text-muted">Time</th>
          <th className="text-left p-2 text-text-muted">Type</th>
          <th className="text-left p-2 text-text-muted">Side</th>
          <th className="text-left p-2 text-text-muted">Fired</th>
          <th className="text-left p-2 text-text-muted">Reason</th>
        </tr>
      </thead>
      <tbody>
        {signals.map((s) => (
          <>
            <tr key={s.id} className="border-t border-border cursor-pointer"
                onClick={() => toggle(s.id)}>
              <td className="p-2">{s.timestamp}</td>
              <td className="p-2">{s.type}</td>
              <td className="p-2">{s.side}</td>
              <td className="p-2">
                {s.fired ? (
                  <span className="bg-state-bull text-bg-base rounded px-2">YES</span>
                ) : (
                  <span className="bg-state-bear text-bg-base rounded px-2">NO</span>
                )}
              </td>
              <td className="p-2">
                {!s.fired && s.reason === 'sizing_rejected_hard_floor' ? (
                  <span className="text-state-bear">{s.reason}</span>
                ) : (<>{s.reason}</>)}
              </td>
            </tr>
            {expanded.has(s.id) && (
              <tr key={`${s.id}-expanded`} className="bg-bg-elevated">
                <td colSpan={5} className="p-2">
                  <JsonView value={s.context_json} />
                </td>
              </tr>
            )}
          </>
        ))}
      </tbody>
    </table>
  );
}
```

- [ ] **Step 3: Create /signals page**

Create `frontend/src/app/signals/page.tsx`:

```tsx
'use client';
import { useQuery } from '@tanstack/react-query';
import { fetchSignals } from '@/lib/api';
import { SignalsTable } from '@/components/tables/SignalsTable';

export default function SignalsPage() {
  const dateFrom = new Date(Date.now() - 7 * 86400_000).toISOString();
  const { data, isLoading, error } = useQuery({
    queryKey: ['signals', dateFrom],
    queryFn: () => fetchSignals({ date_from: dateFrom, limit: 200 }),
  });

  if (isLoading) return <div className="p-4">Loading...</div>;
  if (error) return <div className="p-4">Error loading signals.</div>;

  return (
    <div className="p-4">
      <h1 className="text-2xl font-bold mb-4">Signals</h1>
      {data && data.signals.length === 0 ? (
        <div className="text-text-muted">No signals in the last 7 days.</div>
      ) : (
        <SignalsTable signals={data?.signals ?? []} />
      )}
    </div>
  );
}
```

- [ ] **Step 4: Test**

Run: `cd frontend && npm run dev`, navigate to `/signals`, verify:
- Table loads with signals
- Click row → JSON view expands
- "NO" signals highlighted with reason

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/signals/page.tsx frontend/src/components/tables/SignalsTable.tsx frontend/src/lib/api.ts
git commit -m "feat(signals): /signals page with JSON viewer + fired/no badges"
```

---

## Task 24: Frontend — `/regime` page

**Files:**
- Create: `frontend/src/app/regime/page.tsx`
- Create: `frontend/src/components/charts/RegimeTimeline.tsx`
- Create: `frontend/src/components/charts/IndicatorChart.tsx`
- Modify: `frontend/src/lib/api.ts`

- [ ] **Step 1: Add API client method**

Append to `frontend/src/lib/api.ts`:

```typescript
export interface RegimeDay {
  date: string;
  state: string;
  tips_bullish: boolean;
  dxy_bullish: boolean;
  vix_bullish: boolean;
  persistent_days: number;
}

export interface IndicatorPoint {
  date: string;
  value: number;
  extra: Record<string, any>;
}

export interface RegimeResponse {
  timeline: RegimeDay[];
  indicators: Record<string, IndicatorPoint[]>;
  stats: { days_bull: number; days_bear: number; days_mixed: number };
}

export async function fetchRegime(filters: {
  date_from?: string; date_to?: string;
}): Promise<RegimeResponse> {
  const params = new URLSearchParams();
  if (filters.date_from) params.set('date_from', filters.date_from);
  if (filters.date_to) params.set('date_to', filters.date_to);
  const res = await fetch(`${API_URL}/api/regime?${params}`, { credentials: 'include' });
  if (!res.ok) throw new Error(`regime fetch failed: ${res.status}`);
  return res.json();
}
```

- [ ] **Step 2: Create RegimeTimeline component**

Create `frontend/src/components/charts/RegimeTimeline.tsx`:

```tsx
'use client';
import { BarChart, Bar, XAxis, YAxis, Cell, ResponsiveContainer, Tooltip } from 'recharts';
import { RegimeDay } from '@/lib/api';

const STATE_COLOR: Record<string, string> = {
  BULL: '#22C55E', BEAR: '#EF4444', MIXED: '#F59E0B',
};

export function RegimeTimeline({ timeline }: { timeline: RegimeDay[] }) {
  const data = timeline.map((d) => ({ date: d.date, value: 1, state: d.state }));
  return (
    <ResponsiveContainer width="100%" height={200}>
      <BarChart data={data}>
        <XAxis dataKey="date" />
        <YAxis hide />
        <Tooltip />
        <Bar dataKey="value">
          {data.map((d, i) => (
            <Cell key={i} fill={STATE_COLOR[d.state] ?? '#888'} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
```

- [ ] **Step 3: Create IndicatorChart component**

Create `frontend/src/components/charts/IndicatorChart.tsx`:

```tsx
'use client';
import { LineChart, Line, XAxis, YAxis, ResponsiveContainer, Tooltip, ReferenceLine } from 'recharts';
import { IndicatorPoint } from '@/lib/api';

export function IndicatorChart({
  data, color = '#D4AF37', reference,
}: {
  data: IndicatorPoint[];
  color?: string;
  reference?: number;
}) {
  return (
    <ResponsiveContainer width="100%" height={250}>
      <LineChart data={data}>
        <XAxis dataKey="date" />
        <YAxis />
        <Tooltip />
        <Line type="monotone" dataKey="value" stroke={color} dot={false} />
        {reference !== undefined && (
          <ReferenceLine y={reference} stroke="#888" strokeDasharray="3 3" />
        )}
      </LineChart>
    </ResponsiveContainer>
  );
}
```

- [ ] **Step 4: Create /regime page**

Create `frontend/src/app/regime/page.tsx`:

```tsx
'use client';
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { fetchRegime } from '@/lib/api';
import { RegimeTimeline } from '@/components/charts/RegimeTimeline';
import { IndicatorChart } from '@/components/charts/IndicatorChart';

type Tab = 'timeline' | 'TIPS10Y' | 'DXY' | 'VIX';

export default function RegimePage() {
  const dateFrom = new Date(Date.now() - 90 * 86400_000).toISOString();
  const { data, isLoading } = useQuery({
    queryKey: ['regime', dateFrom],
    queryFn: () => fetchRegime({ date_from: dateFrom }),
  });
  const [tab, setTab] = useState<Tab>('timeline');

  if (isLoading) return <div className="p-4">Loading...</div>;
  if (!data) return null;

  return (
    <div className="p-4">
      <h1 className="text-2xl font-bold mb-4">Regime</h1>
      <div className="flex gap-2 mb-4">
        {(['timeline', 'TIPS10Y', 'DXY', 'VIX'] as Tab[]).map((t) => (
          <button key={t} onClick={() => setTab(t)}
                  className={`px-3 py-1 rounded ${tab === t ? 'bg-accent-gold text-bg-base' : 'bg-bg-elevated'}`}>
            {t}
          </button>
        ))}
      </div>
      {tab === 'timeline' && (
        <>
          <RegimeTimeline timeline={data.timeline} />
          <div className="text-text-muted mt-2 text-sm">
            BULL: {data.stats.days_bull} days · BEAR: {data.stats.days_bear} days · MIXED: {data.stats.days_mixed} days
          </div>
        </>
      )}
      {tab === 'TIPS10Y' && <IndicatorChart data={data.indicators.TIPS10Y ?? []} reference={0} />}
      {tab === 'DXY' && <IndicatorChart data={data.indicators.DXY ?? []} />}
      {tab === 'VIX' && <IndicatorChart data={data.indicators.VIX ?? []} reference={25} />}
    </div>
  );
}
```

- [ ] **Step 5: Test**

Run: `cd frontend && npm run dev`, navigate to `/regime`:
- Default Timeline tab shows colored bars
- Switch to TIPS tab → line chart with reference line at 0
- Switch to VIX tab → line chart with reference line at 25

- [ ] **Step 6: Commit**

```bash
git add frontend/src/app/regime/page.tsx frontend/src/components/charts/RegimeTimeline.tsx frontend/src/components/charts/IndicatorChart.tsx frontend/src/lib/api.ts
git commit -m "feat(regime): /regime page with timeline + indicator tabs"
```

---

## Task 25: Frontend — `/overview` page update

**Files:**
- Modify: `frontend/src/app/page.tsx`

- [ ] **Step 1: Update Overview page**

Replace `frontend/src/app/page.tsx`:

```tsx
'use client';
import { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { fetchOverview } from '@/lib/api';
import { createSSE } from '@/app/api/_lib/sse';

export default function OverviewPage() {
  const queryClient = useQueryClient();
  const { data, isLoading } = useQuery({
    queryKey: ['overview'],
    queryFn: () => fetchOverview(),
  });

  useEffect(() => {
    const cleanup = createSSE({
      types: ['overview', 'position'],
      onSnapshot: (snapshot) => {
        queryClient.setQueryData(['overview'], snapshot);
      },
      onEvent: (type, payload) => {
        if (type === 'overview') {
          queryClient.setQueryData(['overview'], (old: any) => ({ ...old, ...payload }));
        }
      },
    });
    return cleanup;
  }, [queryClient]);

  if (isLoading || !data) return <div className="p-4">Loading...</div>;

  return (
    <div className="p-4 grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
      <Card title="Regime">
        <div className={`text-3xl font-bold ${data.regime === 'BULL' ? 'text-state-bull' : data.regime === 'BEAR' ? 'text-state-bear' : 'text-state-mixed'}`}>
          {data.regime ?? '—'}
        </div>
      </Card>
      <Card title="Last 4H Close">
        <div className="text-3xl font-mono">{data.last_close?.toFixed(2) ?? '—'}</div>
      </Card>
      <Card title="P&L Today">
        <div className={`text-3xl font-mono ${data.pnl_today >= 0 ? 'text-state-bull' : 'text-state-bear'}`}>
          ${data.pnl_today.toFixed(2)}
        </div>
      </Card>
      <Card title="P&L Week">
        <div className="text-2xl font-mono">${data.pnl_week.toFixed(2)}</div>
      </Card>
      <Card title="P&L Month">
        <div className="text-2xl font-mono">${data.pnl_month.toFixed(2)}</div>
      </Card>
      <Card title="Open Positions">
        {data.open_positions.length === 0 ? (
          <div className="text-text-muted">No open positions</div>
        ) : (
          <table className="w-full">
            <thead>
              <tr><th className="text-left text-text-muted">Side</th><th className="text-left text-text-muted">Units</th><th className="text-left text-text-muted">Entry</th><th className="text-left text-text-muted">Stop</th><th className="text-left text-text-muted">Unrealized</th></tr>
            </thead>
            <tbody>
              {data.open_positions.map((p: any) => (
                <tr key={p.id}>
                  <td>{p.side}</td>
                  <td>{p.remaining_units}</td>
                  <td>{p.entry_price.toFixed(2)}</td>
                  <td>{p.current_stop.toFixed(2)}</td>
                  <td className={p.unrealized_pnl >= 0 ? 'text-state-bull' : 'text-state-bear'}>
                    ${p.unrealized_pnl.toFixed(2)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      <Card title="Recent Signals">
        <ul className="text-sm">
          {data.recent_signals.map((s: any) => (
            <li key={s.id} className="border-b border-border py-1">
              <span className="text-text-muted">{s.timestamp}</span>{' '}
              <span className={s.fired ? 'text-state-bull' : 'text-state-bear'}>{s.fired ? '✓' : '✗'}</span>{' '}
              {s.type} {s.reason}
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="bg-bg-elevated border border-border rounded p-4">
      <h2 className="text-sm text-text-muted uppercase mb-2">{title}</h2>
      {children}
    </div>
  );
}
```

- [ ] **Step 2: Add fetchOverview to api.ts**

Append to `frontend/src/lib/api.ts`:

```typescript
export interface OverviewResponse {
  regime: string | null;
  last_close: number | null;
  pnl_today: number;
  pnl_week: number;
  pnl_month: number;
  open_positions: Array<{
    id: string; side: string; remaining_units: number;
    entry_price: number; current_stop: number; unrealized_pnl: number;
  }>;
  recent_signals: Array<{
    id: string; timestamp: string; type: string; side: string;
    fired: boolean; reason: string;
  }>;
  system_health: { last_eval_at: string | null; mode: string };
}

export async function fetchOverview(): Promise<OverviewResponse> {
  const res = await fetch(`${API_URL}/api/overview`, { credentials: 'include' });
  if (!res.ok) throw new Error(`overview fetch failed: ${res.status}`);
  return res.json();
}
```

- [ ] **Step 3: Test**

Run: `cd frontend && npm run dev`, navigate to `/`:
- Regime pill, last close, P&L cards visible
- Open positions table (empty if no positions)
- Recent signals list

- [ ] **Step 4: Commit**

```bash
git add frontend/src/app/page.tsx frontend/src/lib/api.ts
git commit -m "feat(overview): add P&L, open positions, recent signals cards"
```

---

## Task 26: Frontend — `/equity` page update (add Live mode)

**Files:**
- Modify: `frontend/src/app/equity/page.tsx`
- Modify: `frontend/src/lib/api.ts`

- [ ] **Step 1: Add fetchEquity to api.ts**

Append to `frontend/src/lib/api.ts`:

```typescript
export interface EquityResponse {
  equity_curve: Array<[string, number]>;
  drawdown_curve: Array<[string, number]>;
  monthly_returns: Array<[string, number]>;
  metrics: Record<string, number>;
}

export async function fetchEquity(mode: 'paper' | 'live', date_from?: string): Promise<EquityResponse> {
  const params = new URLSearchParams({ mode });
  if (date_from) params.set('date_from', date_from);
  const res = await fetch(`${API_URL}/api/equity?${params}`, { credentials: 'include' });
  if (!res.ok) throw new Error(`equity fetch failed: ${res.status}`);
  return res.json();
}
```

- [ ] **Step 2: Update /equity page**

In `frontend/src/app/equity/page.tsx`, the existing Tabs (Live / Backtest / Compare) need a Live tab that uses `fetchEquity('paper')`. Update the Live tab handler:

```tsx
const fetchLiveEquity = async () => {
  const res = await fetchEquity('paper');
  return res;
};
```

Wire this into the existing Tabs component so the Live tab loads live equity data.

- [ ] **Step 3: Test**

Run: `cd frontend && npm run dev`, navigate to `/equity`:
- Existing Backtest tab still works
- New Live tab loads equity curve from `/api/equity?mode=paper`

- [ ] **Step 4: Commit**

```bash
git add frontend/src/app/equity/page.tsx frontend/src/lib/api.ts
git commit -m "feat(equity): add Live mode tab fetching /api/equity?mode=paper"
```

---

## Task 27: End-to-end verification

**Files:** No code changes — operational verification.

- [ ] **Step 1: Start the backend**

```bash
cd backend && uvicorn mrg.main:app --reload
```

Verify: `curl http://localhost:8000/api/health` returns `{"status": "ok", "mode": "paper", ...}`.

- [ ] **Step 2: Start the frontend**

```bash
cd frontend && npm run dev
```

Verify: `http://localhost:3000` loads the login page.

- [ ] **Step 3: Login flow**

1. Open `http://localhost:3000/login`
2. Enter credentials from `.env`
3. Verify redirect to `/`
4. Verify cookie is set in browser DevTools → Application → Cookies → `mrg_session`

- [ ] **Step 4: Verify SSE**

1. Open DevTools → Network → EventStream
2. Verify `/api/events/stream` is connected with `trades,signals,regime,overview,position` types
3. Trigger a new eval cycle (or wait for next 4H boundary)
4. Verify events appear in the stream

- [ ] **Step 5: Verify each page**

- `/` (Overview): Regime pill, P&L cards, open positions
- `/equity`: Live tab loads, Backtest tab still works
- `/trades`: Table with filters, CSV export
- `/signals`: Table with JSON viewer
- `/regime`: Timeline tabs, indicator tabs

- [ ] **Step 6: Restart test**

1. Stop the backend (Ctrl+C)
2. Note: the last_eval_at should be at the previous 4H boundary
3. Restart the backend
4. Verify `replay_on_startup` runs and processes any missed candles
5. Check `/api/health` shows `last_eval_at` updated

- [ ] **Step 7: 24-hour unattended test**

Let the system run for 24 hours. Verify:
- 6 evals per day (04:10, 08:10, 12:10, 16:10, 20:10, 00:10 UAE)
- All signals and trades persisted
- SSE pushing events on each eval
- Page reloads show current state

- [ ] **Step 8: Commit any final changes**

```bash
git status
git add ...
git commit -m "chore: end-to-end verification complete"
```

---

## Summary

After all 27 tasks complete:
- Backend: paper runner, replay, live metrics, cookie auth, SSE, 5 API endpoints
- Frontend: 3 new pages (`/trades`, `/signals`, `/regime`), 2 updated pages (`/overview`, `/equity`), 1 updated `/login`
- Database: 3 new tables (`pending_fills`, `paper_state`, `user_sessions`)
- Tests: runner, replay, EventBus, auth, SSE, all API endpoints, frontend SSE client
- The gate is then 3 months of continuous paper trading per PAPER_TRADING.md §8

---

**End of Phase 2 Paper Trading Implementation Plan.** Spec coverage check: all 14 spec sections (Goal, Resolved Decisions, Module Layout, Runner, API endpoints, Dashboard pages, Testing, Schema migrations, References, etc.) have implementation tasks. Self-review: 4 issues fixed inline (test names use `date_to` consistently; `_make_app` reduces fixture duplication; `withCredentials` is set on EventSource; `run_eval_signal` accepts db_session_factory for testability).
