# Workflows — task recipes + verification

**Audience:** an AI coding agent new to this repo. This is the "how do I safely make a change" file.
Every command, path and gate is verified against `AGENTS.md`, `backend/pyproject.toml`,
`frontend/package.json` and the code. Backend commands run from `backend/`, frontend from `frontend/`.

## 1. Pre-flight

**Read order (do not skip 1–3):** `AGENTS.md` (authoritative repo rules) → `docs/README.md` (doc index)
→ `docs/agent/README.md` (agent-doc index) → `docs/agent/architecture.md` (process map, "where to change
what") → the domain doc for your task: `docs/agent/strategy.md` (detector, params, parity) or
`docs/agent/backtesting.md` (engine, sweeps, CPCV/PBO/DSR) → `docs/operations/testing-guide.md` (manual
QA) and `docs/operations/broker-facts.md` (broker ground truth).

**The 4 commands that must pass before you claim "done"** — there is **no CI**, these *are* the gate
(`backend/pyproject.toml:32-60`):

```powershell
cd backend
uv run pytest -q              # full suite green
uv run ruff check app tests   # lint: line-length 100, py312, select E,F,W,I,N,UP,B,SIM
uv run ruff format --check app
uv run mypy app               # strict, files=["app"]
```

If you touched `frontend/`, also `cd frontend` → `npm run build` (`tsc -b && vite build`) → `npm run lint` (`oxlint`).

## 2. Repo command sheet

| # | Task | Command | Working dir |
|---|---|---|---|
| B1 | Install backend deps | `uv sync --group dev` | `backend/` |
| B2 | Run the API (dev) | `uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload` | `backend/` |
| B3 | Test | `uv run pytest -q` | `backend/` |
| B4 | Lint | `uv run ruff check app tests` | `backend/` |
| B5 | Format check | `uv run ruff format --check app` | `backend/` |
| B6 | Types | `uv run mypy app` | `backend/` |
| B7 | Script | `uv run python scripts/<name>.py` | `backend/` |
| F1 | Install frontend deps | `npm install` (once) | `frontend/` |
| F2 | Dev server (→ :5173) | `npm run dev` | `frontend/` |
| F3 | Build | `npm run build` | `frontend/` |
| F4 | Lint | `npm run lint` | `frontend/` |
| F5 | Format (writes) | `npm run format` | `frontend/` |

**Scripts** (`backend/scripts/`): `verify_env.py` (pre-flight) · `broker_history_depth.py`,
`seed_recent_history.py` / `pull_full_history.py` (data) · `check_dxy_symbol.py`, `mt5_session.py` ·
`run_pipeline_once.py` (needs `AI_GATEWAY_API_KEY`) · `live_dry_run.py` / `live_spot_check.py` /
`live_failure_drill.py` (drills) · `sweep_*.py` (grids) · `mc_risk.py` (risk gate) ·
`analyze_decisions.py`, `evaluate_forecast.py` · `session_transition_study.py` (08:30 study) ·
`st_forward_check.py` (read-only full-target-rate check for the live ST forward test; excludes
`unknown-exit` rows and flags manual partial closes) · `migrate_*.py` / `fix_*.py` (one-off, idempotent).

**Env**: `backend/.env` (pydantic-settings; blank = unset, unknown keys ignored) and `frontend/.env`
(`VITE_API_BASE_URL`, `VITE_WS_URL` = `http://localhost:8000`). **Restart the backend after any
`backend/.env` change; restart `npm run dev` after any `frontend/.env` change** (Vite bakes env).

## 3. Recipe — change a detector rule

| Step | Action | Files |
|---|---|---|
| 1 | Read the rule | `backend/app/strategy/detector.py:303` (`evaluate`); helpers `indicators.py`, `levels.py`, `candles.py`, `regime.py` |
| 2 | Add/retune the knob | `backend/app/strategy/params.py:66` (`StrategyParams`) — new field defaults to **today's behaviour** (`None`/`False`) so the parity baseline stays byte-identical |
| 3 | Validate the knob | `StrategyParams.__post_init__` (`params.py:197`) — reject bad values here, not at the call site |
| 4 | Keep it pure | `app/strategy/**` and `app/risk/**` import **no** MT5 / Mongo / FastAPI / Backtrader |
| 5 | Test | `test_detector.py` (reasons, geometry), `test_live_parity.py` (live↔backtest), `test_atr_single_source.py` |
| 6 | Prove it | `uv run python scripts/sweep_detector_filters.py --from 2024-02-20 --to 2026-10-08` (judge per §5) |

**Parity impact.** The detector is called identically by the backtest (`bt_strategy.py`) and the live
loop (`live/scheduler.py:1098-1107`); a rule present on one side only is a parity bug. Keep
`test_backtest_parity.py`, `test_live_parity.py` and the backtrader-isolation test green. **Do NOT
change** `live/scheduler.py` (it delegates) or `main.py` (wiring only), and never flip a default
without a full-history sweep.

## 4. Recipe — add/adjust a strategy parameter

Four homes, four resolution times — pick the right one.

| Home | Owns | Resolved | Default ships in |
|---|---|---|---|
| `StrategyParams` (`app/strategy/params.py:66`) | detector + exit-shape knobs | **once at wiring** (live) → **restart**; **exception:** `allow_longs` / `counter_trend_enabled` overlay per scan from `RiskConfig.allowLongs` / `counterTrendEnabled` (`LiveScheduler._resolve_strategy_params`, next M15 close — no restart); per run (backtest) | `params.py` field defaults |
| `BacktestParams` (`app/backtest/runner.py:166`) | per-run input (risk %, kelly, sessions, dates, `method`) | per run | `runner.py:169-185` |
| `RiskConfig` (`app/db/models.py`) | operator knobs (caps, trailing, weekend, cutoffs) | **per trade** (live) — next trade | `DEFAULT_RISK_CONFIG` + `PUT /api/risk-config` |
| `Settings` (`app/settings.py`) | env knobs (poll cadence, slippage budget, watchdog thresholds) | **at boot** → restart | `backend/.env` + `settings.py` |

- New knobs default to **today's behaviour** — the repo invariant (`params.py:111-115`).
- Never re-declare `WEEKEND_FLAT` / `FRIDAY_CUTOFF` in `Settings`; read `RiskConfig` (`settings.py:291-293`).
- `atr_period` has ONE source: `StrategyParams.atr_period` (`params.py:82`); `RiskConfig.atrPeriod` was deleted.
- Live params come from `resolve_strategy_params()` (`main.py:206`) → `ConfigService.get_strategy_params()`; **that repo is not wired** (`main.py:1320`), so live always runs `StrategyParams()` defaults — persisting the singleton is a separate, explicit change.
- `StrategyParams` is hashed into every run (`runner.py:259-281`) — any knob change changes the hash and defeats dedup.

**Persistence:** the resolved instance is written as the `strategyParams` sidecar on the run doc
(`runner.py:1025-1062`); `params` holds `BacktestParams` verbatim, `provenance.method` the method
(`runner.py:1118`). **Frontend surfacing** (only if an operator must edit it): add the field to
`frontend/src/api/contract.ts` (`RiskConfig` at `:319`) → `api/real/rest.ts` → `store/*.ts` → the
component; backend route `backend/app/api/routes_config.py:57`.

## 5. Recipe — run and judge a backtest

**Canonical command** (HTTP, one run at a time — body = `BacktestParams`, camelCase):

```powershell
curl -s -X POST http://localhost:8000/api/backtests -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" `
  -d '{"riskPct":0.5,"kellyFraction":0.25,"sessionWindows":["asian","london","newyork","rollover"],"biasTimeframe":"H4","entryTimeframe":"M15","trailingStop":false,"dateFrom":"2024-02-20","dateTo":"2026-10-08","atrPeriod":14,"autoBackfill":false,"method":"detector_only"}'
```

**Script form** (research, cache-only, no HTTP): `uv run python scripts/sweep_<x>.py --from <ISO> --to <ISO>`. Both forms are single-flight: a second run → **409** (`runner.py:1071-1074`).

**Result fields to read** (Mongo `backtest_runs` / `GET /api/backtests/{id}`):

| Field | Meaning |
|---|---|
| `stats` | sharpe, sortino, maxDrawdownPct, winRate, payoffRatio, totalTrades, netPnl, profitFactor |
| `provenance.holdout.in_sample` / `.out_of_sample` | fixed holdout split, window `2026-07-01..2026-12-31` (`runner.py:253-254`) |
| `provenance.oos` | OOS distribution (p5…p95, per-path max DD) |
| `provenance.config_hash` / `duplicate_of` | same inputs? `duplicate_of` set ⇒ dedup, excluded from corpus counts |
| `provenance.backfill` · `error.code` | `truncated`/`errors` ⇒ range not fully covered · `NO_BARS` / `INSUFFICIENT_HISTORY` / `VALIDATION` / `INTERNAL` |
| `strategyParams` | the exact knob instance that produced the run |

**Gates** (`docs/handoffs/strategy-improvement-handoff.md:76-85`): CPCV over the full history reporting
the **OOS distribution** (a point estimate is not evidence), **PBO** (`app/backtest/validation.py:371`),
**DSR** (`:293`), walk-forward not dramatically worse than CPCV; for any risk change also
`scripts/mc_risk.py` → **P95 maxDD < 30 % and ruin < 1 %**.

**False positives:** peak PnL is not evidence · a win-rate gain that costs payoff is not an
improvement · a grid-level PBO is not discriminative · counting a duplicate run twice inflates every
metric · a holdout used to *choose* a variant is no longer a holdout. **Reject when** PBO is high,
DSR collapses vs baseline, OOS mean/P5 is worse than baseline, the holdout is worse than the
baseline's `out_of_sample`, or the gain exists in one window only.

## 6. Recipe — change live behaviour

**Surfaces:** `backend/app/live/scheduler.py:648` (cycle order, pre-checks, scan) · `live/lifecycle.py:521`
(position management) · `live/orders.py:361` (`place_order`, revalidation `:252`) · `live/watchdog.py:71`
(halt matrix). Wiring lives in `backend/app/main.py:654`.

| Change | Restart? |
|---|---|
| `RiskConfig` edit via the API | **No** — resolved per trade |
| `Settings` / `.env` edit | **Yes** |
| `StrategyParams` edit | **Yes** (resolved at wiring, `main.py:1019`) — except the two switches mapped from `RiskConfig.allowLongs` / `counterTrendEnabled`, which apply per scan (next M15 close, no restart) |
| Scheduler cutoffs, trailing, weekend-flat | **Yes** (`main.py:219`, `:243`) |

**Safety rails (never remove):** single-flight on backtests and pipeline runs (409 is a feature) ·
`max_open_positions=1` wired explicitly (`main.py:993`) plus same-direction refusal
(`scheduler._precheck`) · kill switch (`POST /api/kill-switch`, `routes_control.py:41`) flattens and
pauses, resume is manual (`:84`) · weekend flat + Friday cutoff from `RiskConfig` · daily-loss /
drawdown / open-risk caps in `app/risk/engine.py` · entry-slippage budget · watchdog latches (gate +
parity never auto-resume, `main.py:1171-1184`).

**Observe:** backend logs (request id in `X-Request-ID`) · `GET /api/loop/status` (`routes_loop.py:270`:
state, heartbeat age, parity count, drift warning) · `GET /api/loop/start|stop` · `GET /api/positions`,
`GET /api/trades` · WS `/ws/stream?token=` (`tick`, `account_snapshot`, `position_update`, `agent_event`,
`system_state`) · Mongo `setup_decisions` (one row per M15 scan) and `trades`.
**Drills (no live money):** `scripts/live_dry_run.py --windows 12 --use-db` (detector → gate →
would-be ticket on a fake broker) · `scripts/live_spot_check.py --windows 60` (backtest vs live
detector, same bars) · `scripts/live_failure_drill.py` (MT5 disconnect / LLM timeout / stale
calendar) · `scripts/run_pipeline_once.py` (needs `AI_GATEWAY_API_KEY`).

## 7. Recipe — add or change an API field / endpoint

1. **Backend router** — `backend/app/api/routes_*.py`; a new router must be registered in `create_app` (`main.py:1430-1442`).
2. **Contract** — `frontend/src/api/contract.ts` is the **single source of truth**; components may only import types from there (`contract.ts:11-12`).
3. **REST impl** — `frontend/src/api/real/rest.ts` (server DTOs are returned as-is; no reshaping).
4. **Store** — `frontend/src/store/*.ts` (zustand; backtest polls every 2 s, `store/backtest.ts:7`).
5. **Component** — `frontend/src/components/<area>/` + `frontend/src/views/`.
6. **Test** — `backend/tests/test_routes_*.py` mounts the router on a throwaway app with `get_context` overridden (see `test_routes_backtest.py:19-27`); bearer auth runs for real.

**Additive rule.** New response fields are optional/additive (e.g. `contract.ts:453`); never remove or
rename a field the frontend already reads, and never make a new field required in a request body. A WS
event change touches **both** sides: `backend/app/api/ws.py:50` and `frontend/src/api/real/socket.ts:96`.

## 8. Recipe — frontend change

- **State lives in zustand stores** (`frontend/src/store/`): `market.ts` (live), `app.ts` (shell), `connection.ts` (WS liveness), `backtest.ts` / `audit.ts` / `costs.ts` / `credits.ts`. **Types only from `frontend/src/api/contract.ts`** — never a component-local type for a server DTO.
- **Views** — `LiveView / BacktestView / AuditView / SettingsView / LoginView`; chrome `components/shell/`, primitives `components/ui/` (shadcn), charts `components/charts/`. Alias `@` → `src/`.
- **Verify** — `npm run build` (tsc -b is strict) then `npm run lint`; restart `npm run dev` after editing `frontend/.env`.
- **What breaks** — a `contract.ts` type change breaks every importer at build time (good); a runtime DTO change *without* a contract change breaks silently at runtime — so change the contract first.

## 9. Test map (`backend/tests/`)

| Area | Test files |
|---|---|
| Detector / strategy | `test_detector.py`, `test_indicators.py`, `test_regime.py`, `test_atr_single_source.py`, `test_exit_variants.py`, `test_tp_giveback.py`, `test_trailing.py`, `test_kelly.py` |
| Risk / sessions / news | `test_risk_engine.py`, `test_session.py`, `test_cooldown.py`, `test_news_windows.py`, `test_calendar.py`, `test_calendar_snapshots.py` |
| Backtest engine | `test_backtest_runner.py`, `test_backtest_wiring.py`, `test_backtest_stats.py`, `test_backtest_repository.py`, `test_backtest_dedup.py`, `test_backtest_parity.py`, `test_validation.py` |
| Live loop | `test_live_scheduler.py`, `test_live_bars.py`, `test_live_parity.py`, `test_live_wiring.py`, `test_live_emissions.py`, `test_live_repository.py`, `test_lifecycle.py`, `test_orders.py`, `test_watchdog.py`, `test_recovery.py`, `test_equity.py`, `test_decision_log.py` |
| Broker / MT5 | `test_mt5_client.py`, `test_mt5_worker.py`, `test_broker_errors.py`, `test_broker_modify.py`, `test_timeutil.py`, `test_timeframes.py` |
| Agents / LLM | `test_agents_graph.py`, `test_agents_nodes.py`, `test_agents_fusion.py`, `test_graph_method.py`, `test_pipeline_runner.py`, `test_pipeline_parity.py`, `test_llm_client.py`, `test_llm_parsing.py`, `test_tool_loop.py`, `test_macro_tools.py`, `test_exa_tools.py`, `test_llm_costs.py`, `test_ai_demotion.py`, `test_exit_judge.py`, `test_judge_usage.py` |
| Market / data | `test_aggregator.py`, `test_ingestion.py`, `test_history_backfill.py`, `test_history_gaps_warmup.py`, `test_pull_full_history.py` |
| HTTP surface | `test_auth.py`, `test_routes_agents.py`, `test_routes_backtest.py`, `test_routes_loop.py`, `test_routes_trades.py`, `test_routes_history.py`, `test_routes_credits.py` |
| Infra / services | `test_repositories.py`, `test_services.py`, `test_settings.py`, `test_config_migrations.py`, `test_meta_model.py`, `test_meta_service.py`, `test_bandit.py`, `test_bandit_service.py`, `test_notify_telegram.py`, `test_forecast_windows.py`, `test_timesfm_service.py`, `test_evaluate_forecast.py`, `test_p06_hygiene.py`, `test_phase4_review_fixes.py`, `test_review_batch_b.py`, `test_placeholder.py` |

**"Skipped" Mongo tests.** `test_db` is function-scoped and **skips (not fails)** when MongoDB is
unreachable (`backend/tests/conftest.py:60-80`) — a run full of skips means those assertions did *not*
run: treat as *unverified*, not *green*. The DB name is unique per session, so parallel runs never
collide. `fake_broker` (`:40-50`) needs symbols registered explicitly. `asyncio_mode = "auto"`
(`pyproject.toml:59`) — no async decorators, no `event_loop` fixture.

## 10. Debugging playbook

| Symptom | First look | Command / fix |
|---|---|---|
| `409` "another backtest run is already queued or running" | `runner.py:1071-1074` | Single-flight by design — wait, or `DELETE /api/backtests/{id}`. Pipeline 409: `services/pipeline.py` + `routes_agents.py:195-202` |
| WS closes with `4401` | `backend/app/api/ws.py:42` | Missing/invalid `?token=` — a WS token is **not** an `Authorization` header. Re-login; check `DASHBOARD_TOKEN_TTL_HOURS` |
| `(-10005, 'IPC timeout')` | `backend/app/broker/base.py:220` (codes `-10005/-10004/-10003`) | MT5 mid-update → wait for the update, restart `terminal64.exe`, retry with backoff. `scripts/mt5_session.py` |
| Boot aborts "Gold symbol is missing; refusing to start" | `backend/app/main.py:1277-1283` | **Fatal.** Symbol is `XAUUSD-VIP` — terminal not logged in, symbol hidden, wrong symbol. `scripts/check_dxy_symbol.py` |
| Boots but no live prices; `/health/ready` → `mt5: "error"` | `main.py:1284-1292` | **Degraded mode** — API serves DB data, backtest auto-backfill off (`broker=None`). Readiness always answers HTTP 200; read `db`/`mt5` in the payload |
| Backtest `failed` (`NO_BARS` / `INSUFFICIENT_HISTORY`) or `422` "no stored M15 history" | `runner.py:1299-1319`, `routes_backtest.py:61-72` | Seed history (`scripts/seed_recent_history.py --days 30`, `pull_full_history.py`), or set `autoBackfill: true` with MT5 connected so backfill fills gaps |
| `mypy` failure | `backend/pyproject.toml:45-48` (strict) | Fix the annotation; do not loosen `strict`. `scipy/sklearn/lightgbm/pandas` are already `ignore_missing_imports` (`:53-55`) |
| `ruff` failure | `backend/pyproject.toml:32-43` | line-length 100, py312, MT5 import alias `mt5`. `uv run ruff format app`, then re-check |
| Frontend blank / old API URL after `.env` edit, or `npm run build` type error | Vite bakes env at start; `tsc -b` is strict | Restart `npm run dev`; fix the reported file:line — a `contract.ts` change ripples to every importer |
| Login `401` with the right password | `backend/.env` / `CORS_ORIGINS` | Fix `.env`, **restart the backend** (env is read at boot) |
| A live change "did not take effect" | resolution timing | Risk config = next trade; detector params + scheduler/lifecycle cutoffs = **restart** (`main.py:690-696`) — except `allowLongs`/`counterTrendEnabled`, which apply per scan |
| Loop is quiet | by design | Rollover (17:00–18:00 New York; 21:00–22:00 GMT in US summer, 22:00–23:00 GMT in winter), Friday cutoff, news windows, 3–15 setups/day are normal. Check `GET /api/loop/status` and `setup_decisions` reasons |

## 11. Do-not-touch list

- **`backend/tests/conftest.py`** — foundation-owned; never edit. Define extra fixtures locally (`conftest.py:1-16`).
- **Frozen evidence docs** — `docs/strategy/postmortem-2026-09-24-live-losses.md`, `docs/handoffs/strategy-improvement-handoff.md`, `docs/plans/2026-10-18-live-fixes-and-winrate.md` (§7.1). They are the record a default flip is judged against; do not rewrite them to fit a result.
- **The fixed holdout** `2026-07-01..2026-12-31` (`runner.py:253-254`) and the frozen validated defaults (e.g. `time_stop_bars=16`).
- **Domain symbols** — gold is `XAUUSD-VIP` (plain `XAUUSD` does not exist); DXY is `USDX.` (trailing dot significant; `USDX`/`DX` are different instruments). `check_dxy_symbol.py` exists to *check*, not to "fix" the config.
- **Parity defaults** — `StrategyParams()` defaults are the live↔backtest baseline. Never diverge live from backtest; never re-declare `WEEKEND_FLAT`/`FRIDAY_CUTOFF` in `Settings`.
- **Secrets** — never commit `.env`, tokens, `AI_GATEWAY_API_KEY`, `DASHBOARD_PASSWORD`; redact them from logs, tickets and screenshots. Stay on the **demo** server.
- **Import boundaries** — `MetaTrader5` only in `app/broker/mt5_worker.py`; `backtrader` only in `app/backtest/adapter.py` + `bt_strategy.py`; `langgraph` only lazily (inside functions) in `app/main.py` and `app/live/**`.

## 12. Definition of done

- [ ] `uv run pytest -q` green — and no Mongo skips you relied on.
- [ ] `uv run ruff check app tests` · `uv run ruff format --check app` · `uv run mypy app` green.
- [ ] Frontend (if touched): `npm run build` + `npm run lint` green; `contract.ts` updated.
- [ ] A test covers the new behaviour; live↔backtest parity tests still green.
- [ ] Behaviour change proven by a sweep on an explicit `--from/--to` range, judged on the OOS distribution + PBO + DSR (not peak PnL); risk changes also pass `scripts/mc_risk.py`.
- [ ] Resolution timing (per trade vs at wiring) and any restart requirement stated.
- [ ] No secrets, no `.env` committed, no default flipped without evidence.
- [ ] Docs updated (`docs/agent/*` if the map changed); results recorded as **distributions** with the run ids.
