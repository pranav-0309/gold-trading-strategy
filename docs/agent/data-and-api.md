# Data & API — gold-trading-strategy

The seam between MongoDB, FastAPI, the WebSocket stream and the React dashboard.
Every claim cites `path:line`. Process topology lives in `docs/agent/architecture.md`;
this file is the contract an agent must not break when adding an endpoint or a field.

`frontend/src/api/contract.ts` is the **single source of truth** for the dashboard↔backend
interface; the backend mirrors it with camelCase pydantic DTOs.

## 1. Auth

| Item | Detail |
|---|---|
| Login route | `POST /auth/login` — mounted at the **root**, not under `/api` (`backend/app/api/routes_auth.py:36`). Public: it must work before a token exists. |
| Request / response | `LoginRequest{username,password}` → `LoginResponse{token, expiresAt}` (`routes_auth.py:22-33`). `expiresAt` is Unix **ms**; the token's `exp` claim is Unix **seconds** (`backend/app/api/auth.py:92-96`). |
| Token format | `base64url(payload_json) + "." + base64url(HMAC-SHA256(secret, payload_json))`, both segments unpadded (`auth.py:3-9`, `issue_token` `auth.py:85`). Payload = `{"sub","iat","exp"}`; the signature covers the exact payload bytes, so a tampered payload fails verification (`auth.py:143`). |
| TTL | `DASHBOARD_TOKEN_TTL_HOURS`, default **12** h (`backend/app/settings.py:90`). Expired ⇒ `verify_token` raises `ValueError` ⇒ 401. |
| Signing secret | `DASHBOARD_TOKEN_SECRET`. When unset the secret is derived deterministically from `DASHBOARD_PASSWORD` and a one-time WARNING is logged (`auth.py:59-77`). Set a real secret for anything non-local. |
| Credential compare | `hmac.compare_digest` on both fields, no short-circuit; empty input ⇒ `False` (`auth.py:153-168`). |
| REST header | `Authorization: Bearer <token>` (`backend/app/api/deps.py:36`, `require_auth` `deps.py:75`). Missing/other scheme ⇒ `AuthError` ⇒ **401**. |
| WS auth | `?token=<token>` query param — the browser `WebSocket` cannot set headers (`backend/app/api/ws.py:102`). |
| WS reject | Missing/invalid token ⇒ close **before** `accept()` with code **4401** (`ws.py:42`, `:105`, `:111`); missing app context ⇒ close 1011 (`ws.py:99`). |
| Frontend 401 | Any 401 on an authed REST call fires `onUnauthorized` → `clearAuth()` + app-store logout (`frontend/src/api/real/client.ts:171`, `api/real/auth.ts:89`, `store/app.ts:211`). Login passes `auth:false`, so a login 401 means **bad credentials**, not an expired session (`client.ts:169-170`). |
| Frontend 4401 | The socket never retries a 4401; it notifies `onUnauthorized` → expired-session logout (`api/real/socket.ts:264`, `store/app.ts:212`). |
| Dev credentials | **Location only:** `DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD` in `backend/.env` (git-ignored — never print or commit it). Code fallbacks are `operator` / `change_me` (`backend/app/settings.py:81-84`); `backend/.env.example:58-59` carries the same placeholders. |
| Token storage | `localStorage` keys `xau-token` / `xau-token-expires-at` (`api/real/auth.ts:16-17`). No refresh endpoint: expiry ⇒ re-login. |

Every route except `/health`, `/health/ready` and `/auth/login` carries
`dependencies=[Depends(require_auth)]` on its router (`backend/app/main.py:1430-1442`).

## 2. MongoDB collections

16 collection constants in `backend/app/db/collections.py:12-27`; 4 fixed singleton `_id`s
at `:30-33`. Indexes are created idempotently on every boot by `ensure_indexes` (`:36`) —
there are **no migrations**, so a new index is a code change, not a migration script.

| Collection (const) | Owner module | Key document fields | Indexes / retention | Mode | Written by |
|---|---|---|---|---|---|
| `ticks_ohlc` (TICKS_OHLC) | `db/repositories.py:74` `OhlcRepository` | `symbol, timeframe, time` (unix s bar open), `open/high/low/close, volume` | unique `(symbol,timeframe,time)`; `(timeframe,time)` (`collections.py:55-59`) | append/upsert | **one writer per timeframe:** the tick ingestion writes M1/M5/M15/H1 (the tick aggregator emits **no H4**, `aggregator.py:42-44`); the live loop persists newly-closed polled **H4** through its bar sink (`LiveScheduler.bars_sink_fn` → `main._persist_polled_bars` → `OhlcRepository.upsert_bars`, `main.py:779-783`) — MT5 is the single H4 writer and its bars sit on the **broker's 4h anchor** (21/01/05/09/13/17 UTC in US summer, one hour later in US winter), not the UTC 00/04/08 grid; backfill reads it |
| `ticks_raw` (TICKS_RAW) | `db/repositories.py:225` `TickRepository` | `symbol, ts (aware UTC), epochMs, bid, ask` | **TTL** on `ts` = `RAW_TICK_TTL_DAYS`×86400 (default 90 d) (`collections.py:62`); `(symbol,ts)` | append | live ingestion only (`ingestion.py:251`) |
| `predictions` (PREDICTIONS) | `app/forecast/repository.py:53` | `timestamp` (**bar seconds**), `symbol, forecast, quantiles, setupId, runId, success, errorCode, maxBarTime…` | `timestamp` (`collections.py:65`) | append (one per inference, success *or* failure) | forecast / pipeline |
| `trades` (TRADES) | `app/live/repository.py:125` `TradeLifecycleRepository` | ticket-keyed legs: `ticket, symbol, direction, lots, entry, sl, tp, openedAt, closedAt, pnl, rMultiple, outcome, session, mfe, mae, status, lifecycle[], closeReason, method, agentRunId, riskInputs` | `closedAt`, `openedAt`, `agentRunId`, `ticket`, `(status,openedAt)` (`collections.py:67-74`) | append + update in place | **live loop only** — backtest trades are nested inside the `backtest_runs` doc |
| `equity_curve` (EQUITY_CURVE) | `app/live/repository.py:423` `EquityCurveRepository` | `timestamp, balance, equity, openExposure, drawdownPct, provenance ("live"\|"reconciled")` | `timestamp`; `(provenance,timestamp)` (`collections.py:76-78`) | append | live equity engine (throttled + broker reconcile) |
| `agent_logs` (AGENT_LOGS) | `app/agents/repository.py:161` `AgentRunsRepository` | one doc per pipeline run: `runId, triggeredAt, setup, steps[], outcome, proposal, violation, provenance, totals` | `runId`, `timestamp` (`collections.py:80-81`) | append | pipeline (`app/services/pipeline.py`) |
| `news_cache` (NEWS_CACHE) | `app/news/cache.py:195` `NewsCache` | `key` (fixed calendar key or per-query sha), `payload[]`, `fetched_at` | unique `key`; `fetched_at` desc; **deliberately no TTL** — expired rows are the last-good copy (`collections.py:84-88`) | upsert per key | news / macro path |
| `calendar_history` (CALENDAR_HISTORY) | `app/news/cache.py:195` | `key, snapshot_date, payload[], fetched_at` | unique `snapshot_date`; `fetched_at` desc (`collections.py:94-99`) | one row per UTC day (upsert) | calendar fetcher |
| `config_versions` (CONFIG_VERSIONS) | `db/repositories.py:269` | `changedAt, diffs[{param,from,to}], reason` | `changedAt` (`collections.py:101`) | append-only audit trail | `ConfigService.save` (`app/services/config_service.py:173`) |
| `runtime_state` (RUNTIME_STATE) | `db/repositories.py:388` | `systemState, pausedAt, pausedReason, peakEquity, dayBaseline, dayKey, drawdownCooldownUntil, pipelineRunId, pipelineClaimedAt` | `_id="runtime"` only (`collections.py:30`) | **singleton** (upsert) | `RuntimeStateService` (`app/services/runtime_state.py:26`) |
| `config` (CONFIG) | `db/repositories.py:246` + `config_service.py:89` | risk singleton `_id="risk"`; strategy params `_id="strategy_params"` | `_id` only | **singleton ×2** (upsert) | `ConfigService` / `StrategyParamsRepository` (`config_service.py:52`) |
| `backtest_runs` (BACKTEST_RUNS) | `app/backtest/repository.py:91` | `params, strategyParams, costs, blockedWindows, provenance, status, progress, startedAt, finishedAt, stats, equityCurve, drawdownCurve, trades, error` | `startedAt` desc (`collections.py:104`) | append + update (one doc per run, `_id` = run id) | backtest runner only |
| `llm_usage` (LLM_USAGE) | `db/repositories.py:432` | `runId, agent, model, promptVersion, promptTokens, completionTokens, totalTokens, costUsd, costSource, generationId, latencyMs, timestamp, outcome, errorCode, toolCallCount, detail` | unique `(runId,agent,timestamp)` (idempotent) + `runId,timestamp` / `timestamp` / `agent,timestamp` / `model,timestamp` (`collections.py:111-119`) | append | pipeline (`services/pipeline.py:437`) |
| `loop_state` (LOOP_STATE) | `app/live/repository.py:471` `LoopStateRepository` | `heartbeatMs, cycle, activeTickets[], inFlightSetupId, inFlightRunId, skipCount, parityMismatchCount, lastTradedSetupId, lastTradedAtMs` | `_id="loop"` only | **singleton** (upsert) | live loop supervisor |
| `primary_weights` (PRIMARY_WEIGHTS) | `db/repositories.py:410` | `mode, refreshedAt, updatedAt, weights{}, outcomes{}, window, decay, minObservations, minMultiplier, maxMultiplier` | `_id="primary"` only | **singleton** (upsert) | Phase-7 bandit (`app/bandit/service.py:76`) |
| `setup_decisions` (SETUP_DECISIONS) | `db/repositories.py:289` `DecisionRepository` | `setupId, triggeredAt, ts, symbol, timeframe, cycle, reason, gate, bias, direction, triggerPrice, atr, session, regime, rsi, touchedLevel, traded, tradeId, outcome, rMultiple, mfe, mae, timeStop*` | unique `setupId`; `triggeredAt` desc; `tradeId`; **TTL** on `ts` = 180 d (`collections.py:123-128`) | upsert per M15 scan | live loop decision log (`app/live/decisions.py:22`) — **no REST/UI surface; query Mongo directly** |

## 3. Data models

Pydantic shapes live in `backend/app/db/models.py`. Everything that crosses the wire
extends `ContractModel` (`:32-36`): `alias_generator=to_camel`, `populate_by_name=True`,
`extra="ignore"` (Mongo's `_id` and unknown keys must not break validation).

| Model | Location | Fields that matter |
|---|---|---|
| `Candle` | `models.py:44` | `time` (unix **s**, bar open), `open/high/low/close`, `volume` |
| `Tick` | `models.py:55` | `symbol, bid, ask, timestamp` (unix **ms**) |
| `Position` | `models.py:64` | `id`(=ticket str), `direction, lots, entry, sl, tp, openedAt(ms), currentPrice, pnl, pnlPct`, `method` (string\|null strategy tag — `null` for adopted/untagged legs, `models.py:78`) |
| `AccountSummary` | `models.py:81` | `balance, equity, openRiskPct, dailyPnl, dailyLossCapPct, drawdownPct, drawdownGatePct, openRiskCapPct` |
| `RiskConfig` | `models.py:164` | 4 caps + `riskPerTradePct, maxPositionPct(0-200), kellyFraction, coolingOffHours, sameDirectionLossCooldownMinutes, allowLongs (default true — false blocks long-bias setups with `long-disabled`), counterTrendEnabled (default false — enables the counter-trend structure-break path), trailingStopEnabled, atrSlMultiplier, riskReward, atrTrailMultiplier, breakEvenBufferPoints, tpGivebackArmR/R, strategyMethod, exitJudgeMode(+model/bars/…), metaFilterMode, volatilityTargetDailyPct(+min/max scale), kellyFromPwin, portfolioHeatPct, perDirectionOpenRiskCapPct, maxPositionsPerSymbol, primaryWeightMode, sessionTransition` (nested opt-in block, `SessionTransitionConfig` `models.py:124`: `enabled=false, entryTimeBroker="06:30", exitTimeBroker="07:45", minBodyAtr=0.4, slAtrMultiple=0.75, slPips=null, takeProfitR=2.0, takeProfitPips=null, entryJudgeMode="off", notifySkips=true`; pip values are x $0.01 and take precedence over the ATR/R values, and `entryJudgeMode="live"` puts the Jev entry judge on the direction with its answer stored on the decision row as `entryJudge*`). **No `atrPeriod`** — that lives in `StrategyParams` (`app/strategy/params.py`). `allowLongs`/`counterTrendEnabled` resolve **per scan** (next M15 close, no restart; `scheduler.py:795-813`). |
| `ConfigDiff` / `ConfigVersion` | `models.py:107` / `:115` | `param, from, to` (`from_` aliased); `id, changedAt, diffs[], reason` |
| `StrategyMethod` | `models.py:104` | `Literal["multi_agent","forecaster_only","detector_only","fixed_fusion"]`; default `detector_only` (the shipped deterministic one) |
| `SystemState` | `models.py:94` | `Literal["running","paused"]` |
| `TradeDoc` | `models.py:402` | `entry/exit/sl/tp/lots, direction, openedAt/closedAt(ms), pnl, rMultiple, outcome, session, mfe, mae, riskInputs, agentRunId, initialSl, ticket, symbol, setupId, status, lifecycle[], closeReason, externallyOpened, method` — `method` is a **trade tag**: `session_transition` marks the opt-in strategy and is **not** part of the `StrategyMethod` union (backtests reject it). `lots` is the **remaining open volume**: a manual partial close sets it to the broker's remainder and appends a `note` event whose reason starts `partial-close:`, so `pnl`/`rMultiple` on such a row cover the remainder only |
| `TradeLifecycleEvent` | `models.py:384` | `timestamp, kind(open\|modify\|close\|adopt\|reconcile\|note), actor(loop\|broker\|operator\|weekend\|kill-switch), price, reason, sl, tp` |
| `DecisionDoc` | `models.py:456` | `setupId, triggeredAt, ts, reason, gate, bias, direction, triggerPrice, atr, session, regime, rsi (trigger-bar RSI, now filled whenever the detector computes one — still None for forming-bar/insufficient-data/neutral-bias/no-level-touch/long-disabled), touchedLevel (the matched H1 level the trigger touched; setup rows only), traded, tradeId, outcome, rMultiple, mfe, mae, timeStop*, jevHoldProbability, closeReason` |
| `OhlcBarDoc` / `TickDoc` | `models.py:327` / `:351` | bar fields; tick `ts` is the TTL field, `epochMs` its numeric twin |
| `EquityPointDoc` | `models.py:485` | `timestamp, balance, equity, openExposure, drawdownPct, provenance` |
| `AgentLogDoc` | `models.py:501` | `runId, agent, input, output, latencyMs, model, timestamp` (per-call; the run document stores more) |
| `LlmUsageDoc` | `models.py:565` | cost-audit row (fields listed in §2) |
| `RuntimeStateDoc` | `models.py:521` | `systemState, pausedAt/Reason, peakEquity, dayBaseline, dayKey, drawdownCooldownUntil, pipelineRunId, pipelineClaimedAt` |
| `LoopStateDoc` | `models.py:595` | `heartbeatMs, cycle, activeTickets[], inFlightSetupId/RunId, skipCount, parityMismatchCount, lastTradedSetupId/AtMs` |
| `PrimaryWeightsDoc` | `models.py:545` | `mode, weights{}, outcomes{}, window, decay, minObservations, minMultiplier, maxMultiplier` |
| `PredictionDoc` | `models.py:372` | loose on purpose: `timestamp, symbol, forecast, quantiles, agentRefs, finalSignal` |
| `BacktestParams` | `app/backtest/runner.py:166` | `riskPct, kellyFraction, sessionWindows[], biasTimeframe, entryTimeframe, trailingStop, dateFrom, dateTo, atrPeriod, autoBackfill, method` |
| `BacktestRunDoc` | `app/backtest/repository.py:40` | `id, params, strategyParams, costs, blockedWindows, provenance, status(queued\|running\|complete\|failed\|cancelled), progress, startedAt, finishedAt, stats, equityCurve, drawdownCurve, trades, error{code,message}` |
| `LoginRequest` / `LoginResponse` | `app/api/routes_auth.py:22` / `:29` | the only contract shapes with no Mongo counterpart (defined in the router, not `db/models.py`) |

## 4. REST API

All routers are included in `backend/app/main.py:1430-1442`. `Auth` = bearer required.
Every error renders one envelope: `{"error":{"code","message","detail?"}}`
(`backend/app/api/errors.py:91`), with `detail` omitted when `None`.

| Router | Method | Path | Purpose | Auth | Request → Response | Notes |
|---|---|---|---|---|---|---|
| health | GET | `/health` | liveness | no | → `HealthResponse{status:"ok"}` | constant (`routes_health.py:55`) |
| health | GET | `/health/ready` | readiness report | no | → `ReadinessReport` | **always 200**; `db:"ok"\|"error"`, `mt5:"ok"\|"degraded"\|"error"`, `lastTickAgeMs, ingestionQueueDepth, barsWritten` (`routes_health.py:61-97`) |
| auth | POST | `/auth/login` | issue a bearer token | no | `LoginRequest` → `LoginResponse` | 401 `unauthorized` on bad credentials (`routes_auth.py:39-41`) |
| account | GET | `/api/account/summary` | account snapshot + risk gates | yes | → `AccountSummary` | broker read; broker failure ⇒ 503 (`routes_account.py:18`) |
| positions | GET | `/api/positions` | open positions | yes | → `Position[]` | `currentPrice` = forming M1 close, else the entry (`routes_positions.py:31-36`); the leg `method` for the strategy badges is joined from **one** `ctx.trades.list_open()` read and degrades to `null` on a read failure — never a 500 (`routes_positions.py:39-49`) |
| history | GET | `/api/history` | candles, oldest-first | yes | → `Candle[]` | query `timeframe` M5\|M15\|H1\|H4 (default M5; **M1 ⇒ 422**), `limit` 1..2000 (default 500), `before` (unix s, exclusive) (`routes_history.py:67-84`) |
| history | GET | `/api/history/meta` | bar count + time bounds | yes | → `HistoryMeta{symbol,timeframe,count,oldest,newest}` | end-of-history detection (`routes_history.py:48`) |
| config | GET | `/api/risk-config` | current risk config | yes | → `RiskConfig` | seeds `DEFAULT_RISK_CONFIG` on first run (`routes_config.py:51`) |
| config | PUT | `/api/risk-config` | persist a new config | yes | `RiskConfigUpdate{config,reason}` → `ConfigVersion` | out-of-range ⇒ 422 before the service (`routes_config.py:34-60`) |
| config | GET | `/api/config-versions` | audit trail, newest-first | yes | → `ConfigVersion[]` | `limit` default 50, max 200 (`routes_config.py:63`) |
| control | POST | `/api/kill-switch` | pause + flatten all | yes | → 200 empty | 503 + `detail: [ticket=…, …]` when a close failed — the pause still took effect (`routes_control.py:41-81`) |
| control | POST | `/api/resume` | un-pause | yes | → 200 empty | publishes `system_state` (`routes_control.py:84`) |
| loop | GET | `/api/loop/status` | scheduler state + counters | yes | → `LoopStatusResponse` | falls back to an idle "stopped" controller when the lifespan published none (`routes_loop.py:256`) |
| loop | POST | `/api/loop/start` | resume entries | yes | → `LoopStatusResponse` | **409** when already running (`routes_loop.py:204`) |
| loop | POST | `/api/loop/stop` | halt new entries | yes | `{reason: 1..280 chars}` → `LoopStatusResponse` | blank/whitespace reason ⇒ 422 (`routes_loop.py:94-105`) |
| backtests | POST | `/api/backtests` | enqueue a run | yes | `BacktestParams` → `BacktestRun` | **409** while one run is active; 422 on a bad window / empty stored M15 (cache-only runs only — `autoBackfill=true` fills gaps itself) (`routes_backtest.py:56-84`) |
| backtests | GET | `/api/backtests` | run history, newest-first | yes | → `BacktestRun[]` | summaries omit `equityCurve`/`drawdownCurve`/`trades`; `limit` default 50, max 200 |
| backtests | GET | `/api/backtests/{run_id}` | one run | yes | → `BacktestRun` | 404 unknown (`routes_backtest.py:99`) |
| backtests | DELETE | `/api/backtests/{run_id}` | cancel a queued/running run | yes | → `BacktestRun` | 404 unknown; **409** on a terminal run (`routes_backtest.py:110`) |
| agent-runs | POST | `/api/agent-runs/run` | trigger the pipeline | yes | `TriggerBody{setupId?}` → **202** `{runId,status:"pending"}` | header `Retry-After: 5`. The run is a background task (30–90 s) — poll `GET /api/agent-runs/{id}`. 409 busy; 422 `NO_SETUP` / `STALE_SETUP` (`routes_agents.py:160-252`) |
| agent-runs | GET | `/api/agent-runs` | run list, newest-first | yes | → `AgentRun[]` | query `outcome` (trade\|pass\|veto, else 422), `from`, `to`, `limit` 1..200 (default 50) |
| agent-runs | GET | `/api/agent-runs/{run_id}` | full run detail | yes | → `AgentRun` + `reason/forecastRef/provenance/totals/setupFull` | 404 unknown (`routes_agents.py:296`) |
| agent-runs | GET | `/api/predictions/latest` | latest forecast (diagnostic) | yes | → prediction doc + `id` | 404 when none stored. **`timestamp` here is bar seconds**, not ms (`routes_agents.py:309-326`) |
| ai-costs | GET | `/api/ai-costs` | per-call LLM usage ledger | yes | → `LlmUsage[]` | query `runId, agent, model, from, to, limit` (default 200, max 500). Run-scoped reads are oldest-first, otherwise newest-first (`routes_costs.py:33`) |
| ai-costs | GET | `/api/ai-costs/summary` | token/cost aggregates | yes | → `CostSummary` | query `from, to, groupBy` day\|agent\|model (else 422) (`routes_costs.py:59`) |
| ai-costs | GET | `/api/ai-credits` | AI Gateway balance | yes | → `AiCredits{balance,totalUsed,source,error}` | degraded, not an error, when the gateway is unreachable (`routes_costs.py:77`) |
| trades | GET | `/api/trades` | closed trades, newest-first | yes | → `Trade[]` | query `direction, outcome, session, from, to, limit` (default 50, max 200). `session=unknown` ⇒ 422 (`routes_trades.py:37-65`) |

## 5. WebSocket `/ws/stream`

| Item | Detail |
|---|---|
| Path / auth | `WS /ws/stream?token=<token>` (`backend/app/api/ws.py:93`, token read at `:102`). Rejected **before** `accept()` with close code **4401** when the token is missing/invalid (`:105`, `:111`); **1011** when the app context is missing (`:99`). |
| Wire format | `{"type": envelope.type, **envelope.payload}` (`ws.py:50`) — the broadcaster payload is already contract-shaped, so a tick envelope serialises to exactly the contract `TickEvent`. |
| Transport | `Broadcaster` (in-process pub/sub, `app/services/broadcaster.py:72`); each client owns a bounded queue (default 100) and **events are dropped for a slow client** rather than blocking the publisher (`:90-109`). |
| Heartbeat | **None.** No `{"type":"ping"}` frame exists; liveness is detected by `websocket.receive()` raising `WebSocketDisconnect` (`ws.py:19-22`, `:53-63`). |
| Frontend | `frontend/src/api/real/socket.ts` — `fromWireEvent` (`:96`) is the one sanctioned mapping point; unknown types are dropped, never crash (`default:` branch `:144`). Reconnect uses capped exponential backoff (`:215`). |

| `type` | Payload | Emitted by |
|---|---|---|
| `tick` | `{tick: {symbol,bid,ask,timestamp}}` | live ingestion, per drained tick (`app/market/ingestion.py:212-224`) |
| `account_snapshot` | `{account: AccountSummary, formingCandle: Candle\|null, lastCompletedCandle: Candle\|null}` | ingestion snapshot provider (`ingestion.py:312` → provider built in `app/main.py:1319-1348`), throttled by `ACCOUNT_SNAPSHOT_MS` |
| `agent_event` | `{run: AgentRun}` — one per pipeline stage, stage *i* carries `steps[:i+1]` | `app/live/events.py:162-198` (`AGENT_EVENT_TYPE` `:36`) |
| `position_update` | `{positions: Position[], closed?: {position, trade}}` — on every lifecycle transition; each `Position` carries the strategy `method` tag | `app/live/events.py:288-296` (`POSITION_UPDATE_TYPE` `:37`) |
| `system_state` | `{state: "running"\|"paused"}` | `POST /api/kill-switch` / `/api/resume` (`app/api/routes_control.py:36-38`) |
| `loop_recovered` | recovery summary payload | `app/live/recovery.py:54`, `:196-258` — **not in the contract**; the frontend drops it (`socket.ts:10-11`) |

## 6. Frontend contract

`frontend/src/api/contract.ts` is the single source of truth: *"Frontend components must
ONLY import types from this file"* (`contract.ts:11-12`). The backend mirrors it 1:1 —
camelCase pydantic DTOs (`db/models.py:32-36`) and dict-shaped responses served verbatim
(no reshaping in `api/real/rest.ts`).

| Backend shape | Contract type | Notes |
|---|---|---|
| `app/db/models.py` DTOs | `Candle` `:62`, `Tick` `:53`, `Position` `:104`, `AccountSummary` `:88`, `RiskConfig` `:342`, `ConfigVersion` `:513`, `SystemState` `:525` | camelCase on both sides; `RiskConfig` carries `allowLongs`/`counterTrendEnabled` (`:353-355`) and the optional Phase-5/7 knobs are `?` in TS (`:360-370`) |
| `app/backtest/runner.py` + `repository.py` | `BacktestParams` `:367`, `BacktestRun` `:449`, `BacktestStats` `:385`, `EquityPoint` `:396`, `BacktestProvenance` `:416` | `provenance` is a free-form dict on the wire; TS types the known keys |
| `app/live/repository.py:83` `to_contract_trade` | `Trade` `:271` | `closeReason` / `method` are optional (absent on older payloads) |
| `app/agents/repository.py:102` `to_contract_run` | `AgentRun` `:165`, `AgentStep` `:138`, `AgentRunTotals` `:182` | the run detail adds `reason/forecastRef/provenance/totals/setupFull` — typed locally as `AgentRunDetail` in `store/audit.ts:17-40` |
| `db/models.py:565` | `LlmUsage` `:198`, `CostSummary` `:244`, `CostSummaryGroup` `:235`, `AiCredits` `:256` | `CostSummary.group_by` keeps the snake_case wire name |
| WS envelopes | `StreamEvent` union `:598` = `TickEvent`/`PositionUpdateEvent`/`AgentEvent`/`AccountSnapshotEvent`/`SystemStateEvent` | `loop_recovered` is deliberately absent from the union |
| REST surface | `TradingApi` `:531`, `AuthApi` `:622`, `LoopApi` `:653` | `getAgentRun?` and `cancelBacktest?` are optional members |

`api/real/` is the only transport left — the old mock is gone (a stale comment survives at
`contract.ts:544`).

| File | Role |
|---|---|
| `api/real/client.ts` | `apiRequest<T>` (`:141`): base URL from `VITE_API_BASE_URL` (`:15`), bearer header from a registered token provider (`:144-149`), `ApiError{status,code,detail}` (`:21`). **Branch on `status`, never on the envelope `code`** (`:7-9`) — 409 means "busy" though the code is the generic `"conflict"`. |
| `api/real/auth.ts` | login + localStorage persistence + `setTokenProvider(getToken)` / `onUnauthorized(clearAuth)` wiring (`:86-89`). |
| `api/real/rest.ts` | `realTradingApi` (`:59`) and `realLoopApi` (`:136`) — one method per endpoint, `satisfies TradingApi` / `satisfies LoopApi`. |
| `api/real/socket.ts` | WS client: URL build (`:74`), envelope mapping (`:96`), reconnect/backoff (`:215`), `4401` handling (`:264`). |

| Store | Page / component | REST | WS |
|---|---|---|---|
| `store/market.ts` | LiveView | `GET /api/account/summary`, `/api/positions`, `/api/history` (per TF, limit 2000), `/api/agent-runs` | `tick`, `account_snapshot`, `agent_event`, `position_update`, `system_state` |
| `store/app.ts` | app shell + SettingsView | `POST /auth/login`, `GET`+`PUT /api/risk-config`, `GET /api/config-versions`, `POST /api/kill-switch`, `POST /api/resume` | `system_state` (mirror) |
| `store/backtest.ts` | BacktestView | `POST /api/backtests`, `GET /api/backtests`, `GET /api/backtests/{id}`, `DELETE /api/backtests/{id}` | — |
| `store/audit.ts` | AuditView (trades + runs tabs) | `GET /api/trades`, `GET /api/agent-runs`, `GET /api/agent-runs/{id}` | — |
| `store/costs.ts` | AuditView (costs tab) | `GET /api/ai-costs`, `GET /api/ai-costs/summary` | — |
| `store/credits.ts` | TopBar | `GET /api/ai-credits` | — |
| `store/connection.ts` | TopBar | — | socket status only (`lastEventAt`, `rehydratedEpoch`) |
| components (via `api/real/rest.ts` only) | `components/live/LoopStatusPill.tsx`, `components/settings/LoopControlCard.tsx` | `GET /api/loop/status`, `POST /api/loop/start`, `POST /api/loop/stop` | — |

Components never call `api/*` directly for settings; they go through `useAppStore`
(`store/app.ts:131-133`).

## 7. Settings / env

`backend/app/settings.py` → pydantic-settings over `backend/.env` (`:49`). Field names are
snake_case; env vars match case-insensitively (`MT5_LOGIN` → `mt5_login`). **An empty
string means unset** for the optional fields (`_blank_means_unset` `:344-356`); unknown env
keys are ignored. **Restart the backend after any `.env` change** — `get_settings()` is
`@lru_cache`d (`:364`).

| Area | Field | Default | Effect |
|---|---|---|---|
| db | `mongodb_uri` / `mongodb_db` | `mongodb://localhost:27017` / `gold_trading` | connection string + database name (`:76`, `:79`) |
| auth | `dashboard_username` / `dashboard_password` | `operator` / `change_me` | login credentials — placeholders, change them (`:81-84`) |
| auth | `dashboard_token_secret` | `None` | HMAC secret; derived from the password when unset, with a WARNING (`:85`, `api/auth.py:59`) |
| auth | `dashboard_token_ttl_hours` | `12` | token lifetime (`:90`) |
| auth | `cors_origins` | `http://localhost:5173` | comma-separated allowed origins (`:94`) |
| broker | `mt5_login` / `mt5_password` / `mt5_server` | `None` | account + broker; absent ⇒ use the terminal's session (`:51-58`) |
| broker | `mt5_terminal_path` | `C:\Program Files\MetaTrader 5\terminal64.exe` | terminal64.exe (`:56`) |
| broker | `mt5_symbol_gold` / `mt5_symbol_dxy` | `XAUUSD-VIP` / `USDX.` | exact broker symbols — DXY's trailing dot is significant (`:59`, `:62`) |
| broker | `mt5_server_utc_offset_hours` | `0.0` | broker clock lead over UTC, subtracted on ingress (`:65`) |
| broker | `tick_poll_ms` / `account_snapshot_ms` | `250` / `2000` | MT5 tick poll cadence / `account_snapshot` WS cadence (`:99`, `:101`) |
| broker | `raw_tick_ttl_days` | `90` | `ticks_raw` TTL (`:100`) |
| AI | `ai_gateway_api_key` / `ai_gateway_base_url` | `None` / `https://ai-gateway.vercel.sh/v1` | gateway key + base URL; pipeline runs fail without a key (`:132`, `:135`) |
| AI | `openrouter_api_key` / `openrouter_base_url` / `openrouter_timeout_s` | `None` / `https://openrouter.ai/api/v1` / `60.0` | **deprecated aliases** of the `ai_gateway_*` fields (`:120-143`) |
| AI | `agent_default_model` | `zai/glm-5.3-flash` | default model for all four agents (`:145`) |
| AI | `agent_model_technical` / `_forecast` / `_macro` / `_trader` | `None` | per-agent override; falls back to the default (`:149-171`) |
| AI | `agent_reasoning_technical` / `_forecast` / `_macro` / `_trader` | `high` | reasoning effort; blank ⇒ `high` (`:172-183`) |
| AI | `exit_judge_model` / `exit_judge_base_url` / `exit_judge_timeout_s` | `typesafe-ai/jev-1.14.0` / `https://ai-gateway.vercel.sh/typesafe` / `2.0` | Jev exit-judge transport (`:174-183`) |
| AI | `telegram_bot_token` / `telegram_chat_id` / `telegram_timeout_s` | `None` / `None` / `5.0` | trade notifications; absent credentials disable it (`:186-194`) |
| AI | `exa_api_key` / `exa_mcp_url` | `None` / default Exa endpoint | macro tool server; absent key ⇒ degraded macro path (`:198`, `:201`) |
| AI | `exa_cache_minutes` / `exa_max_results` / `exa_max_age_hours` / `exa_max_fetch_urls` | `30` / `10` / `48` / `3` | macro budget (`:208-219`) |
| AI | `macro_max_tool_iters` / `forecast_max_tool_iters` | `4` / `2` | agent tool-loop caps (`:220-225`) |
| AI | `llm_price_per_1k_prompt` / `llm_price_per_1k_completion` | `0.00015` / `0.0005` | cost estimates; must match `PRICE_PER_1K_*` in `app/llm/config.py` (`:273-278`) |
| news | `calendar_feed_url` | Faireconomy weekly JSON | calendar feed (`:228`) |
| news | `calendar_refresh_hours` / `calendar_max_age_hours` | `6.0` / `48.0` | fetch cadence / staleness flag (`:237-241`) |
| news | `calendar_block_minutes_before` / `_after` | `30` / `30` | no-trade window around high-impact releases (`:243-248`) |
| forecast | `timesfm_model_id` | `google/timesfm-3.0-pytorch` | forecast checkpoint (`:251`) |
| forecast | `timesfm_context_bars` / `timesfm_horizon_bars` / `timesfm_quantiles` | `512` / `12` / `0.1,0.5,0.9` | forecast window / horizon / quantiles (`:254-262`) |
| live | `loop_enabled` | `True` | `False` keeps the loop installed but idle; the API still works (`:311`) |
| live | `loop_poll_interval_s` | `5.0` | scheduler poll cadence (`:294`) |
| live | `loop_bar_count` / `loop_window_bars` | `300` / `200` | bars fetched per poll / retained window — the fetch must exceed the window or the H4 EMA stays cold (`:297-310`) |
| live | `max_entry_slippage_points` | `20.0` | adverse entry-slippage budget (`:315`) |
| live | `loop_stall_ms` | `30000` | heartbeat age ⇒ loop stalled (`:320`) |
| live | `broker_unavailable_halt_cycles` / `parity_mismatch_halt_count` | `3` / `3` | consecutive failures before entries halt (`:325-331`) |
| live | `parity_check_enabled` | `False` | polled-vs-stored M15 parity check; off by default (different provenance ⇒ false halts) (`:333`) |
| live | `equity_persist_interval_s` / `equity_reconcile_interval_s` / `equity_drift_warn_pct` | `5.0` / `60.0` / `1.0` | equity write cadence / broker reconcile cadence / drift warning (`:281-289`) |
| backtest | `pipeline_max_concurrent` | `1` | single-flight cap — overlaps return 409 (`:266`) |
| backtest | `backtest_max_points` | `2000` | equity-curve downsampling cap (`:107`) |
| misc | `log_level` | `INFO` | root logging level (`:105`) |

**Not settings (do not re-declare).** `WEEKEND_FLAT` / `FRIDAY_CUTOFF` are read from
`RiskConfig` (`db/models.py:201-203`); `atrPeriod` lives in `StrategyParams`
(`app/strategy/params.py`). There is **no** backtest-concurrency knob — one run at a time
by design (`settings.py:110-113`).

| Frontend env | Example | Effect |
|---|---|---|
| `VITE_API_BASE_URL` | `http://localhost:8000` | REST base URL (`api/real/client.ts:15`) |
| `VITE_WS_URL` | `http://localhost:8000` | WS base; `http://`→`ws://` and `/ws/stream` is appended (`api/real/socket.ts:68-78`) |

Vite bakes the env — **restart `npm run dev`** after editing `frontend/.env`.

## 8. Change recipes

**A. Add a REST endpoint** — 1. Backend route in the right `app/api/routes_*.py`; add `dependencies=[Depends(require_auth)]` unless it is a health/login route, and raise `ApiError` subclasses (`api/errors.py:44-88`) rather than hand-rolling an error shape. 2. Request/response model in `app/db/models.py` extending `ContractModel` (camelCase) — or in the router file when it has no Mongo counterpart (as `LoginRequest` does). 3. `frontend/src/api/contract.ts`: add the types and the `TradingApi` member (make it optional `?` if a transport may not implement it). 4. `frontend/src/api/real/rest.ts`: add the `realTradingApi` method calling `apiRequest<T>('/api/...')`, keeping `satisfies TradingApi`. 5. Consume it through a zustand store in `frontend/src/store/*.ts` (components must not call `api/*` directly). 6. Test in `backend/tests/test_routes_*.py`: 200 + body shape, 401 without a token, and the specific error status (409/404/422) you rely on.

**B. Add a WebSocket message** — 1. Emit in the owning module: `app/live/events.py` for live events, `app/market/ingestion.py` for market data, or the route itself for control events. Publish a `StreamEventEnvelope(type=..., payload=...)` (`services/broadcaster.py:30`); the payload must already be contract-shaped. 2. `frontend/src/api/contract.ts`: add the event interface and add it to the `StreamEvent` union (`:598`). 3. `frontend/src/api/real/socket.ts`: add a `case` in `fromWireEvent` (`:96`) — a missing case silently drops the event. 4. Handle it in the store that owns the state (`store/market.ts` `handleEvent` `:200`) and re-render. 5. Test the backend envelope shape and the frontend mapping (unknown types must still be dropped).

**C. Add a persisted field** — 1. `app/db/models.py`: add the field **with a default** (additive-with-default) so existing documents validate; `extra="ignore"` drops unknown legacy keys. 2. `app/db/repositories.py` (or the owning repository): read/write it. Singletons are upserted by `_id`; append collections need a new index only if you query by it. 3. `frontend/src/api/contract.ts`: add the field as optional (`?`) unless the server always sends it. 4. Render it through the store, not a direct fetch. 5. Test a repository round-trip plus a route test asserting the new key.

**D. Add a config knob** — 1. `app/settings.py`: add the field with a default; if secret-ish use `repr=False` and add it to `_OPTIONAL_FIELDS` (`:20-38`) so a blank value means unset. 2. `backend/.env.example`: document it with a placeholder. 3. Read it at the right granularity: per-trade/per-setup knobs go in `RiskConfig` (`db/models.py:164`, resolved per trade — no restart); scheduler/lifecycle cutoffs resolve at wiring (restart required). 4. If operator-visible, add it to `RiskConfig` **and** to `frontend/src/api/contract.ts` `RiskConfig` + `DEFAULT_RISK_CONFIG` (`:371`). 5. Test `backend/tests/test_settings.py` plus a config round-trip.

## 9. Invariants & gotchas

1. **`contract.ts` is the source of truth.** Components import types only from it; the backend mirrors it field-for-field. Changing one side without the other breaks the dashboard silently (the REST client does not reshape payloads).
2. **Additive only.** New response fields are additive; new request fields need defaults. `RiskConfig` and the doc models are additive-with-default on purpose, so stored configs keep validating (`db/models.py:124-126`).
3. **Auth on every non-health route.** Missing/malformed `Authorization` ⇒ 401 `unauthorized`; the WS equivalent is close 4401. Health, readiness and login are the only public routes.
4. **One error envelope.** `{"error":{"code","message","detail?"}}` for every failure, including pydantic validation (422, `detail` = the error list) and broker failures (503 `broker_unavailable`, or 503 `order_rejected` for a refused order) (`api/errors.py:91-133`). The frontend branches on the HTTP **status**, not the code.
5. **Single-flight is by design.** One backtest at a time and one pipeline run at a time ⇒ 409, never a queue. There is no concurrency knob.
6. **Timestamps are not uniform.** Bar `time` = unix **seconds**; ticks/positions/config = unix **ms**; `predictions.timestamp` = bar **seconds** (`app/forecast/repository.py:107-110`). Converting wrongly is silent.
7. **No secrets in responses.** `Settings` marks secret fields `repr=False`; tokens and credentials never appear in a payload or a log line. Never print `backend/.env`; commit only `.env.example`.
8. **Mongo is the only durable state**, and there are no migrations: indexes come from `ensure_indexes` on boot (`db/collections.py:36`). A new collection must get a constant there and an index, or it is unindexed forever.
9. **Units and symbols.** Gold is `XAUUSD-VIP`; DXY is `USDX.` with the trailing dot. The broker clock offset is applied on ingress, so every stored timestamp is true UTC.
10. **Additive WS events.** A new event type is dropped by an un-updated frontend (`socket.ts:144`) — never re-purpose an existing type string.
11. **H4 has exactly one writer.** The tick aggregator emits M1/M5/M15/H1 only (`aggregator.py:42-44`); MT5's H4 bars sit on the broker's 4h anchor (21/01/05/09/13/17 UTC in US summer, one hour later in US winter) and are persisted by the live loop's poll sink (`main.py:779-783`). `history_gaps.find_overlaps` reports interleaved grid anchors (`history_gaps.py:56-76`) and `history_backfill` warns on them; `scripts/purge_aggregator_h4.py` is the one-off cleanup for the legacy aggregator-grid H4 rows.
