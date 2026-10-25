# Phase 3 — Risk Engine + Backtesting Core

Plan for building Phase 3 per `docs/product/implementation-roadmap.md`, against the strategy
rules in `docs/product/gold-trading-strategy-prd.md`, the broker facts in `docs/operations/broker-facts.md`,
and the shapes frozen in `frontend/src/api/contract.ts` + `backend/app/db/models.py`.

This phase builds the **account-safety layer and the deterministic backtest** — before
any AI. No TimesFM, no news sentiment, no LangGraph agents, no live loop. Phases 4–5
must find a tested risk gate, a shared setup detector, and a runnable backtest service
waiting for them.

**Operator decisions that override the roadmap wording (binding for the implementer):**

| Roadmap says | This plan does | Why |
|---|---|---|
| NautilusTrader | **Backtrader** (pure-Python, event-driven) | Operator choice. Bonus: Backtrader runs natively on the Windows dev machine, where NautilusTrader has no official support — no WSL/Docker detour. |
| Backtest runner "service" (route scope unclear) | **Register real `/api/backtests*` routes now** | Phase 2 left them unregistered; Phase 3 wires the real runner behind them so results are testable via API long before Phase 6. Frontend keeps mocks until Phase 6. |
| Risk engine as a new standalone module | **Risk engine becomes canonical; `services/account.py` refactors onto it** | One sizing/gate implementation used by live snapshots, backtests, and later the Phase 5 loop — backtest-to-live parity by construction. |
| Kelly "rolling stats" (window unspecified) | **Fixed window, fixed by this plan (§5.2)** — not left to the implementer | See §5.2 for the chosen window + guards. |
| "Close stale positions before weekend close (configurable)" | **Flatten ALL open positions 15 min before weekend close, default Friday 21:45 GMT** | Operator asked for a decision; 5 min is unsafe (§5.4). |

---

## 1. Goal & Verify

**Roadmap goal:** the account-safety layer and a working, validated backtest of the
deterministic strategy — before any AI. Built as standalone, fully unit-tested modules.

**Roadmap verify:** extensive unit tests on the risk engine (every gate, every boundary);
backtest of the deterministic strategy runs end-to-end on real broker history and
produces results the frontend mock shape can render; every risk-gate violation in a
crafted scenario is caught.

**Phase 3 verify (concrete):** `pytest` green including the new risk/detector/backtest
suites; a script pulls full broker history into `ticks_ohlc`; a backtest over at least
12 months of real XAUUSD-VIP history completes via `POST /api/backtests` and its
`GET` result renders with the Phase 1 backtest-lab shapes (equity curve, drawdown,
trade list, Sharpe/Sortino/max-DD/win-rate/payoff); a crafted gate-violation scenario
for each of the six gates fails safe.

---

## 2. Locked Decisions (Phase 3)

| Decision | Choice | Rationale |
|---|---|---|
| Backtest engine | **Backtrader** (`backtrader` on PyPI, pinned) | Operator decision; native Windows support; event-driven; sufficient for a single-instrument deterministic strategy. |
| Backtrader data source | **MongoDB `ticks_ohlc`, loaded via the existing `OhlcRepository`** | Backtests read exactly what live ingestion wrote — no second feed, no CSV shadow copy. |
| History source | **MT5 broker history via the Phase 2 `BrokerClient.rates_from_pos`** | Same feed as live execution (PRD parity requirement); chunked below the 100k MaxBars cap per `broker-facts.md`. |
| Risk engine purity | **Pure logic, no MT5/Mongo/FastAPI imports** | Unit-testable without IO; callable from backtests, routes, and later the live loop identically. |
| Setup detector purity | **Pure Python on bar sequences, no IO** | Same detector runs in Backtrader and (later) the Phase 5 scheduler — parity by construction. |
| Kelly window | **Last 50 closed trades, min 20, 12-month staleness guard** (§5.2) | Fixed by this plan per operator instruction. |
| Weekend flatten | **All positions, Friday 21:45 GMT default, 15-min buffer** (§5.4) | 5 min is unsafe (spread explosion in final minutes); 15 min clears exposure before liquidity collapses. |
| Fill realism | **Fixed spread + slippage model from live-measured defaults, configurable per run** (§8) | Backtrader has no native bid/ask; explicit cost model keeps results honest. |
| Job execution | **Asyncio background task in-process, job row in MongoDB** | No Celery/Redis for v1; one machine, one operator, few concurrent runs. Concurrency cap of 1 active run. |
| Route scope | **Real backtest routes registered now** (§10) | Testable early; frontend still mocked until Phase 6. |
| Account math | **Refactor `account.py` onto the risk engine** (§5.7) | Single source of truth for open-risk/drawdown/daily-P&L semantics. |

---

## 3. Scope Boundary

**Phase 3 delivers:** risk engine (sizing + Kelly + all gates + session/weekend filter +
trailing-stop calculator + time-exit signal), setup detector, full-history pull script,
Backtrader strategy wiring, backtest runner service with MongoDB persistence, real
`/api/backtests*` routes, risk/config model extensions, and the `account.py` refactor.

**Phase 3 does NOT deliver** (seams prepared, behaviour not): TimesFM forecasting
(Phase 4), economic-calendar/news ingestion — only the deterministic no-trade-window
*seam* the calendar will later feed (§5.4), LangGraph agents (Phase 4), the live
execution loop and trade-lifecycle management (Phase 5), equity-curve snapshotting
(Phase 5), WebSocket `agent_event` emission, frontend mock removal (Phase 6).

**Limitations to state openly in code docs and the plan:**

- Backtrader is in maintenance mode upstream (no feature releases since 2023-era).
  Mitigation: pin the version, isolate all Backtrader imports to one adapter module,
  keep strategy/detector/risk logic engine-agnostic so a future swap is contained.
- Backtests simulate on **closed-bar** data (M15 entry timeframe); intrabar stop-outs
  are approximated, not tick-exact. Documented as a known optimism source.
- DXY is pulled and stored for Phase 4 but **not consumed** by the Phase 3 strategy.
- `BacktestParams` from the contract is honoured verbatim; extra strategy knobs live in
  a versioned sidecar (§11), never by silently reinterpreting contract fields.

---

## 4. Backend Module Layout

```
backend/
├── app/
│   ├── risk/
│   │   ├── engine.py        # RiskEngine: sizing + all gates, pure (no IO)
│   │   ├── kelly.py         # Fractional-Kelly calculator over rolling trade stats
│   │   ├── session.py       # Session/rollover/weekend/news-window filter, pure
│   │   ├── trailing.py      # ATR trailing-stop + break-even calculator, pure
│   │   └── types.py         # Risk inputs/outputs/violations (dataclasses, no IO)
│   ├── strategy/
│   │   ├── detector.py      # Setup detector: H4 EMA bias + H1 levels + M15 RSI/rejection
│   │   ├── indicators.py    # EMA / ATR / RSI pure functions (shared by detector + risk)
│   │   ├── levels.py        # H1 swing-high/low + round-number level detection, pure
│   │   ├── candles.py       # Rejection-candle pattern predicates, pure
│   │   └── params.py        # StrategyParams: extra knobs beyond BacktestParams, versioned
│   ├── backtest/
│   │   ├── adapter.py       # ONLY module that imports backtrader (feed + broker mapping)
│   │   ├── bt_strategy.py   # Thin Backtrader strategy: delegates to detector + risk engine
│   │   ├── costs.py         # Spread + slippage + commission model, pure
│   │   ├── runner.py        # Job lifecycle: validate → load bars → run → persist
│   │   ├── stats.py         # Sharpe / Sortino / max-DD / win-rate / payoff / profit-factor, pure
│   │   └── repository.py    # Backtest run/result persistence in MongoDB
│   ├── api/
│   │   └── routes_backtest.py  # POST/GET /api/backtests*, auth-gated, thin over runner
│   └── services/
│       └── (account.py refactored onto risk/engine.py — no new file)
├── scripts/
│   ├── pull_full_history.py # Full broker-depth pull into ticks_ohlc (idempotent upsert)
│   └── (existing Phase 0/2 scripts)
└── tests/
    ├── test_risk_engine.py
    ├── test_kelly.py
    ├── test_session.py
    ├── test_trailing.py
    ├── test_indicators.py
    ├── test_detector.py
    ├── test_backtest_stats.py
    ├── test_backtest_runner.py
    ├── test_routes_backtest.py
    └── conftest.py          # extended: FakeBroker with scripted bar series, test DB
```

**Hard rules:** nothing outside `app/backtest/adapter.py` and `bt_strategy.py` may import
`backtrader`. Nothing inside `app/risk/` or `app/strategy/` may import MT5, MongoDB,
FastAPI, or Backtrader. The `BrokerClient` protocol boundary from Phase 2 is unchanged.

---

## 5. Risk Engine

### 5.1 Position sizing (the binding formula)

Inputs per trade idea: equity, entry price, stop-loss distance (from ATR or structure —
see §5.1.1), live `SymbolSpec` (contract size, volume min/step, tick value), current
`RiskConfig`, Kelly-adjusted risk fraction.

Order of operations (each step is independently unit-tested):

1. Compute USD risk budget = equity × effective-risk-pct, where effective-risk-pct =
   min(configured `riskPerTradePct`, Kelly-derived pct). The 1% cap is therefore always
   binding over Kelly — Kelly can only shrink, never grow, the trade.
2. Convert to lots = risk-budget ÷ (SL-distance-in-price × contract-size).
3. Apply the `maxPositionPct` ceiling: lots capped so notional ≤ equity × maxPositionPct.
4. Round **down** to the broker volume step, floor at volume-min; if the floored size
   still breaches any gate, the trade is vetoed (never rounded up into a violation).
5. Re-check total-open-risk cap including this candidate trade; veto if the sum would
   exceed `openRiskCapPct`.

SL/TP construction (§5.1.1): SL distance = ATR × `atrSlMultiplier` (default 1.5, in the
strategy sidecar); TP distance = SL distance × `riskReward` (default 2.0). Both are run
parameters, persisted per backtest and version-logged for live — never magic numbers.

### 5.1.1 ATR source

ATR uses the entry-timeframe series (M15 default) with `atrPeriod` from the active
`RiskConfig`. The ATR function lives in `strategy/indicators.py` so detector, sizing,
and trailing stop share one implementation. Wilder smoothing is the specified variant;
document it so a future Wilder-vs-SMA change is a conscious diff.

### 5.2 Fractional Kelly window (fixed by this plan)

Operator instruction: choose the best option, leave nothing to the implementer.

- **Window: last 50 closed trades, minimum 20.** Fewer than 20 closed trades → Kelly
  is skipped entirely and sizing uses the fixed `riskPerTradePct` cap. This prevents
  tiny-sample Kelly from exploding or collapsing early position sizes.
- **Staleness guard: ignore trades older than 12 months** when building the window.
  A strategy idle for a year must not size today on last year's edge.
- **Fraction: `kellyFraction` from config (default 0.25).** Full Kelly fraction computed
  from window win-rate and payoff ratio, multiplied by 0.25, then expressed as a
  risk-pct and capped by `riskPerTradePct` per §5.1.
- **Scope symmetry:** backtests compute the window from *simulated* closed trades
  inside the run; live (later Phase 5) computes it from the MongoDB `trades`
  collection. Same formula, same minimums, same guard — the data source is the only
  difference, and the runner documents which source was used per run.
- **Edge cases pinned:** zero losses in window → Kelly fraction treated as 0 above the
  cap path (i.e. fall back to fixed cap, never infinite); zero wins → Kelly 0 (veto
  sizing to minimum, still subject to gates); breakeven trades excluded from both
  win-rate numerator and payoff averaging but counted toward the 20-trade minimum.

### 5.3 The six gates (veto semantics)

Every gate returns a structured violation (which gate, observed value, threshold,
action) — never a bare boolean — so backtest trade records, logs, and future agent
traces can render *why* a trade died. Gate order is fixed and tested:

1. **System paused** (kill-switch / manual pause) → veto everything.
2. **Daily loss cap (default 4%)** → halt new entries for the rest of the UTC day.
   Measured equity-vs-day-baseline, same semantics as the Phase 2 runtime state.
3. **Drawdown gate (default 5%)** → 24h cooling-off (`coolingOffHours` from config)
   with manual review required; the engine reports remaining cooldown, it does not
   auto-resume.
4. **Total open risk cap (default 3%)** → veto any candidate that would push aggregate
   stop-distance risk over the cap. Hedging-account aware: computed per-ticket, never
   netted per-symbol.
5. **Session filter** (§5.4) → veto when the bar timestamp falls in a blocked window.
6. **Max position notional** (`maxPositionPct`, default 3%) → sizing cap from §5.1,
   enforced as a veto when even minimum size breaches it.

Kill-switch and pause/resume behaviour from Phase 2 (`routes_control.py`,
`RuntimeStateService`) is reused unchanged; the risk engine *reads* paused state, it
does not own it.

### 5.4 Session filter, rollover, weekend flatten, news seam

- **Trade 24/5 whenever a setup appears**, except:
  - Daily rollover **21:00–22:00 GMT** — hard blocked, no entries. (Rollover spreads
    on gold widen destructively; this window is non-configurable in v1.)
  - Weekend: **flatten ALL open positions Friday 21:45 GMT** (configurable time,
    default 21:45). No new entries after 21:30 GMT Friday until Sunday 22:05 GMT.
- **Why 15 minutes, not 5:** the operator asked whether 5 min before close is safe —
  it is not. In the final 5 minutes spreads on XAUUSD-VIP routinely widen several-fold
  and liquidity thins; a market-close order then can slip far beyond the model. The
  15-minute buffer clears exposure while the book is still orderly. The plan makes this
  the default; the exact minute stays configurable (`weekendFlatTimeGMT`) for later
  tuning once live spreads near the close are observed.
- **News windows:** Phase 4 owns the calendar. Phase 3 provides the seam: the session
  filter accepts an explicit blocked-window list (start/end UTC + reason) that defaults
  to empty. The backtest runner accepts the same list per run so NFP/FOMC/CPI-style
  exclusions can already be simulated manually; Phase 4 will feed this list
  automatically.

### 5.5 Trailing stop + break-even (calculator, not a loop)

`risk/trailing.py` is a pure function: given entry, current price, direction, ATR at
entry, config flag, and highest-favourable excursion, return the new SL (or "hold").
Two behaviours, both gated by `trailingStopEnabled`:

- **Break-even move:** once price reaches +1R, SL moves to entry + small buffer
  (buffer in points, configured, default 10 points of XAUUSD-VIP).
- **ATR trail:** thereafter SL trails at distance ATR × `atrTrailMultiplier`
  (default 2.0), ratcheting only in the favourable direction, never loosening.

The live loop (Phase 5) will call this per bar; the backtest calls it per closed bar.
Same function, same constants.

### 5.6 Time-based exit signal

The engine exposes "flat-before-weekend" as a first-class signal: given a timestamp,
report whether the weekend-flatten time has passed. Backtrader's strategy calls it at
each bar and market-closes all open simulated positions when true. Phase 5 will call
the same predicate to trigger real closes. No position is ever left open into the
weekend gap by design.

### 5.7 `account.py` refactor (single source of truth)

Per operator decision, `services/account.py` stops computing risk math inline and
delegates aggregate-risk, drawdown-pct, and daily-P&L semantics to the risk engine
(using the live positions + equity + runtime state as inputs). Observable API shapes
do not change; existing Phase 2 route tests must keep passing after the refactor, plus
new tests asserting engine/account agreement on crafted portfolios (including SL-less
positions contributing 0, missing specs warning, hedging tickets never netted).

---

## 6. Setup Detector (shared deterministic trigger)

Pure component in `strategy/detector.py`, called with aligned bar arrays (H4, H1, M15)
and returning either "no setup" or a setup (bias, entry direction, trigger price,
ATR-at-trigger, textual reason codes). Identical call in backtest and (later) live.

- **H4 bias:** EMA-20 vs EMA-50 relationship on the last two closed H4 bars.
  Price above both + EMA20 > EMA50 → long-only; mirrored for shorts; any cross or
  flat separation below `emaMinSeparationAtr` (default 0.05 ATR) → neutral, no setup.
  This is the filter the PRD credits with removing trend-fighting trades.
- **H1 levels:** swing-high/low over the last 60 H1 bars (fractal-2) plus round-number
  levels every 10 USD for gold. A setup requires price within `levelTouchAtr`
  (default 0.25 ATR) of a level — the "key level approach" condition.
- **M15 confirmation:** RSI-14 in the directional zone (longs: RSI crosses up through
  or holds 45–70; shorts mirrored 30–55) AND a rejection candle on the trigger bar:
  long lower wick ≥ 40% of range closing in the top half; shorts mirrored. Both must
  hold on the **closed** M15 bar — never on a forming bar.
- **Reason codes:** every accepted/rejected evaluation emits machine-readable reasons
  (e.g. wrong-bias, no-level-touch, rsi-zone-fail, no-rejection) so backtest diagnostics
  and the future agent pipeline can explain silence, not just trades.
- **Configurability:** EMA lengths, RSI period/zones, level lookback, wick fraction,
  and the H4/M15 timeframe pair are `StrategyParams` (§11) with the PRD values as
  defaults — adjustable per backtest without code changes.

---

## 7. Market Data for Backtest

- `scripts/pull_full_history.py` pages the full available range (per `broker-facts.md`:
  M15/H1/H4 from 2024-02-20; M5 from 2025-04-21) via `rates_from_pos` in chunks well
  under the 100k MaxBars cap, upserting into `ticks_ohlc` on `(symbol, timeframe, time)`.
  Idempotent and resumable; logs per-timeframe counts and the resulting date range, and
  refreshes `docs/operations/broker-facts.md` if the measured depth moved.
- The runner never calls MT5 directly: it reads `ticks_ohlc` through `OhlcRepository`
  (`get_range` / `get_latest`), so a backtest is reproducible from stored bars even if
  the terminal is offline. The run record stores the bar counts + max bar time per
  timeframe as provenance.
- DXY (`USDX.`) history is pulled alongside gold (same script, same idempotency) and
  stored — not consumed by the Phase 3 strategy, but present so Phase 4 TimesFM work
  needs no backfill.

---

## 8. Backtrader Wiring

- `backtest/adapter.py` is the only Backtrader-touching data layer: converts stored
  `Bar` sequences into a Backtrader feed (one feed per timeframe used: H4/H1/M15, with
  M15 as the primary), normalises timestamps to UTC epoch, and maps the cost model.
- `backtest/bt_strategy.py` is deliberately thin: on each M15 bar close it assembles
  the trailing H4/H1/M15 windows, calls the shared detector, and for accepted setups
  calls the shared risk engine for sizing + gates. No indicator or sizing logic lives
  in Backtrader classes — they delegate outward, preserving parity with the future
  live path.
- **Fill realism (`costs.py`):** fixed spread default 0.35 USD on XAUUSD-VIP plus
  slippage 0.10 USD per side (both per-run configurable, recorded per run). Modelled as
  an effective commission/slippage pair on every simulated fill. Defaults are chosen
  from typical VT Markets demo conditions and must be re-measured live in Phase 5;
  the plan requires the defaults to be documented as estimates, not broker facts.
- **Known approximation (documented):** ATR trailing and SL/TP stops resolve on
  closed-bar highs/lows; intrabar excursions within one M15 bar are not simulated.
  Direction of bias: mildly optimistic on stop-outs. Trades table carries a per-trade
  flag noting this so Phase 5 live-vs-backtest comparisons can discount it.

---

## 9. Backtest Runner Service + Persistence

`backtest/runner.py` owns the job lifecycle; `backtest/repository.py` owns storage.
New MongoDB collection `backtest_runs` (indexed by startedAt; IDs are hex UUIDs matching
the contract's string `id`).

Job lifecycle: `queued → running → complete | failed | cancelled`, with progress 0..1
updated as bars are consumed. Only **one active run** at a time (second `POST` while one
runs returns 409 — the operator is solo and full-history runs are CPU-heavy).

Per run, persisted (and served verbatim by `GET`):

- Input: full `BacktestParams` as received + resolved `StrategyParams` sidecar + cost
  model + blocked-window list + data provenance (bar counts, max bar time, history
  date range).
- Output, shaped exactly to the contract `BacktestRun`: `stats` (Sharpe, Sortino,
  max-drawdown-pct, win-rate, payoff, total-trades, net-PnL, profit-factor), `equityCurve`
  + `drawdownCurve` (downsampled to at most 2000 points for UI sanity, full series kept
  in a separate `backtest_equity` collection if needed), `trades` in the contract
  `Trade` shape with `riskInputs` (equity-at-entry, ATR, SL distance, lots, Kelly
  fraction applied) and `agentRunId` absent (no agents in Phase 3).
- Failure record: error code + message; cancelled runs keep partial progress.

Stats (`stats.py`, pure): Sharpe/Sortino annualised on the M15 bar clock with 0% risk-free;
max drawdown from the simulated equity peak; win-rate/payoff/profit-factor from closed
simulated trades; breakeven trades (PnL within ±1 spread-cost) counted as breakeven,
never forced into win/loss.

---

## 10. FastAPI Routes (real, registered now)

All under `/api`, all requiring the Phase 2 bearer auth; errors use the existing JSON
envelope (validation → 422, broker/DB failure → 503, busy → 409).

| Method + path | Contract method | Behaviour |
|---|---|---|
| `POST /api/backtests` | `startBacktest` | Validate `BacktestParams` (date range within stored history, timeframes in contract union, session windows non-empty); enqueue job; return the `queued` run immediately. |
| `GET /api/backtests/{id}` | `getBacktestRun` | Return the run with stats/curves/trades when complete; progress while running; error payload when failed. |
| `GET /api/backtests` | `getBacktestHistory` | Newest-first run summaries (stats + params, curves/trades omitted for list weight). |
| `DELETE /api/backtests/{id}` | *(additive, §10.1)* | Cancel a queued/running run; completed runs are immutable (409). |

### 10.1 Additive contract note

`BacktestRun.status` gains `'failed'` alongside the existing four states, and an
optional `error?: {code, message}` field is added. Both are additive: existing Phase 1
mocks and views typecheck unchanged. The plan requires the implementer to extend
`frontend/src/api/contract.ts` additively only (same discipline as Phase 2 §14) —
no view, store, or mock file changes in Phase 3.

---

## 11. Config & Settings Additions

- `RiskConfig` gains (additive, with defaults so existing stored configs migrate
  cleanly): `weekendFlatTimeGMT` (default `"21:45" Friday`), `fridayEntryCutoffGMT`
  (default `"21:30"`), `atrSlMultiplier` (default 1.5), `riskReward` (default 2.0),
  `atrTrailMultiplier` (default 2.0), `breakEvenBufferPoints` (default 10).
  Validation ranges mirror the Phase 2 style; `save` diffs flow into
  `config_versions` unchanged.
- `StrategyParams` (new, stored per backtest run + as a versioned singleton for
  future live use): EMA lengths (20/50), `emaMinSeparationAtr` (0.05), RSI period (14)
  + long/short zones, level lookback (60 H1 bars), round-number step (10 USD),
  `levelTouchAtr` (0.25), wick fraction (0.40). Every backtest persists the exact
  params used — reproducibility is non-negotiable.
- `Settings` gains: `BACKTEST_MAX_POINTS` (default 2000, curve downsampling),
  `BACKTEST_MAX_CONCURRENT` (default 1). No new third-party runtime dependency beyond
  `backtrader` itself.

---

## 12. Testing Strategy

Pure/logic-first; IO faked or pointed at the throwaway `gold_trading_test` database.
No test requires live MT5 — the live path is a manual smoke check (§13, final step).

| Area | Tests |
|---|---|
| Sizing | 1%-of-equity → lots math on XAUUSD-VIP contract size 100; volume-step round-down; volume-min floor; zero/negative equity veto; SL-less idea vetoed |
| Kelly | <20 trades → fixed-cap fallback; 20–50 window exact fraction; 50-trade sliding; all-wins/all-losses/breakeven edges; 12-month staleness exclusion |
| Daily-loss gate | equity-vs-baseline at exactly 4% (boundary holds), 4.01% trips; baseline rollover at UTC midnight; restart persistence via runtime state |
| Drawdown gate | exactly 5% trips; 4.99% holds; 24h cooldown enforced then released; manual-review flag present in violation |
| Open-risk cap | concurrent-ticket aggregation to 3%; hedging long+short same symbol never netted; candidate-trade inclusion veto |
| Session filter | rollover 21:00–22:00 GMT blocked (boundaries inclusive); Friday 21:30 entry cutoff; Sunday reopen 22:05; blocked-window list respected; empty list default |
| Weekend flatten | Friday 21:45 signal fires once; all simulated positions closed; no entries until reopen; configurable time honoured |
| Trailing | +1R break-even move exact; ATR trail ratchets up never down (longs, mirrored shorts); disabled flag leaves SL untouched |
| Detector | H4 EMA cross/neutral separation; H1 level touch vs miss; RSI zone edges; rejection-wick 40% boundary; forming-bar input rejected |
| Indicators | EMA/ATR/RSI against hand-computed fixtures; Wilder smoothing pinned; empty/short-series errors |
| Costs | spread+slippage applied per side; per-run overrides recorded; zero-cost run flagged |
| Stats | Sharpe/Sortino on synthetic equity; max-DD; win-rate/payoff/profit-factor incl. breakeven handling |
| Runner | queued→running→complete happy path on scripted bars; failure → failed with error; cancel → cancelled; 409 on concurrent run; provenance recorded |
| Routes | each backtest route via `httpx.AsyncClient`: contract-shaped responses, 401 without token, 422 on bad params, 409 when busy, 404 on unknown id |
| Account refactor | engine/account agreement on crafted portfolios (SL-less, missing spec, hedging); all Phase 2 route tests still green |
| Parity | scripted bar series through detector+risk directly vs through Backtrader strategy → identical setup/sizing decisions |

`ruff` and `mypy --strict` clean (mypy already scoped to `app`).

---

## 13. Build Order

Each step ends with `pytest` green and the API bootable; no long broken stretches.

| # | Step | Verify |
|---|---|---|
| 1 | `risk/types.py`, `strategy/indicators.py` (EMA/ATR/RSI) + `strategy/candles.py`, `strategy/levels.py` with fixture tests | Indicator values match hand-computed fixtures; pattern/level predicates pass boundary tests |
| 2 | `strategy/detector.py` + `strategy/params.py` on scripted H4/H1/M15 series | Crafted bars yield accept + each rejection reason; never fires on forming bars |
| 3 | `risk/kelly.py` (50/20/12-month rule) + `risk/session.py` (rollover/weekend/windows) + `risk/trailing.py` | Kelly/session/trailing suites green incl. every boundary in §12 |
| 4 | `risk/engine.py` (sizing + six gates in fixed order) | Full gate matrix green; every violation carries gate/id/observed/threshold |
| 5 | Refactor `services/account.py` onto the engine; extend `conftest.py` fakes | Phase 2 route/service tests still green + new agreement tests pass |
| 6 | `scripts/pull_full_history.py`; run it (gold + DXY) | `ticks_ohlc` holds full depth matching broker-facts ranges; provenance logged; `broker-facts.md` refreshed if depth moved |
| 7 | `backtest/costs.py` + `stats.py` (pure) | Cost application and stats suites green on synthetic series |
| 8 | `backtest/adapter.py` + `bt_strategy.py` (Backtrader isolation) on stored bars | Scripted-bars parity test passes (direct vs Backtrader path identical) |
| 9 | `backtest/repository.py` + `runner.py` (job lifecycle, 1-concurrency, provenance) | Runner happy-path/failed/cancelled tests pass against test DB |
| 10 | `api/routes_backtest.py` + wire into `main.py`/`deps.py`; additive `contract.ts` status/error extension | Route tests green (auth/validation/409/404); frontend `npm run build` still typechecks, no view/mock touched |
| 11 | `RiskConfig` + `Settings` additions; config migration path for existing stored configs | Old stored config loads, new fields take defaults, diff/version flow works |
| 12 | End-to-end: full-history backtest via live API; gate-violation scenario battery | ≥12-month real-history run completes with contract-shaped results; all six gates demonstrably trip on crafted scenarios (roadmap verify) |

---

## 14. Dependencies & Environment

**Add (backend `pyproject.toml`):** `backtrader` (pinned, e.g. `backtrader>=1.9.78,<2` —
implementer confirms the latest stable at build time). No other new runtime dependency:
MongoDB driver, FastAPI, MT5 package, and test tooling are already present.

**`.env` additions (and `.env.example`):** none strictly required. Optional overrides
with documented defaults: `BACKTEST_MAX_POINTS` (2000), `BACKTEST_MAX_CONCURRENT` (1).
Backtest cost defaults (spread/slippage) are per-run parameters, not env.

---

## 15. Definition of Done (Roadmap Verify Mapping)

| Roadmap verify | Where satisfied |
|---|---|
| Extensive unit tests on risk engine (every gate, every boundary) | §12 sizing/Kelly/gates/session/weekend/trailing matrix; §13 steps 3–4 |
| Backtest of the deterministic strategy runs end-to-end on real broker history | §13 step 12 (≥12-month XAUUSD-VIP run via the real API) |
| Produces results the frontend mock shape can render | §9–§10 (contract-`BacktestRun` shapes verbatim; list/detail weight split) |
| Every risk-gate violation in a crafted scenario is caught | §13 step 12 (six-gate battery) + §12 gate rows |

Plus, per this plan: Backtrader isolated to two modules; detector + risk shared pure
code ready for Phases 4–5; `account.py` delegates to the engine with Phase 2 tests
still green; `ruff`, `mypy --strict`, and `pytest` clean; frontend contract extended
additively with zero view/mock changes.

---

## 16. Risks & Operational Notes

- **Backtrader is unmaintained upstream.** Containment (§3–§4 isolation + pin) is the
  mitigation; strategy/detector/risk stay engine-agnostic. If Backtrader ever breaks on
  a Python upgrade, only the adapter is rewritten.
- **Closed-bar approximation (§8) flatters stop-outs.** Treat backtest drawdown/win-rate
  as an upper bound until Phase 5 live-vs-backtest spot-checks on identical bars correct it.
- **History depth binds conclusions.** Per `broker-facts.md`, M15+ spans ~2y7mo but M5
  only ~1y4mo. The 12-month minimum in §13 is a floor, not a claim of statistical power —
  regime coverage (calm vs news-volatile gold) matters more than bar count.
- **Spread defaults are estimates.** 0.35 USD spread + 0.10 slippage are placeholders
  from typical demo conditions until Phase 5 measures them live; rerun backtests once
  measured values exist.
- **Weekend-flatten is real logic.** The 21:45 GMT default genuinely closes simulated
  positions and (from Phase 5) will close real ones — never test it against a live
  account unintentionally; backtests are the safe place.
- **One-run concurrency** is deliberate for v1 (full-history Backtrader runs are
  single-threaded and memory-hungry). Raising it later is a runner change, not a
  contract change.
- **Deferred writers untouched:** `predictions`, `agent_logs`, `equity_curve` remain
  schema-only; the new `backtest_runs` collection does not collide with them. Phase 4/5
  plug into the seams prepared here.

(End of file)
