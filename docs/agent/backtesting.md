# Backtesting — where it lives, how it works, how to validate a change

**Audience:** an AI coding agent new to this repo. **Scope:** the backtest engine, the HTTP/UI path, the CLI sweep harnesses, the validation machinery (CPCV / PBO / DSR), and the safe-change workflow. Paths are repo-relative; backend commands run from `backend/`.

---

## 1. The two ways to run a backtest

### (a) HTTP API + UI — interactive, one run at a time

| Step | Call | Notes |
|---|---|---|
| Start | `POST /api/backtests` (body = `BacktestParams`) | `backend/app/api/routes_backtest.py:56` |
| Poll | `GET /api/backtests/{run_id}` | `progress` 0..1; `status` ∈ `queued\|running\|complete\|failed\|cancelled` |
| History | `GET /api/backtests?limit=50` (max 200) | newest-first **summaries** — curves/trades stripped (`runner.py:789`) |
| Cancel | `DELETE /api/backtests/{run_id}` | terminal runs are immutable → 409 |

Request fields (`backend/app/backtest/runner.py:166-185`; mirrored in `frontend/src/api/contract.ts:367`): `riskPct` (0-100), `kellyFraction` (0-1), `sessionWindows` (non-empty), `biasTimeframe`, `entryTimeframe`, `trailingStop`, `dateFrom`, `dateTo` (ISO), `atrPeriod` (≥1), `autoBackfill` (default true), `method` (default `detector_only`).

```bash
# credentials come from backend/.env (DASHBOARD_USERNAME / DASHBOARD_PASSWORD)
TOKEN=$(curl -s -X POST http://localhost:8000/auth/login -H "Content-Type: application/json" \
  -d '{"username":"operator","password":"change_me"}' | python -c "import json,sys; print(json.load(sys.stdin)['token'])")
curl -s -X POST http://localhost:8000/api/backtests -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"riskPct":0.5,"kellyFraction":0.25,"sessionWindows":["asian","london","newyork","rollover"],"biasTimeframe":"H4","entryTimeframe":"M15","trailingStop":false,"dateFrom":"2024-02-20","dateTo":"2026-10-08","atrPeriod":14,"autoBackfill":false,"method":"detector_only"}'
```

**Single-flight is by design.** At most one `queued`/`running` run may exist (`runner.py:1071-1074` → `has_active()`); a second start raises `ConcurrencyBusy` → **409** (`routes_backtest.py:75-76`). The UI surfaces the 409 and links to the in-flight run (`frontend/src/store/backtest.ts:50-54`).

**422s the API enforces:** only `biasTimeframe="H4"` + `entryTimeframe="M15"` is supported — anything else is rejected loudly, never reinterpreted (`runner.py:924-930`); `method` ∈ `multi_agent | detector_only | forecaster_only | fixed_fusion` (`runner.py:936-945`); `forecaster_only` **requires** a forecast stream the HTTP path never supplies, so it is always refused — use `scripts/evaluate_forecast.py` (`runner.py:954-962`); `dateFrom > dateTo` (`runner.py:243-244`); cache-only runs (`autoBackfill=false`) with no stored M15 in range (`routes_backtest.py:61-72`).

### (b) Scripts / CLI sweeps — research, many variants

Sweep scripts instantiate `BacktestRunner` **in-process** (no HTTP, no server), run cache-only (`autoBackfill=False`), never touch MT5, and await each variant so the single-flight rule holds.

```bash
cd backend
uv run python scripts/sweep_exits.py --quick
uv run python scripts/sweep_detector_filters.py --window full
uv run python scripts/sweep_sessions.py --days 150
uv run python scripts/sweep_time_stop.py --from 2026-04-01 --to 2026-10-08
uv run python scripts/mc_risk.py --from-run <run_id> --risk-pct 0.5
```

Selection rule (non-negotiable): **pick by the OOS distribution, never by peak PnL** — `docs/strategy/improvement/05-IMPLEMENTATION-ROADMAP.md:59`.

---

## 2. Engine map

| File | Responsibility | Key symbols |
|---|---|---|
| `backend/app/backtest/runner.py` | Job lifecycle, validation, bar loading, book derivation, persistence | `BacktestRunner`, `BacktestParams`, `_simulate`, `_config_hash`, `_fixed_holdout_window` |
| `backend/app/backtest/adapter.py` | **Only** module allowed to import `backtrader` besides `bt_strategy` | `run_cerebro`, `make_feed`/`BarFeed`, `apply_costs`, `FixedPerSideCommission` |
| `backend/app/backtest/bt_strategy.py` | Backtrader strategy; delegates to the shared detector + risk engine | `GoldStrategy`, `DecisionRecord`, `roll_sim_position`, `sim_close_pnl` |
| `backend/app/backtest/costs.py` | Pure fill-cost model | `CostConfig`, `entry_fill_price`, `exit_fill_price`, `round_trip_usd_cost` |
| `backend/app/backtest/stats.py` | Pure stats | `compute_stats`, `classify_trade`, `downsample_curve`, `oos_distribution_summary` |
| `backend/app/backtest/validation.py` | Pure CV / overfit machinery | `combinatorial_purged_cv`, `cpcv_paths`, `pbo_cscv`, `deflated_sharpe_ratio`, `shuffled_label_gate` |
| `backend/app/backtest/repository.py` | `backtest_runs` accessors | `BacktestRunDoc`, `BacktestRunRepository` |
| `backend/app/backtest/warmup.py` | Warm-up bar counts → fetch window | `required_fetch_start`, `WARMUP_BARS` |
| `backend/app/api/routes_backtest.py` | HTTP surface, error mapping | `router` |
| `backend/app/market/history_backfill.py` | Gap-aware backfill before a run | `HistoryBackfillService.ensure_coverage` |

**Bars.** `_load_bars` (`runner.py:1161-1184`) reads `ticks_ohlc` via `OhlcRepository.get_range` for **H4 + H1 + M15** only. The fetch window extends backwards per timeframe via `required_fetch_start` (`warmup.py:70-84`): `start_s - warmup_bars[tf] * tf_seconds - 4 days` (the 4 days cover the weekend). Warm-up counts: H4 `max(ema_slow+1, regime floor)`, H1 `level_lookback`, M15 `max(rsi_period, atr_period)+1` (`warmup.py:31-58`). Only M15 at/after `dateFrom` is **evaluated**; H1/H4 stay whole for context (`runner.py:1298`). With `autoBackfill`, `HistoryBackfillService` fetches only the *missing* intervals from the broker (cache-only without a broker) and reports `truncated`/`errors` in provenance (`runner.py:1223-1260`).

**Closed-bar windows (re-baseline warning).** `GoldStrategy._on_bar` advances its H4/H1 windows only over bars that have fully closed by the trigger M15 close — `open + timeframe <= M15 open + 900 s` (`_closed_upto`, `bt_strategy.py:179-189`), so a still-forming H4/H1 bar never leaks its unclosed close (future price) into the detector; the M15 window ends at the trigger bar itself. Before this fix (2026-10-26) the forming bar leaked, so historical runs over-read the H4/H1 trend (~15% of H4 instants disagreed with live). **Every pre-2026-10-26 backtest/sweep result was produced with that leak and must be re-baselined before being used to justify a default.** The parity oracle in `backend/tests/test_backtest_parity.py` applies the same closed-bar rule (its direct window assembly, `:200`) and carries a leak-detecting fixture: `_wed_leak_series` (`:140`) + `test_parity_h4_decoy_bar_opening_at_trigger_hidden` (`:485`).

**StrategyParams.** `GoldStrategy._on_bar` (`bt_strategy.py:568-872`) runs once per M15 close, assembles trailing H4/H1/M15 windows and calls outward — it never re-implements logic: `detector.evaluate` → `risk.engine.evaluate` (sizing + 6 gates) → `risk.trailing.compute_trailing_stop` (via `roll_sim_position`) → `risk.session.should_flatten`. `StrategyParams` (`backend/app/strategy/params.py:65-311`) holds the behaviour knobs (exit shape, exhaustion filters, `allow_longs`, `blocked_hours_utc`, `session_rsi_bands`, `regime_gate_enabled`, `counter_trend_enabled`); `risk_config` holds the risk knobs. `atr_period` has exactly one source of truth (`StrategyParams.atr_period`, default 14) — `RiskConfig.atrPeriod` was removed (`backend/app/db/models.py:128-134`).

**Methods.** `method` + an index-aligned `forecast_directions` tuple reach the strategy (`adapter.py:138-197`, `bt_strategy.py:516-552`). `multi_agent` and `detector_only` are the legacy engine (detector direction *is* the trade — the parity baseline); `fixed_fusion` runs the deterministic fusion rule with proxy seats (detector bias = technical, calendar = macro, forecast stream = forecast); `forecaster_only` takes direction from the TimesFM terminal path. **No LLM is ever called inside a backtest** (`bt_strategy.py:56-58`).

**Costs.** `CostConfig` — spread `0.275` USD (measured), slippage `0.10` USD/side (conservative estimate), commission `0.00` (measured) — is mapped onto the Backtrader broker by `apply_costs` (half-spread + one side slippage as fixed slippage; flat USD commission per side). The runner books the trades itself: entries at the trigger close, exits at the strategy-recorded `exit_mid` (rolled/trailing-aware stop, target, or bar close), each side worsened by `entry_fill_price`/`exit_fill_price` (`runner.py:600-767`, `costs.py:69-105`). Cerebro runs in **record-only mode** (`trade_enabled=False`, `runner.py:29-30`); the books are derived from the returned decisions, so margin/cash never binds.

**Stats.** `_simulate` returns `(trades, equity_values)`; `compute_stats` (`stats.py:124-176`) turns them into the contract `BacktestStats` (sharpe, sortino, maxDrawdownPct, winRate, payoffRatio, totalTrades, netPnl, profitFactor). Sharpe/Sortino annualise on the M15 clock (24 192 bars/yr, 0% risk-free, population std). A trade within ±its own round-trip cost is **breakeven**, never forced to win/loss. Curves are downsampled to `max_points` (default 2000, `settings.backtest_max_points`).

---

## 3. Run lifecycle

1. **Validate** (`runner.py:915-1011`): date range; H4/M15 combo; method whitelist; refuse `forecaster_only` without a forecast stream; `equity > 0`; `weekendFlatTimeGMT` normalised; every `BlockedWindow` checked.
2. **Resolve inputs**: `CostConfig` (default), `SymbolSpec` (`default_gold_spec()` fallback, `runner.py:196-212`), `StrategyParams` (from `atrPeriod` unless a sidecar is passed), `RISK_DEFAULTS` + `riskPct`/`kellyFraction`/`trailingStop`/`atrPeriod` + `risk_overrides` (`runner.py:973-990`).
3. **Hash inputs**: `_config_hash` (`runner.py:259-281`) = SHA-256 over canonical JSON of `params` + `costs` + the **full** `StrategyParams` (`asdict`) — any behaviour-affecting knob changes it.
4. **Dedup**: one equality query on `{"status":"complete","provenance.config_hash":hash}` (`runner.py:1012-1020`); a match sets `provenance.duplicate_of = <prior id>`. The run still executes but is excluded from corpus counts by `deduplicated_corpus` (`runner.py:811-822`).
5. **Enqueue** (`runner.py:1021-1094`): insert the `queued` doc (`_id` = hex uuid = run id), take the single-flight lock (`has_active()` → `ConcurrencyBusy` → 409), create the worker task, return the id.
6. **Worker** (`_execute`, `runner.py:1262-1364`): `mark_running` (CAS `queued→running`) → backfill (progress scaled 0.0–0.15, partial provenance `{"phase":"backfill",…}`) → load bars → record bar provenance → guards: no M15 in range → `NO_BARS`; missing H1/H4 → `INSUFFICIENT_HISTORY`; fewer than 51 H4 bars (and no broker, or truncated backfill) → `INSUFFICIENT_HISTORY`.
7. **Run Cerebro** inside `asyncio.to_thread`. The analyzer hook `_ThreadHook` (`runner.py:437-485`) fires once per consumed M15 bar: persists progress (whole-percent throttle) and raises `_CancelRun` when the cancel flag is set.
8. **Cancel** (`runner.py:1131-1148`, `1458-1504`): `cancel()` flags the run; a `queued` run settles immediately; a running run aborts at the next bar and the consumed prefix is **replayed through the same code path** so partial curves/trades stay exact. Terminal run → `BacktestStateError` → 409.
9. **Persist complete** (`runner.py:1366-1456`): `_simulate` → curves → `compute_stats` → holdout split → merge provenance (bars + `holdout` + `oos` + `config_hash` [+ `duplicate_of`]) → `set_complete` (`status=complete`, `progress=1.0`).
10. **Fail**: `_RunFailed` → `set_failed` with `error {code, message}`; codes `NO_BARS`, `INSUFFICIENT_HISTORY`, `VALIDATION`, `INTERNAL` (`runner.py:60-61`). Any other exception → `INTERNAL` with `"{Type}: {msg}"` — the worker never dies silently (`runner.py:1355-1361`).

---

## 4. Validation machinery

All of it lives in the **pure** module `backend/app/backtest/validation.py` (numpy/pandas/scipy/sklearn only — no IO, no Mongo, no broker).

| Concept | Where | What it does |
|---|---|---|
| Purged/embargoed K-fold | `validation.purged_embargoed_splits` (`:93`) | Purges train samples whose *label span* overlaps the test fold, plus an embargo band after it. Purge is by label span, not bounding box. |
| **CPCV** | `validation.combinatorial_purged_cv` (`:127`) | One fold per size-`k_test` combination of contiguous groups → `C(n_groups, k_test)` folds. |
| CPCV paths | `validation.cpcv_paths` (`:207`) | `C(n_groups-1, k_test-1)` full time-ordered OOS arrays, each covering every sample once. |
| Uniqueness weights | `validation.uniqueness_weights` (`:238`) | López de Prado average-uniqueness weights per label span. |
| **PBO** | `validation.pbo_cscv` (`:371`) | CSCV over an (n_configs × n_paths) matrix → PBO ∈ [0,1]. Block-partitioned (`_cscv_partition`, `:337`) so a 30-month matrix never enumerates C(30,15). |
| **DSR** | `validation.deflated_sharpe_ratio` (`:293`) | Deflated Sharpe probability accounting for `n_trials` and the null SR0. |
| Shuffled-label gate | `validation.shuffled_label_gate` (`:422`) | Real vs permuted OOF AUC — the meta-model's "is this noise?" gate. |
| OOS distribution | `validation.oos_distribution` (`:492`) | Terminal percentiles + per-path max drawdown. |
| Window table | `validation.per_window_table` (`:535`) | `{window, runs, mean_net_pnl, positive_runs, positive_share}`. |
| **Fixed holdout** | `runner.HOLDOUT_START_UTC` / `HOLDOUT_END_UTC` (`runner.py:253-254`) | **One canonical calendar window** `2026-07-01 .. 2026-12-31`, never a fraction of the requested range, so shrinking `dateTo` cannot relocate or hide it. |
| Holdout report | `runner._fixed_holdout_window` (`:327`), `_partition_stats` (`:284`) | In-sample vs out-of-sample stats, labelled by each trade's *entry* bar. If the run never reaches the window: `holdout.available=false`, `reason="run window excludes the fixed holdout"` — never silently relabelled. |

**What a "valid" result requires** — gates are written down in `docs/handoffs/strategy-improvement-handoff.md:76-85` (§7) and per phase in `docs/strategy/improvement/05-IMPLEMENTATION-ROADMAP.md:20,35,50,62,76,92,105`: (1) purged/CPCV over the full history reporting the OOS equity-curve **distribution**, per-window table, **PBO** and **DSR** — a single point estimate is not acceptable evidence; (2) walk-forward not dramatically worse than CPCV; (3) shuffled-label gate: permuted labels must collapse meta OOS AUC to ≈0.5; (4) a live↔backtest parity test for every detector/exit rule change; (5) costs **measured**, not estimated, before any net result is trusted; (6) the meta-filter must show OOS precision lift, else keep the deterministic rule filter and say so; (7) risk sizing gate: MC **P95 maxDD < 30 % and ruin < 1 %** (`scripts/mc_risk.py:50-52`).

**Automated vs manual — be honest.** Automatic: the fixed-holdout split + in/out-of-sample stats in every run's provenance (`runner.py:1392-1435`); `config_hash`/`duplicate_of` dedup (`runner.py:1012-1020`); CPCV folds, PBO, DSR and the OOS distribution (computed and printed by the sweep scripts); the shuffled-label gate (`scripts/train_meta.py:84-91`); the MC P95/ruin verdict plus process exit code (`mc_risk.py:196-202`). Manual: which variant to **ship**; whether an OOS shift is real or a window artifact; the Go/No-Go escalation when holdout expectancy ≤ ~0R (handoff §7); the live-vs-backtest judgement after parity tests pass; sign-off that walk-forward holds. There is **no CI** in this repo and no automated gate that blocks a merge — the gates are a human/agent checklist.

---

## 5. Script catalogue

| Group | Script | Purpose | Required inputs / env | Writes | Typical command |
|---|---|---|---|---|---|
| Data prep | `seed_recent_history.py` | Pull a recent MT5 window into `ticks_ohlc`; measure M5 depth | Running MT5 terminal (`MT5_LOGIN`/`MT5_PASSWORD`/`MT5_SERVER` optional) | Mongo `ticks_ohlc` | `uv run python scripts/seed_recent_history.py --days 30` |
| Data prep | `pull_full_history.py` | Page the broker's full bar depth (M5/M15/H1/H4) into `ticks_ohlc` | Running MT5 terminal | Mongo `ticks_ohlc` | `uv run python scripts/pull_full_history.py` |
| Data prep | `broker_history_depth.py` | Print the broker's max bar depth per timeframe (no DB write) | Running MT5 terminal | stdout | `uv run python scripts/broker_history_depth.py` |
| Data prep | `check_dxy_symbol.py` | Discover the broker's DXY symbol (`USDX.` — trailing dot significant) | Running MT5 terminal | stdout | `uv run python scripts/check_dxy_symbol.py` |
| Sweeps | `sweep_exits.py` | Exit-shape grid: `break_even_at_r`, `partial_tp_*`, trailing, `risk_reward`, time stop; CV-aware (CPCV OOS + PBO/DSR) | Mongo + seeded `ticks_ohlc` | Mongo `backtest_runs`; stdout | `uv run python scripts/sweep_exits.py --quick` |
| Sweeps | `sweep_detector_filters.py` | Exhaustion/structure/distance/level filters, round_step 25/50, regime gate | Mongo + seeded history | Mongo `backtest_runs`; stdout | `uv run python scripts/sweep_detector_filters.py --window full` |
| Sweeps | `sweep_sessions.py` | Long-book, session-window and blocked-UTC-hour variants | Mongo + seeded history | Mongo `backtest_runs`; stdout | `uv run python scripts/sweep_sessions.py --days 150` |
| Sweeps | `sweep_time_stop.py` | Conditional time stop (`hold_min_r` / `extended_bars` grid) | Mongo + seeded history | Mongo `backtest_runs`; stdout | `uv run python scripts/sweep_time_stop.py --from 2026-04-01 --to 2026-10-08` |
| ML/meta | `build_meta_dataset.py` | Reconstruct detector candidates from `ticks_ohlc`, triple-barrier labels, uniqueness weights, feature rows | Mongo + history (DXY optional, `--dxy`) | CSV `backend/data/meta/meta_dataset.csv` | `uv run python scripts/build_meta_dataset.py --from 2024-02-20 --to 2026-10-08` |
| ML/meta | `train_meta.py` | Purged walk-forward train/validate + shuffled-label gate | the dataset CSV | artifact `backend/data/meta/meta_model.pkl` | `uv run python scripts/train_meta.py --label label_k1` |
| ML/meta | `bandit_refresh.py` | Monthly Thompson refresh over the fixed primaries (never tunes params) | Mongo; `--outcomes-json` labels | Mongo `primary_weights` singleton | `uv run python scripts/bandit_refresh.py --dry-run` |
| Risk/MC | `mc_risk.py` | Bootstrap R-multiples → maxDD distribution; PASS/FAIL vs P95<30 % & ruin<1 % | Mongo (or `--trades-json`) | stdout; reads `backtest_runs.trades` | `uv run python scripts/mc_risk.py --from-run <run_id> --risk-pct 0.5` |
| Analysis | `analyze_decisions.py` | Rolling 50-trade expectancy / WR / PF over the live `setup_decisions` audit feed, bucketed by session/regime/reason | Mongo | stdout | `uv run python scripts/analyze_decisions.py --limit 10000` |
| Analysis | `evaluate_forecast.py` | TimesFM calibration: direction hit-rate, quantile coverage, execution sim, move-threshold sweep | Mongo `predictions` + `ticks_ohlc`; `--extend` needs the TimesFM checkpoint | stdout (+ optional `--json-out`) | `uv run python scripts/evaluate_forecast.py --horizon 12` |
| Live drills | `live_dry_run.py` | Full live chain on stored/fixture bars: detector → pipeline → gate → would-be ticket (`FakeBroker`) | `--use-db` needs Mongo; `--pipeline auto` needs `AI_GATEWAY_API_KEY` (or deprecated `OPENROUTER_API_KEY`) | stdout | `uv run python scripts/live_dry_run.py --windows 12 --use-db` |
| Live drills | `live_spot_check.py` | Backtrader strategy vs live detector on identical bars; diffs setup identity + sizing | `--use-db` needs Mongo | stdout | `uv run python scripts/live_spot_check.py --windows 60` |
| Live drills | `live_failure_drill.py` | Fault drills: MT5 disconnect / LLM timeout / stale calendar | none (fakes only) | stdout | `uv run python scripts/live_failure_drill.py` |
| Live drills | `run_pipeline_once.py` | One real pipeline run on the latest detector flag | Mongo + history; **needs `AI_GATEWAY_API_KEY`** | stdout + the normal pipeline run docs | `uv run python scripts/run_pipeline_once.py --equity 100000` |
| Live drills | `verify_env.py` | Python/Node/MT5/terminal sanity check | none | stdout | `uv run python scripts/verify_env.py` |

**One-off migrations** (idempotent, dry-run by default): `fix_broker_time_offset.py` (shift pre-fix broker-server bars to UTC), `fix_risk_config_floor.py` (raise stored `maxPositionPct` to the code default), `migrate_risk_config.py` (release the old notional ceiling, drop stale `atrPeriod`), `migrate_weekend_config.py` (flatten before the broker's 21:00 UTC Friday close), `migrate_exit_judge.py` (enable the bounded Jev exit judge), `purge_aggregator_h4.py` (delete the tick-aggregator's UTC-epoch-grid H4 rows — the dry run at 2026-10-26 counted **~121 gold / ~118 `USDX.` contaminating rows** that still need `--apply` + a re-backfill of the purged range; refuses `--apply` when the server offset is 4h-aligned; **pre-migration H4 rows are indistinguishable from broker rows and cannot be repaired by this script** — handle those manually if they surface).

---

## 6. Results & artifacts

**Collection:** `backtest_runs` (`backend/app/db/collections.py:23`), index on `startedAt` desc (`collections.py:104`); `_id` is the run id (hex uuid) — unique by construction. Document model: `backend/app/backtest/repository.py:40-89`.

| Field | Content |
|---|---|
| `params` | the `BacktestParams` exactly as received (camelCase) |
| `strategyParams` | the resolved `StrategyParams` sidecar (ema/rsi/level/atr/risk-reward/exit-shape/filters/session bands + `allowLongs`/`counterTrendEnabled`) — `runner.py:1025-1062` |
| `costs` | `{spreadUsd, slippageUsdPerSide, commissionUsdPerSide}` actually used |
| `blockedWindows` | explicit no-trade windows |
| `provenance` | `method`, `decision_core`/`fusion_proxies` (fixed_fusion), bar counts + `maxTime` per timeframe, `historyFrom`/`historyTo`, `fetchFrom` (warm-up window), `backfill` report, `config_hash`, `duplicate_of`, `holdout`, `oos`, `phase` during backfill |
| `status` / `progress` / `startedAt` / `finishedAt` | lifecycle |
| `stats` | the contract `BacktestStats` (8 fields) |
| `equityCurve` / `drawdownCurve` | `[{t, equity, drawdownPct}]`, downsampled to `max_points` |
| `trades` | `[{direction, lots, entry, exit, sl, tp, openedAt, closedAt, pnl, rMultiple, outcome, session, mfe, mae, riskInputs{equityAtEntry, atr, slDistance, lots, kellyFraction, kellyPctApplied}}]` — **never** `agentRunId` |
| `error` | `{code, message}` when failed |

**Where the UI reads it.** `frontend/src/api/real/rest.ts:111-123` (`POST/GET/DELETE /api/backtests`), state in `frontend/src/store/backtest.ts` (2 s poll; merges server history with the session's full runs), rendered by `frontend/src/views/BacktestView.tsx` (coverage line from `provenance.historyFrom/To`, holdout panel from `provenance.holdout`). The UI polls the REST API — it never reads Mongo directly.

**Comparing runs.** Same inputs? Compare `provenance.config_hash`; equal hash + `duplicate_of` set ⇒ a re-run duplicate, excluded by `deduplicated_corpus` (`runner.py:811-822`). In-sample vs out-of-sample: `provenance.holdout.in_sample` vs `.out_of_sample` (boundary is a fixed calendar date, not a fraction of the window). OOS spread: `provenance.oos` (p5…p95, per-path max drawdowns). Trade drill-down: `trades[].riskInputs`.

---

## 7. Live/backtest parity — and the differences you must preserve

| Parity test | Pins |
|---|---|
| `backend/tests/test_backtest_parity.py:448` `test_parity_wednesday_setup_and_sizing` | direct per-bar window assembly vs the Backtrader path produce **identical** `DecisionRecord`s bar-for-bar |
| `backend/tests/test_backtest_parity.py:467` `test_parity_friday_flatten_closes_sim` | the weekend flatten fires identically on both paths |
| `backend/tests/test_backtest_parity.py:485` `test_parity_h4_decoy_bar_opening_at_trigger_hidden` | H4/H1 bars enter the window **only once closed** by the trigger M15 close (`_closed_upto`, `bt_strategy.py:179`); the old open-time rule would leak the forming bar's close into the detector |
| `backend/tests/test_backtest_parity.py:540` `test_backtrader_imports_are_isolated_to_adapter_and_strategy` | **only** `adapter.py` and `bt_strategy.py` may import `backtrader` (plan §4 hard rule) |
| `backend/tests/test_live_parity.py:212-379` | per-rule live↔backtest parity: regime gate, exhaustion gate, structure-reversal gate, level gate, counter-trend path |
| `backend/tests/test_exit_variants.py` | exit-shape levers (break-even, partial TP, R bookkeeping) |
| `backend/tests/test_backtest_wiring.py` | Kelly sizing from simulated closes, gates 1-4 threading, session windows, trailed-stop exit booking, one shared breakeven basis |
| `backend/tests/test_backtest_dedup.py` | dedup corpus + fixed-holdout provenance shape |
| `backend/tests/test_backtest_runner.py` | lifecycle: happy path, failure, cancel, `ConcurrencyBusy` |
| `backend/tests/test_backtest_stats.py`, `test_backtest_repository.py`, `test_routes_backtest.py` | stats math, legacy-error coercion, HTTP error mapping |

**Known, intentional differences — preserve them:**

| Difference | Where | Note |
|---|---|---|
| ATR trailing and SL/TP resolve on **closed-bar** highs/lows; intrabar excursions are not simulated | `bt_strategy.py:26-29` | Mildly optimistic on stop-outs |
| When one bar touches both SL and TP, **SL wins** (conservative tie-break) | `bt_strategy.py:28-29` | Do not "fix" it |
| One simulated position at a time | `bt_strategy.py:32-34` | A setup on the bar a position closes is not opened |
| Backtest falls back to `default_gold_spec()`; live reads the real broker spec | `runner.py:196-212` | Contract size (1 lot = 100 oz) is the fact that matters |
| Risk gate 1 (kill-switch / manual pause) is structurally N/A in simulation — passed as `paused=False` | `bt_strategy.py:661-664` | Kept explicit so the call mirrors live |
| `blocked_hours_utc` is enforced by the **backtest** entry gate only; live is not wired | `sweep_sessions.py:36-39` | Promoting it is a separate, explicit decision |
| MAE/MFE windows are **not identical**: the backtest measures over `[signal-bar open, exit-bar open]`; live (`lifecycle._excursions`) over the M15 bars overlapping `[entry wall-time, exit wall-time]` (start floored to the M15 boundary, a boundary exit excludes the following bar) so the backtest starts one M15 bar earlier — for the same geometry **live MAE/MFE sit slightly lower** | `runner.py:704`; `live/lifecycle.py:1585-1637` | Do not diff them row-for-row |
| Backtest sizes on live *simulated* equity (base + realized + open mark) and the run's own Kelly window; the live spot-check sizes on flat equity | `bt_strategy.py:585`, `live_spot_check.py:19-22` | Expected, non-fatal diff in the spot-check |
| `forecaster_only` needs an injected forecast stream; live calls TimesFM for real | `runner.py:954-962` | Backtests never call an LLM |

**Live wiring:** weekend flatten / Friday cutoff / Sunday reopen come from `RiskConfig`, not `Settings`; scheduler cutoffs and lifecycle trailing/weekend resolve at wiring time (restart needed). Risk config otherwise resolves **per trade**.

---

## 8. Common failures — symptom → cause → fix

| Symptom | Cause | Fix |
|---|---|---|
| `422` "…has no stored M15 history for XAUUSD-VIP" | Cache-only run over an unseeded range | `uv run python scripts/seed_recent_history.py --days 30` (or `pull_full_history.py`), or set `autoBackfill: true` with MT5 running |
| Run `failed`, `error.code = "NO_BARS"` | No M15 inside the run window | Widen the range / seed history (`runner.py:1300`) |
| Run `failed`, `error.code = "INSUFFICIENT_HISTORY"` | Missing H1/H4 context, or fewer than 51 H4 bars (regime floor) and no broker / truncated backfill | Seed H4 back to 2024-02-20; run the backend with MT5 connected so backfill can fill the gap (`runner.py:1301-1319`) |
| `503` "backtest store unavailable: …" | MongoDB down | Start `mongodb://localhost:27017` (db `gold_trading`); scripts print "No M15 history for …" when the DB is empty |
| `422` "forecaster_only backtests require a forecast stream…" | Method B needs real TimesFM output, not wired into the engine | Use `scripts/evaluate_forecast.py`; or `detector_only` |
| `409` "another backtest run is already queued or running" | Single-flight cap | Wait, or `DELETE /api/backtests/{id}`. In scripts, `await runner.wait_for(...)` before the next variant |
| `409` on cancel | The run is terminal — immutable | Nothing to cancel; read the result |
| MT5 script fails / `(-10005, 'IPC timeout')` | Terminal mid-update, or not running/logged in | Restart the terminal, wait, retry with backoff. `mt5_session.py` retries init 5× / 10 s |
| Broker history stops early | Terminal `MaxBars` = 100 k caps one request | Scripts page in 50 k chunks (`pull_full_history.py:53-60`); `MAX_PAGES = 100` bounds the walk |
| Live pipeline returns `outcome=pass, reason="llm-unavailable"` | No `AI_GATEWAY_API_KEY` (or deprecated `OPENROUTER_API_KEY`) in `backend/.env` | Set `AI_GATEWAY_API_KEY` and **restart the backend**. 0 tokens spent, the run is still recorded (`backend/app/services/pipeline.py:960-974`) |
| `run_pipeline_once.py` fails immediately | Same missing key / no stored history | Set the key; seed history |

---

## 9. Safe-change workflow (7 steps)

1. **Change one param or rule.** Behaviour knobs live in `app/strategy/params.py`, risk knobs in `app/risk/*`. New knobs default to **today's behaviour** (`None`/`False`/`off`) so live is unchanged until an operator opts in — the repo's stated invariant (`docs/strategy/improvement/06-IMPLEMENTATION-REPORT.md:189-191`). Never re-declare `WEEKEND_FLAT`/`FRIDAY_CUTOFF` in `Settings`; read `RiskConfig`.
2. **Unit tests.** Add/extend a test in `backend/tests/` for the new rule (`test_exit_variants.py` for exit shape, `test_live_parity.py` for detector rules). Run `uv run pytest -q`, `uv run ruff check app tests`, `uv run mypy app` from `backend/`. Never edit `tests/conftest.py`.
3. **Sweep on a fixed range.** Run the relevant script with an explicit `--from`/`--to` (never a drifting default) over history you have already validated, e.g. `uv run python scripts/sweep_exits.py --from 2024-02-20 --to 2026-10-08`.
4. **CPCV / OOS gate.** Read the OOS distribution (mean R, P5), PBO and DSR — not peak PnL — and apply the handoff §7 gates. For a risk change also run `scripts/mc_risk.py` and require **P95 maxDD < 30 % and ruin < 1 %**.
5. **Holdout check.** The fixed holdout (`2026-07-01 .. 2026-12-31`) must not be worse than the baseline's `provenance.holdout.out_of_sample`, and must not be used to *choose* variants.
6. **Parity test.** Add the live↔backtest parity test for the new rule and keep the backtrader isolation test green — the rule must work identically through `bt_strategy.py` and in `app/live/*`.
7. **Only then consider live.** Flip the default (or the `RiskConfig` field) in a separate, explicit change, wire it live if it is not live-wired yet, restart the backend, re-run the spot-check, and update `docs/strategy/remediation-plan.md` + the improvement docs with the numbers — results are reported as **distributions**, not single numbers.

---

## 10. Canonical reference set

| Document | What it holds | Read it when |
|---|---|---|
| `docs/strategy/improvement/06-IMPLEMENTATION-REPORT.md` | The **latest end-to-end empirical results**: what shipped per phase (`:13-108`), detector-filter sweep with PBO/DSR (`:112-122`), direction asymmetry (`:124-132`), meta-filter negative result (`:134-136`), MC risk sizing (`:138-146`), Phase-3 exit sweep (`:148-172`), verification status (`:177-186`) | You need the current numbers before proposing a change |
| `docs/handoffs/strategy-improvement-handoff.md` | The **validation gates** (§7, `:76-85`), guardrails (§8, `:87-94`), repo commands (§9), and the full empirical findings log incl. the complete Phase-3 exit-sweep table (§12, `:128+`) | You must judge whether a change passes "done" |
| `docs/plans/2026-10-18-live-fixes-and-winrate.md` | The newest **live-side** evidence: the 7-trade sample, the payoff/win-rate sweep showing 70 % WR loses money (`:57-68`), stop-width and time-stop findings, the conditional time-stop plan | You are changing risk, exits, or the time stop; also the honest answer on win-rate targets |
| `docs/strategy/improvement/05-IMPLEMENTATION-ROADMAP.md` | The phased plan with per-phase **exit criteria** and file map (`:9-132`) | You are planning a change and need the intended order |
| `docs/operations/broker-facts.md` | Measured spread/commission/depth and the History Depth table | You are changing `costs.py` defaults or a history window |
| `docs/operations/testing-guide.md` | Full manual QA procedure | You are doing end-to-end manual verification |
| `docs/plans/phase-3-risk-backtest.md` | The original engine contract (plan §8-§13) the code still cites | You need the design intent behind a module |

**Local conventions to honour:** gold symbol is `XAUUSD-VIP` (not `XAUUSD`); DXY is `USDX.` (the trailing dot is significant); MT5 is Windows-only; single-flight ⇒ 409 is expected; restart the backend after any `backend/.env` change; never commit `.env`, tokens, or passwords.
