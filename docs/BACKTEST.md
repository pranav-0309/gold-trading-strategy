# BACKTEST — Gold Trading Platform (`MRG`)

**Document type:** Backtest Engine Specification
**Status:** Pre-implementation
**Version:** 0.4
**Related:** [`STRATEGY.md`](./STRATEGY.md) (v1.3) §12, [`PRD.md`](./PRD.md) (v0.4) §12, [`ARCHITECTURE.md`](./ARCHITECTURE.md) (v0.3) §4, [`DATA_PIPELINE.md`](./DATA_PIPELINE.md) (v0.2) §9

This document is the deep-dive on the backtest engine. It specifies the methodology, code architecture, simulation logic, metrics, reports, and validation. The strategy spec already defines the rules; this doc defines how we test them against historical data.

---

## 1. Overview

**Purpose:** validate the v1.3 strategy against historical data before going live with real money.

**Philosophy:**
- Same code path as live (per `ARCHITECTURE.md` §4). The strategy engine is pure functions; the backtest driver is the event loop.
- Walk-forward out-of-sample testing across many periods, not a single train/test split. (Terminology: the v1 method is **rolling out-of-sample** — fixed parameters, rolling windows — not classical walk-forward. See §2 for the precise term.)
- Regime-segmented analysis: full period, pre-2022 (pre-central-bank-bid), 2022+ (post-shift).
- Honest about limitations: no look-ahead, no overfitting, conservative fill assumptions.

**Critical invariant:** the backtest uses the **same** `strategy/engine.py` module as live. There is no separate "backtest version" of the strategy. If the engine changes, both backtest and live change. This prevents spec drift.

---

## 2. Methodology

### Rolling out-of-sample, not single split

We use a rolling out-of-sample approach:

| Parameter | Value | Rationale |
|---|---|---|
| Train window | 6 months | Enough for indicator lookback (50-period Donchian = ~8 days; DXY 50-day SMA = 50 days; 6 months gives margin) |
| Test window | 1 month | One calendar month of out-of-sample evaluation |
| Roll period | 1 month | Slide the train+test window forward by 1 month each step |
| Total span | 2010-01 to 2026-07 | ~200 test windows |

**Important clarification:** the v1.3 strategy has **fixed parameters** (Donchian 50, ATR mult 1.5, etc.). We are not optimizing parameters on the train period. The "train" period exists as a lookback buffer for indicators, and the "test" period is the actual evaluation.

This is sometimes called **expanding-window out-of-sample testing**. It's a stricter test than a single train/test split because:
- The strategy is evaluated in ~200 different 1-month windows
- Each window is in a different market regime
- The aggregate result reflects real-world performance variability

**Window boundary behavior:** at each 1-month window boundary, the following state carries over (or resets) deterministically:
- **Capital** carries forward (no reset; equity at end of window N = start of window N+1)
- **Position state** is closed at window boundary (any open position is force-closed at the last 4H candle's close, P&L realized)
- **Regime state** carries forward (regime evaluation at the start of window N+1 uses the last state from window N)
- **Circuit breakers** reset at window boundary (daily/weekly/monthly counters reset; trailing-30-day-DD uses real calendar days, not window days)

### Regime-segmented reports

In addition to the aggregate rolling out-of-sample backtest, we run three separate full-period backtests:

| Segment | Span | Why |
|---|---|---|
| **Full** | 2010-01 to 2026-07 | Headline number |
| **Pre-CB-bid** | 2010-01 to 2021-12 | Old correlation regime: gold tracked real yields cleanly |
| **Post-CB-bid** | 2022-01 to 2026-07 | New regime: central bank buying partially decoupled gold from real yields |

If the strategy works in the pre-2022 period but not the post, we have a structural problem (e.g., the strategy is fit to the old correlation regime). If it works in both, the strategy is more likely to be robust.

---

## 3. Data Inputs

| Input | Source | Range | Notes |
|---|---|---|---|
| XAU/USD 4H candles | OANDA v20 (backfill via `data/backfill.py`) | 2010-01-01 to 2026-07-31 | ~24,000 candles; 5 paginated OANDA requests |
| DXY daily | yfinance `DX-Y.NYB` | Same | ~4,000 days |
| 10Y TIPS real yield | FRED `DFII10` | Same | ~4,000 days, 1-day publication lag baked in |
| VIX daily | yfinance `^VIX` | Same | ~4,000 days |
| Event calendar | FMP / local JSON / pattern | Same | For events 2010-2026, mostly pattern-based (FMP only has recent) |

**Event calendar for backtest:** FMP's free tier typically only goes back a few years. For backtest, we use the **pattern-based** event generator (NFP = 1st Friday, CPI ≈ 10th-13th, etc.) for the entire 2010-2026 period, supplemented by a curated FOMC schedule.

Initial capital: **$100,000** (configurable, but $100K matches our paper account size).

---

## 4. Code Architecture

```
strategy/
├── engine.py            # Pure functions (shared with live)
├── indicators.py        # ATR, Donchian, SMA (shared)
├── regime.py            # Regime state machine (shared)
├── backtest.py          # Backtest driver (this doc's focus)
└── reports.py           # Report generation

data/
├── backfill.py          # One-time historical data fetcher
└── oanda_client.py      # OANDA client (shared)

cli/
└── run_backtest.py      # CLI entry: `python -m mrg.cli.run_backtest --config <yaml>`
```

### `backtest.py` interface

```python
@dataclass
class BacktestConfig:
    start_date: date
    end_date: date
    initial_capital: float = 100_000
    risk_pct: float = 0.01
    max_units_cap: int = 500
    slippage_dollars: float = 0.50      # per unit, per fill
    commission_dollars: float = 0.0     # OANDA standard: spread only
    walk_forward_train_months: int = 6
    walk_forward_test_months: int = 1
    walk_forward_roll_months: int = 1
    segments: list[tuple[date, date]] | None = None  # for segmented reports

@dataclass
class BacktestResult:
    config: BacktestConfig
    metrics: dict[str, float]            # PF, win rate, Sharpe, etc.
    equity_curve: list[tuple[datetime, float]]
    drawdown_curve: list[tuple[datetime, float]]
    trades: list[Trade]
    signals: list[Signal]
    regime_coverage: dict[str, int]      # count of days in each regime
    by_regime_metrics: dict[str, dict]   # PF by regime state
    monthly_returns: list[tuple[str, float]]  # (YYYY-MM, return_pct)

def run_backtest(config: BacktestConfig, db_path: str) -> BacktestResult:
    """Run a single backtest (one segment or aggregate)."""

def run_walk_forward(config: BacktestConfig, db_path: str) -> list[BacktestResult]:
    """Run walk-forward: list of backtest results, one per test window."""

def run_segmented(config: BacktestConfig, db_path: str) -> dict[str, BacktestResult]:
    """Run segmented reports (full / pre-2022 / post-2022)."""
```

---

## 5. The Backtest Loop

For each 4H candle in the test window:

```
1. Append candle to rolling history (keep last 200 4H candles for indicator calc)
2. If today is a new day, evaluate regime:
   a. Compute TIPS 20d change, DXY vs 50d SMA, VIX state
   b. Apply hysteresis (2-day persistence)
   c. Update regime state
3. If within 24h of an event, set `in_event_window = True`
4. Strategy: call `evaluate_signal(candle, history, position, regime, events)`
5. If signal:
   a. If ENTRY: compute size, simulate fill at next candle open + slippage
   b. If TRIM/STOP/TIME_EXIT: simulate fill at next candle open + slippage
   c. Update position state
   d. Record trade
   e. Record signal
6. Compute current equity: cash + (unrealized P&L of open positions)
7. Append to equity curve
8. Check circuit breakers; if hit, log but continue (don't pause mid-backtest)
```

**Fill model:**
- Signal fires at candle close
- Fill at the **next candle's open** (1-candle delay)
- Slippage: `slippage_dollars` per unit, applied unfavorably
- Commission: per the configured value (default $0 for OANDA standard)
- **Stop execution:** uses close-based trigger and fills at next candle open with adverse slippage (per `STRATEGY.md` §6 execution semantics — the candle's intra-candle low/high is ignored; only the close matters for stop evaluation, then fill at next candle open)

**Why fill at next candle open, not current close:** realistic execution. You can't fill at the exact moment a signal fires; there's always latency. The 1-candle delay is conservative and prevents look-ahead bias.

---

## 6. Position State Machine

Same as live (per `ARCHITECTURE.md` §11). Implemented as a stateful object that transitions on each candle:

```python
class PositionState(Enum):
    FLAT = "FLAT"
    LONG_TRIM_0 = "LONG_TRIM_0"   # full position, initial stop
    LONG_TRIM_1 = "LONG_TRIM_1"   # ⅔ position, stop at breakeven
    LONG_TRIM_2 = "LONG_TRIM_2"   # ⅓ position, stop at entry + 1× ATR
    LONG_TRAILING = "LONG_TRAILING"  # ⅓ position, 2× ATR trail

def transition(state: PositionState, candle: Candle, position: Position, signal: Signal | None) -> tuple[PositionState, Trade | None]:
    """Returns (new_state, completed_trade_if_any)."""
```

The state machine is **deterministic**: given the same candle sequence and signals, it produces the same trades. This is essential for reproducibility.

---

## 7. Metrics

All metrics computed from the trade list and equity curve.

### Core metrics

| Metric | Formula | Target | Hard floor |
|---|---|---|---|
| **Profit factor** | gross profit / gross loss | >1.5 | >1.3 |
| **Win rate** | wins / total trades | >45% | >40% |
| **Max drawdown** | max peak-to-trough % decline of equity | <8% | <12% |
| **Expectancy per trade** | avg pnl in R-multiples | >0.3R | >0.1R |
| **Sharpe ratio (annualized)** | mean(daily_returns) / std(daily_returns) × √252 | >1.0 | >0.5 |
| **Number of trades** | count | >200 (full) | >100 |
| **Avg win / avg loss** | mean(win_pnl) / mean(loss_pnl) | >1.5 | >1.0 |
| **Time in market** | total candles in position / total candles | 30-60% | 20-80% |
| **Avg holding period** | mean(trade_duration) in 4H candles | 10-40 | 5-80 |

### Regime coverage

| Metric | Description |
|---|---|
| Days in `BULL` | Count of daily evaluations where regime = BULL |
| Days in `BEAR` | Same for BEAR |
| Days in `MIXED` | Same for MIXED |
| Trades by entry regime | Count of entries that occurred in each regime |
| PF by entry regime | Profit factor of trades entered in each regime |

A strategy that only works in one regime is fragile; a strategy that works across regimes is robust.

### Equity-curve derived

| Metric | Description |
|---|---|
| Max consecutive wins | Longest streak of winning trades |
| Max consecutive losses | Longest streak of losing trades |
| Recovery time from max DD | Days from max DD point to recovery |
| % of months positive | Fraction of months with positive return |
| Best/worst month | Largest gain / largest loss in any month |

---

## 8. Reports

After each backtest run, generate:

### 8.1 Equity curve chart
- X-axis: time
- Y-axis: account equity ($)
- Overlay: regime color bands (green=BULL, red=BEAR, amber=MIXED)
- Saved as `equity_<run_id>.png` and as JSON timeseries for the dashboard

### 8.2 Drawdown underwater chart
- X-axis: time
- Y-axis: % below peak equity
- Shaded area below zero
- Saved as `drawdown_<run_id>.png`

### 8.3 Monthly returns heatmap
- Rows: years
- Columns: months
- Cell color: green for positive, red for negative, intensity = magnitude
- Saved as `monthly_<run_id>.png`

### 8.4 Trade log
- CSV with one row per trade: `entry_time, exit_time, side, units, entry_price, exit_price, pnl, r_multiple, regime_at_entry, regime_at_exit, exit_reason`
- Also stored in `trades` table in the DB

### 8.5 Signal log
- All signals (fired and not-fired) with full context
- CSV: `timestamp, type, side, fired, reason, regime, context_json`

### 8.6 Metric summary table
- All metrics in one table (markdown + JSON)
- Per-segment breakdown

### 8.7 Regime coverage
- Pie chart or bar chart of time spent in each regime
- PF by regime bar chart

### 8.8 Stored in DB
- `backtest_runs` table row with `config_json` and `metrics_json`
- Linked trades and signals stored separately
- All reports are addressable by `run_id`

---

## 9. Configuration

Backtests are configured via YAML:

```yaml
# backtest_config.yaml
name: "v1.2 full rolling out-of-sample"
start_date: "2010-01-01"
end_date: "2026-07-31"
initial_capital: 100000
risk_pct: 0.01
max_units_cap: 500
slippage_dollars: 0.50
commission_dollars: 0.0

walk_forward:
  train_months: 6
  test_months: 1
  roll_months: 1

segments:
  - name: "full"
    start: "2010-01-01"
    end: "2026-07-31"
  - name: "pre_2022"
    start: "2010-01-01"
    end: "2021-12-31"
  - name: "post_2022"
    start: "2022-01-01"
    end: "2026-07-31"

output:
  reports_dir: "./reports/backtest_<run_id>"
  save_charts: true
  save_trades_csv: true
```

CLI:
```bash
python -m mrg.cli.run_backtest --config backtest_config.yaml
```

Output goes to a new `backtest_runs` row + files in `reports/`.

---

## 10. Validation and Sanity Checks

Before accepting a backtest result, the system runs these checks:

| Check | Rule | On failure |
|---|---|---|
| Determinism | Run twice with same seed; metrics must be identical | Fail the run |
| Sanity: PF | 0 < PF < 10 | Fail (PF > 10 = likely bug) |
| Sanity: win rate | 0% < win rate < 100% | Fail |
| Sanity: max DD | 0% < max DD < 100% | Fail |
| Sanity: trade count | > 10 (for any non-trivial test) | Warn |
| Outlier check | No single trade accounts for >50% of gross profit | Warn |
| Equity curve continuity | No NaN, no gaps in the equity series | Fail |

These catch bugs in the backtest engine itself, not just bad strategy performance.

---

## 11. Performance

Estimated runtime on a modern CPU (single core):

| Task | Duration |
|---|---|
| Initial backfill (16 years of data) | ~30 seconds |
| Single full backtest (24K candles) | < 30 seconds |
| Rolling out-of-sample (~200 windows × ~30s / 7 = test-only) | ~5 minutes |
| Segmented (3 segments) | ~1 minute |
| Total: full backtest with all reports | ~5-10 minutes |

The bottleneck is the strategy logic per candle, not data I/O. Optimizations if needed (probably not for v1):
- NumPy vectorization for indicator calcs
- Parallel test windows
- Cache indicator values between windows

---

## 12. Testing the Backtest

| What | How |
|---|---|
| Determinism | Run same config twice → metrics identical to the bit |
| Indicator accuracy | Compare against hand-calculated values for known historical periods |
| Position state machine | Unit tests for each transition |
| Fill model | Unit test: signal at candle N → fill at candle N+1's open |
| Slippage application | Unit test: slippage applied in unfavorable direction |
| Metrics | Reference examples with hand-computed expected values |
| Edge cases | Test first day of backtest, last day, single trade, no trades, all wins, all losses |
| Integration | One end-to-end backtest on a 1-year sample, manually inspect trade log |

---

## 13. Limitations (be honest about them)

| Limitation | Impact | Mitigation |
|---|---|---|
| Fill at next candle open | Slightly worse than intra-candle fill | Already conservative |
| No spread model | Doesn't widen during events | Add spread model in v1.2 |
| No slippage on stops | Stop-loss hunts not modeled | Add in v1.2 if needed |
| 1-day TIPS lag in backtest | Same as live, but backtest could use real-time | Document only; doesn't change results materially |
| 4H granularity | Misses intra-4H moves | Strategy is 4H-based, so this is fine |
| Pattern-based events for backtest | Some events may be off by 1 day | Validate against known FOMC dates |
| Pattern-based events for FOMC | 8 dates/year for 16 years = 128 FOMC events | Cross-check against Fed's published schedule |
| No regime-change simulation | Assumes regime known at each evaluation | Same as live; strategy uses info available at decision time |
| No Monte Carlo on trade order | Trade sequence may not reflect true variance | Add in v1.2 |

These limitations bias the backtest **slightly positively** (no spread widening, no slippage on stops) — meaning real performance is likely *worse* than backtest. Plan accordingly.

---

## 14. Open Questions

1. **Monte Carlo simulation** — should we shuffle trade order and re-compute metrics to estimate variance? Useful for confidence intervals. Defer to v1.2.
2. **Parameter optimization mode** — should we add a "find best parameters on train" mode for v1.2? Risks overfitting; would need strict out-of-sample holdout.
3. **Benchmark comparison** — should we always include a buy-and-hold gold benchmark in the report? Helpful for context. Add by default in v1.2.
4. **Event-window analysis** — separate report for trades entered within 24h of events vs outside? Useful for debugging the event-block rules. Add in v1.2.
5. **Slippage assumption sensitivity** — run the same backtest with 0, $0.50, $1.00, $2.00 slippage to see how robust the result is. Add as standard output in v1.2.

---

## 15. Small Account Mode Backtest (Addendum)

### 15.1 Why this exists

The strategy's full spec (1.5× ATR stop, 1×/2× ATR trim structure, 2× ATR chandelier) requires ~$4K minimum account to honor the 1% risk target with OANDA's 1-unit minimum. For users deploying live at $200, the **Small Account Mode** in `STRATEGY.md` §7 is required: 0.1× ATR stop, single +1× ATR take-profit, no trims.

This is a **different strategy**, not a parameter tweak. The win rate, average win/loss ratio, and edge are different. The backtest in this document (above) is for the full spec; this addendum is the additional test required for small-account mode.

**Going live at $200 without running this backtest is gambling.** The backtest is the only way to know whether the strategy has an edge at 0.1× ATR before risking real money.

### 15.2 Configuration

Add to `BacktestConfig` (see §4) or via a separate config file:

```yaml
# small_account_config.yaml
name: "v1.3 small account mode"
start_date: "2010-01-01"
end_date: "2026-07-31"
initial_capital: 1000          # use $1K for sizing; actual user equity is $200 but $1K lets the engine test if 1% target is achievable
mode: small_account            # NEW: triggers the small-account code path

# Small-account overrides
stop_atr_mult: 0.1             # vs. 1.5 in full spec
take_profit_atr_mult: 1.0      # close 100% at +1× ATR profit
trim_structure: false          # disables 1×/2× ATR trim transitions
trailing_stop: false           # no chandelier; replaced by the +1× ATR take-profit
per_trade_risk_cap_pct: 0.02   # 2% hard cap (vs. 1.5% in full spec)
max_units_cap: 50              # vs. 500 in full spec

# Same as full spec
risk_pct: 0.01                 # 1% target (when achievable)
slippage_dollars: 0.5
commission_dollars: 0.0
walk_forward:
  train_months: 6
  test_months: 1
  roll_months: 1
```

### 15.3 Implementation

The strategy engine exposes two modes via a `mode` parameter:

```python
def compute_position_size(
    account_equity: float,
    atr: float,
    regime: RegimeEvaluation,
    mode: Literal["full", "small_account"] = "full",
    risk_pct: float = 0.01,
    max_units_cap: int = 500,
) -> int:
    # mode-specific parameters
    if mode == "small_account":
        stop_distance = atr * 0.1
        risk_cap = 0.02
        cap = 50
    else:
        stop_distance = atr * 1.5
        risk_cap = 0.015
        cap = 500

    risk_dollars = account_equity * risk_pct
    units = risk_dollars / stop_distance
    units = max(units, 1)            # OANDA minimum
    units = min(units, cap)
    # Per-trade risk cap: actual risk = units × stop_distance; reject if > risk_cap × equity
    actual_risk = units * stop_distance
    if actual_risk > risk_cap * account_equity:
        units = max(1, int((risk_cap * account_equity) / stop_distance))
    return units


def update_position(
    position: Position,
    candle: Candle,
    regime: RegimeEvaluation,
    mode: Literal["full", "small_account"] = "full",
) -> tuple[Position, Signal | None]:
    if mode == "small_account":
        # Simple: TP at +1× ATR, stop at 0.1× ATR, no trims
        if candle.high >= position.entry_price + position.atr_at_entry * 1.0:
            return position, Signal(type=SignalType.TIME_EXIT, ...)  # treat as full close
        if candle.low <= position.current_stop:
            return position, Signal(type=SignalType.STOP, ...)
        return position, None
    else:
        # Full spec: trim structure (per §6)
        ...
```

**Return semantics:** `compute_position_size` returns `int` (units, floored). After applying the risk cap above, the function rejects the entry if the resulting 1-unit minimum still exceeds the per-trade risk cap — i.e., if `1 × stop_distance > risk_cap × account_equity`, the call returns 0 and the entry is skipped (this is the small-account hard floor enforced at the sizing layer; the engine's caller must check for 0 before placing an order).

### 15.4 Methodology

Identical to the main backtest (§2):

- **Rolling out-of-sample** (not classical walk-forward)
- 6-month train / 1-month test, rolling monthly
- XAU/USD 4H candles from OANDA + DXY/TIPS/VIX daily
- Same walk-forward schedule, same segmentation (full / pre-2022 / post-2022)
- Same fill model (next candle open + slippage)
- Same validation/sanity checks

The only change is the strategy parameters (above). The data, infrastructure, and report generation are shared.

### 15.5 Metrics and Targets

Because the strategy is structurally different, the targets are adjusted:

| Metric | Full spec target | Full spec floor | Small account target | Small account floor |
|---|---|---|---|---|
| Profit factor | > 1.5 | > 1.3 | **> 1.3** | **> 1.1** |
| Max drawdown | < 8% | < 12% | **< 12%** | **< 15%** |
| Win rate | > 45% | > 40% | **> 30%** | **> 25%** |
| Expectancy per trade (R) | > 0.3 | > 0.1 | **> 0.1** | **> 0.05** |
| Sharpe (annualized) | > 1.0 | > 0.5 | **> 0.5** | **> 0.3** |
| Trades (full period) | > 200 | > 100 | **> 200** | **> 100** |
| Avg win / avg loss | > 1.5 | > 1.0 | **> 0.8** | **> 0.5** |
| Avg holding period | 10-40 | 5-80 | **5-30** (tighter → faster turnover) | 3-60 |

**Why the win rate target is lower for small-account mode:** with 0.1× ATR stops and 1× ATR targets, the R:R is ~10:1. To break even at 50% win rate, you'd need R:R > 1. The strategy gets most of its edge from the rare big winners, not from a high win rate. The 30% target is what the math suggests is achievable with 0.1× ATR — if the backtest shows otherwise, the mode is rejected.

**Source-of-truth note:** the small-account gates in §15.5 and §15.6 are the canonical targets and decision gates for the user's $200 live deployment. `STRATEGY.md` §7 (small account mode) cross-references these tables; if there is any discrepancy, **this document wins**. `STRATEGY.md` §7 describes the parameter differences from the full spec; this document describes the metrics targets and go/no-go decision logic. The two together are the complete small-account specification.

### 15.6 Decision Gates

| Backtest result | Action |
|---|---|
| All targets met → **Approved** | Small account mode approved for live. User can go live at $200 (or larger). |
| Profit factor 1.1-1.3 → **Borderline** | Run a paper period at $100K of OANDA Practice alongside; re-evaluate after 30 out-of-sample trades. Do not go live. |
| Profit factor < 1.1 → **Rejected** | Mode has no edge. User must run paper at $100K until equity reaches $4K, then activate full spec mode. |
| Max drawdown > 15% → **Rejected** (regardless of PF) | Risk too high. Same as above. |
| Win rate < 25% → **Rejected** | Even high R:R can't overcome extreme low win rate. |
| Avg win / avg loss < 0.5 → **Rejected** | The TP is rarely hit; the strategy is just bleeding on stops. |

These are hard gates. The user must not negotiate themselves out of a failed backtest. (See source-of-truth note in §15.5 above.)

### 15.7 Integration with the Main Backtest

Same engine, different config. The CLI:

```bash
python -m mrg.cli.run_backtest --config small_account_config.yaml
```

The output is a separate `backtest_runs` row tagged with `mode: small_account` in `config_json`. The dashboard displays small-account backtest results under `/backtest` with a clear visual distinction (e.g., "Small Account Mode" badge).

### 15.8 Why $1K Initial Capital for the Backtest (not $200)

The user's actual live equity is $200, but the backtest uses **$1,000 initial capital** so the engine can test whether the 1% risk target is achievable at varying sizes. At $200, the 1-unit OANDA minimum forces 2% risk per trade; at $1K, the engine can size to 2.5 units for a 1% target. This is what real-world growth looks like: as equity grows, the strategy can size closer to the 1% target.

The backtest results at $1K are the **ceiling** of small-account mode performance. At $200, results are slightly worse (more stops eaten by the 1-unit minimum). The $1K backtest is the test that justifies the mode; the $200 reality is a known degradation.

### 15.9 Open Questions for This Addendum

1. **What if the small-account backtest passes but barely (PF 1.1-1.3)?** The borderline case is ambiguous. Should we run a tighter stop (0.05× ATR) as a third option? Or accept the borderline and trust the live paper period to confirm? Default: accept the borderline + paper at $100K in parallel for 30 trades.
2. **Does the strategy need a minimum sample size in small-account mode?** Same as full spec (≥200 trades). With a 10:1 R:R and ~30% win rate, the variance is high; 200 trades is the minimum for statistical confidence.
3. **Should the small-account mode have a different regime filter?** The full spec uses TIPS/DXY/VIX with 2-day hysteresis. At 0.1× ATR, regime filtering may be overkill (the strategy already has a tight stop). But removing regime filtering makes the strategy more vulnerable to chop, which is bad at small accounts. Decision: keep the same regime filter as full spec; it's better to be conservative.

---

**End of §15. Small Account Mode Backtest.** This addendum is the gate for the user's $200 live deployment. Without a small-account-mode backtest that passes, the user must run paper at $100K until equity reaches $4K.

---

**End of BACKTEST v0.4.** This spec is sufficient to start coding the backtest engine. The `strategy/backtest.py` module is the primary deliverable; `reports.py` and `cli/run_backtest.py` are secondary.

## Changelog

### v0.2 → v0.3
| Change | Reason |
|---|---|
| Added §15 Small Account Mode Backtest (addendum) | Required by `STRATEGY.md` v1.3 small-account mode. The strategy in 0.1× ATR / single-TP form is a different system; must be backtested independently before live at $200 |
| Updated header to v0.3 | Same |

### v0.1 → v0.2
| Change | Reason |
|---|---|
| Renamed v1 method to "rolling out-of-sample" (kept "walk-forward" only for the future parameter-optimization feature) | Distinguish fixed-parameter expanding-window OOS from classical walk-forward; align with `STRATEGY.md` §12 |

### v0.3 → v0.4
| Change | Reason |
|---|---|
| Bumped STRATEGY reference to v1.3; PRD reference to v0.4; ARCHITECTURE reference to v0.3 | Cross-doc version sync |
| §2 added window boundary behavior note (capital carries forward; position closed; regime carries forward; circuit breakers reset) | Explicit semantics for how rolling-window state transitions work in the backtest engine |
| §5 stop execution: replaced "intra-candle fill at stop level" with close-based trigger + next candle open + adverse slippage | Match `STRATEGY.md` §6 execution semantics; remove look-ahead risk |
| §15.3 added note: `compute_position_size` returns `int`, rejects entry (returns 0) when min unit exceeds risk cap | Document the small-account hard-floor rejection at the sizing layer |
| §15.5/15.6 source-of-truth note added | Make `BACKTEST.md` the canonical small-account decision gates; `STRATEGY.md` §7 cross-references here |
