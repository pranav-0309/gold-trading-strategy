# Architecture — gold-trading-strategy

Code-grounded map of the running system for an agent new to the repo. Every claim cites `path:line`.
Strategy semantics live in `docs/strategy/`; backtest methodology in `docs/plans/phase-3-risk-backtest.md`;
broker ground truth in `docs/operations/broker-facts.md`. This file does not duplicate them.

## 1. Process topology

One Windows host runs everything; nothing is containerised and MongoDB is a separate local service.

| # | Process / thread | Owner | Entry point | Notes |
|---|---|---|---|---|
| 1 | MetaTrader 5 terminal | external Windows app | `C:\Program Files\MetaTrader 5\terminal64.exe` (`backend/app/settings.py:18`) | Broker session. The `MetaTrader5` package is Windows-only. |
| 2 | `mt5-worker` + `mt5-ticks` daemon threads | backend process | `Mt5Worker.start()` → `backend/app/broker/mt5_worker.py:233` (threads `:238-239`) | The command thread serialises **all** MT5 IPC and resolves a `concurrent.futures.Future`; the tick thread polls `symbol_info_tick` into a bounded queue (10 000, `:54`). |
| 3 | FastAPI event loop | backend process | `uvicorn app.main:app` → `backend/app/main.py:1446` | Never blocks on MT5: `Mt5Client` marshals every call onto thread 2 via `asyncio.wrap_future` (`backend/app/broker/mt5_client.py:40`). |
| 4 | `market-ingestion` asyncio task | backend process | `IngestionPipeline.start()` → `backend/app/market/ingestion.py:130` | Drains ticks → bars → batched Mongo writes → WebSocket fan-out → account snapshots. |
| 5 | `live-loop` asyncio task | backend process | `_loop_supervisor(...)` → `backend/app/main.py:612` | recovery → poll → lifecycle → scan → equity. Crash ⇒ backoff ⇒ recovery ⇒ restart. |
| 6 | `session-transition` asyncio task | backend process | `SessionTransitionRunner` → `backend/app/session_transition/runner.py`, supervised by `_st_supervisor` (`backend/app/main.py:1048`) | Opt-in second strategy, default off; entry time configurable (live plan 08:30 broker). Built in `_wire_live_loop` **only when the live loop is enabled**; stored as `app.state.session_transition_task`; at shutdown cancelled **before** the loop task and `broker.shutdown()` (`backend/app/main.py:1436-1444`). |
| 7 | Backtest worker task | backend process | `BacktestRunner.start()` → `backend/app/backtest/runner.py:1093` | In-process asyncio task; Cerebro runs in `asyncio.to_thread` (`:1334`). No Celery. |
| 8 | MongoDB | separate service | `mongodb://localhost:27017`, db `gold_trading` (`backend/app/settings.py:76-79`) | Motor async client (`backend/app/db/client.py:19`); indexes on boot, no migrations (`backend/app/db/collections.py:36`). |
| 9 | React SPA | browser (Vite dev server) | `frontend/src/main.tsx:6` → `frontend/src/App.tsx:8` | Vite :5173, API :8000. No SSR. |
| 10 | Vercel AI Gateway | external HTTP | `backend/app/llm/client.py:149` (`/chat/completions`) | Base `https://ai-gateway.vercel.sh/v1` (`backend/app/settings.py:135`); the `openrouter_*` fields are deprecated aliases. |
| 11 | Exa MCP | external MCP/HTTP | `ExaMCPToolExecutor` → `backend/app/news/exa_tools.py:304` | Macro-agent tool server; endpoint `backend/app/settings.py:201`. Absent key ⇒ degraded macro path. |
| 12 | TimesFM 3.0 | in-process (torch) | `TimesfmForecaster` → `backend/app/forecast/timesfm_service.py:79` | Only torch-touching module; `timesfm`/`torch` imported lazily. Checkpoint `google/timesfm-3.0-pytorch` (`backend/app/settings.py:251`). |
| 13 | Telegram Bot API | external HTTP | `TelegramNotifier` → `backend/app/notify/telegram.py:43` | Built only when bot token + chat id are set (`:97`). Absent ⇒ no notifications. |
| 14 | Economic calendar feed | external HTTP | `fetch_calendar_payload` → `backend/app/news/calendar.py:172` | `nfs.faireconomy.media` weekly JSON (`backend/app/settings.py:228`); Mongo-cached, last-good copy served when stale. |

**Symbol facts (do not "fix").** Gold is `XAUUSD-VIP` (`backend/app/settings.py:60`); plain `XAUUSD` does
not exist on this broker. DXY is `USDX.` — the trailing dot is part of the symbol (`:63`). The broker clock
offset `MT5_SERVER_UTC_OFFSET_HOURS` is subtracted on ingress so every timestamp shares true UTC
(`:65-73`, `backend/app/broker/mt5_worker.py:205`).
## 2. Backend map (`backend/app`)

| Folder | Responsibility | Key files → public API |
|---|---|---|
| `main.py` (root) | App factory + lifespan; the single wiring point | `create_app` `:1412` (routers `:1430-1442`, CORS, `RequestIdMiddleware` `:124`); `lifespan` `:1256`; `_wire_live_loop` `:654`; `_loop_supervisor` `:610`; `resolve_strategy_params` `:204`; `lifecycle_config_from_risk` `:219`; `scheduler_cutoffs_from_risk` `:243`; `build_trade_gates` `:251`; `refresh_loop_status` `:551`; `observe_loop_watchdog` `:500` |
| `settings.py` (root) | pydantic-settings over `backend/.env`; blank = unset; unknown keys ignored | `Settings` `:41`; `get_settings` `:364`; `reset_settings_cache` `:370`; `cors_origin_list` `:358` |
| `api/` | HTTP + WebSocket surface, error envelopes, auth | `deps.py`: `AppContext` `:39`, `get_context` `:59`, `require_auth` `:75`. `auth.py`: `issue_token` `:85`, `verify_token` `:125`. `errors.py`: `ApiError` `:44`, `register_error_handlers` `:159`. `ws.py`: `ws_stream` `:93`. `routes_loop.py`: `LoopController` `:140`. `routes_agents.py`: `trigger_agent_run` (202) `:160`. `routes_backtest.py`: `start_backtest` `:56`. `routes_health.py`: `readiness` `:61` |
| `broker/` | The only broker surface; MT5 is imported nowhere else | `base.py`: `BrokerClient` protocol `:152`, error taxonomy `:18-72`, `map_mt5_error` `:240`. `mt5_client.py`: `Mt5Client` `:45` (runs the boot-time clock check in `connect()`, exposes `clock_offset()`). `clock.py`: `check_clock_offset` / `ClockOffset` — a >20-min drift from `MT5_SERVER_UTC_OFFSET_HOURS` is logged and Telegrammed once at boot. `symbols.py`: `SymbolMap` `:24`, `SymbolRegistry` `:47`. `fake.py`: `FakeBroker` `:65` (tests) |
| ↳ `broker/mt5_worker.py` | | `Mt5Worker` `:181` (2 daemon threads, `submit` `:279` command queue, `drain_ticks` `:268`), `Mt5Health` `:113`, `Mt5Api` protocol `:59`, `health()` `:259`, `clock_skew_s()` (raw server stamp, only trusted when the quote advances) |
| `market/` | Tick→bar aggregation, ingestion loop, history backfill | `ingestion.py`: `IngestionPipeline` `:88`, `IngestionStats` `:62`. `aggregator.py`: `BarAggregator` `:79`, `CompletedBar` `:43` — emits **M1/M5/M15/H1 only** (no H4: MT5 is the single H4 writer, `_ALL_TIMEFRAMES` `:42-44`). `bar_warmup.py`: `warm_up` `:55` (seeds M1/M5/M15/H1 — no H4). `history_backfill.py`: `HistoryBackfillService` `:79`, `BackfillReport` `:63`. `history_gaps.py`: `find_missing_intervals` `:18`, `find_overlaps` `:56` (interleaved grid anchors) |
| `db/` | Mongo access; the only layer that speaks BSON | `client.py`: `connect_db` `:19`, `get_database` `:42`. `collections.py`: name constants `:12-33`, `ensure_indexes` `:36`. `models.py`: `RiskConfig`, `DEFAULT_RISK_CONFIG`, `RuntimeStateDoc`, `OhlcBarDoc`, `LlmUsageDoc` |
| ↳ `db/repositories.py` | | `OhlcRepository` `:74` (`upsert_bars` `:80`, `get_range` `:112`), `TickRepository` `:225`, `ConfigRepository` `:246`, `ConfigVersionRepository` `:269`, `DecisionRepository` `:289`, `RuntimeStateRepository` `:388`, `PrimaryWeightsRepository` `:410`, `LlmUsageRepository` `:432` |
| `services/` | Cross-cutting orchestration: config, runtime state, pipeline, broadcast | `config_service.py`: `ConfigService` `:112` (`get` `:131`, `get_strategy_params` `:149`, `save` `:163`), `StrategyParamsRepository` `:89`. `runtime_state.py`: `RuntimeStateService` `:26` (`load` `:41`). `broadcaster.py`: `Broadcaster` `:72`, `BroadcasterSubscription` `:37`, `StreamEventEnvelope` `:30`. `account.py`: `AccountService` `:36`. `credits.py`: `CreditsService` `:59` |
| ↳ `services/pipeline.py` | | `run_pipeline_for_setup` `:573` (the Phase-4 entry point), `PipelineSummary` `:88`, `PipelineBusyError` `:80`, `try_reserve_run_slot` `:162`, `is_pipeline_busy` `:157`, `resolve_phase4_configs_with_exa` `:201` |
| `strategy/` | Pure signal logic (no IO) | `detector.py`: `evaluate` `:303`, `Setup` `:119`, `DetectorResult` `:131`. `params.py`: `StrategyParams` `:66` (the persisted singleton). `indicators.py`: `ema` `:28`, `atr` `:63`, `adx` `:83`, `rsi` `:142`. `levels.py`: `find_levels` `:81`. `regime.py`: `Regime` `:27`, `classify_regime` `:237`. `candles.py`: rejection candles `:13`, `:24` |
| `risk/` | Sizing, gates, session windows, trailing | `engine.py`: `evaluate` `:174`, `TradeIdea` `:48`, `sl_distance_from_atr` `:62`, `tp_distance` `:67`, `open_risk_usd` `:97`, `resolve_drawdown_state` `:77`, `volatility_target_scale` `:147`. `session.py`: `session_for_timestamp` `:56`, `entry_allowed` `:90`, `is_rollover` `:49`, `should_flatten` `:109`, `BlockedWindow` `:30`. `trailing.py`: `compute_trailing_stop` `:32`. `kelly.py`: `kelly_risk_pct` `:31`. `types.py`: `Violation` `:24`, `SizingResult` `:41` |
| `backtest/` | Backtest lifecycle, Backtrader bridge, validation stats | `adapter.py`: `run_cerebro` `:138` (the only Cerebro driver), `make_feed` `:63`, `apply_costs` `:85`. `bt_strategy.py`: `GoldStrategy` `:416`, `DecisionRecord` `:109`, `sim_close_pnl` `:196`. `stats.py`: `compute_stats` `:124`, `sharpe_ratio` `:70`, `max_drawdown_pct` `:96`, `downsample_curve` `:195`. `repository.py`: `BacktestRunRepository` `:91`. `costs.py`: `CostConfig` `:49`, `round_trip_usd_cost` `:79`. `validation.py`: `combinatorial_purged_cv` `:127`, `cpcv_paths` `:207`, `deflated_sharpe_ratio` `:293`, `pbo_cscv` `:371`. `warmup.py`: `required_fetch_start` `:70` |
| ↳ `backtest/runner.py` | | `BacktestRunner` `:855` (`start` `:890`, `get` `:1120`, `list_runs` `:1127`, `cancel` `:1131`, `_execute` `:1262`, `_persist_complete` `:1366`), `BacktestParams` `:166`, `ConcurrencyBusy` `:137`, `BacktestValidationError` `:141`, `BacktestNotFoundError` `:145` |
| `live/` | The 24/5 execution loop (never imports MT5/torch/langgraph — `backend/app/live/__init__.py:3`) | `orders.py`: `place_order` `:361`, `revalidate` `:252`, `OrderProposal` `:102`, `GateSnapshot` `:129`. `events.py`: `emit_pipeline_result` `:233`, `emit_agent_events` `:201`, `build_position_update_envelope` `:287`, `build_account_snapshot_envelope` `:315`. `watchdog.py`: `Watchdog` `:71`, `WatchdogConfig` `:38`. `recovery.py`: `recover` `:129`. `equity.py`: `EquityEngine` `:128`. `bars.py`: `BarTracker` `:129`, `update_poll_state` `:71`. `decisions.py`: `DecisionLog` `:22`. `cooldown.py`: `LossCooldown` `:15`. `parity.py`: `compare_bars` `:67`, `ParityTracker` `:98`. `exit_judge.py`: `JevExitJudge` `:74`, `build_exit_judge` `:175`, `build_state` `:214`. `repository.py`: `TradeLifecycleRepository` `:125`, `EquityCurveRepository` `:423`, `LoopStateRepository` `:471` |
| ↳ `live/scheduler.py` | | `LiveScheduler` `:648`, `run_cycle` `:829`, `_scan_once` `:1066`, `_precheck` `:1613`, `SchedulerConfig` `:303`, `DecisionRecord` `:361`, `POLL_ORDER = ("M15","H1","H4")` `:120` |
| ↳ `live/lifecycle.py` | | `LifecycleManager` `:521`, `run_cycle` `:577`, `LifecycleConfig` `:376`, `CycleResult` `:436`, `TradeStore` protocol `:85` |
| `session_transition/` | Opt-in second live strategy: pure rule + async runner + Jev entry judge; **no MT5/Mongo/FastAPI/Backtrader imports of its own** — broker, store, notifier, decision log, clock and judge are all injected. It reuses the core order path (`_trade_fn` → `place_order`), lifecycle bookkeeping and Telegram, and **never writes a trade row itself** (`main.py` owns the wiring). Its legs are skipped by the live exit judge | `strategy.py` (pure): `decide_signal` (body-sign or judge-supplied side; ATR or pip SL/TP geometry), `PIP_PRICE`, `broker_hhmm_to_utc`, skip reasons `Skip`, `ST_METHOD`. `judge.py`: `JevEntryJudge` (pinned, one bounded call → `LONG`/`SHORT`/`NO_TRADE`, `None` on any failure), `build_entry_state` (causal M5 state), `entry_prompt_hash`. `runner.py`: `SessionTransitionRunner` (clock/state machine, entry via `trade_fn`, `exitTimeBroker` time exit, skip notices) |
| `agents/` | LangGraph decision graph + per-agent prompts/parsing | `graph.py`: `build_graph` `:262` (technical ∥ forecast ∥ macro → trader → [fusion] → risk), `run_pipeline` `:350`, `GraphDeps` `:69`, `PipelineRunResult` `:111`. `state.py`: `SetupBundle` `:39`, `BarBundle` `:53`, `StepRecord` `:62`, `LLMClient` protocol `:118`. `technical.py`: `run_technical` `:131`. `forecast_node.py`: `run_forecast` `:208`, `terminal_band_width` `:94`. `macro.py`: `run_macro` `:127`. `trader.py`: `run_trader` `:227`, `validate_trader_levels` `:122`. `risk_node.py`: `run_risk` `:80`, `RiskInputs` `:38`, `RiskVerdict` `:56`. `fusion.py`: `fuse_votes` `:148`, `synthesize_fixed_fusion` `:254`, `forecaster_direction` `:297`. `repository.py`: `AgentRunsRepository` `:161` |
| `llm/` | Gateway transport, prompts, output parsing | `client.py`: `OpenRouterClient` `:93` (gateway/OpenAI-compatible), `chat_json` `:121`, `ChatResult` `:60`, `LLMError`/`LLMTimeout`/`LLMProviderError` `:35-57`. `config.py`: `AgentLLMConfig` `:59`. `prompts.py`: `build_technical_prompt` `:108`, `build_forecast_prompt` `:121`, `build_macro_prompt` `:142`, `build_trader_prompt` `:156`. `parsing.py`: `parse_agent_output` `:244`, `MalformedResponse` `:32`. `tools.py`: `CalcToolExecutor` `:175`, `ToolExecutor` protocol `:49`. `fake.py`: `FakeLLM` `:51` |
| `forecast/` | TimesFM windowing + inference (only module touching torch) | `timesfm_service.py`: `TimesfmForecaster` `:79`, `get_singleton` `:287`, `reset_singleton` `:315`. `windows.py`: `ForecastConfig` `:72`, `build_forecast_window` `:247`, `align_and_fill` `:184`. `interface.py`: `ForecastResult` `:72`, `ForecastWindow` `:48`, `Forecaster` protocol `:103`, `ForecastError` family `:17-41`. `repository.py`: `ForecastRepository` `:53` |
| `news/` | Economic calendar + macro headline cache | `cache.py`: `NewsCache` `:195`, `Headline` `:43`, `NewsResult` `:85`. `calendar.py`: `CalendarConfig` `:47`, `parse_calendar_payload` `:152`, `fetch_calendar_payload` `:172`, `should_refresh` `:201`, `HighImpactEvent` `:79`. `windows.py`: `evaluate_calendar` `:102`, `events_to_blocked_windows` `:82`, `WindowsConfig` `:43`. `exa_tools.py`: `ExaMCPToolExecutor` `:304`, `ExaToolConfig` `:84`. `keywords.py`: `is_gold_critical` `:45`, `is_usd_high_impact` `:51` |
| `meta/` | Learned P(win) model over decision features | `model.py`: `MetaModel` `:149`, `train_meta_model` `:230`, `size_from_pwin` `:348`, `meta_shuffled_label_gate` `:323`. `features.py`: `agent_direction` `:72`, `timesfm_direction` `:97`, `forecast_vs_technical_disagreement` `:136`. `service.py`: `MetaService` `:41`, `load_cached` `:146`, `p_win` `:159` |
| `bandit/` | Phase-7 primary-weighting bandit (size multipliers only) | `service.py`: `BanditService` `:76` (`load` `:222`, `record` `:162`). `thompson.py`: `BanditParams` `:28`, `ArmState` `:67`, `allocation` `:146`, `multipliers` `:172`, `observe` `:73`. `primary.py`: `Primary` `:19`, `classify_primary` `:27` |
| `notify/` | Trade notifications | `telegram.py`: `TelegramNotifier` `:43`, `build_notifier` `:97`, `format_trade` `:24` |

Root helpers: `timeframes.py` (`Timeframe`, `CANDLE_TIMEFRAMES`), `timeutil.py` (`now_utc`,
`utc_to_epoch_ms`), `logging_setup.py` (`configure_logging`, `log_extra`).
**Lazy-import boundary:** `services/pipeline.py` pulls `langgraph` transitively, so `app.live` and
`app/main.py` import it *inside functions* — `backend/app/main.py:542`, `backend/app/main.py:795`;
`backend/app/live/scheduler.py:50-55` documents the rule (the pipeline runner is an injected callable).

## 3. Wiring & lifespan

`create_app()` (`backend/app/main.py:1412`) does framework work only: logging, error handlers, CORS,
`RequestIdMiddleware`, 13 routers + the WebSocket router. All collaborators are built in `lifespan`
(`backend/app/main.py:1256`):

1. `connect_db` → `get_database` → `ensure_indexes` (`:1260-1262`); repositories + `ConfigService` +
   `RuntimeStateService` + `runtime.load()` (`:1264-1268`); `AccountService`, `Broadcaster`, `BarAggregator`
   (`:1269-1271`).
2. `Mt5Client(settings, [gold, dxy])` + `await broker.connect()` (`:1273-1292`).
3. `warm_up(...)` — best effort (`:1294-1298`); `BacktestRunner(...)` (`:1304-1308`); `SymbolRegistry` seeded from live specs (`:1310-1314`).
4. `IngestionPipeline` + `pipeline.start()` (`backend/app/main.py:1400`); `_wire_live_loop(...)` (`:1402`) →
   `LoopController` + the supervised loop task + the supervised `session-transition` task, stored as
   `app.state.session_transition_task` (`:1280`, created only when the live loop is enabled); publish
   **one** `AppContext` on `app.state.ctx` (`:1414`).

Shutdown reverses it: cancel the `session-transition` task → cancel the loop task → `pipeline.stop()` →
`broker.shutdown()` → `close_db` (`backend/app/main.py:1436-1458`).

### Degraded vs fatal

| Condition | Behaviour |
|---|---|
| `SymbolMissing` on the **gold** symbol | **Fatal** — DB closed, exception re-raised, process does not boot (`backend/app/main.py:1277-1283`; gold is load-bearing in `backend/app/broker/mt5_client.py:77-78`). |
| Any other `BrokerError` on connect | **Degraded** — warning, boot continues, `broker_connected=False` (`:1284-1292`); API serves DB-backed data and `/health/ready` reports `mt5: "error"` (`backend/app/api/routes_health.py:74-83`). |
| Bar warm-up failure | Non-fatal, warning only (`:1294-1298`). |
| Live-loop wiring failure | Non-fatal — controller degrades to `build_disabled_controller("loop-wiring-failed")`, API runs loop-free (`:1248-1252`). |
| MongoDB unreachable | `connect_db` is unguarded, so a Mongo failure at boot aborts the process. Once booted, `/health/ready` always answers **HTTP 200** with `db: "error"` in the payload (`backend/app/api/routes_health.py:8-13`, `:68-72`). |

### Single-flight guards (both by design, both surface as HTTP 409)

| Guard | Mechanism |
|---|---|
| One pipeline run | Sync in-process flag `_IN_FLIGHT` claimed **before** the first await (`backend/app/services/pipeline.py:139-149`) + a cross-process Mongo marker (`try_reserve_run_slot` `:162`). Overlap → `PipelineBusyError` → `ConflictError` → 409 (`backend/app/api/routes_agents.py:195-202`). `pipeline_max_concurrent != 1` is warned about and still single-flight (`:633-641`). |
| One backtest run | `await self._runs.has_active()` under a lock → `ConcurrencyBusy` → 409 (`backend/app/backtest/runner.py:1071-1073`; `backend/app/api/routes_backtest.py:75-76`). Hardcoded — there is deliberately no `backtest_max_concurrent` setting (`backend/app/settings.py:110-113`). |
| Live position cap | `max_open_positions=1` wired explicitly (`backend/app/main.py:993`); same-direction stacking additionally refused in `scheduler._precheck` (`backend/app/live/scheduler.py:1613`). |

**Config granularity (matters when editing).** Risk config resolves *per trade* (edits apply to the next
order, `backend/app/main.py:674-676`); scheduler cutoffs and lifecycle trailing/weekend values resolve *once
at wiring* and need a restart (`:676-679`, `:751`). `WEEKEND_FLAT` / `FRIDAY_CUTOFF` are never re-declared
in `Settings` — the loop reads them from `RiskConfig` (`backend/app/settings.py:291-293`). The two detector
switches on `RiskConfig` (`allowLongs`, `counterTrendEnabled`) additionally **overlay `StrategyParams`
per scan** (`LiveScheduler._resolve_strategy_params`, `backend/app/live/scheduler.py:795-813`) — they land
on the next M15 close, ≤~35 s after a save, no restart; every other detector param is still wiring-time.
The opt-in `RiskConfig.sessionTransition` block (the second live strategy, `backend/app/db/models.py:124`)
resolves through the same 30 s gate-probe cell, so its enable/times/SL-TP edits apply within ~30 s;
the broker clock offset it consumes (`MT5_SERVER_UTC_OFFSET_HOURS`) is read once at wiring and still
needs a restart.

## 4. Frontend map (`frontend/src`)

`frontend/src/api/contract.ts` is the **single source of truth for types**: components may only import
types from there (`frontend/src/api/contract.ts:11-12`). The backend implements the same shapes; the
frontend never reshapes server DTOs (`frontend/src/api/real/rest.ts:1-14`).

| Path | Responsibility | Key exports |
|---|---|---|
| `api/contract.ts` | Shared types + enums (sessions, timeframes, strategy methods, DTOs, `StreamEvent` union) | `TradingSession`, `StrategyMethod`, `Timeframe`, `Tick`, `Candle`, `AccountSummary`, `Position`, `AgentRun`, `BacktestParams`, `BacktestRun`, `RiskConfig`, `LoopStatus`, `StreamEvent`, `TradingApi`/`LoopApi` |
| `api/real/client.ts` | Authenticated fetch wrapper; base URL from `VITE_API_BASE_URL` | `apiRequest` `:141`, `ApiError` `:21`, `setTokenProvider` `:48`, `onUnauthorized` `:64` |
| `api/real/rest.ts` | REST impls of `TradingApi` + `LoopApi` (server DTOs as-is) | `realTradingApi` `:59`, `realLoopApi` `:136` |
| `api/real/socket.ts` | Native `WebSocket` client; `?token=` auth; backoff reconnect | `connect` `:281`, `disconnect` `:289`, `reconnectNow` `:300`, `subscribe` `:152`, `fromWireEvent` `:96`, `resolveStreamUrl` `:68`, `WS_UNAUTHORIZED_CODE = 4401` `:25` |
| `api/real/auth.ts` | Login + token persistence (`xau-token`, `xau-token-expires-at`) | `login` `:76`, `getToken` `:64`, `isAuthenticated` `:71`, `clearAuth` `:48`; wires `setTokenProvider` + `onUnauthorized(clearAuth)` at import `:88-89` |
| `store/market.ts` | Live state: tick, candles per timeframe, positions, account, agent runs | `useMarketStore` `:136`, `useMarketStream` `:431` (reference-counted socket) |
| `store/app.ts` | Shell state: theme, view id, system state, auth flag, kill-switch/logout | `useAppStore` `:77` |
| `store/connection.ts` | WS liveness mirror; `rehydratedEpoch` forces REST re-hydration after reconnect | `useConnectionStore` `:32` |
| `store/backtest.ts` `store/audit.ts` `store/costs.ts` `store/credits.ts` | Run list + polling (`POLL_INTERVAL_MS = 2000`); agent-run feed; AI cost + credit views | `useBacktestStore` `:65`, `useAuditStore` `:113`, `useCostsStore` `:90`, `useCreditsStore` `:45` |
| `views/` | `LiveView`, `BacktestView`, `AuditView`, `SettingsView`, `LoginView` | `frontend/src/App.tsx:8` switches `Shell` vs `LoginView` on `isAuthenticated` |
| `components/shell/` `components/live/` `components/backtest/` `components/audit/` `components/settings/` | App chrome, live panel, backtest panel, audit panel, settings panel | `Shell`, `Dock`, `TopBar`, `ConnectionBanner`; `HeroPrice`, `AccountCard`, `PositionsTable`, `AgentFeed`; `ParamsForm`, `StatsPanel`, `TradeList`; `RunsTab`, `Transcript`, `CostsTab`; `RiskEditor`, `KillSwitchCard`, `LoopControlCard` |
| `components/charts/` `components/ui/` `components/login/` `components/motion/` `lib/` | Charts, shadcn/ui primitives, login UI, GSAP motion, helpers | `PriceChart`, `EquityChart`, `DrawdownChart`; `LoginForm`; `Reveal`, `CountUp`; `lib/gsap.ts`, `lib/session.ts`, `lib/threshold.tsx`, `lib/utils.ts` |

### Data flow

1. **Auth** — `LoginView` → `auth.login()` → `POST /auth/login` → token + expiry in `localStorage`
   (`frontend/src/api/real/auth.ts:76-83`); the backend issues an HMAC token (`backend/app/api/auth.py:85`).
2. **REST** — every call carries `Authorization: Bearer <token>` (`frontend/src/api/real/client.ts:144-148`);
   a 401 clears the session via `onUnauthorized` (`:171`), and `store/app.ts` subscribes logout.
3. **WebSocket** — the browser cannot set headers, so the token rides in the query string
   (`buildStreamUrl`, `frontend/src/api/real/socket.ts:74-78`); the backend rejects a missing/invalid token
   **before** `accept()` with close code `4401` (`backend/app/api/ws.py:102-112`).
4. **Envelope** — the server sends `{"type": envelope.type, **envelope.payload}`
   (`backend/app/api/ws.py:50`); `fromWireEvent` is the single sanctioned mapping point onto the contract
   union and drops unknown types (e.g. `loop_recovered`) instead of crashing
   (`frontend/src/api/real/socket.ts:96-147`).
5. **Stores** — zustand. `useMarketStream` reference-counts one socket for N mounted views
   (`frontend/src/store/market.ts:431-438`); on reconnect `rehydratedEpoch` bumps so consumers re-fetch REST
   snapshots before trusting deltas (`frontend/src/store/connection.ts:24-27`).
6. **Env** — `VITE_API_BASE_URL` / `VITE_WS_URL` = `http://localhost:8000` (`frontend/.env`); Vite bakes env
   at start, so restart `npm run dev` after editing it.

## 5. Runtime flows

### (a) Live cycle — scheduler → bars → pipeline → risk → order → lifecycle → events

Supervised by `_loop_supervisor` (`backend/app/main.py:612`): recovery runs before the first cycle, then
`_run_forever` = `_cycle_once()` + `sleep(LOOP_POLL_INTERVAL_S)` (`:1236-1240`); five consecutive crashes ⇒
`scheduler.stop("crash-loop")` and a 30 s sleep (`:642-647`).

1. **Refresh feeds + managed tickets** — `backend/app/main.py:1122-1130`: parity cache every 12 cycles,
   calendar every 120, gate probe every 30 s (`:191`, also refreshing the method + risk cells `:1046-1048`).
   A failed `store.list_open()` sets `tickets_unavailable=True` so the position cap fails **closed**
   (`main.py:1180-1190`). The ticket list excludes `method="session_transition"` legs (`_core_tickets`,
   `backend/app/main.py:656`), so the session-transition runner keeps its own slot; its closes
   never arm the post-loss cooldown (`backend/app/live/lifecycle.py:1201`, `:1356`), while kill
   switch, Friday flatten and the 16-bar time stop still apply to its legs.
2. **Heartbeat + bar poll** — the loop marker is stamped with cycle + tickets
   (`backend/app/live/scheduler.py:854-859`), then a staggered `rates_from_pos` for M15/H1/H4
   (`POLL_ORDER` `:120`): `BarTracker` enforces closed-bar discipline, gaps become `poll_notes` (`:871-902`);
   `N` consecutive `BrokerUnavailable` cycles set the entry halt (`:929-943`). Every newly-closed bar
   batch flows through the `bars_sink_fn` seam (`:922-932`); a gap cycle promotes nothing but sends its
   closed prefix instead, because it has already advanced the anchor past the hole. Production persists
   the newly-closed polled
   **H4** bars to `ticks_ohlc` (`main._persist_polled_bars` → `OhlcRepository.upsert_bars`,
   `backend/app/main.py:779-783`) so MT5 stays the single H4 writer — M5/M15/H1 keep coming from the
   tick ingestion instead (`aggregator.py` emits no H4, `backend/app/market/aggregator.py:42-44`); the
   H4 bars land on the broker's 4h anchor (21/01/05/09/13/17 UTC in US summer, one hour later in US winter).
3. **Lifecycle pass first** — `LifecycleManager.run_cycle` (`backend/app/live/lifecycle.py`): adopt fills →
   reconcile a manual partial close (`position.volume` < leg `lots` ⇒ `record_partial_close`, remainder becomes
   the leg's lots) → resolve missing tickets → kill-switch flatten → weekend flatten → time-stop / exit judge
   (once per closed M15 bar) / near-TP give-back (every 5s poll) / trailing / break-even. The pass receives the
   quote read at **cycle start**, not the previous cycle's fold. Every
   transition emits one `position_update` (`:634`, `backend/app/live/events.py:298`).
4. **Calendar + scan + detector** — `calendar_fn` feeds the pre-check; a broken feed is a loud note, never a
   crash (`backend/app/live/scheduler.py:947-957`). The scan runs only on a newly-closed M15 bar
   (`:959-993`); the detector runs first on it — `strategy.detector.evaluate(h4, h1, m15, params,
   m15_forming=False, event_windows=...)` (`:1098-1107`) — and a raising detector is fail-closed
   (`:1108-1119`).
5. **Pre-checks + method routing** — `scheduler._precheck` (`:1143`, impl `:1613`): paused / stopped /
   entry-halted / session / calendar / gates / same-direction / position cap / duplicate setup; any hit ⇒ a
   skip row, no LLM spend. `detector_only` / `forecaster_only` then skip the LLM pipeline, `multi_agent` /
   `fixed_fusion` run the graph (`:1177-1195`).
6. **Pipeline** — injected `_pipeline_runner` → `services.pipeline.run_pipeline_for_setup`
   (`backend/app/main.py:791-817`): freeze inputs, claim the single-flight slot, build the TimesFM window,
   run the LangGraph graph (`backend/app/agents/graph.py:262-347`: technical ∥ forecast ∥ macro → trader →
   [fusion] → risk), roll up cost, persist the transcript to `agent_logs`. Outcome is `trade` / `pass` /
   `veto` — never an un-gated trade (`backend/app/services/pipeline.py:1-12`); busy ⇒ `pipeline-busy`.
7. **Risk + order** — `_trade_fn` (`backend/app/main.py:819-894`) re-reads account + positions, resolves the
   drawdown state, rebuilds the gates, then calls `place_order` (`backend/app/live/orders.py:361`):
   revalidation (`:252`) → staleness check → `order_send_market` → leg persisted. A broker fault never
   raises; it becomes a `rejected`/`failed` outcome.
8. **Equity fold, post-cycle, events** — the tick goes into `EquityEngine.on_tick` (display path only,
   `backend/app/live/scheduler.py:995-1003`); then watchdog verdict, equity persist/reconcile and status
   seams (`backend/app/main.py:1160-1234`; a stale heartbeat raises so the supervisor restarts the task,
   `:1178-1184`). Transcripts → `emit_agent_events`, outcome → `emit_pipeline_result`, both to the
   `Broadcaster` and out over `/ws/stream` (`backend/app/live/events.py:201`, `:233`).

### (b) Backtest run — route → runner → adapter/bt_strategy → stats → repository

1. **Route** — `POST /api/backtests` (`backend/app/api/routes_backtest.py:56`). Cache-only runs probe stored
   M15 and 422 if empty; with `autoBackfill` the runner fills gaps itself (`:60-72`).
2. **Validate + persist** — `BacktestRunner.start` (`backend/app/backtest/runner.py:890`) parses the range,
   rejects any combo other than `biasTimeframe='H4'` + `entryTimeframe='M15'` (`:924-930`), rejects unknown
   `method` values (`:936-945`), refuses `forecaster_only` without a forecast stream (`:954-962`), then
   claims the single-run slot and persists a `queued` doc (`:1071-1074`).
3. **Worker** — `asyncio.create_task(self._execute(...))` (`:1093`); `_execute` (`:1262`): `mark_running` →
   backfill (`:1269-1284`) → `_load_bars` (H4/H1/M15 from `ticks_ohlc`, never MT5 directly; the window is
   extended by `required_fetch_start` for warm-up) (`:1285-1286`) → `NO_BARS` / `INSUFFICIENT_HISTORY`
   (`:1299-1319`).
4. **Engine + books + stats** — `asyncio.to_thread(_execute_cerebro, ...)` (`:1334`) → `adapter.run_cerebro`
   (`backend/app/backtest/adapter.py:138`), the **only** place Backtrader is touched. Record-only mode
   (`trade_enabled=False`): `GoldStrategy` (`backend/app/backtest/bt_strategy.py:416`) steps the shared
   detector + risk engine and records sizing decisions. `_simulate` then derives trades and the equity curve
   with per-side costs (`:1370-1378`); `compute_stats` (`backend/app/backtest/stats.py:124`) applies
   per-trade breakeven thresholds (`:1385-1391`), curves are downsampled (`:1380`), and the fixed holdout /
   OOS partition follows (`:1392-1440`).
5. **Persist + poll** — `BacktestRunRepository.set_complete` / `set_failed` / `set_cancelled`
   (`backend/app/backtest/repository.py:91`; doc in `backtest_runs`, `backend/app/db/collections.py:23`).
   `GET /api/backtests/{run_id}` returns progress; `DELETE` cancels (terminal runs are immutable → 409)
   (`backend/app/api/routes_backtest.py:99-120`, `backend/app/backtest/runner.py:1131-1148`).

## 6. Where to change what

| I want to change… | Edit here | Not here |
|---|---|---|
| Live decision loop / cycle order | `backend/app/live/scheduler.py` (`run_cycle` `:829`, `_scan_once` `:1066`) | `backend/app/main.py` (wiring only) |
| Entry signal rules | `backend/app/strategy/detector.py` (`evaluate` `:303`) | `backend/app/live/scheduler.py` |
| Strategy tunables | `backend/app/strategy/params.py` (`StrategyParams` `:66`); `ConfigService` reads them, but its repo is not wired, so the persisted singleton is never read (`backend/app/main.py:1320`) — live runs `StrategyParams()` defaults plus the per-scan `allowLongs`/`counterTrendEnabled` overlay (`backend/app/live/scheduler.py:795-813`) | `Settings` |
| Sizing, gates, drawdown, daily loss | `backend/app/risk/engine.py` (`evaluate` `:174`) | `backend/app/live/orders.py` |
| Session windows / weekend flat / rollover | `backend/app/risk/session.py` | `Settings` — read from `RiskConfig` (`backend/app/settings.py:291-293`) |
| Order placement, slippage budget, revalidation | `backend/app/live/orders.py` (`place_order` `:361`) | `backend/app/broker/*` |
| Position management (trailing, BE, time stop, flatten) | `backend/app/live/lifecycle.py` (`run_cycle` `:577`) | — |
| A broker call / new MT5 operation | 1. add to the `BrokerClient` protocol `backend/app/broker/base.py:152`; 2. implement on `Mt5Worker` + `Mt5Client`; 3. map errors in `map_mt5_error` `:240` (+ the code sets `:220-226`) | never import `MetaTrader5` outside `broker/mt5_worker.py` |
| Graph shape / agent wiring | `backend/app/agents/graph.py` (`build_graph` `:262`) | `backend/app/services/pipeline.py` (orchestration) |
| Agent prompt / output parsing | `backend/app/llm/prompts.py` / `backend/app/llm/parsing.py` | — |
| Pipeline orchestration / single-flight | `backend/app/services/pipeline.py` (`run_pipeline_for_setup` `:573`) | — |
| Backtest job lifecycle | `backend/app/backtest/runner.py` | `backend/app/backtest/bt_strategy.py` |
| Backtrader strategy / exit rules | `backend/app/backtest/bt_strategy.py` (`GoldStrategy` `:416`) | `runner.py` must never import backtrader (`backend/app/backtest/runner.py:16-19`) |
| Backtest validation stats (CPCV, DSR, PBO) | `backend/app/backtest/validation.py` | — |
| Mongo collections / indexes | `backend/app/db/collections.py` | — |
| New DB access | a repository in `backend/app/db/repositories.py` | never in a route handler |
| API endpoint | `backend/app/api/routes_*.py` + register it in `create_app` (`backend/app/main.py:1430-1442`) | — |
| HTTP error shape | `backend/app/api/errors.py` | — |
| WebSocket envelope | `backend/app/api/ws.py:50` **and** `frontend/src/api/real/socket.ts:96` (both sides change together) | — |
| API type shared with the frontend | `frontend/src/api/contract.ts` (single source of truth) | any component-local type |
| REST call / UI state / panel UI | `frontend/src/api/real/rest.ts` / `frontend/src/store/*.ts` (zustand) / `frontend/src/components/<area>/` | components |
| Env var (runtime / frontend) | `backend/app/settings.py` + `backend/.env.example` / `frontend/.env` | — |
| Ops runbook / manual QA | `docs/operations/testing-guide.md`, `docs/operations/broker-facts.md` | — |
| Strategy semantics, post-mortems, research | `docs/strategy/**` | — |

## 7. Boot & verification quick reference

```bash
# backend (from backend/)  → API on :8000
uv sync --group dev
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
uv run pytest -q && uv run ruff check app tests && uv run ruff format --check app && uv run mypy app

# frontend (from frontend/) → SPA on :5173
npm install && npm run dev      # VITE_API_BASE_URL / VITE_WS_URL = http://localhost:8000
npm run build && npm run lint   # tsc -b && vite build ; oxlint
```

MongoDB `mongodb://localhost:27017` / db `gold_trading` (`backend/app/settings.py:76-79`); MT5 terminal
`C:\Program Files\MetaTrader 5\terminal64.exe` (`:18`). Health probes are public (no bearer token): `GET
/health` (constant `ok`) and `GET /health/ready` (`backend/app/api/routes_health.py:55`, `:61`) — readiness
always answers HTTP 200, so read `db` and `mt5` from the payload.

### Runtime failure modes

| Symptom | Cause | Behaviour | Where |
|---|---|---|---|
| Boot aborts; log `Gold symbol is missing; refusing to start` | `SymbolMissing` for `XAUUSD-VIP` (wrong symbol, terminal not logged in, symbol hidden) | **Fatal** — DB closed, exception re-raised, process exits | `backend/app/main.py:1277-1283`; `backend/app/broker/mt5_client.py:77-78` |
| API serves DB data but no live prices; `/health/ready` → `mt5: "error"` | Terminal down / not logged in / DXY missing | **Degraded** — boot continues, `broker_connected=False`, backtest auto-backfill disabled (`broker=None`) | `backend/app/main.py:1284-1292`, `:1304-1308`; `backend/app/api/routes_health.py:74-83` |
| `(-10005, 'IPC timeout')` in the log | Terminal mid-update → its IPC window is gone | Classified `TransientIpcError` (codes `-10005/-10004/-10003`): the live cycle backoff-and-continues, the tick thread retries. Wait for the terminal update to finish, restart it, retry with backoff. | `backend/app/broker/base.py:220`, `:255-256`; `backend/app/live/scheduler.py:885-887`; `backend/app/broker/mt5_worker.py:54-56` |
| `/health/ready` → `db: "error"`; DB-backed routes error | MongoDB down | Boot aborts if Mongo is down at startup (`connect_db` is unguarded, `backend/app/main.py:1260`); once running, readiness still answers HTTP 200 with `db: "error"` and routes surface `BrokerApiError` | `backend/app/api/routes_health.py:68-72`; `backend/app/api/errors.py:77` |

### Not verified

- The exact failure text for a dead MongoDB **at boot** was not exercised; the claim rests on `connect_db`
  being called unguarded at `backend/app/main.py:1260`.
- `app.bandit` and `app.meta.service` have no live-loop wiring found in `backend/app` (`BanditService` is
  imported only by `backend/scripts/bandit_refresh.py`; `app.meta.model.size_from_pwin` is used by
  `backend/app/risk/engine.py:351`) — treat both as offline/optional until a caller is found.
