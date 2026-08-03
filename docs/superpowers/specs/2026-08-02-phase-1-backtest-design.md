# Phase 1 Backtest Engine — Design Spec

**Project:** MRG — Macro Regime Gold Trading System
**Phase:** 1 (Backtest engine)
**Status:** Approved design, pre-implementation
**Date:** 2026-08-02
**Author:** Brainstorming session between user and assistant
**Related canonical docs:**
- [`docs/STRATEGY.md`](../../STRATEGY.md) v1.4 — trading rules
- [`docs/PRD.md`](../../PRD.md) v0.5 — product requirements, Phase 1 gate
- [`docs/ARCHITECTURE.md`](../../ARCHITECTURE.md) v0.4 — module layout, DDL, API
- [`docs/DATA_PIPELINE.md`](../../DATA_PIPELINE.md) v0.3 — data sources, fallbacks
- [`docs/BACKTEST.md`](../../BACKTEST.md) v0.4 — methodology (this spec implements it)
- [`docs/UI_DESIGN.md`](../../UI_DESIGN.md) v0.3 — Equity + Backtest dashboard pages

---

## 0. Goal & Scope

**Goal (PRD §5 Phase 1):** Rolling out-of-sample backtest of the v1.4 strategy with full reports.

**Gate (PRD §5 + STRATEGY.md §12):** All hard floors met — profit factor > 1.3, max drawdown < 12%, win rate > 40%, expectancy > 0.1R, Sharpe > 0.5, ≥ 100 trades (full period). If any fail, the spec is iterated — the project is not skipped.

**Out of scope:** Phase 2 (paper trading), Phase 3 (live trading), Phase 4 (polish/alerts/runbook). Kill switch, broker reconciliation, live polling are deferred to later phases per the orientation message.

---

## 1. Resolved decisions (this session)

These were locked in via one-at-a-time questions during brainstorming:

| # | Decision | Choice | Reason |
|---|---|---|---|
| 1 | Scope of small-account mode | Full spec primary; small-account opt-in via `mode` config field | Each CLI/API call runs one mode; user calls twice for both reports |
| 2 | Trade counting | Each trim close = separate `trades` row (3 per full-spec position) | Matches `trades` table schema (one row per close with `units` + `exit_reason`) |
| 3 | MIXED regime sizing | Halve `risk_pct` before `compute_position_size` | Cleanest match to STRATEGY.md §5 "50% SIZE" wording |
| 4 | Async run execution | `asyncio.create_task` in FastAPI handler | Single event loop; client polls `GET /api/backtest/runs/{id}` |
| 5 | Report rendering | matplotlib PNGs on disk + JSON timeseries for dashboard | PNG = archival artifact per BACKTEST.md §8; JSON = dashboard input |
| 6 | Backfill timing | Auto-triggered by backtest if data is missing | Single user action gets zero → results; trade-off: first run ~10 min |
| 7 | Run ↔ trades linking | Nullable `run_id TEXT` on `positions` and `trades` | Shared tables; live/paper have `NULL`, backtest sets `run_id` |
| 8 | Driver organization | Layered per-candle phased functions | Each phase independently unit-testable; same algorithm as monolith |

These are the canonical Phase 1 decisions. Anything that contradicts them is a bug.

---

## 2. Module layout & changes

### 2.1 New files

| Path | Purpose |
|---|---|
| `backend/src/mrg/strategy/backtest.py` | Layered per-candle driver (`run_backtest`, `run_rolling_oos`, `run_segmented`) |
| `backend/src/mrg/strategy/reports.py` | Metrics + matplotlib PNG charts + JSON timeseries |
| `backend/src/mrg/data/backfill.py` | One-time historical ingestion (auto-triggered by driver if missing) |
| `backend/src/mrg/cli/run_backtest.py` | CLI entry: `python -m mrg.cli.run_backtest --config <yaml>` |
| `backend/src/mrg/api/backtest.py` | FastAPI endpoints (`GET/POST /api/backtest/runs`, `GET /api/backtest/runs/{id}`, `GET /api/backtest/runs/{id}/files/{name}`) |
| `backend/alembic/versions/<rev>_add_run_id_to_trades_positions.py` | Nullable `run_id` migration |
| `frontend/src/app/equity/page.tsx` | Equity / drawdown / monthly heatmap (UI_DESIGN §4.2) |
| `frontend/src/app/backtest/page.tsx` | Backtest runs list + detail (UI_DESIGN §4.3) |

### 2.2 Expanded files

| Path | Addition |
|---|---|
| `backend/src/mrg/strategy/engine.py` | `evaluate_signal()`, `update_position()`, position state machine; `Candle`, `Signal`, `Position`, `Event`, `Side`, `SignalType`, `PositionState` dataclasses per ARCHITECTURE §2/§4 |
| `backend/src/mrg/strategy/regime.py` | No changes — `evaluate_regime()` already exists |
| `backend/src/mrg/strategy/indicators.py` | Existing; `atr()` function used by driver and engine |
| `backend/src/mrg/models.py` | `run_id TEXT NULL` on `Position` and `Trade` models; `idx_positions_run_id` and `idx_trades_run_id` indexes |
| `backend/src/mrg/main.py` | Mount the `api/backtest` router |
| `backend/src/mrg/requirements.txt` | Add `matplotlib>=3.8` |

### 2.3 Data flow

```
                  ┌────────────────────────┐
                  │  data/backfill.py      │   ← OANDA v20 / yfinance / FRED / FMP
                  │  (one-shot, 16y)       │
                  └───────────┬────────────┘
                              │ writes
                              ▼
   ┌─────────────────────────────────────────────────────┐
   │                  SQLite  /data/mrg.db                │
   │  candles · daily_indicators · events · regime_state │
   │  trades (run_id NULLABLE) · positions (run_id NULLABLE) │
   │  backtest_runs                                        │
   └──────────────────────────┬───────────────────────────┘
                              │ reads
                              ▼
                  ┌────────────────────────┐
                  │  strategy/backtest.py   │
                  │  ┌──────────────────┐   │
                  │  │ phased per-candle │   │
                  │  │ driver loop       │   │
                  │  └────┬─────────────┘   │
                  │       │ calls           │
                  │       ▼                 │
                  │  strategy/engine.py     │   ← evaluate_signal, update_position,
                  │                         │     compute_position_size (already in Phase 0)
                  │                         │
                  │       │ returns         │
                  │       ▼                 │
                  │  BacktestResult         │
                  │  (trades, signals,      │
                  │   equity_curve,         │
                  │   metrics)              │
                  └───────────┬────────────┘
                              │ passes
                              ▼
                  ┌────────────────────────┐
                  │  strategy/reports.py    │
                  │  metrics + matplotlib   │
                  │  PNGs + JSON dump       │
                  └───────────┬────────────┘
                              │ persists
                              ▼
                       backtest_runs row
                       + reports/backtest_<id>/*.png
                       + trades/positions rows (run_id set)
```

### 2.4 Entry points

| Surface | Path | Behavior |
|---|---|---|
| **CLI** | `python -m mrg.cli.run_backtest --config <yaml>` | Loads YAML, calls `run_segmented()`, persists, prints summary, exits |
| **API: list** | `GET /api/backtest/runs` | Returns array of `BacktestRunSummary` (id, started_at, completed_at, status, key metrics); optional `?mode=` and `?segment=` filters |
| **API: create** | `POST /api/backtest/runs` (body: form-generated config) | Creates row, spawns `asyncio.create_task`, returns 202 with `{id, status: "RUNNING"}` |
| **API: detail** | `GET /api/backtest/runs/{id}` | Returns full run: config, metrics, equity curve JSON, regime coverage |
| **API: file** | `GET /api/backtest/runs/{id}/files/{name}.png` | Static file serve from `reports/backtest_<id>/` (path-traversal protected) |
| **Dashboard** | `/backtest` | List + new-run modal (form-based per UI_DESIGN §4.3) |
| **Dashboard** | `/equity` | Backtest equity mode (picks a run from selector) |

### 2.5 Determinism guarantees

The **metrics** of a backtest (PF, win rate, Sharpe, drawdown, equity curve, monthly returns, by-regime metrics) are fully deterministic given the same input candles + daily indicators + events + config. No randomness, no clock-based IDs affect metric computation.

**Trade IDs** are deterministic: UUIDv5 derived from `(parent_run_id, candle_timestamp_utc, sequence_in_position)`. Same trade always gets the same ID across runs.

**Run IDs** are UUIDv4 (identifiers only; don't affect metric reproducibility). This means re-running the same backtest produces fresh `backtest_runs.id`s — the metric reproducibility test runs on the in-memory `BacktestResult` *before* persistence, comparing `result.metrics` dicts.

---

## 3. Strategy engine expansion (`strategy/engine.py`)

### 3.1 New dataclasses (per ARCHITECTURE §2)

```python
class Side(str, Enum):          LONG = "LONG"; SHORT = "SHORT"
class SignalType(str, Enum):    ENTRY, TRIM_1, TRIM_2, STOP, TIME_EXIT, REGIME_EXIT
class PositionState(str, Enum): FLAT, LONG_TRIM_0, LONG_TRIM_1, LONG_TRIM_2, LONG_TRAILING

@dataclass(frozen=True)
class Candle:           timestamp: datetime (UTC), open, high, low, close, volume: int

@dataclass(frozen=True)
class Event:            timestamp: datetime (UTC), type: str ('FOMC'|'CPI'|'NFP'|'PCE'|'ECB'), name: str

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
    trim_count: int               # 0, 1, or 2
    unrealized_pnl: float
    atr_at_entry: float           # frozen at entry; for stops + trim triggers
    current_atr: float            # recomputed each 4H; for trailing chandelier
    trailing_high: float          # highest high since entry; for 2×ATR trail

@dataclass(frozen=True)
class Signal:
    type: SignalType
    side: Side
    timestamp: datetime
    price: float
    units: int | None        # None placeholder from engine; filled by driver via compute_position_size
    reason: str              # "donchian_breakout" | "sizing_rejected_hard_floor" | "trim_1" | ...
    context: dict            # regime state, ATR, donchian level, event list, etc.

@dataclass(frozen=True)
class Trade:                         # engine-level; persisted to trades table
    id: str                          # deterministic uuid.uuid5 from (run_id, candle_ts, seq)
    position_id: str
    opened_at: datetime
    closed_at: datetime
    side: Side
    units: int                       # units closed in this trade row
    entry_price: float
    exit_price: float
    pnl: float                       # realized P&L in dollars (incl. slippage, excl. commission)
    fees: float                      # commission dollars
    r_multiple: float                # pnl / initial_risk_dollars for this trade
    regime_at_entry: str
    regime_at_exit: str
    exit_reason: SignalType          # TRIM_1 / TRIM_2 / STOP / TIME_EXIT / REGIME_EXIT
```

The existing Phase 0 `compute_position_size(account_equity, atr, regime, mode)` is extended with an optional `risk_pct: float | None = None` parameter. When `None`, it uses the mode-default (0.01). When provided (e.g., 0.005 for MIXED), it overrides. The `per_trade_risk_cap_pct` from the mode's params still applies as the hard floor.

`RegimeEvaluation`, `Account`, `DailyIndicators` already exist (or are in `regime.py`).

### 3.2 `evaluate_signal()` — entry conditions when no position is open

Signature:
```python
def evaluate_signal(
    candle: Candle,
    candle_history: list[Candle],            # last 200 closed 4H candles, oldest first
    regime: RegimeEvaluation,
    upcoming_events: list[Event],            # events within next 24h
    mode: Mode = "full",
) -> Signal | None:
```

Returns `None` unless ALL of these are true:

1. `regime.state` in `{BULL, MIXED}` — BEAR → no entries
2. **Donchian breakout (period 50):** `candle.close > max(c.high for c in candle_history[-50:])`. Excludes current candle — no look-ahead (per STRATEGY.md §6)
3. **No event block:** `not in_event_window(candle.timestamp, upcoming_events)` — within 24h before FOMC/CPI/NFP/PCE/ECB release → block (per STRATEGY.md §10)
4. Spread check — skipped in backtest (no live spread data); the spec acknowledges this as a no-op
5. No open position — driver invariant (belt-and-suspenders assertion; engine also checks `caller passes position=None`)

On ENTRY:
- Returns `Signal(type=ENTRY, side=LONG, timestamp=candle.timestamp, price=candle.close, units=None, reason=..., context={regime, atr, donchian_level, event_list})`.
- The `units=None` placeholder is filled by `compute_position_size` in the driver (after `risk_pct` is halved for MIXED — see §3.4).
- Driver converts `None` units → non-fired signal with reason `"sizing_rejected"` (hard floor or 0-units rejection); non-zero units → schedule pending fill for next candle open.

### 3.3 `update_position()` — position state transitions

Signature:
```python
def update_position(
    position: Position,
    candle: Candle,
    regime: RegimeEvaluation,
    mode: Mode = "full",
    atr_current: float | None = None,
) -> tuple[Position, Signal | None]:
```

**Full-spec mode** (per STRATEGY.md §6/§8/§11 state diagram):

| Current state | Trigger | Action | New state |
|---|---|---|---|
| LONG_TRIM_0 | `candle.low <= position.current_stop` | STOP signal, close 100% | FLAT |
| LONG_TRIM_0 | `candle.high >= entry + 1×position.atr_at_entry` | TRIM_1 signal, close `floor(units/3)` units, move stop to breakeven | LONG_TRIM_1 |
| LONG_TRIM_1 | `candle.low <= position.current_stop` | STOP signal, close remaining | FLAT |
| LONG_TRIM_1 | `candle.high >= entry + 2×position.atr_at_entry` | TRIM_2 signal, close `floor(remaining/2)` units, move stop to entry+1×ATR | LONG_TRIM_2 |
| LONG_TRIM_2 | `candle.low <= position.current_stop` | STOP signal, close remaining | FLAT |
| LONG_TRIM_2 | `position.trailing_high` updated and 2×ATR trail triggers | (no signal; just ratchet stop) | LONG_TRAILING |
| LONG_TRAILING | `candle.low <= position.current_stop` | STOP signal, close remaining | FLAT |
| LONG_TRIM_* / LONG_TRAILING | age ≥ 80 candles since entry | TIME_EXIT signal, close 100% | FLAT |
| LONG_TRIM_* / LONG_TRAILING | regime flipped to BEAR (driver detects) | REGIME_EXIT signal, close 100% | FLAT |

Trim quantity: `floor(original_units/3)` first trim, `floor(remaining_after_trim1/2)` second trim, residual stays in trailing ⅓. If `original_units < 3`, the first trim closes the full position (no further trims). Time-stop measures from `position.entry_time` (NOT reset on TRIM). Regime-exit happens at the first 4H candle after the driver sees regime=BEAR.

**Small-account mode** (per STRATEGY.md §7): no trim states, no chandelier trail, no 2×ATR trail. Position stays in `LONG_TRIM_0` state until exit:

| Trigger | Action | New state |
|---|---|---|
| `candle.high >= entry + 1×position.atr_at_entry` | TIME_EXIT signal, close 100% | FLAT |
| `candle.low <= position.current_stop` (0.1×ATR) | STOP signal, close 100% | FLAT |
| age ≥ 80 candles since entry | TIME_EXIT signal, close 100% | FLAT |

**Stop evaluation rule** (per STRATEGY.md §6 + BACKTEST.md §5): close-based trigger only. If the candle's low traded through the stop level intra-candle but closed above, the stop does **not** fire. The engine emits the STOP signal at the candle's *close*; the driver fills at the next candle's open with adverse slippage. (Same semantics for trim/trailing — we evaluate the level at close, fill at next open.)

### 3.4 MIXED regime sizing

In the driver, between `evaluate_signal()` and `compute_position_size()`:

```python
risk_pct = config.risk_pct   # 0.01 default
if last_regime.state == "MIXED":
    risk_pct *= 0.5          # 0.005
units = compute_position_size(
    account_equity=cash + unrealized_pnl,
    atr=atr_at_entry,
    regime=last_regime,
    mode=config.mode,
    risk_pct=risk_pct,
)
if units == 0:
    # Hard floor rejected (per_trade_risk_cap_pct would be breached)
    # Record as non-fired signal for visibility
    signals.append(Signal(type=ENTRY, side=LONG, fired=False, reason="sizing_rejected_hard_floor", ...))
    pending_fill = None
else:
    pending_fill = PendingFill(type=ENTRY, units=units, fill_price=next_candle_open, side=LONG)
```

The 0-units case is rare in BULL regime (1% risk is well within the 1.5% cap); more common in MIXED at $200-equivalent small accounts (still rare with $100K backtest capital).

### 3.5 ATR handling

ATR(14, 4H) per STRATEGY.md §7:
- `TR_t = max(high_t - low_t, |high_t - close_{t-1}|, |low_t - close_{t-1}|)`
- `ATR_t = (13 × ATR_{t-1} + TR_t) / 14`
- Seeded by simple mean of first 14 TRs

Implemented in `strategy/indicators.py` (Phase 0). Phase 1 calls `atr(candle_history)` per candle from the driver.

- **Frozen at entry:** `Position.atr_at_entry` is captured when the ENTRY fill executes; used for initial stop, trim 1 trigger, trim 2 stop. Survives the position's lifetime.
- **Recomputed each 4H:** `atr_current` passed into `update_position()` for the 2×ATR chandelier trail — the trail tightens as volatility falls.

---

## 4. Backtest driver (`strategy/backtest.py`)

### 4.1 Config and result dataclasses

```python
@dataclass(frozen=True)
class BacktestConfig:
    mode: Literal["full", "small_account"] = "full"
    start_date: date
    end_date: date
    initial_capital: float = 100_000
    initial_capital_small: float = 1_000       # used when mode == "small_account"
    risk_pct: float = 0.01
    max_units_cap: int | None = None           # default 500 (full) / 50 (small)
    slippage_dollars: float = 0.50             # per unit, applied unfavorably
    commission_dollars: float = 0.0            # OANDA standard: spread only
    train_months: int = 6
    test_months: int = 1
    roll_months: int = 1
    segments: list[tuple[str, date, date]] | None = None
    rolling_oos_enabled: bool = False          # CLI: --rolling; API: request field
    seed: int = 42                             # unused in v1; reserved for v1.2 Monte Carlo

@dataclass
class BacktestResult:
    config: BacktestConfig
    run_id: str                                # UUIDv4; assigned at persist time
    metrics: dict[str, float]
    equity_curve: list[tuple[datetime, float]]
    drawdown_curve: list[tuple[datetime, float]]
    trades: list[Trade]                        # engine-level dataclasses
    signals: list[Signal]
    monthly_returns: list[tuple[str, float]]
    regime_coverage: dict[str, int]            # days in BULL / BEAR / MIXED
    by_regime_metrics: dict[str, dict[str, float]]
```

### 4.2 Entry points

```python
def run_backtest(config: BacktestConfig, db_path: str) -> BacktestResult:
    """Single segment: one full-period backtest (no rolling)."""

def run_rolling_oos(config: BacktestConfig, db_path: str) -> list[BacktestResult]:
    """Rolling out-of-sample methodology:
    for window_start in (start_date, +roll_months, ..., end_date - test_months):
        run a backtest over [window_start - train_months, window_start + test_months]
        with the train portion providing indicator warmup but NO trades
        only the test portion's trades count toward metrics
    Returns list of per-window results."""

def run_segmented(config: BacktestConfig, db_path: str) -> dict[str, BacktestResult]:
    """Run one segment (full / pre-2022 / post-2022) end-to-end."""
```

The CLI and API call `run_segmented()` by default (3 canonical reports). `run_rolling_oos()` is also called when `config.rolling_oos_enabled=True` (CLI flag `--rolling`, API request field), creating one `backtest_runs` row per window.

### 4.3 Per-candle phased functions

Each phase is a pure function over its inputs — independently unit-testable.

```python
def _process_pending_fills(
    candle: Candle,
    pending: list[PendingFill],
    position: Position | None,
    cash: float,
) -> tuple[Position | None, float, list[Trade], list[PendingFill]]:
    """Execute fills scheduled at THIS candle's open (from signals at PREVIOUS candle's close).
    ENTRY fill: open new Position, debit cash by entry_price × units.
    TRIM/STOP/TIME/REGIME_EXIT fill: reduce remaining_units, realize P&L as Trade row,
    return (new_position, updated_cash, [trade], []).
    Slippage applied unfavorably: long entry fills at open + slippage; long exit fills at open - slippage.
    Empty `pending` list when no fills scheduled."""

def _update_regime_if_new_day(
    candle: Candle,
    current_day: date | None,
    last_regime: RegimeEvaluation | None,
    indicators_today: DailyIndicators | None,
    indicators_history: list[DailyIndicators],
) -> tuple[date, RegimeEvaluation]:
    """At the first 4H candle of each UAE day, call evaluate_regime().
    Returns (today, regime_evaluation). Hysteresis is internal to evaluate_regime()."""

def _evaluate_entry_signal(
    candle: Candle,
    candle_history: list[Candle],
    regime: RegimeEvaluation,
    events: list[Event],
    mode: Mode,
    atr_at_entry: float,
    equity: float,
    risk_pct: float = 0.01,
) -> tuple[Signal | None, PendingFill | None]:
    """Wraps evaluate_signal() + compute_position_size().
    Applies MIXED halving internally (driver passes risk_pct already halved).
    On ENTRY: schedule a PendingFill for next candle's open at candle.close ± slippage.
    On rejection: record a non-fired Signal with reason='sizing_rejected_hard_floor'."""

def _update_open_position(
    candle: Candle,
    position: Position,
    regime: RegimeEvaluation,
    mode: Mode,
    atr_current: float,
    is_window_boundary: bool,
    candles_since_entry: int,
) -> tuple[Position | None, Signal | None, PendingFill | None]:
    """Wraps update_position(). is_window_boundary force-closes any open position
    (per BACKTEST.md §2 'position state closed, P&L realized')."""

def _append_equity_point(
    candle: Candle,
    cash: float,
    position: Position | None,
    equity_curve: list[tuple[datetime, float]],
    drawdown_curve: list[tuple[datetime, float]],
) -> None:
    """equity = cash + (position.remaining_units × (candle.close - position.entry_price)) if long.
    Drawdown = (equity - peak_equity) / peak_equity."""

def _check_circuit_breakers(
    candle: Candle,
    equity: float,
    daily_pnl: float,
    weekly_pnl: float,
    monthly_pnl: float,
    trailing_30d_dd: float,
) -> list[str]:
    """Returns list of breaker names that fired. Per BACKTEST.md §5: log but don't pause.
    Daily ≤ -2%, weekly ≤ -5%, monthly ≤ -8%, trailing 30-day DD ≤ -10%.
    Resets at window boundary per BACKTEST.md §2."""
```

### 4.4 Driver loop (top-level orchestrator)

```python
def run_backtest(config, db_path) -> BacktestResult:
    # 1. Load data upfront (16y of candles is ~24K rows; fits in memory)
    candles = load_candles(db_path, "XAU_USD", "H4", config.start_date, config.end_date)
    daily_indicators = load_daily_indicators(db_path, config.start_date, config.end_date)
    events = load_events(db_path, config.start_date, config.end_date)

    # 2. Auto-trigger backfill if data is missing (per decision #6)
    if not candles or not daily_indicators:
        backfill(config.start_date, config.end_date, db_path)
        candles = load_candles(...)
        daily_indicators = load_daily_indicators(...)

    # 3. Initialize state
    cash = config.initial_capital_small if config.mode == "small_account" else config.initial_capital
    position = None
    pending_fills: list[PendingFill] = []
    equity_curve, drawdown_curve = [], []
    trades, signals = [], []
    last_regime = None
    current_day: date | None = None
    candles_since_entry = 0
    window_boundary = False
    daily_pnl, weekly_pnl, monthly_pnl, trailing_30d_dd = 0.0, 0.0, 0.0, 0.0
    candle_history: deque[Candle] = deque(maxlen=200)
    indicator_history_window: deque[DailyIndicators] = deque(maxlen=60)  # for regime eval

    # 4. Loop over each 4H candle
    for i, candle in enumerate(candles):
        candle_history.append(candle)
        window_boundary = _is_window_boundary(candle, config)

        # 4a. Process fills triggered by PREVIOUS candle's signals (open of THIS candle)
        position, cash, new_trades, pending_fills = _process_pending_fills(
            candle, pending_fills, position, cash
        )
        trades.extend(new_trades)

        # 4b. Regime eval at first candle of each UAE day
        # indicators_for_candle resolves to the DailyIndicators row for the UAE date
        # of THIS candle (loaded upfront from daily_indicators); None if no data yet.
        indicators_for_candle = _resolve_indicators_for_candle(candle, daily_indicators)
        if indicators_for_candle is not None:
            indicator_history_window.append(indicators_for_candle)
        current_day, last_regime = _update_regime_if_new_day(
            candle, current_day, last_regime,
            indicators_for_candle, list(indicator_history_window)
        )

        # 4c. ATR for this candle (Wilder smoothing, seeded from history)
        atr_current = atr(list(candle_history))
        atr_at_entry = position.atr_at_entry if position else atr_current
        current_equity = cash + (
            (candle.close - position.entry_price) * position.remaining_units
            if position is not None else 0.0
        )

        # 4d. Evaluate signal OR update open position
        if position is None:
            risk_pct = config.risk_pct
            if last_regime and last_regime.state == "MIXED":
                risk_pct *= 0.5
            signal, fill = _evaluate_entry_signal(
                candle, list(candle_history), last_regime, events,
                config.mode, atr_at_entry, current_equity, risk_pct
            )
            if signal: signals.append(signal)
            if fill: pending_fills.append(fill)
        else:
            candles_since_entry += 1
            new_pos, signal, fill = _update_open_position(
                candle, position, last_regime, config.mode, atr_current,
                window_boundary, candles_since_entry
            )
            position = new_pos
            if signal: signals.append(signal)
            if fill: pending_fills.append(fill)
            if position is None: candles_since_entry = 0

        # 4e. Equity point + drawdown
        _append_equity_point(candle, cash, position, equity_curve, drawdown_curve)

        # 4f. Circuit breakers (log only)
        breaker_hits = _check_circuit_breakers(
            candle, equity_curve[-1][1], daily_pnl, weekly_pnl, monthly_pnl, trailing_30d_dd
        )
        for b in breaker_hits:
            log.warning(f"circuit_breaker_fired: {b}")

    # 5. Force-close any still-open position at the end (BACKTEST.md §2 spirit)
    if position is not None and candles:
        last_candle = candles[-1]
        end_fill = PendingFill(type=TIME_EXIT, units=position.remaining_units,
                                fill_price=last_candle.close - config.slippage_dollars,
                                side=position.side)
        _, cash, end_trades, _ = _process_pending_fills(
            last_candle, [end_fill], position, cash
        )
        trades.extend(end_trades)

    # 6. Compute metrics + delegate to reports
    metrics = compute_metrics(trades, equity_curve)
    monthly = monthly_returns(equity_curve)
    coverage = _compute_regime_coverage(signals, daily_indicators)
    by_regime = by_regime_breakdown(trades, daily_indicators)
    run_id = str(uuid.uuid4())  # UUIDv4
    return BacktestResult(
        config=config, run_id=run_id, metrics=metrics,
        equity_curve=equity_curve, drawdown_curve=drawdown_curve,
        trades=trades, signals=signals, monthly_returns=monthly,
        regime_coverage=coverage, by_regime_metrics=by_regime
    )
```

### 4.5 Window-boundary behavior

Per BACKTEST.md §2, at each rolling-OOS window boundary:

- **Capital** carries forward (no reset; equity at end of window N = start of window N+1)
- **Position** is force-closed at the last 4H candle's close, P&L realized (driver's `_update_open_position` checks `is_window_boundary` and emits a TIME_EXIT fill)
- **Regime** carries forward (regime evaluation at start of window N+1 uses last state from window N)
- **Circuit breakers** reset at window boundary (daily/weekly/monthly counters reset; trailing-30-day-DD uses real calendar days, not window days)

`_is_window_boundary(candle, config)` returns `True` on the first 4H candle of each `roll_months` window. Driver's `_update_regime_if_new_day` and `_check_circuit_breakers` honor the boundary semantics.

### 4.6 Regime-segmented reports

`run_segmented()` calls `run_backtest()` three times with date ranges from `config.segments` (default):
- `("full", date(2010,1,1), date(2026,7,31))`
- `("pre_2022", date(2010,1,1), date(2021,12,31))`
- `("post_2022", date(2022,1,1), date(2026,7,31))`

Each segment is persisted as its own `backtest_runs` row tagged by `segment_name` (stored in `config_json`). The CLI/API returns a summary that includes all three.

Rolling OOS runs additionally create one `backtest_runs` row per test window. With 200 monthly windows over 16y, that's 200 rows per mode; the `/backtest` UI's "list" view filters them by mode and shows aggregated metrics as the primary view.

---

## 5. Reports (`strategy/reports.py`)

### 5.1 `compute_metrics()`

Per BACKTEST.md §7 + STRATEGY.md §12. Returns dict:

| Key | Formula |
|---|---|
| `profit_factor` | gross_profit / gross_loss |
| `win_rate` | wins / total_trades |
| `max_drawdown_pct` | max peak-to-trough % decline of equity curve |
| `expectancy_r` | mean(pnl) / mean(initial_risk_per_trade) |
| `sharpe_annualized` | mean(daily_returns) / std(daily_returns) × √252 |
| `num_trades` | len(trades) |
| `avg_win_loss_ratio` | mean(win_pnl) / mean(loss_pnl) |
| `time_in_market_pct` | sum(1 if had_position else 0 for candle) / total_candles |
| `avg_holding_candles` | mean(trade_duration in 4H candles) |
| `recovery_time_from_max_dd_days` | days from max DD point to recovery |
| `pct_months_positive` | fraction of months with positive return |
| `best_month_pct` | largest monthly gain |
| `worst_month_pct` | largest monthly loss |

### 5.2 `by_regime_breakdown()`

Groups trades by `regime_at_entry`; computes PF + win_rate per group. Returns `{"BULL": {"profit_factor": ..., "win_rate": ...}, "BEAR": {...}, "MIXED": {...}}`.

### 5.3 `monthly_returns()`

Resamples equity curve to month-end snapshots; computes `(YYYY-MM, pct_return)`. Pure function over `(equity_curve: list[(datetime, float)]) -> list[(str, float)]`.

### 5.4 `render_charts()`

Matplotlib. Outputs to `reports/backtest_<run_id>/`:

| File | Contents | Style |
|---|---|---|
| `equity_<id>.png` | Equity curve with regime color bands (BULL=green, BEAR=red, MIXED=amber per UI_DESIGN §1 tokens) | Line chart, dark bg |
| `drawdown_<id>.png` | Drawdown underwater (% below peak, negative) | Area chart, red fill |
| `monthly_<id>.png` | Monthly returns heatmap (rows=years, cols=months) | HTML table with intensity colors (also as PNG for archive) |
| `regime_coverage_<id>.png` | Bar chart of days in BULL / BEAR / MIXED | Bar chart |
| `pf_by_regime_<id>.png` | Bar chart of PF by entry regime | Bar chart |

All PNGs use the design tokens from UI_DESIGN §1 (dark theme, gold accent). File paths returned as `list[Path]`.

### 5.5 `to_json_payload()`

Serializes result to dashboard-friendly JSON:
```json
{
  "run_id": "...",
  "config": { ... },
  "metrics": { ... },
  "equity_curve": [["2026-08-01T00:00:00+00:00", 100523.45], ...],
  "drawdown_curve": [["...", -0.023], ...],
  "trades": [ { ... full trade dict ... } ],
  "signals": [ { ... } ],
  "monthly_returns": [["2025-01", 0.034], ...],
  "regime_coverage": {"BULL": 2840, "BEAR": 1100, "MIXED": 880},
  "by_regime_metrics": { ... }
}
```

Stored as `metrics_json` on the `backtest_runs` row. If the payload exceeds 1 MB (rare; only for full 16y + 1000+ trades), split into the row's `metrics_json` (metrics only) and a sidecar file at `reports/backtest_<id>/result.json` (full payload).

---

## 6. Data layer (`data/backfill.py`)

```python
def backfill(start_date: date, end_date: date, db_path: str) -> None:
    """Idempotent. Resumable. Called manually OR auto-triggered by run_backtest()
    if candles are missing for the requested range.

    1. XAU/USD 4H candles from OANDA v20:
       - Paginate backwards from end_date in 5,000-candle chunks
         (OANDA returns max 5,000 per request; ~24,000 candles total → 5 requests)
       - All requests use alignmentTimezone=UTC&dailyAlignment=0&smooth=false
       - For each chunk: validate OHLC consistency, sanity range (1000-10000),
         continuity vs existing rows
       - On gap: fetch missing range from yfinance GC=F (4H), merge, re-check
       - Halt if 3 consecutive gaps (CRITICAL log)

    2. DXY / VIX from yfinance: 16y of daily, ticker.history(period="16y")
       - If symbol's history starts later, fall back to period="max"

    3. TIPS from FRED: 16y of DFII10 daily, via fred_client

    4. Events: full FOMC schedule + pattern-based NFP/CPI/PCE for 2010-2026
       - Pattern-based per DATA_PIPELINE.md §5 (NFP = 1st Friday, etc.)
       - Stored in events.json if not already there

    5. Resume support: SELECT MAX(timestamp) FROM candles ... on restart
       - Skip already-stored ranges

    Logs progress to audit_log. Estimated runtime ~30s on a fast connection.
    Raises BackfillError on irrecoverable gap; run_backtest catches and
    surfaces as backtest_runs.error_message."""
```

Auto-triggered by `run_backtest()` when `load_candles()` returns empty for the requested range. Also exposed as `python -m mrg.data.backfill` for manual one-shot. Logs `audit_log` rows with component=INGEST, level=INFO per chunk.

---

## 7. CLI (`cli/run_backtest.py`)

```python
# Usage:
#   python -m mrg.cli.run_backtest --config backtest_full.yaml
#   python -m mrg.cli.run_backtest --config backtest_small.yaml --json
#   python -m mrg.cli.run_backtest --config backtest_full.yaml --rolling

import argparse, json, sys
from pathlib import Path

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--json", action="store_true", help="Emit JSON summary to stdout")
    parser.add_argument("--rolling", action="store_true", help="Run rolling out-of-sample windows")
    parser.add_argument("--db-path", type=Path, default=None)
    args = parser.parse_args()

    config = BacktestConfig.from_yaml(args.config.read_text())
    db_path = args.db_path or default_db_path()

    # Single CLI call → one mode. User runs twice (once per mode) for both reports.
    if args.rolling:
        results = run_rolling_oos(config, db_path)
    else:
        results = run_segmented(config, db_path)

    for name, result in results.items() if isinstance(results, dict) else [(None, r) for r in results]:
        persist_run(result, db_path)
        render_charts(result, Path(f"reports/backtest_{result.run_id}"))

    if args.json:
        print(json.dumps({k: to_json_payload(r)["metrics"] for k, r in results.items()}, indent=2))
    else:
        print(format_summary(results))

if __name__ == "__main__":
    main()
```

`BacktestConfig.from_yaml()` parses the YAML schema from BACKTEST.md §9 (start_date, end_date, initial_capital, slippage_dollars, walk_forward block, segments block, output block) plus a `mode:` field (decision #1) and optional `initial_capital_small` field.

---

## 8. API (`api/backtest.py`)

```python
router = APIRouter(prefix="/api/backtest", tags=["backtest"])

@router.get("/runs", response_model=list[BacktestRunSummary])
async def list_runs(
    mode: Literal["full", "small_account"] | None = None,
    segment: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
) -> list[BacktestRunSummary]:
    """Lists past runs, newest first. Optional filters: mode, segment name."""

@router.post("/runs", status_code=202, response_model=BacktestRunCreated)
async def create_run(
    request: BacktestRunRequest,
    db: Session = Depends(get_db),
) -> BacktestRunCreated:
    """Creates the backtest_runs row in 'RUNNING' status, spawns the task,
    returns {id, status: 'RUNNING'}. Client polls GET /runs/{id} for completion."""

@router.get("/runs/{run_id}", response_model=BacktestRunDetail)
async def get_run(run_id: str, db: Session = Depends(get_db)) -> BacktestRunDetail:
    """Returns full detail: config, metrics, equity_curve JSON, drawdown_curve,
    trades, signals, regime_coverage, by_regime_metrics, monthly_returns.
    On status='RUNNING' returns config + partial progress."""

@router.get("/runs/{run_id}/files/{filename}")
async def get_chart_file(run_id: str, filename: str) -> FileResponse:
    """Static file serve from reports/backtest_<run_id>/.png.
    Path-traversal protected (filename validated against ^[a-z0-9_]+\\.[a-z]+$)."""
```

`create_run` uses `asyncio.create_task` per decision #4:
```python
async def create_run(request, db):
    run_id = str(uuid.uuid4())
    config = BacktestConfig.from_form(request)
    # Insert parent row + 3 child rows (one per segment) with status='RUNNING'
    parent_id = run_id
    db.add(BacktestRun(id=parent_id, status="RUNNING",
                       config_json=json.dumps(asdict(config)),
                       started_at=now_iso()))
    db.commit()
    # Spawn the task — runs concurrently with other API requests
    asyncio.create_task(_execute_run(parent_id, config, db_path))
    return BacktestRunCreated(id=parent_id, status="RUNNING")

async def _execute_run(parent_id, config, db_path):
    try:
        segment_results = run_segmented(config, db_path)
        for seg_name, seg_result in segment_results.items():
            seg_id = f"{parent_id}_{seg_name}"
            seg_result.run_id = seg_id  # override so chart paths are unique per segment
            persist_run(seg_id, seg_result, db_path)
            render_charts(seg_result, Path(f"reports/backtest_{seg_id}"))
        # If rolling also requested
        if config.rolling_oos_enabled:
            rolling_results = run_rolling_oos(config, db_path)
            for i, r in enumerate(rolling_results):
                r.run_id = f"{parent_id}_rolling_{i:03d}"
                persist_run(r.run_id, r, db_path)
        # Mark parent COMPLETED
        update_run_status(parent_id, "COMPLETED", completed_at=now_iso())
    except Exception as e:
        log.exception("backtest_failed")
        update_run_status(parent_id, "FAILED", error_message=str(e))
```

DB writes happen via a separate sync session in `_execute_run` (FastAPI's `get_db` is async; backtest is sync work that opens its own session). The FastAPI process is single-threaded for the DB, so no concurrency conflict.

### 8.1 Persistence (`persist_run`)

```python
def persist_run(run_id: str, result: BacktestResult, db_path: str) -> None:
    """Inserts/updates DB rows for a backtest run.

    1. UPSERT backtest_runs row:
       - id, started_at, completed_at, status='COMPLETED',
         config_json=json(asdict(config)), metrics_json=json(metrics),
         error_message=NULL

    2. INSERT positions rows: one per entry-to-exit cycle.
       position_id = uuid.uuid5(NAMESPACE_URL, f"{run_id}:pos:{n}")  # deterministic
       All position fields + regime_at_entry + regime_at_exit + run_id

    3. INSERT trades rows: one per close (trim 1, trim 2, trailing exit, stop, etc.)
       trade_id = uuid.uuid5(NAMESPACE_URL, f"{run_id}:trade:{pos_n}:{seq}")
       All trade fields + position_id + run_id + r_multiple

    Idempotent: existing run_id is overwritten (UPSERT). Used by both CLI and API.
    """
```

The deterministic UUIDv5 trade IDs are scoped to the run; rerunning the same backtest produces identical trade IDs. `run_id` is UUIDv4 (identifier only; metrics reproducibility is checked on in-memory result, not persisted rows).

---

## 9. Schema migration

Alembic migration `add_run_id_to_trades_positions.py`:

```python
def upgrade():
    with op.batch_alter_table("positions") as batch:
        batch.add_column(Column("run_id", Text, nullable=True))
        batch.create_index("idx_positions_run_id", ["run_id"])
    with op.batch_alter_table("trades") as batch:
        batch.add_column(Column("run_id", Text, nullable=True))
        batch.create_index("idx_trades_run_id", ["run_id"])

def downgrade():
    with op.batch_alter_table("trades") as batch:
        batch.drop_index("idx_trades_run_id")
        batch.drop_column("run_id")
    with op.batch_alter_table("positions") as batch:
        batch.drop_index("idx_positions_run_id")
        batch.drop_column("run_id")
```

Live/paper trades have `run_id = NULL`. Backtest persistence sets `run_id` to the parent `backtest_runs.id`. Existing rows (if any in Phase 0 — currently empty) default to NULL via the migration.

`models.py` updated to add the column to `Position` and `Trade`. The SQLAlchemy `__table_args__` updated with the new indexes.

---

## 10. Frontend

### 10.1 `/equity` page (`frontend/src/app/equity/page.tsx`)

Per UI_DESIGN §4.2:

- **Mode selector** at top: Live / Backtest / Compare (radio)
- When "Backtest" selected: dropdown to pick a `backtest_runs.id`; fetches `GET /api/backtest/runs/{id}`
- Sections:
  1. **Equity curve** (Recharts LineChart with regime color bands)
  2. **Drawdown underwater** (Recharts AreaChart, % below peak)
  3. **Monthly returns heatmap** (HTML table with intensity colors per UI_DESIGN §6.4)
  4. **Stats table** — all metrics from BACKTEST.md §7 (PF, win rate, max DD, Sharpe, expectancy, time-in-market, etc.)
- Loading skeleton on every section
- "Stale data" yellow banner if last fetch > 5 min
- Compare mode: multi-select 2-3 runs, overlay equity curves via `GET /api/equity/compare?run_ids=...` (UI_DESIGN §4.2 — same as live-vs-backtest overlay)

### 10.2 `/backtest` page (`frontend/src/app/backtest/page.tsx`)

Per UI_DESIGN §4.3:

- **Run list table**: date range, mode badge (Full / Small account), segment badge (Full / Pre-2022 / Post-2022 / Rolling-i), status, key metrics (PF, win rate, max DD, Sharpe, #trades)
- **"New run" button** → modal with form-based input (per UI_DESIGN §4.3, no YAML editor in v1):
  - Mode radio (Full / Small account)
  - Start date, end date (date pickers; default 2010-01-01 → 2026-07-31)
  - Initial capital (default 100000 or 1000 based on mode)
  - Slippage (default $0.50), commission (default $0)
  - Walk-forward block: train/test/roll months (defaults 6/1/1)
  - Segments: checkboxes for full / pre-2022 / post-2022
  - "Run" button → POST `/api/backtest/runs` with form-generated config
- **Selected run detail panel** (when row clicked):
  - Same as `/equity` (equity curve, drawdown, monthly heatmap, stats)
  - **Plus**: regime coverage chart (bar chart of days in each state) + PF-by-regime bar chart
- **Compare mode**: multi-select 2-3 runs, overlay equity curves
- Uses TanStack Query for data fetching; loading skeletons; empty state messages

### 10.3 Charts

- **Equity curve, drawdown, regime coverage, PF by regime**: Recharts
- **Monthly returns heatmap**: HTML table with calculated `background-color` (per UI_DESIGN §6.4)
- **TradingView Lightweight Charts**: not used on Phase 1 pages; reserved for `/trades` (Phase 2+)

---

## 11. Testing strategy

Per ARCHITECTURE §14.

| Layer | Tests | Notes |
|---|---|---|
| **Indicators** | `test_atr_wilder_smoothing`, `test_donchian_50`, `test_sma_50` | Hand-crafted candle sequences; known-input → known-output |
| **Strategy engine** | `test_evaluate_signal_donchian_breakout`, `test_no_entry_in_bear`, `test_no_entry_in_event_window`, `test_no_entry_when_position_open`, `test_update_position_trim_1`, `test_update_position_trim_2`, `test_update_position_stop_close_trigger`, `test_update_position_time_stop`, `test_mixed_regime_halves_risk_pct`, `test_small_account_mode_tp_at_1x_atr`, `test_small_account_mode_no_trim_states` | Each transition / branch covered; fixtures per STRATEGY.md §6 |
| **Backtest reproducibility** | `test_same_data_same_metrics` — runs the same backtest twice with identical config + DB; asserts `result.metrics` dicts are byte-equal | The determinism gate; runs in <2s on a 1-year fixture |
| **Backtest fill model** | `test_entry_fill_at_next_candle_open`, `test_slippage_unfavorable_for_long`, `test_stop_uses_close_trigger_not_intra_candle` | Unit tests against `_process_pending_fills` and `_update_open_position` |
| **Backtest driver** | `test_driver_end_to_end_1_year` — fixture of 1y 4H candles + indicators; asserts non-zero trade count and reasonable metrics | Integration; uses an in-memory SQLite |
| **Window-boundary behavior** | `test_window_boundary_force_closes_position`, `test_window_boundary_resets_circuit_breakers`, `test_regime_carries_forward_across_window` | Per BACKTEST.md §2 |
| **Reports** | `test_compute_metrics_pf`, `test_compute_metrics_win_rate`, `test_compute_metrics_sharpe`, `test_monthly_returns_resampling`, `test_by_regime_breakdown`, `test_render_charts_creates_pngs` | Hand-computed expected values |
| **Backfill** | `test_backfill_idempotent_no_duplicates`, `test_backfill_resumes_from_max_timestamp`, `test_backfill_gap_falls_back_to_yfinance` (respx mocks) | Edge cases |
| **API** | `test_list_runs`, `test_create_run_returns_202`, `test_get_run_includes_metrics`, `test_get_run_file_serves_png`, `test_get_run_file_path_traversal_blocked`, `test_auth_required` | httpx.AsyncClient + httpx.BasicAuth |
| **Time zone** | `test_candle_to_uae_date_boundary_at_0000_uae`, `test_daily_eval_at_01_15_uae`, `test_dst_safety_no_alignment_drift` | UTC ↔ UAE conversion correctness |

Target: 80%+ coverage on `strategy/`, `data/backfill.py`, `strategy/backtest.py`, `strategy/reports.py`. Lower on `api/` and `cli/` (plumbing).

---

## 12. End-to-end verification (the Phase 1 gate)

After implementation:

1. `docker-compose up --build` (or `uvicorn` + `npm run dev` locally)
2. Trigger one full-spec backtest via `POST /api/backtest/runs` (form-generated; defaults)
3. Wait ~10 min (first run includes auto-backfill; subsequent runs ~5 min)
4. Poll `GET /api/backtest/runs/{id}` until status=COMPLETED
5. Inspect the 3 segment reports on `/backtest`
6. Compare against STRATEGY.md §12 hard floors:
   - PF > 1.3 ✓ or ✗
   - Max DD < 12% ✓ or ✗
   - Win rate > 40% ✓ or ✗
   - Expectancy > 0.1R ✓ or ✗
   - Sharpe > 0.5 ✓ or ✗
   - ≥ 100 trades (full period) ✓ or ✗
7. **If any fail**: per PRD §5, iterate the spec — do not skip the gate. Common fixes documented in BACKTEST.md §15.6 and PAPER_TRADING.md §8.
8. **If pass**: Phase 1 complete; Phase 2 (paper trading) can begin.

---

## 13. Risks & mitigations (Phase 1 specific)

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Backfill takes >10 min (slow OANDA) | Low | Medium | First run warning in dashboard; UI shows "Backfilling…" status |
| Strategy fails backtest gate | Medium | High (project pause) | Per BACKTEST.md §15.6 and STRATEGY.md §12, iterate spec, don't skip |
| Determinism test fails (intermittent metrics) | Low | High | Fix the engine (no randomness); if engine is correct but DB writes are non-deterministic, gate the test on `result.metrics` (pre-persistence) |
| OANDA rate limit during backfill | Low | Medium | Per DATA_PIPELINE §8: 3 retries with exponential backoff; circuit breaker after 3 consecutive failures |
| `matplotlib` install fails in Docker | Low | Low | Pin `matplotlib>=3.8` in `requirements.txt`; verify in CI |
| Path traversal in `/api/backtest/runs/{id}/files/{name}` | Low | Medium | Filename validated against `^[a-z0-9_]+\.[a-z]+$` regex; reject otherwise |
| Long-running backtest blocks event loop | Medium | Medium | `asyncio.create_task` runs concurrently with FastAPI's other handlers; CPU work is bounded by ~5 min |

---

## 14. Out of scope (explicit deferrals)

- **Monte Carlo trade shuffling** (BACKTEST.md §14 Q1) — deferred to v1.2
- **Parameter optimization mode** (BACKTEST.md §14 Q2) — deferred to v1.2
- **Buy-and-hold benchmark comparison** (BACKTEST.md §14 Q3) — deferred to v1.2
- **Event-window analysis** (BACKTEST.md §14 Q4) — deferred to v1.2
- **Slippage sensitivity sweep** (BACKTEST.md §14 Q5) — deferred to v1.2
- **Streaming pricing** (Phase 3+ concern)
- **Reconciliation, kill switch, broker adapter** (Phase 3)
- **Telegram alerts** (Phase 4)
- **Daily SQLite backup** (Phase 4)
- **Paper trading runner, live polling, scheduler signals** (Phase 2)

---

## 15. References

- [`docs/STRATEGY.md`](../../STRATEGY.md) v1.4 §6 (execution semantics), §7 (position sizing), §8 (trim structure), §10 (event-day handling), §12 (backtest plan + hard floors), §18 (resolved open questions)
- [`docs/PRD.md`](../../PRD.md) v0.5 §5 (Phase 1 deliverables + gate), §8.2 (tech stack), §14 (resolved decisions)
- [`docs/ARCHITECTURE.md`](../../ARCHITECTURE.md) v0.4 §1 (module structure), §2 (key types), §3 (canonical DDL), §4 (strategy engine API), §6 (FastAPI endpoints), §11 (state machines), §14 (testing strategy), §18 (resolved open questions)
- [`docs/DATA_PIPELINE.md`](../../DATA_PIPELINE.md) v0.3 §9 (backfill), §8 (error handling), §5 (event fallback chain)
- [`docs/BACKTEST.md`](../../BACKTEST.md) v0.4 (full spec; this design implements it)
- [`docs/UI_DESIGN.md`](../../UI_DESIGN.md) v0.3 §4.2 (Equity page), §4.3 (Backtest page), §6 (chart specs)

---

**End of Phase 1 Backtest Design.** Spec self-review complete (5 issues fixed inline: extended `compute_position_size` with `risk_pct` param; added `rolling_oos_enabled` to `BacktestConfig`; added engine-level `Trade` dataclass; clarified `indicators_for_candle` resolution; folded `_unrealized_pnl` into inline expression). Ready for user review.
