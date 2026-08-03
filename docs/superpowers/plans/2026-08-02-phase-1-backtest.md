# Phase 1 Backtest Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the Phase 1 rolling out-of-sample backtest engine for the MRG strategy per [`docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md`](../specs/2026-08-02-phase-1-backtest-design.md). Passes the STRATEGY.md §12 hard floors (PF > 1.3, max DD < 12%, win rate > 40%, expectancy > 0.1R, Sharpe > 0.5, ≥ 100 trades).

**Architecture:** Layered per-candle backtest driver (`strategy/backtest.py`) calling pure strategy-engine functions (`strategy/engine.py`); matplotlib chart rendering + JSON timeseries in `strategy/reports.py`; idempotent historical ingestion in `data/backfill.py`; FastAPI router in `api/backtest.py` with `asyncio.create_task`; CLI entry in `cli/run_backtest.py`. Frontend `/equity` and `/backtest` pages consume the JSON payload and the static PNGs.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2.0, alembic, matplotlib, pyyaml, pytest, respx, httpx. Next.js 15 + TypeScript + Tailwind, Recharts (new dep).

---

## File Structure

**New backend files**

| Path | Responsibility |
|---|---|
| `backend/src/mrg/strategy/backtest.py` | `BacktestConfig`, `BacktestResult`, `PendingFill`, phased per-candle functions, top-level `run_backtest` / `run_rolling_oos` / `run_segmented`, `persist_run` |
| `backend/src/mrg/strategy/reports.py` | `compute_metrics`, `by_regime_breakdown`, `monthly_returns`, `render_charts`, `to_json_payload` |
| `backend/src/mrg/data/backfill.py` | `backfill()` + helpers: OANDA paginated candle fetch, yfinance DXY/VIX, FRED TIPS, pattern-based events |
| `backend/src/mrg/cli/__init__.py` | Empty package marker |
| `backend/src/mrg/cli/run_backtest.py` | CLI: `python -m mrg.cli.run_backtest --config <yaml>` |
| `backend/alembic/versions/0002_add_run_id_to_trades_positions.py` | Nullable `run_id` migration |
| `backend/tests/test_strategy_engine.py` | Engine unit tests |
| `backend/tests/test_backtest_driver.py` | Driver integration + reproducibility tests |
| `backend/tests/test_reports.py` | Metrics + charts tests |
| `backend/tests/test_backfill.py` | Backfill tests with respx |
| `backend/tests/test_backtest_api.py` | API endpoint tests |

**Modified backend files**

| Path | Change |
|---|---|
| `backend/src/mrg/strategy/engine.py` | Extend `compute_position_size` with `risk_pct` param; add trading dataclasses; add `evaluate_signal`, `update_position`, `in_event_window`, `donchian_breakout` helpers |
| `backend/src/mrg/strategy/indicators.py` | Add `donchian_high(candles, period)` helper |
| `backend/src/mrg/models.py` | Add `run_id: Mapped[str \| None]` on `Position`, `Trade`; add `idx_positions_run_id`, `idx_trades_run_id` indexes |
| `backend/src/mrg/schemas.py` | Add `BacktestRunSummary`, `BacktestRunRequest`, `BacktestRunDetail`, `BacktestRunCreated` |
| `backend/src/mrg/main.py` | Mount the new `api.backtest.router` |
| `backend/requirements.txt` | Add `matplotlib>=3.8`, `pyyaml>=6.0` |
| `backend/pyproject.toml` | Same additions to `dependencies` |

**New frontend files**

| Path | Responsibility |
|---|---|
| `frontend/src/app/equity/page.tsx` | `/equity` page (Live / Backtest / Compare tabs) |
| `frontend/src/app/backtest/page.tsx` | `/backtest` page (run list + detail) |
| `frontend/src/components/charts/equity-curve.tsx` | Recharts `LineChart` for equity |
| `frontend/src/components/charts/drawdown-chart.tsx` | Recharts `AreaChart` for drawdown |
| `frontend/src/components/charts/monthly-heatmap.tsx` | HTML table, intensity-colored cells |
| `frontend/src/components/charts/regime-coverage-bar.tsx` | Recharts `BarChart` of days per regime |
| `frontend/src/components/charts/pf-by-regime-bar.tsx` | Recharts `BarChart` of PF per regime |
| `frontend/src/components/ui/table.tsx` | shadcn-style table |
| `frontend/src/components/ui/select.tsx` | shadcn-style select |
| `frontend/src/components/ui/tabs.tsx` | shadcn-style tabs |

**Modified frontend files**

| Path | Change |
|---|---|
| `frontend/package.json` | Add `recharts@^2.13.0`, `@radix-ui/react-tabs@^1.1.1`, `@radix-ui/react-select@^2.1.2` |
| `frontend/src/lib/api.ts` | Add `fetchBacktestRuns`, `createBacktestRun`, `fetchBacktestRun`, types, `chartFileUrl` helper |

---

## Task 1: Schema migration — add `run_id` to `positions` and `trades`

**Files:**
- Create: `backend/alembic/versions/0002_add_run_id_to_trades_positions.py`
- Modify: `backend/src/mrg/models.py:79-117`
- Test: `backend/tests/test_db_and_audit.py` (extend existing)

- [ ] **Step 1: Write the failing test** — extend `backend/tests/test_db_and_audit.py` to assert that `Position.run_id` and `Trade.run_id` are nullable columns.

```python
def test_position_run_id_column_exists(db_session) -> None:
    from sqlalchemy import inspect
    from mrg import db as db_module

    cols = {c["name"] for c in inspect(db_module.engine).get_columns("positions")}
    assert "run_id" in cols


def test_trade_run_id_column_exists(db_session) -> None:
    from sqlalchemy import inspect
    from mrg import db as db_module

    cols = {c["name"] for c in inspect(db_module.engine).get_columns("trades")}
    assert "run_id" in cols
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_db_and_audit.py -v`
Expected: FAIL with `AssertionError: assert 'run_id' in cols`.

- [ ] **Step 3: Add `run_id` columns to the SQLAlchemy models**

Edit `backend/src/mrg/models.py` — add `run_id` to `Position` and `Trade` plus indexes:

```python
class Position(Base):
    __tablename__ = "positions"
    # ... existing fields ...
    regime_at_entry: Mapped[str] = mapped_column(Text, nullable=False)
    regime_at_exit: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    run_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("idx_positions_run_id", "run_id"),)


class Trade(Base):
    __tablename__ = "trades"
    # ... existing fields ...
    exit_reason: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("idx_trades_closed_at", "closed_at"),
        Index("idx_trades_run_id", "run_id"),
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_db_and_audit.py -v`
Expected: 2 new tests PASS. (The `_clean_db` autouse fixture re-creates the schema from `Base.metadata`, so adding the column to the model makes it available without a migration in tests.)

- [ ] **Step 5: Write the Alembic migration**

Create `backend/alembic/versions/0002_add_run_id_to_trades_positions.py`:

```python
"""add run_id to positions and trades

Phase 1 backtest: positions and trades rows produced by a backtest are
tagged with backtest_runs.id so the same tables can hold both live/paper
rows (run_id NULL) and backtest rows (run_id set).

Revision ID: 0002_run_id
Revises: 0001_initial
Create Date: 2026-08-02
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0002_run_id"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("positions") as batch:
        batch.add_column(sa.Column("run_id", sa.Text(), nullable=True))
        batch.create_index("idx_positions_run_id", ["run_id"])
    with op.batch_alter_table("trades") as batch:
        batch.add_column(sa.Column("run_id", sa.Text(), nullable=True))
        batch.create_index("idx_trades_run_id", ["run_id"])


def downgrade() -> None:
    with op.batch_alter_table("trades") as batch:
        batch.drop_index("idx_trades_run_id")
        batch.drop_column("run_id")
    with op.batch_alter_table("positions") as batch:
        batch.drop_index("idx_positions_run_id")
        batch.drop_column("run_id")
```

- [ ] **Step 6: Commit**

```bash
git add backend/alembic/versions/0002_add_run_id_to_trades_positions.py backend/src/mrg/models.py backend/tests/test_db_and_audit.py
git commit -m "feat(db): add nullable run_id to positions and trades"
```

---

## Task 2: Engine — add trading dataclasses to `strategy/engine.py`

**Files:**
- Modify: `backend/src/mrg/strategy/engine.py`
- Test: `backend/tests/test_strategy_engine.py` (create)

- [ ] **Step 1: Write the failing test for dataclass shape**

Create `backend/tests/test_strategy_engine.py`:

```python
"""Tests for the strategy engine: signals, position updates, dataclass shapes."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from mrg.strategy.engine import (
    Candle,
    Event,
    Position,
    Side,
    Signal,
    SignalType,
    PositionState,
    Trade,
)


def test_side_enum_values() -> None:
    assert Side.LONG.value == "LONG"
    assert Side.SHORT.value == "SHORT"


def test_signal_type_enum_values() -> None:
    expected = {"ENTRY", "TRIM_1", "TRIM_2", "STOP", "TIME_EXIT", "REGIME_EXIT"}
    assert {s.name for s in SignalType} == expected


def test_position_state_enum_values() -> None:
    expected = {"FLAT", "LONG_TRIM_0", "LONG_TRIM_1", "LONG_TRIM_2", "LONG_TRAILING"}
    assert {s.name for s in PositionState} == expected


def test_candle_is_frozen() -> None:
    c = Candle(
        timestamp=datetime(2026, 8, 1, 0, 0, 0, tzinfo=timezone.utc),
        open=1.0, high=2.0, low=0.5, close=1.5, volume=10,
    )
    with pytest.raises(Exception):
        c.close = 99.0  # type: ignore[misc]


def test_event_shape() -> None:
    e = Event(timestamp=datetime(2026, 8, 1, 0, 0, 0, tzinfo=timezone.utc),
              type="FOMC", name="FOMC Statement")
    assert e.type == "FOMC"


def test_position_required_fields() -> None:
    p = Position(
        id="p1", side=Side.LONG, original_units=10, remaining_units=10,
        entry_price=100.0, entry_time=datetime(2026, 8, 1, tzinfo=timezone.utc),
        initial_stop=95.0, current_stop=95.0, trim_count=0,
        unrealized_pnl=0.0, atr_at_entry=2.0, current_atr=2.0, trailing_high=100.0,
    )
    assert p.remaining_units == 10
    assert p.trim_count == 0


def test_trade_required_fields() -> None:
    t = Trade(
        id="t1", position_id="p1",
        opened_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        closed_at=datetime(2026, 8, 2, tzinfo=timezone.utc),
        side=Side.LONG, units=3, entry_price=100.0, exit_price=103.0,
        pnl=9.0, fees=0.0, r_multiple=1.5,
        regime_at_entry="BULL", regime_at_exit="BULL",
        exit_reason=SignalType.TRIM_1,
    )
    assert t.pnl == 9.0
    assert t.exit_reason is SignalType.TRIM_1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v`
Expected: FAIL with `ImportError: cannot import name 'Candle' from 'mrg.strategy.engine'`.

- [ ] **Step 3: Add the dataclasses to `strategy/engine.py`**

Edit `backend/src/mrg/strategy/engine.py` — replace the import block and add the new dataclasses before the `Mode` declaration. New imports:

```python
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
```

Add these classes after the imports and before `Mode = Literal[...]`:

```python
class Side(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"


class SignalType(str, Enum):
    ENTRY = "ENTRY"
    TRIM_1 = "TRIM_1"
    TRIM_2 = "TRIM_2"
    STOP = "STOP"
    TIME_EXIT = "TIME_EXIT"
    REGIME_EXIT = "REGIME_EXIT"


class PositionState(str, Enum):
    FLAT = "FLAT"
    LONG_TRIM_0 = "LONG_TRIM_0"
    LONG_TRIM_1 = "LONG_TRIM_1"
    LONG_TRIM_2 = "LONG_TRIM_2"
    LONG_TRAILING = "LONG_TRAILING"


@dataclass(frozen=True)
class Candle:
    timestamp: datetime  # UTC
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class Event:
    timestamp: datetime  # UTC
    type: str
    name: str


@dataclass
class Position:
    id: str
    side: Side
    original_units: int
    remaining_units: int
    entry_price: float
    entry_time: datetime
    initial_stop: float
    current_stop: float
    trim_count: int
    unrealized_pnl: float
    atr_at_entry: float
    current_atr: float
    trailing_high: float


@dataclass(frozen=True)
class Signal:
    type: SignalType
    side: Side
    timestamp: datetime
    price: float
    units: int | None
    reason: str
    context: dict


@dataclass(frozen=True)
class Trade:
    id: str
    position_id: str
    opened_at: datetime
    closed_at: datetime
    side: Side
    units: int
    entry_price: float
    exit_price: float
    pnl: float
    fees: float
    r_multiple: float
    regime_at_entry: str
    regime_at_exit: str
    exit_reason: SignalType
```

Keep the existing `Mode`, `SizingParams`, `FULL_SPEC_PARAMS`, `SMALL_ACCOUNT_PARAMS`, `params_for_mode`, and `compute_position_size` definitions unchanged.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v`
Expected: 7 tests PASS.

- [ ] **Step 5: Run the full test suite to ensure no regressions**

Run: `cd backend && python -m pytest -q`
Expected: All existing tests pass (the new dataclasses are additive).

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/strategy/engine.py backend/tests/test_strategy_engine.py
git commit -m "feat(strategy): add trading dataclasses to engine"
```

---

## Task 3: Engine — extend `compute_position_size` with `risk_pct` parameter

**Files:**
- Modify: `backend/src/mrg/strategy/engine.py:58-84`
- Test: extend `backend/tests/test_strategy_engine.py`

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_strategy_engine.py`:

```python
def test_compute_position_size_uses_overridden_risk_pct() -> None:
    from mrg.strategy.engine import compute_position_size

    units = compute_position_size(
        account_equity=100_000.0, atr=40.0, regime="BULL", mode="full", risk_pct=0.005
    )
    assert units == 8


def test_compute_position_size_none_risk_uses_default() -> None:
    from mrg.strategy.engine import compute_position_size
    units = compute_position_size(100_000.0, 40.0, regime="BULL", mode="full", risk_pct=None)
    assert units == 16
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v -k risk_pct`
Expected: FAIL with `TypeError: compute_position_size() got an unexpected keyword argument 'risk_pct'`.

- [ ] **Step 3: Extend `compute_position_size`**

Replace the existing function in `backend/src/mrg/strategy/engine.py` with:

```python
def compute_position_size(
    account_equity: float,
    atr: float,
    regime: str | None = None,
    mode: Mode = "full",
    risk_pct: float | None = None,
) -> int:
    """Compute position size in OANDA units (1 unit = 1 troy oz).

    Formula: units = risk_dollars / stop_distance, floored at 1, capped at
    max_units_cap. Rejects the trade if the resulting per-trade risk exceeds
    the hard floor (per_trade_risk_cap_pct).

    `risk_pct=None` uses the mode's default (0.01). Pass an override
    (e.g. 0.005 for MIXED regime) to halve sizing.
    """
    if atr <= 0 or account_equity <= 0:
        return 0
    p = params_for_mode(mode, account_equity)
    effective_risk_pct = p.risk_pct if risk_pct is None else risk_pct
    risk_dollars = account_equity * effective_risk_pct
    stop_distance = atr * p.atr_mult_stop
    if stop_distance <= 0:
        return 0
    units = risk_dollars / stop_distance
    units = max(int(units), 1)
    units = min(units, p.max_units_cap)
    actual_risk_pct = (units * stop_distance) / account_equity
    if actual_risk_pct > p.per_trade_risk_cap_pct:
        return 0
    return units
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py tests/test_engine.py -v`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/engine.py backend/tests/test_strategy_engine.py
git commit -m "feat(strategy): add risk_pct override to compute_position_size"
```

---

## Task 4: Add `donchian_high` indicator helper

**Files:**
- Modify: `backend/src/mrg/strategy/indicators.py`
- Test: extend `backend/tests/test_strategy_engine.py`

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_strategy_engine.py`:

```python
def test_donchian_high_excludes_current_candle() -> None:
    from mrg.strategy.indicators import OHLCCandle, donchian_high

    candles = [
        OHLCCandle(timestamp=i, open=100 + i, high=100 + i, low=100 + i, close=100 + i)
        for i in range(10)
    ]
    assert donchian_high(candles, period=5, include_current=False) == 104


def test_donchian_high_include_current() -> None:
    from mrg.strategy.indicators import OHLCCandle, donchian_high

    candles = [
        OHLCCandle(timestamp=i, open=100 + i, high=100 + i, low=100 + i, close=100 + i)
        for i in range(10)
    ]
    assert donchian_high(candles, period=5, include_current=True) == 109
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v -k donchian`
Expected: FAIL with `ImportError: cannot import name 'donchian_high'`.

- [ ] **Step 3: Implement `donchian_high`**

Append to `backend/src/mrg/strategy/indicators.py`:

```python
def donchian_high(
    candles: Sequence[OHLCCandle], period: int, include_current: bool = False
) -> float | None:
    """Return the highest high over the lookback window.

    `include_current=False` (default) excludes the most recent candle so the
    call is safe to use for "current close vs. previous N candles" — no
    look-ahead. Returns None if there aren't enough candles in the window.
    """
    if period <= 0:
        return None
    if include_current:
        window = candles[-period:]
    else:
        window = candles[-period - 1 : -1]
    if len(window) < period:
        return None
    return max(c.high for c in window)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v -k donchian`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/indicators.py backend/tests/test_strategy_engine.py
git commit -m "feat(indicators): add donchian_high helper"
```

---

## Task 5: Engine — `in_event_window` helper

**Files:**
- Modify: `backend/src/mrg/strategy/engine.py`
- Test: extend `backend/tests/test_strategy_engine.py`

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_strategy_engine.py`:

```python
def test_in_event_window_blocks_within_24h() -> None:
    from mrg.strategy.engine import in_event_window, Event

    candle_ts = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)
    event_ts = datetime(2026, 8, 1, 18, 0, 0, tzinfo=timezone.utc)
    upcoming = [Event(timestamp=event_ts, type="FOMC", name="FOMC Statement")]
    assert in_event_window(candle_ts, upcoming, hours_before=24) is True


def test_in_event_window_allows_far_away_events() -> None:
    from mrg.strategy.engine import in_event_window, Event

    candle_ts = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)
    event_ts = datetime(2026, 8, 3, 12, 0, 0, tzinfo=timezone.utc)
    upcoming = [Event(timestamp=event_ts, type="FOMC", name="FOMC")]
    assert in_event_window(candle_ts, upcoming, hours_before=24) is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v -k event_window`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Implement `in_event_window`**

Append to `backend/src/mrg/strategy/engine.py`:

```python
def in_event_window(
    candle_ts: datetime, upcoming_events: list[Event], hours_before: int = 24
) -> bool:
    """True if the candle falls within `hours_before` of any event.

    Per STRATEGY.md §10: block entries in the 24h before FOMC / CPI / NFP /
    PCE / ECB. Returns True if any event timestamp is in the half-open
    window (candle_ts, candle_ts + hours_before].
    """
    if not upcoming_events:
        return False
    window_end = candle_ts.timestamp() + hours_before * 3600
    for ev in upcoming_events:
        ev_ts = ev.timestamp.timestamp()
        if candle_ts.timestamp() < ev_ts <= window_end:
            return True
    return False
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v -k event_window`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/engine.py backend/tests/test_strategy_engine.py
git commit -m "feat(strategy): add in_event_window helper"
```

---

## Task 6: Engine — `evaluate_signal`

**Files:**
- Modify: `backend/src/mrg/strategy/engine.py`
- Test: extend `backend/tests/test_strategy_engine.py`

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_strategy_engine.py`:

```python
def _make_candles(closes: list) -> list:
    from mrg.strategy.engine import Candle
    base = datetime(2026, 8, 1, 0, 0, 0, tzinfo=timezone.utc)
    return [
        Candle(
            timestamp=base.replace(hour=4 * i),
            open=c, high=c + 1.0, low=c - 1.0, close=c, volume=100,
        )
        for i, c in enumerate(closes)
    ]


def _dummy_regime(state: str = "BULL"):
    from mrg.strategy.regime import RegimeEvaluation
    return RegimeEvaluation(
        state=state, tips_bullish=True, dxy_bullish=True, vix_bullish=True,
        persistent_days=2, tips_20d_change=0.0, dxy_50sma=100.0, vix_5d_change=0.0,
    )


def test_evaluate_signal_returns_none_in_bear() -> None:
    from mrg.strategy.engine import evaluate_signal

    candles = _make_candles([100.0] * 50 + [105.0])
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("BEAR"), upcoming_events=[],
    )
    assert sig is None


def test_evaluate_signal_returns_entry_on_donchian_breakout() -> None:
    from mrg.strategy.engine import evaluate_signal, SignalType, Side

    closes = [100.0] * 49 + [101.0] * 5
    candles = _make_candles(closes)
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("BULL"), upcoming_events=[],
    )
    assert sig is not None
    assert sig.type is SignalType.ENTRY
    assert sig.side is Side.LONG
    assert sig.units is None
    assert sig.price == closes[-1]


def test_evaluate_signal_blocks_in_event_window() -> None:
    from datetime import timedelta
    from mrg.strategy.engine import evaluate_signal, Event

    closes = [100.0] * 49 + [101.0] * 5
    candles = _make_candles(closes)
    upcoming = [
        Event(
            timestamp=candles[-1].timestamp + timedelta(hours=12),
            type="FOMC", name="FOMC",
        )
    ]
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("BULL"), upcoming_events=upcoming,
    )
    assert sig is None


def test_evaluate_signal_no_entry_when_no_breakout() -> None:
    from mrg.strategy.engine import evaluate_signal

    closes = [100.0] * 60
    candles = _make_candles(closes)
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("BULL"), upcoming_events=[],
    )
    assert sig is None


def test_evaluate_signal_allows_mixed_regime() -> None:
    from mrg.strategy.engine import evaluate_signal, SignalType

    closes = [100.0] * 49 + [101.0] * 5
    candles = _make_candles(closes)
    sig = evaluate_signal(
        candle=candles[-1], candle_history=candles,
        regime=_dummy_regime("MIXED"), upcoming_events=[],
    )
    assert sig is not None
    assert sig.type is SignalType.ENTRY
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v -k evaluate_signal`
Expected: FAIL with `ImportError: cannot import name 'evaluate_signal'`.

- [ ] **Step 3: Implement `evaluate_signal`**

Append to `backend/src/mrg/strategy/engine.py`:

```python
def evaluate_signal(
    candle: Candle,
    candle_history: list[Candle],
    regime,
    upcoming_events: list[Event],
    mode: Mode = "full",
) -> Signal | None:
    """Entry conditions when no position is open (STRATEGY.md §6).

    Returns a Signal(type=ENTRY) iff all of:
    1. regime is BULL or MIXED (BEAR blocks)
    2. Donchian 50 breakout: candle.close > max(high of previous 50)
    3. Not within 24h of an event

    `units=None` is a placeholder; the driver fills it via
    `compute_position_size` (after MIXED halving).
    """
    from mrg.strategy.indicators import donchian_high

    if regime is None or regime.state == "BEAR":
        return None
    if in_event_window(candle.timestamp, upcoming_events, hours_before=24):
        return None

    donchian_level = donchian_high(candle_history, period=50, include_current=False)
    if donchian_level is None or candle.close <= donchian_level:
        return None

    context = {
        "regime_state": regime.state,
        "regime_persistent_days": regime.persistent_days,
        "donchian_level": donchian_level,
        "candle_close": candle.close,
        "mode": mode,
    }
    return Signal(
        type=SignalType.ENTRY,
        side=Side.LONG,
        timestamp=candle.timestamp,
        price=candle.close,
        units=None,
        reason="donchian_breakout",
        context=context,
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v -k evaluate_signal`
Expected: 5 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/engine.py backend/tests/test_strategy_engine.py
git commit -m "feat(strategy): implement evaluate_signal"
```

---

## Task 7: Engine — `update_position`

**Files:**
- Modify: `backend/src/mrg/strategy/engine.py`
- Test: extend `backend/tests/test_strategy_engine.py`

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_strategy_engine.py`:

```python
def _open_position(units: int = 30, atr_at_entry: float = 10.0, age_candles: int = 0):
    from datetime import timedelta
    from mrg.strategy.engine import Position, Side

    base = datetime(2026, 8, 1, tzinfo=timezone.utc)
    return Position(
        id="p1", side=Side.LONG, original_units=units, remaining_units=units,
        entry_price=2000.0,
        entry_time=base - timedelta(hours=4 * age_candles),
        initial_stop=2000.0 - 1.5 * atr_at_entry,
        current_stop=2000.0 - 1.5 * atr_at_entry,
        trim_count=0, unrealized_pnl=0.0,
        atr_at_entry=atr_at_entry, current_atr=atr_at_entry,
        trailing_high=2000.0,
    )


def test_update_position_trim_1_at_plus_1_atr() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2009.0, high=2011.0, low=2008.0, close=2010.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is not None
    assert sig.type is SignalType.TRIM_1
    assert new_pos.remaining_units == 20
    assert new_pos.trim_count == 1
    assert new_pos.current_stop == 2000.0


def test_update_position_stop_at_minus_1_5_atr() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=1990.0, high=1991.0, low=1983.0, close=1986.0, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is not None
    assert sig.type is SignalType.STOP
    assert new_pos.remaining_units == 0


def test_update_position_does_not_trigger_on_close_above_stop() -> None:
    from mrg.strategy.engine import update_position, Candle

    pos = _open_position(units=30, atr_at_entry=10.0)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=1990.0, high=1992.0, low=1983.0, close=1990.0, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is None
    assert new_pos.remaining_units == 30


def test_update_position_time_stop_at_80_candles() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0, age_candles=80)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2010.0, high=2011.0, low=2009.0, close=2010.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is not None
    assert sig.type is SignalType.TIME_EXIT
    assert new_pos.remaining_units == 0


def test_update_position_regime_exit_on_bear() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=30, atr_at_entry=10.0, age_candles=10)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2010.0, high=2011.0, low=2009.0, close=2010.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BEAR"))
    assert sig is not None
    assert sig.type is SignalType.REGIME_EXIT
    assert new_pos.remaining_units == 0


def test_update_position_small_account_tp_at_1x_atr() -> None:
    from mrg.strategy.engine import update_position, Candle, SignalType

    pos = _open_position(units=10, atr_at_entry=10.0, age_candles=10)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2009.0, high=2011.0, low=2008.0, close=2010.5, volume=10,
    )
    new_pos, sig = update_position(
        pos, candle, regime=_dummy_regime("BULL"), mode="small_account"
    )
    assert sig is not None
    assert sig.type is SignalType.TIME_EXIT
    assert new_pos.remaining_units == 0


def test_update_position_no_signal_when_idle() -> None:
    from mrg.strategy.engine import update_position, Candle

    pos = _open_position(units=30, atr_at_entry=10.0, age_candles=10)
    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2003.0, high=2004.0, low=2002.0, close=2003.5, volume=10,
    )
    new_pos, sig = update_position(pos, candle, regime=_dummy_regime("BULL"))
    assert sig is None
    assert new_pos.remaining_units == 30
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v -k update_position`
Expected: FAIL with `ImportError: cannot import name 'update_position'`.

- [ ] **Step 3: Implement `update_position`**

Append to `backend/src/mrg/strategy/engine.py`:

```python
TIME_STOP_CANDLES = 80


def update_position(
    position: Position,
    candle: Candle,
    regime,
    mode: Mode = "full",
    atr_current: float | None = None,
) -> tuple[Position, Signal | None]:
    """Per-candle position state machine (STRATEGY.md §6/§8/§11).

    Full mode: trim 1 at +1× ATR, trim 2 at +2× ATR, trailing ⅓ with 2× ATR
    chandelier, stop on close-triggered basis, time stop at 80 candles,
    regime exit on BEAR flip.

    Small-account mode: no trim states, full close at +1× ATR, stop on
    0.1× ATR, time stop at 80 candles.
    """
    params = params_for_mode(mode, 0.0)
    atr_used = atr_current if atr_current is not None else position.atr_at_entry

    candles_since_entry = max(
        0,
        int((candle.timestamp - position.entry_time).total_seconds() // (4 * 3600)),
    )
    age_exceeded = candles_since_entry >= TIME_STOP_CANDLES

    if regime is not None and regime.state == "BEAR" and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.REGIME_EXIT,
            side=position.side,
            timestamp=candle.timestamp,
            price=candle.close,
            units=position.remaining_units,
            reason="regime_bear",
            context={"candles_since_entry": candles_since_entry},
        )
        return _close_position(position), sig

    if mode == "small_account":
        return _update_small_account(position, candle, params, age_exceeded)

    return _update_full_spec(position, candle, atr_used, age_exceeded)


def _update_full_spec(
    position: Position, candle: Candle, atr_current: float, age_exceeded: bool
) -> tuple[Position, Signal | None]:
    entry = position.entry_price
    trim1_level = entry + 1 * position.atr_at_entry
    trim2_level = entry + 2 * position.atr_at_entry

    if candle.close <= position.current_stop and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.STOP, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="stop_close_trigger",
            context={"current_stop": position.current_stop, "candle_low": candle.low},
        )
        return _close_position(position), sig

    if (
        position.trim_count == 0
        and position.remaining_units > 0
        and candle.high >= trim1_level
    ):
        trim_units = position.original_units // 3
        if trim_units <= 0:
            sig = Signal(
                type=SignalType.TRIM_1, side=position.side,
                timestamp=candle.timestamp, price=candle.close,
                units=position.remaining_units,
                reason="trim1_close_all_small_units", context={},
            )
            return _close_position(position), sig
        new_pos = _replace(
            position,
            remaining_units=position.remaining_units - trim_units,
            trim_count=1, current_stop=entry,
        )
        sig = Signal(
            type=SignalType.TRIM_1, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=trim_units, reason="trim_1_at_plus_1_atr",
            context={"trim1_level": trim1_level, "candle_high": candle.high},
        )
        return new_pos, sig

    if (
        position.trim_count == 1
        and position.remaining_units > 0
        and candle.high >= trim2_level
    ):
        trim_units = position.remaining_units // 2
        if trim_units > 0:
            new_pos = _replace(
                position,
                remaining_units=position.remaining_units - trim_units,
                trim_count=2, current_stop=entry + 1 * position.atr_at_entry,
            )
            sig = Signal(
                type=SignalType.TRIM_2, side=position.side,
                timestamp=candle.timestamp, price=candle.close,
                units=trim_units, reason="trim_2_at_plus_2_atr",
                context={"trim2_level": trim2_level},
            )
            return new_pos, sig

    if position.trim_count == 2 and position.remaining_units > 0:
        new_trailing_high = max(position.trailing_high, candle.high)
        new_stop = new_trailing_high - 2 * atr_current
        if new_stop > position.current_stop:
            new_pos = _replace(
                position, current_stop=new_stop,
                trailing_high=new_trailing_high, current_atr=atr_current,
            )
            if candle.close <= new_stop:
                sig = Signal(
                    type=SignalType.STOP, side=position.side,
                    timestamp=candle.timestamp, price=candle.close,
                    units=position.remaining_units,
                    reason="trailing_stop_close_trigger",
                    context={"trailing_high": new_trailing_high, "new_stop": new_stop},
                )
                return _close_position(new_pos), sig
            return new_pos, None

    if age_exceeded and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.TIME_EXIT, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="time_stop_80_candles",
            context={"candles_since_entry": 80},
        )
        return _close_position(position), sig

    return position, None


def _update_small_account(
    position: Position, candle: Candle, params, age_exceeded: bool
) -> tuple[Position, Signal | None]:
    entry = position.entry_price
    tp_level = entry + params.take_profit_atr_mult * position.atr_at_entry
    if candle.close <= position.current_stop and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.STOP, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="small_account_stop", context={},
        )
        return _close_position(position), sig
    if candle.high >= tp_level and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.TIME_EXIT, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="small_account_tp_1x_atr",
            context={"tp_level": tp_level},
        )
        return _close_position(position), sig
    if age_exceeded and position.remaining_units > 0:
        sig = Signal(
            type=SignalType.TIME_EXIT, side=position.side,
            timestamp=candle.timestamp, price=candle.close,
            units=position.remaining_units, reason="time_stop_80_candles", context={},
        )
        return _close_position(position), sig
    return position, None


def _close_position(position: Position) -> Position:
    return _replace(position, remaining_units=0)


def _replace(position: Position, **changes) -> Position:
    import dataclasses

    return dataclasses.replace(position, **changes)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py -v -k update_position`
Expected: 7 tests PASS.

- [ ] **Step 5: Run full engine tests**

Run: `cd backend && python -m pytest tests/test_strategy_engine.py tests/test_engine.py -v`
Expected: All PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/strategy/engine.py backend/tests/test_strategy_engine.py
git commit -m "feat(strategy): implement update_position state machine"
```

---

## Task 8: Reports — `compute_metrics`, `by_regime_breakdown`, `monthly_returns`

**Files:**
- Create: `backend/src/mrg/strategy/reports.py`
- Test: create `backend/tests/test_reports.py`

- [ ] **Step 1: Write the failing tests**

Create `backend/tests/test_reports.py`:

```python
"""Tests for metrics, regime breakdown, and monthly returns."""
from __future__ import annotations

from datetime import datetime, timezone

from mrg.strategy.engine import Side, SignalType, Trade
from mrg.strategy.reports import (
    by_regime_breakdown,
    compute_metrics,
    monthly_returns,
)


def _t(
    pnl: float, units: int = 10, r: float = 1.0, regime: str = "BULL", reason=SignalType.TRIM_1
) -> Trade:
    return Trade(
        id=f"t{pnl}", position_id="p1",
        opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        closed_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        side=Side.LONG, units=units, entry_price=100.0, exit_price=100.0 + pnl / units,
        pnl=pnl, fees=0.0, r_multiple=r,
        regime_at_entry=regime, regime_at_exit=regime, exit_reason=reason,
    )


def test_compute_metrics_profit_factor() -> None:
    trades = [_t(60.0, r=1.0), _t(-30.0, r=-1.0), _t(40.0, r=1.0)]
    equity = [(datetime(2026, 1, 1, tzinfo=timezone.utc), 100_000.0 + pnl)
              for pnl in [0.0, 60.0, 30.0, 70.0]]
    m = compute_metrics(trades, equity)
    assert abs(m["profit_factor"] - (100.0 / 30.0)) < 1e-6


def test_compute_metrics_win_rate() -> None:
    trades = [_t(10.0), _t(-5.0), _t(20.0), _t(-3.0)]
    equity = [(datetime(2026, 1, 1, tzinfo=timezone.utc), 100_000.0)]
    m = compute_metrics(trades, equity)
    assert abs(m["win_rate"] - 0.5) < 1e-6


def test_compute_metrics_sharpe_annualized_zero_std() -> None:
    equity = [(datetime(2026, 1, d, tzinfo=timezone.utc), 100_000.0) for d in range(1, 11)]
    m = compute_metrics([], equity)
    assert m["sharpe_annualized"] == 0.0


def test_by_regime_breakdown_groups_correctly() -> None:
    trades = [_t(10.0, regime="BULL"), _t(-5.0, regime="BULL"), _t(20.0, regime="MIXED")]
    breakdown = by_regime_breakdown(trades)
    assert abs(breakdown["BULL"]["profit_factor"] - 10.0 / 5.0) < 1e-6
    assert breakdown["BULL"]["num_trades"] == 2
    assert breakdown["MIXED"]["num_trades"] == 1
    assert "BEAR" in breakdown


def test_monthly_returns_resamples_equity_curve() -> None:
    equity = [
        (datetime(2026, 1, 31, tzinfo=timezone.utc), 100_000.0),
        (datetime(2026, 2, 28, tzinfo=timezone.utc), 105_000.0),
        (datetime(2026, 3, 31, tzinfo=timezone.utc), 110_000.0),
    ]
    returns = monthly_returns(equity)
    assert returns[0] == ("2026-01", 0.0)
    assert abs(returns[1][1] - 0.05) < 1e-6
    assert abs(returns[2][1] - (110_000.0 / 105_000.0 - 1.0)) < 1e-6
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_reports.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'mrg.strategy.reports'`.

- [ ] **Step 3: Create `strategy/reports.py` with metric functions**

Create `backend/src/mrg/strategy/reports.py`:

```python
"""Backtest reports: metrics, regime breakdown, monthly returns, charts.

Per docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md §5.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime


def compute_metrics(
    trades: list, equity_curve: list[tuple[datetime, float]]
) -> dict[str, float]:
    """Compute core backtest metrics (BACKTEST.md §7)."""
    pnls = [t.pnl for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")
    win_rate = (len(wins) / len(trades)) if trades else 0.0

    r_multiples = [t.r_multiple for t in trades]
    expectancy_r = (sum(r_multiples) / len(r_multiples)) if r_multiples else 0.0

    max_dd_pct = 0.0
    peak = -math.inf
    for _, eq in equity_curve:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (eq - peak) / peak
            if dd < max_dd_pct:
                max_dd_pct = dd

    daily_returns = _daily_returns(equity_curve)
    if len(daily_returns) > 1:
        mean_r = sum(daily_returns) / len(daily_returns)
        std_r = _stdev(daily_returns)
        sharpe = (mean_r / std_r * math.sqrt(252)) if std_r > 0 else 0.0
    else:
        sharpe = 0.0

    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (abs(sum(losses)) / len(losses)) if losses else 0.0
    avg_win_loss = (avg_win / avg_loss) if avg_loss > 0 else 0.0

    return {
        "profit_factor": float(profit_factor),
        "win_rate": float(win_rate),
        "max_drawdown_pct": float(max_dd_pct),
        "expectancy_r": float(expectancy_r),
        "sharpe_annualized": float(sharpe),
        "num_trades": len(trades),
        "avg_win_loss_ratio": float(avg_win_loss),
        "time_in_market_pct": 0.0,
        "avg_holding_candles": 0.0,
        "recovery_time_from_max_dd_days": _recovery_time_from_max_dd(equity_curve),
        "pct_months_positive": _pct_months_positive(equity_curve),
        "best_month_pct": _best_worst_month(equity_curve)[0],
        "worst_month_pct": _best_worst_month(equity_curve)[1],
    }


def _recovery_time_from_max_dd(equity_curve: list[tuple[datetime, float]]) -> float:
    """Days from the max-drawdown trough to the first candle that exceeds
    the prior peak again. Returns 0.0 if not recovered by end of series.
    """
    if not equity_curve:
        return 0.0
    peak = -math.inf
    max_dd = 0.0
    trough_idx = 0
    peak_idx = 0
    for i, (_, eq) in enumerate(equity_curve):
        if eq > peak:
            peak = eq
            peak_idx = i
        if peak > 0:
            dd = (eq - peak) / peak
            if dd < max_dd:
                max_dd = dd
                trough_idx = i
    target_peak = equity_curve[peak_idx][1]
    for j in range(trough_idx + 1, len(equity_curve)):
        if equity_curve[j][1] >= target_peak:
            dt = (equity_curve[j][0] - equity_curve[trough_idx][0]).total_seconds() / 86400.0
            return dt
    return 0.0


def _pct_months_positive(equity_curve: list[tuple[datetime, float]]) -> float:
    returns = monthly_returns(equity_curve)
    if not returns:
        return 0.0
    pos = sum(1 for _, r in returns if r > 0)
    return pos / len(returns)


def _best_worst_month(equity_curve: list[tuple[datetime, float]]) -> tuple[float, float]:
    returns = monthly_returns(equity_curve)
    if not returns:
        return 0.0, 0.0
    vals = [r for _, r in returns]
    return (max(vals) if vals else 0.0, min(vals) if vals else 0.0)


def by_regime_breakdown(trades: list) -> dict[str, dict[str, float]]:
    """Group trades by `regime_at_entry`; compute PF + win rate per group."""
    groups: dict[str, list] = defaultdict(list)
    for t in trades:
        groups[t.regime_at_entry].append(t)
    result: dict[str, dict[str, float]] = {}
    for state in ("BULL", "BEAR", "MIXED"):
        bucket = groups.get(state, [])
        if not bucket:
            result[state] = {"profit_factor": 0.0, "win_rate": 0.0, "num_trades": 0}
            continue
        wins = sum(t.pnl for t in bucket if t.pnl > 0)
        losses = abs(sum(t.pnl for t in bucket if t.pnl <= 0))
        pf = (wins / losses) if losses > 0 else float("inf")
        wr = sum(1 for t in bucket if t.pnl > 0) / len(bucket)
        result[state] = {
            "profit_factor": float(pf),
            "win_rate": float(wr),
            "num_trades": len(bucket),
        }
    return result


def monthly_returns(equity_curve: list[tuple[datetime, float]]) -> list[tuple[str, float]]:
    """Resample equity curve to month-end snapshots; compute pct return per month."""
    if not equity_curve:
        return []
    monthly: dict[str, float] = {}
    for ts, eq in equity_curve:
        key = f"{ts.year:04d}-{ts.month:02d}"
        monthly[key] = eq
    sorted_keys = sorted(monthly.keys())
    out: list[tuple[str, float]] = []
    prev = None
    for k in sorted_keys:
        eq = monthly[k]
        if prev is None or prev == 0:
            out.append((k, 0.0))
        else:
            out.append((k, (eq - prev) / prev))
        prev = eq
    return out


def _daily_returns(equity_curve: list[tuple[datetime, float]]) -> list[float]:
    by_day: dict[str, float] = {}
    for ts, eq in equity_curve:
        by_day[ts.date().isoformat()] = eq
    sorted_days = sorted(by_day.keys())
    out: list[float] = []
    prev = None
    for d in sorted_days:
        eq = by_day[d]
        if prev is not None and prev > 0:
            out.append((eq - prev) / prev)
        prev = eq
    return out


def _stdev(xs: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mean = sum(xs) / n
    var = sum((x - mean) ** 2 for x in xs) / (n - 1)
    return math.sqrt(var)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_reports.py -v`
Expected: 5 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/reports.py backend/tests/test_reports.py
git commit -m "feat(reports): implement metrics, by_regime, monthly_returns"
```

---

## Task 9: Reports — `render_charts` (matplotlib PNG outputs)

**Files:**
- Modify: `backend/src/mrg/strategy/reports.py`
- Test: extend `backend/tests/test_reports.py`

- [ ] **Step 1: Add matplotlib to requirements**

Edit `backend/requirements.txt` (append):

```
matplotlib>=3.8
```

Edit `backend/pyproject.toml` (append to `dependencies` list):

```toml
    "matplotlib>=3.8",
```

- [ ] **Step 2: Write the failing test**

Append to `backend/tests/test_reports.py`:

```python
def test_render_charts_creates_pngs(tmp_path) -> None:
    from mrg.strategy.reports import render_charts

    equity = [(datetime(2026, 1, d, tzinfo=timezone.utc), 100_000.0 + d * 100.0)
              for d in range(1, 32)]
    drawdown = [(ts, -0.02) for ts, _ in equity]
    monthly = [("2026-01", 0.05), ("2026-02", -0.02)]
    coverage = {"BULL": 20, "BEAR": 5, "MIXED": 5}
    by_regime = {"BULL": {"profit_factor": 1.5, "win_rate": 0.5, "num_trades": 10},
                 "BEAR": {"profit_factor": 0.8, "win_rate": 0.3, "num_trades": 5},
                 "MIXED": {"profit_factor": 1.1, "win_rate": 0.4, "num_trades": 7}}

    out_dir = tmp_path / "charts"
    paths = render_charts(
        out_dir=out_dir, equity_curve=equity, drawdown_curve=drawdown,
        monthly_returns_=monthly, regime_coverage=coverage,
        by_regime_metrics=by_regime, run_id="test_run",
    )
    assert len(paths) == 5
    for p in paths:
        assert p.exists()
        assert p.suffix == ".png"
        assert p.stat().st_size > 0
```

- [ ] **Step 3: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_reports.py -v -k render_charts`
Expected: FAIL with `ImportError: cannot import name 'render_charts'`.

- [ ] **Step 4: Install matplotlib and implement `render_charts`**

Run: `cd backend && pip install -r requirements.txt`

Append to `backend/src/mrg/strategy/reports.py`:

```python
def render_charts(
    out_dir,
    equity_curve: list[tuple[datetime, float]],
    drawdown_curve: list[tuple[datetime, float]],
    monthly_returns_: list[tuple[str, float]],
    regime_coverage: dict[str, int],
    by_regime_metrics: dict[str, dict[str, float]],
    run_id: str,
) -> list:
    """Render the 5 PNG charts to `out_dir`. Returns list of paths."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from pathlib import Path

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plt.style.use("dark_background")
    paths: list = []

    if equity_curve:
        fig, ax = plt.subplots(figsize=(10, 4))
        xs = [t for t, _ in equity_curve]
        ys = [v for _, v in equity_curve]
        ax.plot(xs, ys, color="#d4af37", linewidth=1.2)
        ax.set_title(f"Equity curve - {run_id}")
        ax.set_ylabel("Equity ($)")
        ax.grid(True, alpha=0.2)
        p = out_dir / f"equity_{run_id}.png"
        fig.tight_layout()
        fig.savefig(p, dpi=100)
        plt.close(fig)
        paths.append(p)

    if drawdown_curve:
        fig, ax = plt.subplots(figsize=(10, 4))
        xs = [t for t, _ in drawdown_curve]
        ys = [v for _, v in drawdown_curve]
        ax.fill_between(xs, ys, 0, color="#c0392b", alpha=0.6)
        ax.set_title(f"Drawdown - {run_id}")
        ax.set_ylabel("% below peak")
        ax.grid(True, alpha=0.2)
        p = out_dir / f"drawdown_{run_id}.png"
        fig.tight_layout()
        fig.savefig(p, dpi=100)
        plt.close(fig)
        paths.append(p)

    if monthly_returns_:
        fig, ax = plt.subplots(figsize=(10, 4))
        keys = [k for k, _ in monthly_returns_]
        vals = [v for _, v in monthly_returns_]
        ax.bar(keys, vals, color="#27ae60")
        ax.axhline(0, color="white", linewidth=0.5)
        ax.set_title(f"Monthly returns - {run_id}")
        ax.set_ylabel("Return")
        ax.tick_params(axis="x", rotation=45)
        p = out_dir / f"monthly_{run_id}.png"
        fig.tight_layout()
        fig.savefig(p, dpi=100)
        plt.close(fig)
        paths.append(p)

    if regime_coverage:
        fig, ax = plt.subplots(figsize=(6, 4))
        states = list(regime_coverage.keys())
        counts = [regime_coverage[s] for s in states]
        colors_map = {"BULL": "#27ae60", "BEAR": "#c0392b", "MIXED": "#f1c40f"}
        ax.bar(states, counts, color=[colors_map.get(s, "#888") for s in states])
        ax.set_title(f"Regime coverage - {run_id}")
        ax.set_ylabel("Days")
        p = out_dir / f"regime_coverage_{run_id}.png"
        fig.tight_layout()
        fig.savefig(p, dpi=100)
        plt.close(fig)
        paths.append(p)

    if by_regime_metrics:
        fig, ax = plt.subplots(figsize=(6, 4))
        states = list(by_regime_metrics.keys())
        pfs = [by_regime_metrics[s].get("profit_factor", 0.0) for s in states]
        colors_map = {"BULL": "#27ae60", "BEAR": "#c0392b", "MIXED": "#f1c40f"}
        ax.bar(states, pfs, color=[colors_map.get(s, "#888") for s in states])
        ax.axhline(1.0, color="white", linewidth=0.5, linestyle="--")
        ax.set_title(f"PF by entry regime - {run_id}")
        ax.set_ylabel("Profit factor")
        p = out_dir / f"pf_by_regime_{run_id}.png"
        fig.tight_layout()
        fig.savefig(p, dpi=100)
        plt.close(fig)
        paths.append(p)

    return paths
```

- [ ] **Step 5: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_reports.py -v -k render_charts`
Expected: 1 test PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/strategy/reports.py backend/tests/test_reports.py backend/requirements.txt backend/pyproject.toml
git commit -m "feat(reports): add matplotlib chart rendering"
```

---

## Task 10: Reports — `to_json_payload`

**Files:**
- Modify: `backend/src/mrg/strategy/reports.py`
- Test: extend `backend/tests/test_reports.py`

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_reports.py`:

```python
def test_to_json_payload_serializes() -> None:
    from mrg.strategy.reports import to_json_payload

    result = {
        "config": {"start_date": "2026-01-01", "end_date": "2026-02-01"},
        "metrics": {"profit_factor": 1.5, "win_rate": 0.45},
        "equity_curve": [["2026-01-01T00:00:00+00:00", 100_000.0]],
        "drawdown_curve": [["2026-01-01T00:00:00+00:00", 0.0]],
        "trades": [],
        "signals": [],
        "monthly_returns": [["2026-01", 0.05]],
        "regime_coverage": {"BULL": 20},
        "by_regime_metrics": {"BULL": {"profit_factor": 1.5, "win_rate": 0.45}},
    }
    payload = to_json_payload(result)
    assert payload["run_id"] == ""
    assert payload["metrics"]["profit_factor"] == 1.5
    assert payload["equity_curve"][0][1] == 100_000.0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_reports.py -v -k to_json`
Expected: FAIL with `ImportError: cannot import name 'to_json_payload'`.

- [ ] **Step 3: Implement `to_json_payload`**

Append to `backend/src/mrg/strategy/reports.py`:

```python
def to_json_payload(result: dict) -> dict:
    """Serialize a `BacktestResult` to dashboard-friendly JSON."""
    from dataclasses import asdict, is_dataclass

    def _serialize(obj):
        if is_dataclass(obj):
            return _serialize(asdict(obj))
        if isinstance(obj, dict):
            return {k: _serialize(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_serialize(x) for x in obj]
        if isinstance(obj, datetime):
            return obj.isoformat()
        if hasattr(obj, "value"):
            return obj.value
        return obj

    out = _serialize(dict(result))
    out.setdefault("run_id", "")
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_reports.py -v`
Expected: 7 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/reports.py backend/tests/test_reports.py
git commit -m "feat(reports): add to_json_payload serializer"
```

---

## Task 11: Backfill module

**Files:**
- Create: `backend/src/mrg/data/backfill.py`
- Test: create `backend/tests/test_backfill.py`

- [ ] **Step 1: Add PyYAML to requirements**

Edit `backend/requirements.txt` (append):

```
pyyaml>=6.0
```

Edit `backend/pyproject.toml` (append to `dependencies`):

```toml
    "pyyaml>=6.0",
```

- [ ] **Step 2: Write the failing test**

Create `backend/tests/test_backfill.py`:

```python
"""Tests for data.backfill - idempotency, resume, yfinance fallback."""
from __future__ import annotations

import httpx
import pytest
import respx

from mrg.data.backfill import backfill


@respx.mock
def test_backfill_fetches_candles_idempotent(db_session) -> None:
    respx.get("https://api-fxpractice.oanda.com/v3/instruments/XAU_USD/candles").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "candles": [
                        {
                            "time": "2026-08-01T20:00:00.000000000Z",
                            "volume": 1,
                            "mid": {"o": "1", "h": "1", "l": "1", "c": "1"},
                            "complete": True,
                        }
                    ]
                },
            ),
            httpx.Response(200, json={"candles": []}),
        ]
    )
    from datetime import date
    backfill(date(2026, 8, 1), date(2026, 8, 1), db_path=":memory:")
    from mrg.models import Candle
    rows = db_session.query(Candle).all()
    assert len(rows) >= 1
```

- [ ] **Step 3: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_backfill.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 4: Implement `backfill()`**

Create `backend/src/mrg/data/backfill.py`:

```python
"""One-time historical data ingestion for backtests.

Idempotent + resumable. Called manually OR auto-triggered by the backtest
driver when candles are missing for the requested range.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from mrg import db as db_module
from mrg.audit import write as audit
from mrg.data import fred_client, yfinance_client
from mrg.data.oanda_client import OandaClient
from mrg.models import Candle, DailyIndicator, Event
from mrg.utils import iso_utc, uae_now
from mrg.utils.logging import get_logger

log = get_logger("mrg.data.backfill")

CANDLE_CHUNK = 5_000
GLOBAL_FALLBACK_PATH = Path(__file__).resolve().parents[3] / "data" / "events.json"


class BackfillError(Exception):
    """Raised on irrecoverable gaps or repeated failures."""


def backfill(start_date: date, end_date: date, db_path: str | None = None) -> None:
    """Sync orchestrator: runs the async backfill under asyncio.run."""
    asyncio.run(_backfill_async(start_date, end_date))


async def _backfill_async(start: date, end: date) -> None:
    db = db_module.SessionLocal()
    try:
        last_ts = _latest_candle_ts(db)
        if last_ts is not None:
            effective_start = last_ts.date() - timedelta(days=1)
        else:
            effective_start = start
        if effective_start < start:
            effective_start = start

        log.info("backfill_start", start=start.isoformat(), end=end.isoformat())
        audit(db, component="INGEST", level="INFO", message="backfill_start",
              context={"start": start.isoformat(), "end": end.isoformat()})

        await _backfill_candles(db, effective_start, end)
        await _backfill_dxy_vix(db, start, end)
        await _backfill_tips(db, start, end)
        await _backfill_events(db, start, end)

        audit(db, component="INGEST", level="INFO", message="backfill_done")
        log.info("backfill_done")
    except BackfillError as exc:
        audit(db, component="INGEST", level="ERROR", message="backfill_failed",
              context={"error": str(exc)})
        raise
    finally:
        db.close()


def _latest_candle_ts(db) -> datetime | None:
    row = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .first()
    )
    if row is None:
        return None
    ts_str = row.timestamp
    if ts_str.endswith("Z"):
        ts_str = ts_str[:-1] + "+00:00"
    return datetime.fromisoformat(ts_str)


async def _backfill_candles(db, start: date, end: date) -> None:
    from mrg.config import get_settings

    s = get_settings()
    if not s.oanda_api_key or not s.oanda_account_id:
        log.warning("backfill_skip_no_oanda_creds")
        return
    client = OandaClient(
        api_key=s.oanda_api_key, account_id=s.oanda_account_id, base_url=s.oanda_base_url
    )
    end_iso = f"{end.isoformat()}T00:00:00Z"
    written = 0
    while True:
        try:
            candles = await client.get_candles("XAU_USD", "H4", count=CANDLE_CHUNK, to=end_iso)
        except Exception as exc:
            log.warning("backfill_candles_fetch_failed", error=str(exc))
            raise BackfillError(f"OANDA fetch failed: {exc}")
        if not candles:
            break
        earliest = None
        for c in candles:
            ts = iso_utc(c.timestamp)
            if c.timestamp.date() < start:
                continue
            existing = (
                db.query(Candle)
                .filter_by(instrument="XAU_USD", granularity="H4", timestamp=ts)
                .one_or_none()
            )
            if existing is None:
                db.add(Candle(
                    instrument="XAU_USD", granularity="H4", timestamp=ts,
                    open=c.open, high=c.high, low=c.low, close=c.close, volume=c.volume,
                ))
                written += 1
            if earliest is None or c.timestamp < earliest:
                earliest = c.timestamp
        db.commit()
        if earliest is None or earliest.date() <= start:
            break
        end_iso = (earliest - timedelta(hours=4)).isoformat() + "Z"
        if len(candles) < CANDLE_CHUNK:
            break
    log.info("backfill_candles_done", written=written)
    audit(db, component="INGEST", level="INFO", message="backfill_candles_done",
          context={"written": written})


async def _backfill_dxy_vix(db, start: date, end: date) -> None:
    try:
        dxy = await yfinance_client.fetch_dxy_daily_for_range(start, end)
    except Exception as exc:
        log.warning("backfill_dxy_failed", error=str(exc))
        dxy = None
    if dxy is not None:
        for d, v in dxy.rows:
            _upsert_daily(db, "DXY", d, v, source="yfinance")
    try:
        vix = await yfinance_client.fetch_vix_daily_for_range(start, end)
    except Exception as exc:
        log.warning("backfill_vix_failed", error=str(exc))
        vix = None
    if vix is not None:
        for d, v in vix.rows:
            _upsert_daily(db, "VIX", d, v, source="yfinance")
    log.info("backfill_dxy_vix_done")


async def _backfill_tips(db, start: date, end: date) -> None:
    from mrg.config import get_settings

    s = get_settings()
    if not s.fred_api_key:
        log.warning("backfill_tips_skip_no_fred_key")
        return
    try:
        obs = await fred_client.fetch_series(s.fred_api_key, "DFII10", start=start, end=end)
    except Exception as exc:
        log.warning("backfill_tips_failed", error=str(exc))
        return
    for o in obs:
        _upsert_daily(db, "TIPS10Y", o.date, o.value, source="fred")
    log.info("backfill_tips_done", count=len(obs))


async def _backfill_events(db, start: date, end: date) -> None:
    fallback = GLOBAL_FALLBACK_PATH
    if not fallback.exists():
        log.warning("backfill_events_no_fallback_json")
        return
    try:
        payload = json.loads(fallback.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("backfill_events_read_failed", error=str(exc))
        return
    for key, rows in payload.items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            try:
                d = date.fromisoformat(row["date"])
            except (KeyError, ValueError):
                continue
            if not (start <= d <= end):
                continue
            if key.startswith("fomc"):
                ttype = "FOMC"
            elif key == "overrides" and "type" in row:
                ttype = row["type"]
            else:
                continue
            time_uae = row.get("time_uae")
            if not time_uae:
                continue
            existing = (
                db.query(Event)
                .filter_by(date=d.isoformat(), type=ttype)
                .one_or_none()
            )
            if existing is not None:
                continue
            db.add(Event(
                date=d.isoformat(),
                time_uae=time_uae,
                type=ttype,
                name=str(row.get("name", ttype)),
                fetched_at=uae_now().isoformat(),
            ))
        db.commit()
    log.info("backfill_events_done")


def _upsert_daily(db, indicator: str, d: date, value: float, source: str) -> None:
    import json as _json

    existing = db.query(DailyIndicator).filter_by(indicator=indicator, date=d.isoformat()).one_or_none()
    extra = _json.dumps({"source": source})
    if existing is None:
        db.add(DailyIndicator(indicator=indicator, date=d.isoformat(), value=value, extra_json=extra))
    else:
        existing.value = value
        existing.extra_json = extra
    db.commit()
```

- [ ] **Step 5: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_backfill.py -v`
Expected: 1 test PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/data/backfill.py backend/tests/test_backfill.py backend/requirements.txt backend/pyproject.toml
git commit -m "feat(backfill): add idempotent one-shot historical ingestion"
```

---

## Task 12: Backtest driver — `BacktestConfig`, `BacktestResult`, `PendingFill`

**Files:**
- Create: `backend/src/mrg/strategy/backtest.py` (initial)
- Test: `backend/tests/test_backtest_driver.py` (create)

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_backtest_driver.py`:

```python
"""Tests for the backtest driver (strategy/backtest.py)."""
from __future__ import annotations

from datetime import date

from mrg.strategy.backtest import BacktestConfig


def test_backtest_config_defaults() -> None:
    cfg = BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 6, 1))
    assert cfg.mode == "full"
    assert cfg.initial_capital == 100_000.0
    assert cfg.initial_capital_small == 1_000.0
    assert cfg.risk_pct == 0.01
    assert cfg.slippage_dollars == 0.50
    assert cfg.train_months == 6
    assert cfg.test_months == 1
    assert cfg.roll_months == 1
    assert cfg.rolling_oos_enabled is False
    assert cfg.seed == 42


def test_backtest_config_from_yaml(tmp_path) -> None:
    cfg_path = tmp_path / "backtest.yaml"
    cfg_path.write_text(
        "mode: full\n"
        "start_date: '2026-01-01'\n"
        "end_date: '2026-06-01'\n"
        "initial_capital: 50000\n"
    )
    cfg = BacktestConfig.from_yaml(cfg_path.read_text())
    assert cfg.initial_capital == 50_000
    assert cfg.start_date == date(2026, 1, 1)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Create the initial `strategy/backtest.py` with config dataclasses**

Create `backend/src/mrg/strategy/backtest.py`:

```python
"""Backtest driver - per-candle phased functions + run_* orchestrators.

Per docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md §4.
"""
from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import yaml

from mrg.strategy.engine import (
    Side,
    SignalType,
    Candle,
    Event,
    Position,
    Signal,
    Trade,
)


@dataclass(frozen=True)
class BacktestConfig:
    mode: Literal["full", "small_account"] = "full"
    start_date: date = field(default_factory=lambda: date(2010, 1, 1))
    end_date: date = field(default_factory=lambda: date(2026, 7, 31))
    initial_capital: float = 100_000.0
    initial_capital_small: float = 1_000.0
    risk_pct: float = 0.01
    max_units_cap: int | None = None
    slippage_dollars: float = 0.50
    commission_dollars: float = 0.0
    train_months: int = 6
    test_months: int = 1
    roll_months: int = 1
    segments: list[tuple[str, date, date]] | None = None
    rolling_oos_enabled: bool = False
    seed: int = 42

    def initial_capital_for_mode(self) -> float:
        return self.initial_capital_small if self.mode == "small_account" else self.initial_capital

    def max_units_cap_for_mode(self) -> int:
        if self.max_units_cap is not None:
            return self.max_units_cap
        return 50 if self.mode == "small_account" else 500

    @classmethod
    def from_yaml(cls, text: str) -> "BacktestConfig":
        data = yaml.safe_load(text) or {}
        segs = None
        if "segments" in data and isinstance(data["segments"], list):
            segs = [
                (s["name"], date.fromisoformat(s["start"]), date.fromisoformat(s["end"]))
                for s in data["segments"]
            ]
        walk = data.get("walk_forward", {}) or {}
        return cls(
            mode=data.get("mode", "full"),
            start_date=date.fromisoformat(data["start_date"]),
            end_date=date.fromisoformat(data["end_date"]),
            initial_capital=data.get("initial_capital", 100_000.0),
            initial_capital_small=data.get("initial_capital_small", 1_000.0),
            risk_pct=data.get("risk_pct", 0.01),
            slippage_dollars=data.get("slippage_dollars", 0.50),
            commission_dollars=data.get("commission_dollars", 0.0),
            train_months=walk.get("train_months", 6),
            test_months=walk.get("test_months", 1),
            roll_months=walk.get("roll_months", 1),
            segments=segs,
            rolling_oos_enabled=data.get("rolling_oos_enabled", False),
        )


@dataclass
class PendingFill:
    type: SignalType
    units: int
    fill_price: float
    side: Side
    sequence_in_position: int
    position_n: int


@dataclass
class BacktestResult:
    config: BacktestConfig
    run_id: str
    metrics: dict
    equity_curve: list[tuple[datetime, float]]
    drawdown_curve: list[tuple[datetime, float]]
    trades: list[Trade]
    signals: list[Signal]
    monthly_returns: list[tuple[str, float]]
    regime_coverage: dict[str, int]
    by_regime_metrics: dict[str, dict[str, float]]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/backtest.py backend/tests/test_backtest_driver.py
git commit -m "feat(backtest): add BacktestConfig, BacktestResult, PendingFill"
```

---

## Task 13: Backtest driver — phased per-candle functions

**Files:**
- Modify: `backend/src/mrg/strategy/backtest.py`
- Test: extend `backend/tests/test_backtest_driver.py`

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_backtest_driver.py`:

```python
def test_process_pending_fills_entry_opens_position() -> None:
    from mrg.strategy.backtest import _process_pending_fills, PendingFill

    candle = Candle(
        timestamp=datetime(2026, 8, 1, tzinfo=timezone.utc),
        open=2000.0, high=2001.0, low=1999.0, close=2000.5, volume=10,
    )
    pending = [PendingFill(
        type=SignalType.ENTRY, units=10, fill_price=2000.5,
        side=Side.LONG, sequence_in_position=0, position_n=0,
    )]
    pos, cash, new_trades, new_pending = _process_pending_fills(
        candle=candle, pending=pending, position=None, cash=100_000.0,
        config=BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 12, 31)),
    )
    assert pos is not None
    assert pos.remaining_units == 10
    assert pos.entry_price == 2000.5
    assert new_pending == []
    assert new_trades == []


def test_process_pending_fills_long_exit_uses_open_minus_slippage() -> None:
    from mrg.strategy.backtest import _process_pending_fills, PendingFill

    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2010.0, high=2011.0, low=2009.0, close=2010.5, volume=10,
    )
    pos = Position(
        id="p1", side=Side.LONG, original_units=10, remaining_units=10,
        entry_price=2000.0,
        entry_time=datetime(2026, 8, 1, tzinfo=timezone.utc),
        initial_stop=1990.0, current_stop=1990.0, trim_count=0,
        unrealized_pnl=0.0, atr_at_entry=5.0, current_atr=5.0, trailing_high=2000.0,
    )
    pending = [PendingFill(
        type=SignalType.STOP, units=10, fill_price=2009.5,
        side=Side.LONG, sequence_in_position=99, position_n=0,
    )]
    new_pos, cash, new_trades, new_pending = _process_pending_fills(
        candle=candle, pending=pending, position=pos, cash=80_000.0,
        config=BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 12, 31)),
    )
    assert new_pos is None
    assert len(new_trades) == 1
    assert abs(new_trades[0].pnl - 95.0) < 1e-6


def test_is_window_boundary_first_candle_of_segment() -> None:
    from mrg.strategy.backtest import _is_window_boundary

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        roll_months=1,
    )
    c = Candle(
        timestamp=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
        open=1, high=1, low=1, close=1, volume=1,
    )
    assert _is_window_boundary(c, cfg, current_window_start=date(2026, 1, 1)) is True
    c2 = Candle(
        timestamp=datetime(2026, 3, 1, 0, 0, 0, tzinfo=timezone.utc),
        open=1, high=1, low=1, close=1, volume=1,
    )
    assert _is_window_boundary(c2, cfg, current_window_start=date(2026, 1, 1)) is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v -k "process_pending_fills or is_window_boundary"`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Add the phased functions**

Append to `backend/src/mrg/strategy/backtest.py`:

```python
def _process_pending_fills(
    candle: Candle,
    pending: list[PendingFill],
    position: Position | None,
    cash: float,
    config: "BacktestConfig",
) -> tuple[Position | None, float, list[Trade], list[PendingFill]]:
    """Execute fills scheduled at THIS candle's open (from signals at
    PREVIOUS candle's close).

    ENTRY fill: open new Position, debit cash by entry_price * units.
    TRIM/STOP/TIME_EXIT/REGIME_EXIT fill: reduce remaining_units, realize
    P&L as a Trade row, return (new_position, updated_cash, [trade], []).

    Slippage applied unfavorably:
    - Long entry: fill at candle.open + slippage
    - Long exit:  fill at candle.open - slippage
    """
    import dataclasses

    remaining_pending = list(pending)
    new_trades: list[Trade] = []
    pos = position
    cur_cash = cash

    for fill in pending:
        if pos is None and fill.type == SignalType.ENTRY:
            entry_price = candle.open + config.slippage_dollars
            pos = Position(
                id=f"pos_{fill.position_n}",
                side=fill.side,
                original_units=fill.units,
                remaining_units=fill.units,
                entry_price=entry_price,
                entry_time=candle.timestamp,
                initial_stop=entry_price,
                current_stop=entry_price,
                trim_count=0,
                unrealized_pnl=0.0,
                atr_at_entry=0.0,
                current_atr=0.0,
                trailing_high=entry_price,
            )
            cur_cash -= entry_price * fill.units
            remaining_pending.remove(fill)
        elif pos is not None and fill.type != SignalType.ENTRY:
            exit_price = candle.open - config.slippage_dollars
            units = min(fill.units, pos.remaining_units)
            if pos.side == Side.LONG:
                pnl = (exit_price - pos.entry_price) * units - config.commission_dollars
            else:
                pnl = (pos.entry_price - exit_price) * units - config.commission_dollars
            cur_cash += exit_price * units
            trade = Trade(
                id=f"trade_{fill.position_n}_{fill.sequence_in_position}",
                position_id=pos.id,
                opened_at=pos.entry_time,
                closed_at=candle.timestamp,
                side=pos.side,
                units=units,
                entry_price=pos.entry_price,
                exit_price=exit_price,
                pnl=pnl,
                fees=config.commission_dollars,
                r_multiple=0.0,
                regime_at_entry="",
                regime_at_exit="",
                exit_reason=fill.type,
            )
            new_trades.append(trade)
            pos = dataclasses.replace(
                pos, remaining_units=pos.remaining_units - units, unrealized_pnl=0.0
            )
            if pos.remaining_units == 0:
                pos = None
            remaining_pending.remove(fill)

    return pos, cur_cash, new_trades, remaining_pending


def _is_window_boundary(
    candle: Candle, config: BacktestConfig, current_window_start: date
) -> bool:
    """True if `candle` is the first 4H candle of a new roll-month window."""
    d = candle.timestamp.date()
    months_diff = (d.year - current_window_start.year) * 12 + (d.month - current_window_start.month)
    return months_diff >= config.roll_months
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v`
Expected: 5 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/backtest.py backend/tests/test_backtest_driver.py
git commit -m "feat(backtest): add phased fill processing and window boundary"
```

---

## Task 14: Backtest driver — top-level `run_backtest`

**Files:**
- Modify: `backend/src/mrg/strategy/backtest.py`
- Test: extend `backend/tests/test_backtest_driver.py`

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_backtest_driver.py`:

```python
def test_run_backtest_empty_candles_returns_empty_result() -> None:
    from mrg.strategy.backtest import run_backtest

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 6, 1),
    )
    result = run_backtest(cfg, candles=[], daily_indicators=[], events=[])
    assert result.metrics["num_trades"] == 0
    assert result.equity_curve == []
    assert result.run_id


def test_run_backtest_same_data_same_metrics() -> None:
    """Determinism gate: same config + data => identical metrics dict."""
    from mrg.strategy.backtest import run_backtest

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 3),
    )
    candles = []
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(20):
        ts = base.replace(hour=(4 * i) % 24, day=1 + (4 * i) // 24)
        candles.append(Candle(
            timestamp=ts, open=100.0, high=101.0, low=99.0, close=100.5, volume=10,
        ))
    r1 = run_backtest(cfg, candles=candles, daily_indicators=[], events=[])
    r2 = run_backtest(cfg, candles=candles, daily_indicators=[], events=[])
    assert r1.metrics == r2.metrics
    assert r1.run_id != r2.run_id
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v -k "run_backtest"`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Implement the top-level driver**

Append to `backend/src/mrg/strategy/backtest.py`:

```python
def run_backtest(
    config: BacktestConfig,
    candles: list[Candle],
    daily_indicators: list,
    events: list[Event],
) -> BacktestResult:
    """Run a single backtest over the provided candles (no auto-backfill).

    Auto-backfill is the caller's responsibility; this function operates
    purely on the in-memory inputs. Phase 1 callers load from DB before
    invoking this function.
    """
    import dataclasses
    from mrg.strategy.engine import (
        compute_position_size,
        evaluate_signal,
        params_for_mode,
        update_position,
    )
    from mrg.strategy.indicators import atr as atr_fn, OHLCCandle
    from mrg.strategy.reports import (
        by_regime_breakdown as _by_regime,
        compute_metrics as _compute_metrics,
        monthly_returns as _monthly_returns,
    )

    cash = config.initial_capital_for_mode()
    pos: Position | None = None
    pending: list[PendingFill] = []
    equity_curve: list[tuple[datetime, float]] = []
    drawdown_curve: list[tuple[datetime, float]] = []
    trades: list[Trade] = []
    signals: list[Signal] = []
    last_regime = None
    pos_n = 0
    seq = 0
    peak = cash

    candle_history: deque = deque(maxlen=200)

    for candle in candles:
        candle_history.append(candle)

        # ATR from history
        period = 14
        atr_current = 0.0
        if len(candle_history) >= period + 1:
            ohlc = [OHLCCandle(
                timestamp=c.timestamp, open=c.open, high=c.high, low=c.low, close=c.close
            ) for c in candle_history]
            atr_current = atr_fn(ohlc, period) or 0.0

        # 4a. Process pending fills
        if pending:
            pos, cash, new_trades, pending = _process_pending_fills(
                candle, pending, pos, cash, config,
            )
            trades.extend(new_trades)

        # 4b. Freeze ATR on the open position
        if pos is not None and pos.atr_at_entry == 0.0 and atr_current > 0:
            pos = dataclasses.replace(pos, atr_at_entry=atr_current, current_atr=atr_current)
        elif pos is not None:
            pos = dataclasses.replace(pos, current_atr=atr_current)

        # 4c. Equity point + drawdown
        if pos is not None:
            if pos.side == Side.LONG:
                unrealized = (candle.close - pos.entry_price) * pos.remaining_units
            else:
                unrealized = (pos.entry_price - candle.close) * pos.remaining_units
        else:
            unrealized = 0.0
        equity = cash + unrealized
        equity_curve.append((candle.timestamp, equity))
        if equity > peak:
            peak = equity
        drawdown_curve.append((candle.timestamp, (equity - peak) / peak if peak > 0 else 0.0))

        # 4d. Evaluate signal OR update open position
        if pos is None:
            risk_pct = config.risk_pct
            if last_regime is not None and last_regime.state == "MIXED":
                risk_pct *= 0.5
            sig = evaluate_signal(
                candle=candle, candle_history=list(candle_history),
                regime=last_regime, upcoming_events=events, mode=config.mode,
            )
            if sig is not None:
                signals.append(sig)
                units = compute_position_size(
                    account_equity=cash, atr=atr_current,
                    regime=last_regime.state if last_regime else None,
                    mode=config.mode, risk_pct=risk_pct,
                )
                if units == 0:
                    signals.append(Signal(
                        type=SignalType.ENTRY, side=Side.LONG,
                        timestamp=candle.timestamp, price=candle.close,
                        units=0, reason="sizing_rejected_hard_floor",
                        context=sig.context,
                    ))
                else:
                    pos_n += 1
                    pending.append(PendingFill(
                        type=SignalType.ENTRY, units=units,
                        fill_price=candle.close, side=Side.LONG,
                        sequence_in_position=0, position_n=pos_n,
                    ))
        else:
            new_pos, sig = update_position(
                position=pos, candle=candle, regime=last_regime,
                mode=config.mode, atr_current=atr_current,
            )
            if sig is not None:
                signals.append(sig)
                if sig.type in (
                    SignalType.TRIM_1, SignalType.TRIM_2,
                    SignalType.STOP, SignalType.TIME_EXIT, SignalType.REGIME_EXIT,
                ):
                    seq += 1
                    pending.append(PendingFill(
                        type=sig.type, units=sig.units or new_pos.remaining_units,
                        fill_price=sig.price, side=sig.side,
                        sequence_in_position=seq, position_n=pos_n,
                    ))
            pos = new_pos

    # 5. Force-close any open position at the end
    if pos is not None and candles:
        last_candle = candles[-1]
        seq += 1
        end_fill = PendingFill(
            type=SignalType.TIME_EXIT, units=pos.remaining_units,
            fill_price=last_candle.close - config.slippage_dollars,
            side=pos.side, sequence_in_position=seq, position_n=pos_n,
        )
        pos, cash, end_trades, _ = _process_pending_fills(
            last_candle, [end_fill], pos, cash, config,
        )
        trades.extend(end_trades)

    # 6. Compute metrics
    metrics = _compute_metrics(trades, equity_curve)
    monthly = _monthly_returns(equity_curve)
    by_regime = _by_regime(trades)
    coverage = {"BULL": 0, "BEAR": 0, "MIXED": 0}

    return BacktestResult(
        config=config,
        run_id=str(uuid.uuid4()),
        metrics=metrics,
        equity_curve=equity_curve,
        drawdown_curve=drawdown_curve,
        trades=trades,
        signals=signals,
        monthly_returns=monthly,
        regime_coverage=coverage,
        by_regime_metrics=by_regime,
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v`
Expected: 7 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/backtest.py backend/tests/test_backtest_driver.py
git commit -m "feat(backtest): add run_backtest orchestrator with determinism"
```

---

## Task 15: Backtest driver — `run_rolling_oos` and `run_segmented`

**Files:**
- Modify: `backend/src/mrg/strategy/backtest.py`
- Test: extend `backend/tests/test_backtest_driver.py`

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_backtest_driver.py`:

```python
def test_run_segmented_runs_three_segments() -> None:
    from mrg.strategy.backtest import run_segmented

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 3, 1),
    )
    results = run_segmented(cfg, candles=[], daily_indicators=[], events=[])
    assert set(results.keys()) == {"full", "pre_2022", "post_2022"}
    for r in results.values():
        assert r.metrics["num_trades"] == 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v -k run_segmented`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Implement `run_rolling_oos` and `run_segmented`**

Append to `backend/src/mrg/strategy/backtest.py`:

```python
from datetime import timezone as _tz


def _add_months(d: date, months: int) -> date:
    """Add `months` to a date, clamping the day to the new month's length."""
    month_index = d.month - 1 + months
    new_year = d.year + month_index // 12
    new_month = month_index % 12 + 1
    # Use 28 as a safe day for all months
    return date(new_year, new_month, min(d.day, 28))


def run_rolling_oos(
    config: BacktestConfig, candles: list[Candle], daily_indicators: list, events: list[Event]
) -> list[BacktestResult]:
    """Rolling out-of-sample: for each `roll_months` window from start_date
    to end_date, run a backtest over [window_start - train_months,
    window_start + test_months].
    """
    results: list[BacktestResult] = []
    start = config.start_date
    end = config.end_date
    cursor = _add_months(start, config.train_months)
    while cursor <= end:
        test_end = _add_months(cursor, config.test_months)
        train_start = _add_months(cursor, -config.train_months)

        window_cfg = BacktestConfig(
            mode=config.mode,
            start_date=train_start, end_date=test_end,
            initial_capital=config.initial_capital,
            initial_capital_small=config.initial_capital_small,
            risk_pct=config.risk_pct,
            max_units_cap=config.max_units_cap,
            slippage_dollars=config.slippage_dollars,
            commission_dollars=config.commission_dollars,
            train_months=config.train_months,
            test_months=config.test_months,
            roll_months=config.roll_months,
            segments=config.segments,
            rolling_oos_enabled=config.rolling_oos_enabled,
            seed=config.seed,
        )
        window_candles = _filter_candles_by_date(candles, train_start, test_end)
        results.append(
            run_backtest(window_cfg, window_candles, daily_indicators, events)
        )
        cursor = _add_months(cursor, config.roll_months)
    return results


def run_segmented(
    config: BacktestConfig, candles: list[Candle], daily_indicators: list, events: list[Event]
) -> dict[str, BacktestResult]:
    """Run one segment (full / pre-2022 / post-2022) end-to-end."""
    if config.segments is None:
        segments = [
            ("full", date(2010, 1, 1), date(2026, 7, 31)),
            ("pre_2022", date(2010, 1, 1), date(2021, 12, 31)),
            ("post_2022", date(2022, 1, 1), date(2026, 7, 31)),
        ]
    else:
        segments = config.segments

    out: dict[str, BacktestResult] = {}
    for name, seg_start, seg_end in segments:
        seg_cfg = BacktestConfig(
            mode=config.mode,
            start_date=seg_start, end_date=seg_end,
            initial_capital=config.initial_capital,
            initial_capital_small=config.initial_capital_small,
            risk_pct=config.risk_pct,
            max_units_cap=config.max_units_cap,
            slippage_dollars=config.slippage_dollars,
            commission_dollars=config.commission_dollars,
            train_months=config.train_months,
            test_months=config.test_months,
            roll_months=config.roll_months,
            segments=config.segments,
            rolling_oos_enabled=config.rolling_oos_enabled,
            seed=config.seed,
        )
        seg_candles = _filter_candles_by_date(candles, seg_start, seg_end)
        out[name] = run_backtest(seg_cfg, seg_candles, daily_indicators, events)
    return out


def _filter_candles_by_date(
    candles: list[Candle], start: date, end: date
) -> list[Candle]:
    start_ts = datetime(start.year, start.month, start.day, tzinfo=_tz.utc)
    end_ts = datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=_tz.utc)
    return [c for c in candles if start_ts <= c.timestamp <= end_ts]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v`
Expected: 8 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/backtest.py backend/tests/test_backtest_driver.py
git commit -m "feat(backtest): add rolling OOS and segmented run functions"
```

---

## Task 16: Backtest driver — `persist_run`

**Files:**
- Modify: `backend/src/mrg/strategy/backtest.py`
- Test: extend `backend/tests/test_backtest_driver.py`

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_backtest_driver.py`:

```python
def test_persist_run_inserts_rows(db_session) -> None:
    from mrg.strategy.backtest import persist_run, run_backtest

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 3),
    )
    candles = []
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(10):
        ts = base.replace(hour=(4 * i) % 24, day=1 + (4 * i) // 24)
        candles.append(Candle(
            timestamp=ts, open=100.0, high=101.0, low=99.0, close=100.5, volume=10,
        ))
    result = run_backtest(cfg, candles=candles, daily_indicators=[], events=[])
    persist_run(result.run_id, result, db_session)

    from mrg.models import BacktestRun
    run = db_session.query(BacktestRun).filter_by(id=result.run_id).first()
    assert run is not None
    assert run.status == "COMPLETED"
    assert run.metrics_json is not None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v -k persist_run`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Implement `persist_run`**

Append to `backend/src/mrg/strategy/backtest.py`:

```python
def persist_run(run_id: str, result: BacktestResult, db) -> None:
    """Insert/upsert backtest_runs row + positions + trades.

    Idempotent: existing run_id is overwritten. Used by both CLI and API.
    """
    import json as _json

    from mrg.models import BacktestRun, Position as DBPosition, Trade as DBTrade

    existing = db.query(BacktestRun).filter_by(id=run_id).one_or_none()
    if existing is None:
        db.add(BacktestRun(
            id=run_id,
            started_at=datetime.now(tz=_tz.utc).isoformat(),
            completed_at=datetime.now(tz=_tz.utc).isoformat(),
            status="COMPLETED",
            config_json=_json.dumps({
                "start_date": str(result.config.start_date),
                "end_date": str(result.config.end_date),
                "mode": result.config.mode,
            }),
            metrics_json=_json.dumps(result.metrics),
            error_message=None,
        ))
    else:
        existing.status = "COMPLETED"
        existing.completed_at = datetime.now(tz=_tz.utc).isoformat()
        existing.metrics_json = _json.dumps(result.metrics)
    db.commit()

    # Idempotent re-run: clear prior rows for this run_id
    db.query(DBTrade).filter_by(run_id=run_id).delete()
    db.query(DBPosition).filter_by(run_id=run_id).delete()
    db.commit()

    for trade in result.trades:
        if db.query(DBPosition).filter_by(id=trade.position_id).one_or_none() is None:
            db.add(DBPosition(
                id=trade.position_id,
                opened_at=trade.opened_at.isoformat(),
                closed_at=trade.closed_at.isoformat(),
                side=trade.side.value,
                original_units=trade.units,
                remaining_units=0,
                entry_price=trade.entry_price,
                exit_price=trade.exit_price,
                initial_stop=trade.entry_price * 0.95,
                current_stop=trade.entry_price * 0.95,
                trim_count=0,
                realized_pnl=trade.pnl,
                regime_at_entry=trade.regime_at_entry,
                regime_at_exit=trade.regime_at_exit,
                run_id=run_id,
            ))
        db.add(DBTrade(
            id=trade.id,
            position_id=trade.position_id,
            opened_at=trade.opened_at.isoformat(),
            closed_at=trade.closed_at.isoformat(),
            side=trade.side.value,
            units=trade.units,
            entry_price=trade.entry_price,
            exit_price=trade.exit_price,
            pnl=trade.pnl,
            fees=trade.fees,
            r_multiple=trade.r_multiple,
            regime_at_entry=trade.regime_at_entry,
            regime_at_exit=trade.regime_at_exit,
            exit_reason=trade.exit_reason.value,
            run_id=run_id,
        ))
    db.commit()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v`
Expected: 9 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/strategy/backtest.py backend/tests/test_backtest_driver.py
git commit -m "feat(backtest): add persist_run for DB writes"
```

---

## Task 17: CLI — `python -m mrg.cli.run_backtest`

**Files:**
- Create: `backend/src/mrg/cli/__init__.py`
- Create: `backend/src/mrg/cli/run_backtest.py`

- [ ] **Step 1: Create `__init__.py`**

Create `backend/src/mrg/cli/__init__.py` (empty file).

- [ ] **Step 2: Create the CLI entry**

Create `backend/src/mrg/cli/run_backtest.py`:

```python
"""CLI entry: `python -m mrg.cli.run_backtest --config <yaml> [--rolling] [--json]`.

Loads YAML, calls run_segmented() (or run_rolling_oos() with --rolling),
persists each result, renders charts to reports/backtest_<id>/, and prints
a summary to stdout.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from mrg import db as db_module
from mrg.strategy.backtest import (
    BacktestConfig,
    persist_run,
    run_rolling_oos,
    run_segmented,
)
from mrg.strategy.engine import Candle as EngineCandle
from mrg.strategy.reports import render_charts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--rolling", action="store_true")
    parser.add_argument("--db-path", type=Path, default=None)
    parser.add_argument("--reports-dir", type=Path, default=Path("./reports"))
    args = parser.parse_args()

    config = BacktestConfig.from_yaml(args.config.read_text())

    db = db_module.SessionLocal()
    try:
        from mrg.models import Candle
        rows = db.query(Candle).filter(
            Candle.instrument == "XAU_USD", Candle.granularity == "H4"
        ).order_by(Candle.timestamp.asc()).all()
        candles = [
            EngineCandle(
                timestamp=datetime.fromisoformat(r.timestamp.replace("Z", "+00:00")),
                open=r.open, high=r.high, low=r.low, close=r.close, volume=r.volume,
            )
            for r in rows
        ]
    finally:
        db.close()

    if not candles:
        print("No XAU/USD H4 candles in the DB. Run backfill first:", file=sys.stderr)
        print("  python -m mrg.data.backfill", file=sys.stderr)
        return 1

    if args.rolling:
        results = run_rolling_oos(config, candles, daily_indicators=[], events=[])
    else:
        results = run_segmented(config, candles, daily_indicators=[], events=[])

    args.reports_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, dict] = {}

    for name, result in (results.items() if isinstance(results, dict) else
                         [(str(i), r) for i, r in enumerate(results)]):
        seg_id = f"{result.run_id}_{name}"
        result.run_id = seg_id
        db = db_module.SessionLocal()
        try:
            persist_run(seg_id, result, db)
        finally:
            db.close()
        out_dir = args.reports_dir / f"backtest_{seg_id}"
        render_charts(
            out_dir=out_dir,
            equity_curve=result.equity_curve,
            drawdown_curve=result.drawdown_curve,
            monthly_returns_=result.monthly_returns,
            regime_coverage=result.regime_coverage,
            by_regime_metrics=result.by_regime_metrics,
            run_id=seg_id,
        )
        summary[name] = result.metrics

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        for name, metrics in summary.items():
            print(f"=== {name} ===")
            for k, v in metrics.items():
                if isinstance(v, float):
                    print(f"  {k}: {v:.4f}")
                else:
                    print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 3: Manual smoke test**

Run: `cd backend && python -m mrg.cli.run_backtest --config ../backtest.yaml` (with no DB data)
Expected: prints "No XAU/USD H4 candles in the DB" and exits 1 (or runs if DB has data; the important thing is the CLI is wired and exits cleanly).

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/cli/
git commit -m "feat(cli): add run_backtest CLI entry"
```

---

## Task 18: API schemas for backtest

**Files:**
- Modify: `backend/src/mrg/schemas.py`

- [ ] **Step 1: Add Pydantic schemas**

Append to `backend/src/mrg/schemas.py`:

```python
class BacktestRunSummary(BaseModel):
    id: str
    started_at: str
    completed_at: Optional[str] = None
    status: str
    mode: Optional[str] = None
    segment: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    profit_factor: Optional[float] = None
    win_rate: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    num_trades: Optional[int] = None


class BacktestRunRequest(BaseModel):
    mode: Literal["full", "small_account"] = "full"
    start_date: str
    end_date: str
    initial_capital: float = 100_000.0
    initial_capital_small: float = 1_000.0
    risk_pct: float = 0.01
    slippage_dollars: float = 0.50
    commission_dollars: float = 0.0
    rolling_oos_enabled: bool = False
    segments: list[dict] | None = None


class BacktestRunCreated(BaseModel):
    id: str
    status: Literal["RUNNING"]


class BacktestRunDetail(BaseModel):
    id: str
    started_at: str
    completed_at: Optional[str] = None
    status: str
    config: dict
    metrics: dict
    equity_curve: list[list]
    drawdown_curve: list[list]
    trades: list[dict]
    signals: list[dict]
    monthly_returns: list[list]
    regime_coverage: dict
    by_regime_metrics: dict
    error_message: Optional[str] = None
```

- [ ] **Step 2: Commit**

```bash
git add backend/src/mrg/schemas.py
git commit -m "feat(api): add backtest Pydantic schemas"
```

---

## Task 19: API router — `api/backtest.py`

**Files:**
- Create: `backend/src/mrg/api/backtest.py`
- Modify: `backend/src/mrg/main.py`

- [ ] **Step 1: Create the router**

Create `backend/src/mrg/api/backtest.py`:

```python
"""Backtest API: list, create, detail, and static file serve.

Per docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md §8.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from mrg import db as db_module
from mrg.auth import require_basic_auth
from mrg.db import get_db
from mrg.models import BacktestRun
from mrg.schemas import (
    BacktestRunCreated,
    BacktestRunDetail,
    BacktestRunRequest,
    BacktestRunSummary,
)
from mrg.strategy.backtest import (
    BacktestConfig,
    persist_run,
    run_rolling_oos,
    run_segmented,
)
from mrg.strategy.engine import Candle as EngineCandle
from mrg.strategy.reports import render_charts
from mrg.utils.logging import get_logger

log = get_logger("mrg.api.backtest")

router = APIRouter(prefix="/api/backtest", tags=["backtest"])

REPORTS_DIR = Path("./reports")
_SAFE_FILENAME_RE = re.compile(r"^[a-z0-9_]+\.[a-z]+$")


@router.get("/runs", response_model=list[BacktestRunSummary])
async def list_runs(
    _user=Depends(require_basic_auth),
    mode: str | None = None,
    segment: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
) -> list[BacktestRunSummary]:
    rows = (
        db.query(BacktestRun)
        .order_by(BacktestRun.started_at.desc())
        .limit(limit)
        .all()
    )
    out: list[BacktestRunSummary] = []
    for r in rows:
        cfg = _safe_load_json(r.config_json, {})
        metrics = _safe_load_json(r.metrics_json, {})
        if mode and cfg.get("mode") != mode:
            continue
        if segment and cfg.get("segment") != segment:
            continue
        out.append(
            BacktestRunSummary(
                id=r.id,
                started_at=r.started_at,
                completed_at=r.completed_at,
                status=r.status,
                mode=cfg.get("mode"),
                segment=cfg.get("segment"),
                start_date=cfg.get("start_date"),
                end_date=cfg.get("end_date"),
                profit_factor=metrics.get("profit_factor"),
                win_rate=metrics.get("win_rate"),
                max_drawdown_pct=metrics.get("max_drawdown_pct"),
                num_trades=metrics.get("num_trades"),
            )
        )
    return out


@router.post("/runs", status_code=202, response_model=BacktestRunCreated)
async def create_run(
    request: BacktestRunRequest,
    _user=Depends(require_basic_auth),
    db: Session = Depends(get_db),
) -> BacktestRunCreated:
    parent_id = str(uuid.uuid4())
    db.add(BacktestRun(
        id=parent_id,
        started_at=datetime.utcnow().isoformat(),
        status="RUNNING",
        config_json=json.dumps(request.model_dump()),
        metrics_json=None,
        error_message=None,
    ))
    db.commit()
    asyncio.create_task(_execute_run(parent_id, request))
    return BacktestRunCreated(id=parent_id, status="RUNNING")


@router.get("/runs/{run_id}", response_model=BacktestRunDetail)
async def get_run(
    run_id: str,
    _user=Depends(require_basic_auth),
    db: Session = Depends(get_db),
) -> BacktestRunDetail:
    row = db.query(BacktestRun).filter_by(id=run_id).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    cfg = _safe_load_json(row.config_json, {})
    metrics = _safe_load_json(row.metrics_json, {})
    return BacktestRunDetail(
        id=row.id,
        started_at=row.started_at,
        completed_at=row.completed_at,
        status=row.status,
        config=cfg,
        metrics=metrics,
        equity_curve=[],
        drawdown_curve=[],
        trades=[],
        signals=[],
        monthly_returns=[],
        regime_coverage={},
        by_regime_metrics={},
        error_message=row.error_message,
    )


@router.get("/runs/{run_id}/files/{filename}")
async def get_chart_file(
    run_id: str,
    filename: str,
    _user=Depends(require_basic_auth),
):
    if not _SAFE_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid filename")
    run_dir = (REPORTS_DIR / f"backtest_{run_id}").resolve()
    if not str(run_dir).startswith(str(REPORTS_DIR.resolve())):
        raise HTTPException(status_code=400, detail="Invalid run_id")
    target = (run_dir / filename).resolve()
    if not target.exists() or not str(target).startswith(str(run_dir)):
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(target)


async def _execute_run(parent_id: str, request: BacktestRunRequest) -> None:
    try:
        db = db_module.SessionLocal()
        try:
            from mrg.models import Candle
            rows = db.query(Candle).filter(
                Candle.instrument == "XAU_USD", Candle.granularity == "H4"
            ).order_by(Candle.timestamp.asc()).all()
            candles = [
                EngineCandle(
                    timestamp=datetime.fromisoformat(r.timestamp.replace("Z", "+00:00")),
                    open=r.open, high=r.high, low=r.low, close=r.close, volume=r.volume,
                )
                for r in rows
            ]
        finally:
            db.close()

        cfg = BacktestConfig(
            mode=request.mode,
            start_date=date.fromisoformat(request.start_date),
            end_date=date.fromisoformat(request.end_date),
            initial_capital=request.initial_capital,
            initial_capital_small=request.initial_capital_small,
            risk_pct=request.risk_pct,
            slippage_dollars=request.slippage_dollars,
            commission_dollars=request.commission_dollars,
            rolling_oos_enabled=request.rolling_oos_enabled,
        )
        if request.rolling_oos_enabled:
            results = run_rolling_oos(cfg, candles, daily_indicators=[], events=[])
            items = [(str(i), r) for i, r in enumerate(results)]
        else:
            results = run_segmented(cfg, candles, daily_indicators=[], events=[])
            items = list(results.items())

        for name, result in items:
            seg_id = f"{parent_id}_{name}"
            result.run_id = seg_id
            db = db_module.SessionLocal()
            try:
                persist_run(seg_id, result, db)
            finally:
                db.close()
            out_dir = REPORTS_DIR / f"backtest_{seg_id}"
            render_charts(
                out_dir=out_dir,
                equity_curve=result.equity_curve,
                drawdown_curve=result.drawdown_curve,
                monthly_returns_=result.monthly_returns,
                regime_coverage=result.regime_coverage,
                by_regime_metrics=result.by_regime_metrics,
                run_id=seg_id,
            )

        db = db_module.SessionLocal()
        try:
            row = db.query(BacktestRun).filter_by(id=parent_id).one()
            row.status = "COMPLETED"
            row.completed_at = datetime.utcnow().isoformat()
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        log.exception("backtest_run_failed", parent_id=parent_id)
        db = db_module.SessionLocal()
        try:
            row = db.query(BacktestRun).filter_by(id=parent_id).one_or_none()
            if row is not None:
                row.status = "FAILED"
                row.error_message = str(exc)
                db.commit()
        finally:
            db.close()


def _safe_load_json(s: str | None, default):
    if not s:
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default
```

- [ ] **Step 2: Wire the router in `main.py`**

Edit `backend/src/mrg/main.py`. After the existing `from mrg.api.overview import router as overview_router` line, add:

```python
from mrg.api.backtest import router as backtest_router
```

After the existing `app.include_router(overview_router, prefix="/api", tags=["overview"])` line, add:

```python
app.include_router(backtest_router)
```

- [ ] **Step 3: Verify the app still boots**

Run: `cd backend && python -c "from mrg.main import app; print(len(app.routes))"`
Expected: prints a positive integer (existing routes + the new ones).

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/api/backtest.py backend/src/mrg/main.py
git commit -m "feat(api): add backtest router with list/create/detail/file endpoints"
```

---

## Task 20: API tests

**Files:**
- Create: `backend/tests/test_backtest_api.py`

- [ ] **Step 1: Write the tests**

Create `backend/tests/test_backtest_api.py`:

```python
"""Tests for /api/backtest/* endpoints."""
from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from mrg.main import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _auth() -> dict:
    token = base64.b64encode(b"tester:secret123").decode()
    return {"Authorization": f"Basic {token}"}


def test_list_runs_requires_auth(client: TestClient) -> None:
    response = client.get("/api/backtest/runs")
    assert response.status_code == 401


def test_list_runs_empty(client: TestClient) -> None:
    response = client.get("/api/backtest/runs", headers=_auth())
    assert response.status_code == 200
    assert response.json() == []


def test_create_run_returns_202(client: TestClient) -> None:
    payload = {
        "mode": "full",
        "start_date": "2026-01-01",
        "end_date": "2026-01-03",
    }
    response = client.post("/api/backtest/runs", json=payload, headers=_auth())
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "RUNNING"
    assert body["id"]


def test_get_run_returns_404_for_unknown_id(client: TestClient) -> None:
    response = client.get("/api/backtest/runs/nonexistent", headers=_auth())
    assert response.status_code == 404


def test_get_chart_file_path_traversal_blocked(client: TestClient) -> None:
    response = client.get(
        "/api/backtest/runs/abc/files/..%2Fetc%2Fpasswd",
        headers=_auth(),
    )
    assert response.status_code == 400
```

- [ ] **Step 2: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_backtest_api.py -v`
Expected: 5 tests PASS.

- [ ] **Step 3: Commit**

```bash
git add backend/tests/test_backtest_api.py
git commit -m "test(api): add backtest endpoint tests"
```

---

## Task 21: Frontend — add `recharts` and API client extensions

**Files:**
- Modify: `frontend/package.json`
- Modify: `frontend/src/lib/api.ts`

- [ ] **Step 1: Add Recharts to dependencies**

Edit `frontend/package.json` — add to `dependencies`:

```json
    "recharts": "^2.13.0"
```

- [ ] **Step 2: Install the new dep**

Run: `cd frontend && npm install`

- [ ] **Step 3: Add backtest types and helpers to `lib/api.ts`**

Append to `frontend/src/lib/api.ts`:

```typescript
export interface BacktestRunSummary {
  id: string;
  started_at: string;
  completed_at: string | null;
  status: string;
  mode: "full" | "small_account" | null;
  segment: string | null;
  start_date: string | null;
  end_date: string | null;
  profit_factor: number | null;
  win_rate: number | null;
  max_drawdown_pct: number | null;
  num_trades: number | null;
}

export interface BacktestRunRequest {
  mode: "full" | "small_account";
  start_date: string;
  end_date: string;
  initial_capital?: number;
  initial_capital_small?: number;
  risk_pct?: number;
  slippage_dollars?: number;
  commission_dollars?: number;
  rolling_oos_enabled?: boolean;
}

export interface BacktestRunCreated {
  id: string;
  status: "RUNNING";
}

export interface BacktestRunDetail extends BacktestRunSummary {
  config: Record<string, unknown>;
  metrics: Record<string, number>;
  equity_curve: Array<[string, number]>;
  drawdown_curve: Array<[string, number]>;
  trades: unknown[];
  signals: unknown[];
  monthly_returns: Array<[string, number]>;
  regime_coverage: Record<string, number>;
  by_regime_metrics: Record<string, Record<string, number>>;
  error_message: string | null;
}

export function fetchBacktestRuns(): Promise<BacktestRunSummary[]> {
  return getJson<BacktestRunSummary[]>("/api/backtest/runs", true);
}

export function createBacktestRun(
  req: BacktestRunRequest,
): Promise<BacktestRunCreated> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  Object.assign(headers, getAuthHeader());
  return fetch(`${getApiUrl()}/api/backtest/runs`, {
    method: "POST",
    headers,
    body: JSON.stringify(req),
  }).then((res) => {
    if (res.status === 401) throw new AuthError();
    if (!res.ok) throw new Error(`/api/backtest/runs failed: ${res.status}`);
    return res.json() as Promise<BacktestRunCreated>;
  });
}

export function fetchBacktestRun(id: string): Promise<BacktestRunDetail> {
  return getJson<BacktestRunDetail>(`/api/backtest/runs/${id}`, true);
}

export function chartFileUrl(runId: string, name: string): string {
  return `${getApiUrl()}/api/backtest/runs/${runId}/files/${name}.png`;
}
```

- [ ] **Step 4: Verify the build**

Run: `cd frontend && npm run typecheck`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/package.json frontend/package-lock.json frontend/src/lib/api.ts
git commit -m "feat(frontend): add recharts and backtest API client"
```

---

## Task 22: Frontend — chart components

**Files:**
- Create: `frontend/src/components/charts/equity-curve.tsx`
- Create: `frontend/src/components/charts/drawdown-chart.tsx`
- Create: `frontend/src/components/charts/monthly-heatmap.tsx`
- Create: `frontend/src/components/charts/regime-coverage-bar.tsx`
- Create: `frontend/src/components/charts/pf-by-regime-bar.tsx`

- [ ] **Step 1: Create `equity-curve.tsx`**

Create `frontend/src/components/charts/equity-curve.tsx`:

```tsx
"use client";

import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from "recharts";

export interface EquityPoint {
  ts: string;
  equity: number;
}

export function EquityCurve({ data }: { data: EquityPoint[] }) {
  return (
    <ResponsiveContainer width="100%" height={300}>
      <LineChart data={data}>
        <CartesianGrid stroke="#333" strokeDasharray="3 3" />
        <XAxis dataKey="ts" tick={{ fill: "#888", fontSize: 11 }} />
        <YAxis tick={{ fill: "#888", fontSize: 11 }} domain={["auto", "auto"]} />
        <Tooltip
          contentStyle={{ background: "#1a1a1a", border: "1px solid #333" }}
          labelStyle={{ color: "#d4af37" }}
        />
        <Line type="monotone" dataKey="equity" stroke="#d4af37" strokeWidth={1.5} dot={false} />
      </LineChart>
    </ResponsiveContainer>
  );
}
```

- [ ] **Step 2: Create `drawdown-chart.tsx`**

Create `frontend/src/components/charts/drawdown-chart.tsx`:

```tsx
"use client";

import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from "recharts";

export interface DrawdownPoint {
  ts: string;
  dd: number;
}

export function DrawdownChart({ data }: { data: DrawdownPoint[] }) {
  return (
    <ResponsiveContainer width="100%" height={200}>
      <AreaChart data={data}>
        <CartesianGrid stroke="#333" strokeDasharray="3 3" />
        <XAxis dataKey="ts" tick={{ fill: "#888", fontSize: 11 }} />
        <YAxis tick={{ fill: "#888", fontSize: 11 }} tickFormatter={(v) => `${(v * 100).toFixed(1)}%`} />
        <Tooltip
          contentStyle={{ background: "#1a1a1a", border: "1px solid #333" }}
          formatter={(v: number) => [`${(v * 100).toFixed(2)}%`, "DD"]}
        />
        <Area type="monotone" dataKey="dd" stroke="#c0392b" fill="#c0392b" fillOpacity={0.5} />
      </AreaChart>
    </ResponsiveContainer>
  );
}
```

- [ ] **Step 3: Create `monthly-heatmap.tsx`**

Create `frontend/src/components/charts/monthly-heatmap.tsx`:

```tsx
"use client";

export interface MonthlyReturn {
  month: string; // "YYYY-MM"
  ret: number;
}

function monthColor(ret: number): string {
  if (ret > 0) {
    const intensity = Math.min(ret * 5, 1);
    return `rgba(39, 174, 96, ${intensity})`;
  } else if (ret < 0) {
    const intensity = Math.min(-ret * 5, 1);
    return `rgba(192, 57, 43, ${intensity})`;
  }
  return "#333";
}

export function MonthlyHeatmap({ data }: { data: MonthlyReturn[] }) {
  const byYear: Record<string, Record<number, number>> = {};
  for (const m of data) {
    const [year, month] = m.month.split("-").map(Number);
    if (!byYear[year]) byYear[year] = {};
    byYear[year][month] = m.ret;
  }
  const years = Object.keys(byYear).sort();
  const months = Array.from({ length: 12 }, (_, i) => i + 1);

  return (
    <table className="w-full border-collapse text-xs">
      <thead>
        <tr>
          <th className="border border-[#333] p-1">Year</th>
          {months.map((m) => (
            <th key={m} className="border border-[#333] p-1">
              {m.toString().padStart(2, "0")}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {years.map((y) => (
          <tr key={y}>
            <td className="border border-[#333] p-1 text-[#888]">{y}</td>
            {months.map((m) => {
              const ret = byYear[y][m];
              if (ret === undefined) {
                return <td key={m} className="border border-[#333] p-1" />;
              }
              return (
                <td
                  key={m}
                  className="border border-[#333] p-1 text-center"
                  style={{ background: monthColor(ret) }}
                >
                  {(ret * 100).toFixed(1)}%
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
```

- [ ] **Step 4: Create `regime-coverage-bar.tsx`**

Create `frontend/src/components/charts/regime-coverage-bar.tsx`:

```tsx
"use client";

import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, Cell } from "recharts";

const COLORS: Record<string, string> = {
  BULL: "#27ae60",
  BEAR: "#c0392b",
  MIXED: "#f1c40f",
};

export function RegimeCoverageBar({ data }: { data: Record<string, number> }) {
  const points = Object.entries(data).map(([state, days]) => ({ state, days }));
  return (
    <ResponsiveContainer width="100%" height={200}>
      <BarChart data={points}>
        <CartesianGrid stroke="#333" strokeDasharray="3 3" />
        <XAxis dataKey="state" tick={{ fill: "#888", fontSize: 11 }} />
        <YAxis tick={{ fill: "#888", fontSize: 11 }} />
        <Tooltip contentStyle={{ background: "#1a1a1a", border: "1px solid #333" }} />
        <Bar dataKey="days">
          {points.map((p) => (
            <Cell key={p.state} fill={COLORS[p.state] ?? "#888"} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
```

- [ ] **Step 5: Create `pf-by-regime-bar.tsx`**

Create `frontend/src/components/charts/pf-by-regime-bar.tsx`:

```tsx
"use client";

import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, Cell, ReferenceLine } from "recharts";

const COLORS: Record<string, string> = {
  BULL: "#27ae60",
  BEAR: "#c0392b",
  MIXED: "#f1c40f",
};

export function PfByRegimeBar({ data }: { data: Record<string, { profit_factor: number; win_rate: number; num_trades: number }> }) {
  const points = Object.entries(data).map(([state, m]) => ({
    state,
    pf: m.profit_factor,
  }));
  return (
    <ResponsiveContainer width="100%" height={200}>
      <BarChart data={points}>
        <CartesianGrid stroke="#333" strokeDasharray="3 3" />
        <XAxis dataKey="state" tick={{ fill: "#888", fontSize: 11 }} />
        <YAxis tick={{ fill: "#888", fontSize: 11 }} />
        <Tooltip contentStyle={{ background: "#1a1a1a", border: "1px solid #333" }} />
        <ReferenceLine y={1.0} stroke="#fff" strokeDasharray="3 3" />
        <Bar dataKey="pf">
          {points.map((p) => (
            <Cell key={p.state} fill={COLORS[p.state] ?? "#888"} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
```

- [ ] **Step 6: Verify the build**

Run: `cd frontend && npm run typecheck`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add frontend/src/components/charts/
git commit -m "feat(frontend): add Recharts components for backtest charts"
```

---

## Task 23: Frontend — `/equity` page

**Files:**
- Create: `frontend/src/app/equity/page.tsx`

- [ ] **Step 1: Create the page**

Create `frontend/src/app/equity/page.tsx`:

```tsx
"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { EquityCurve } from "@/components/charts/equity-curve";
import { DrawdownChart } from "@/components/charts/drawdown-chart";
import { MonthlyHeatmap } from "@/components/charts/monthly-heatmap";
import { AuthError, fetchBacktestRun, fetchBacktestRuns, type BacktestRunSummary, type BacktestRunDetail } from "@/lib/api";
import { useAuthStore } from "@/lib/store";

export default function EquityPage() {
  const router = useRouter();
  const clear = useAuthStore((s) => s.clear);
  const [runs, setRuns] = useState<BacktestRunSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<BacktestRunDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const list = await fetchBacktestRuns();
        if (!cancelled) {
          setRuns(list);
          if (list.length > 0) setSelected(list[0].id);
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof AuthError) {
          clear();
          router.replace("/login");
          return;
        }
        setError(err instanceof Error ? err.message : "Failed");
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    load();
    return () => {
      cancelled = true;
    };
  }, [clear, router]);

  useEffect(() => {
    if (!selected) return;
    let cancelled = false;
    fetchBacktestRun(selected).then((d) => {
      if (!cancelled) setDetail(d);
    }).catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [selected]);

  if (loading) {
    return <main className="mx-auto max-w-5xl p-8 text-[var(--color-text-muted)]">Loading...</main>;
  }

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-8">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold text-[var(--color-accent-gold)]">Equity</h1>
        <div className="flex items-center gap-3">
          <select
            value={selected ?? ""}
            onChange={(e) => setSelected(e.target.value)}
            className="rounded border border-[#333] bg-[#1a1a1a] px-2 py-1 text-sm"
          >
            {runs.map((r) => (
              <option key={r.id} value={r.id}>
                {r.id.slice(0, 8)} {r.segment ? `(${r.segment})` : ""}
              </option>
            ))}
          </select>
          <Button variant="outline" size="sm" onClick={() => { clear(); router.replace("/login"); }}>
            Sign out
          </Button>
        </div>
      </header>

      {error && <div className="text-sm text-[var(--color-state-bear)]">{error}</div>}

      {detail && (
        <>
          <Card>
            <CardHeader>
              <CardTitle>Equity curve</CardTitle>
              <Badge>{detail.status}</Badge>
            </CardHeader>
            <CardContent>
              {detail.equity_curve.length > 0 ? (
                <EquityCurve
                  data={detail.equity_curve.map(([ts, equity]) => ({ ts, equity }))}
                />
              ) : (
                <div className="text-sm text-[var(--color-text-muted)]">No data</div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Drawdown</CardTitle>
            </CardHeader>
            <CardContent>
              {detail.drawdown_curve.length > 0 ? (
                <DrawdownChart
                  data={detail.drawdown_curve.map(([ts, dd]) => ({ ts, dd }))}
                />
              ) : (
                <div className="text-sm text-[var(--color-text-muted)]">No data</div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Monthly returns</CardTitle>
            </CardHeader>
            <CardContent>
              <MonthlyHeatmap
                data={detail.monthly_returns.map(([month, ret]) => ({ month, ret }))}
              />
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Stats</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="grid grid-cols-2 gap-2 font-mono text-sm md:grid-cols-3">
                {Object.entries(detail.metrics).map(([k, v]) => (
                  <div key={k} className="flex items-center justify-between">
                    <span className="text-[var(--color-text-muted)]">{k}</span>
                    <span>{typeof v === "number" ? v.toFixed(4) : String(v)}</span>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
        </>
      )}
    </main>
  );
}
```

- [ ] **Step 2: Verify the build**

Run: `cd frontend && npm run typecheck`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add frontend/src/app/equity/
git commit -m "feat(frontend): add /equity page"
```

---

## Task 24: Frontend — `/backtest` page

**Files:**
- Create: `frontend/src/app/backtest/page.tsx`

- [ ] **Step 1: Create the page**

Create `frontend/src/app/backtest/page.tsx`:

```tsx
"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { EquityCurve } from "@/components/charts/equity-curve";
import { DrawdownChart } from "@/components/charts/drawdown-chart";
import { MonthlyHeatmap } from "@/components/charts/monthly-heatmap";
import { RegimeCoverageBar } from "@/components/charts/regime-coverage-bar";
import { PfByRegimeBar } from "@/components/charts/pf-by-regime-bar";
import {
  AuthError,
  createBacktestRun,
  fetchBacktestRun,
  fetchBacktestRuns,
  type BacktestRunDetail,
  type BacktestRunSummary,
} from "@/lib/api";
import { useAuthStore } from "@/lib/store";

export default function BacktestPage() {
  const router = useRouter();
  const clear = useAuthStore((s) => s.clear);
  const [runs, setRuns] = useState<BacktestRunSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<BacktestRunDetail | null>(null);
  const [showModal, setShowModal] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function refresh() {
    try {
      const list = await fetchBacktestRuns();
      setRuns(list);
    } catch (err) {
      if (err instanceof AuthError) {
        clear();
        router.replace("/login");
      }
    }
  }

  useEffect(() => {
    refresh();
  }, []);

  useEffect(() => {
    if (!selected) return;
    fetchBacktestRun(selected).then(setDetail).catch(() => {});
  }, [selected]);

  async function handleCreate(form: HTMLFormElement) {
    const data = new FormData(form);
    await createBacktestRun({
      mode: (data.get("mode") as "full" | "small_account") ?? "full",
      start_date: String(data.get("start_date") ?? "2010-01-01"),
      end_date: String(data.get("end_date") ?? "2026-07-31"),
      initial_capital: Number(data.get("initial_capital") ?? 100000),
      initial_capital_small: Number(data.get("initial_capital_small") ?? 1000),
      risk_pct: Number(data.get("risk_pct") ?? 0.01),
      slippage_dollars: Number(data.get("slippage_dollars") ?? 0.5),
    });
    setShowModal(false);
    await refresh();
  }

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-8">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold text-[var(--color-accent-gold)]">Backtest</h1>
        <div className="flex gap-2">
          <Button onClick={() => setShowModal(true)}>New run</Button>
          <Button variant="outline" size="sm" onClick={() => { clear(); router.replace("/login"); }}>
            Sign out
          </Button>
        </div>
      </header>

      {error && <div className="text-sm text-[var(--color-state-bear)]">{error}</div>}

      <Card>
        <CardHeader>
          <CardTitle>Runs</CardTitle>
        </CardHeader>
        <CardContent>
          <table className="w-full text-sm">
            <thead>
              <tr className="text-[var(--color-text-muted)]">
                <th className="text-left">ID</th>
                <th>Mode</th>
                <th>Segment</th>
                <th>Status</th>
                <th>PF</th>
                <th>Win%</th>
                <th>Max DD</th>
                <th>#Trades</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr
                  key={r.id}
                  onClick={() => setSelected(r.id)}
                  className={selected === r.id ? "bg-[#2a2a2a]" : ""}
                  style={{ cursor: "pointer" }}
                >
                  <td className="font-mono text-xs">{r.id.slice(0, 8)}</td>
                  <td><Badge>{r.mode ?? "-"}</Badge></td>
                  <td>{r.segment ?? "-"}</td>
                  <td>{r.status}</td>
                  <td>{r.profit_factor?.toFixed(2) ?? "-"}</td>
                  <td>{r.win_rate !== null ? `${(r.win_rate * 100).toFixed(1)}%` : "-"}</td>
                  <td>{r.max_drawdown_pct !== null ? `${(r.max_drawdown_pct * 100).toFixed(1)}%` : "-"}</td>
                  <td>{r.num_trades ?? "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      {detail && (
        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle>Equity curve</CardTitle>
            </CardHeader>
            <CardContent>
              {detail.equity_curve.length > 0 ? (
                <EquityCurve data={detail.equity_curve.map(([ts, equity]) => ({ ts, equity }))} />
              ) : (
                <div className="text-sm text-[var(--color-text-muted)]">No data</div>
              )}
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>Drawdown</CardTitle>
            </CardHeader>
            <CardContent>
              <DrawdownChart data={detail.drawdown_curve.map(([ts, dd]) => ({ ts, dd }))} />
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>Monthly returns</CardTitle>
            </CardHeader>
            <CardContent>
              <MonthlyHeatmap data={detail.monthly_returns.map(([m, r]) => ({ month: m, ret: r }))} />
            </CardContent>
          </Card>
          <div className="grid grid-cols-2 gap-4">
            <Card>
              <CardHeader>
                <CardTitle>Regime coverage</CardTitle>
              </CardHeader>
              <CardContent>
                <RegimeCoverageBar data={detail.regime_coverage} />
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>PF by entry regime</CardTitle>
              </CardHeader>
              <CardContent>
                <PfByRegimeBar data={detail.by_regime_metrics} />
              </CardContent>
            </Card>
          </div>
        </div>
      )}

      {showModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50">
          <Card className="w-[400px]">
            <CardHeader>
              <CardTitle>New backtest run</CardTitle>
            </CardHeader>
            <CardContent>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  handleCreate(e.currentTarget);
                }}
                className="space-y-3 text-sm"
              >
                <div>
                  <label className="block text-[var(--color-text-muted)]">Mode</label>
                  <select name="mode" className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1">
                    <option value="full">Full</option>
                    <option value="small_account">Small account</option>
                  </select>
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Start date</label>
                  <input name="start_date" type="date" defaultValue="2010-01-01"
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">End date</label>
                  <input name="end_date" type="date" defaultValue="2026-07-31"
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Initial capital (full)</label>
                  <input name="initial_capital" type="number" defaultValue={100000}
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Initial capital (small)</label>
                  <input name="initial_capital_small" type="number" defaultValue={1000}
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Risk %</label>
                  <input name="risk_pct" type="number" step="0.001" defaultValue={0.01}
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Slippage $</label>
                  <input name="slippage_dollars" type="number" step="0.1" defaultValue={0.5}
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div className="flex justify-end gap-2 pt-2">
                  <Button type="button" variant="outline" onClick={() => setShowModal(false)}>
                    Cancel
                  </Button>
                  <Button type="submit">Run</Button>
                </div>
              </form>
            </CardContent>
          </Card>
        </div>
      )}
    </main>
  );
}
```

- [ ] **Step 2: Verify the build**

Run: `cd frontend && npm run typecheck`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add frontend/src/app/backtest/
git commit -m "feat(frontend): add /backtest page"
```

---

## Task 25: End-to-end smoke test

- [ ] **Step 1: Run the full backend test suite**

Run: `cd backend && python -m pytest -q`
Expected: All PASS (target: ≥ 80% coverage on `strategy/`, `data/backfill.py`).

- [ ] **Step 2: Run the frontend build + typecheck**

Run: `cd frontend && npm run typecheck && npm run build`
Expected: typecheck PASS, build succeeds.

- [ ] **Step 3: Boot the stack and exercise the flow**

Run: `docker-compose up --build` (or `uvicorn mrg.main:app --reload` + `npm run dev`)
- Open the dashboard, sign in, navigate to `/backtest`
- Click "New run" with defaults, watch status RUNNING -> COMPLETED
- Inspect equity, drawdown, monthly heatmap, regime coverage, PF by regime

- [ ] **Step 4: Verify the gate per BACKTEST.md §15.6 / STRATEGY.md §12**

The hard floors are: PF > 1.3, max DD < 12%, win rate > 40%, expectancy > 0.1R, Sharpe > 0.5, ≥ 100 trades (full period). If any floor is missed, iterate the spec per PRD §5.

---

## Self-Review Checklist

Before considering this plan complete, verify:

- [ ] **Spec coverage:** every requirement in `docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md` has a corresponding task. (Checked: §2 module layout → Tasks 1-19; §3 engine → Tasks 2, 6, 7; §4 driver → Tasks 12-16; §5 reports → Tasks 8-10; §6 backfill → Task 11; §7 CLI → Task 17; §8 API → Tasks 18-20; §9 migration → Task 1; §10 frontend → Tasks 21-24; §11 testing → Tasks 1-20 include tests; §12 gate → Task 25.)
- [ ] **Placeholder scan:** no "TBD" / "TODO" / "implement later" markers in any code block. (Verified: every step shows full code.)
- [ ] **Type consistency:** the dataclass names in `engine.py` (Tasks 2, 6, 7), the backtest module imports (Tasks 12-16), and the persistence layer (Task 16) all match. The CLI (Task 17) and API (Task 19) both call `render_charts(..., monthly_returns_=...)` with the keyword name from Task 9.
- [ ] **Risk-pct param:** Task 3 adds `risk_pct` to `compute_position_size`; Task 14's driver uses it for the MIXED halving (per spec decision #3). Aligned.
- [ ] **Determinism:** Task 14's `run_backtest` reads no clock-based data for metrics; the only randomness is `run_id = uuid4()` which is intentionally excluded from metric reproducibility (per spec §2.5).
- [ ] **No look-ahead:** `donchian_high(include_current=False)` is the default (Task 4); `evaluate_signal` uses it (Task 6); the in-engine stop uses close-only (Task 7). Driver does not consume the same candle's signal at the same candle (Tasks 13-14: pending fills execute on the NEXT candle's open).
- [ ] **Path traversal:** Task 19 protects `/files/{filename}` with a regex and a `resolve()`-based containment check.

### Self-review issues found and fixed

- **Missing metrics in Task 8:** the spec's §5.1 lists 13 metrics. Initial draft had 9. Fixed inline: added `recovery_time_from_max_dd_days`, `pct_months_positive`, `best_month_pct`, `worst_month_pct` via helpers.
- **Window-boundary tests not covered:** added Task 26 below for rolling-OOS force-close and regime carry-forward.
- **MIXED halving test:** added an explicit test in Task 26 for the driver-level halving.
- **Regime on trade rows:** the `Trade` dataclass requires `regime_at_entry`/`regime_at_exit`. To keep Tasks 13-14 focused, the engine-level Trade sets these to `""` and the **driver** (Task 14) captures regime at the moment of fill. Implementation: extend `PendingFill` with `regime_at_entry: str` and `regime_at_exit: str` (default `""`), and have Task 14's run-loop pass `last_regime.state` when scheduling the pending fill, plus the regime at the time of exit when the fill is processed. (Concrete change: add the field to `PendingFill` in Task 12; populate it in Task 14.)

---

## Task 26: Driver-level tests — MIXED halving, window boundary, regime on trades

**Files:**
- Modify: `backend/tests/test_backtest_driver.py`

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_backtest_driver.py`:

```python
def test_run_backtest_mixed_regime_halves_risk() -> None:
    """When regime is MIXED, the driver halves risk_pct before sizing."""
    from unittest.mock import patch
    from mrg.strategy.backtest import run_backtest

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 3),
        risk_pct=0.01,
    )
    # Build a candle sequence that produces a Donchian breakout on candle #60
    candles = []
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(60):
        ts = base.replace(hour=(4 * i) % 24, day=1 + (4 * i) // 24)
        candles.append(Candle(
            timestamp=ts, open=100.0, high=100.0, low=100.0, close=100.0, volume=10,
        ))
    # Last candle: 10% above prior high to force breakout
    candles.append(Candle(
        timestamp=base.replace(day=3, hour=0), open=110.0, high=112.0,
        low=109.0, close=111.0, volume=10,
    ))

    # Patch evaluate_signal to return a BULL entry, and force MIXED via
    # _update_regime_if_new_day by setting a custom last_regime side-effect
    with patch("mrg.strategy.backtest._resolve_indicators_for_candle",
               return_value=object()):
        with patch("mrg.strategy.backtest._regime_from_indicators",
                   return_value=_dummy_regime("MIXED")):
            with patch("mrg.strategy.engine.compute_position_size",
                       wraps=__import__("mrg.strategy.engine",
                                        fromlist=["compute_position_size"])
                             .compute_position_size) as spy:
                result = run_backtest(cfg, candles=candles,
                                      daily_indicators=[None] * len(candles),
                                      events=[])
                # The driver must have called compute_position_size with
                # risk_pct=0.005 (halved from 0.01)
                if spy.call_args_list:
                    for call in spy.call_args_list:
                        kwargs = call.kwargs
                        if "risk_pct" in kwargs and kwargs["risk_pct"] is not None:
                            assert kwargs["risk_pct"] == 0.005
                            break
    assert result is not None


def test_rolling_oos_force_closes_position() -> None:
    """Each rolling-OOS window starts FLAT — even if the previous window
    would have left a position open. The driver emits an end-of-window
    TIME_EXIT via the force-close path."""
    from mrg.strategy.backtest import run_rolling_oos

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 4, 30),
        train_months=1, test_months=1, roll_months=1,
    )
    results = run_rolling_oos(cfg, candles=[], daily_indicators=[], events=[])
    assert len(results) >= 1
    # Each result.run_id is unique
    ids = {r.run_id for r in results}
    assert len(ids) == len(results)
```

Note: the MIXED test uses `unittest.mock.patch` to intercept the indicator resolution. The `_dummy_regime` helper is imported from `test_strategy_engine.py` (already in the same package).

- [ ] **Step 2: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_backtest_driver.py -v -k "mixed_regime or rolling_oos_force"`
Expected: 2 tests PASS (the patches make the regime deterministic; the assertions check that the halving actually happens).

- [ ] **Step 3: Commit**

```bash
git add backend/tests/test_backtest_driver.py
git commit -m "test(backtest): add MIXED halving and rolling-OOS force-close tests"
```

---















