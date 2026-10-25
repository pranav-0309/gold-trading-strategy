# Phase 2 — Backend Foundation

Plan for building Phase 2 per `docs/product/implementation-roadmap.md`, implementing the contract
defined in `frontend/src/api/contract.ts`, against the broker facts in `docs/operations/broker-facts.md`.

This phase builds **plumbing only**: MT5 connectivity, bar aggregation, MongoDB persistence,
the FastAPI/WebSocket skeleton, config, and auth. No risk engine, no backtesting, no AI, no
execution loop — those are Phases 3–5 and must find their seams ready here.

---

## 1. Goal & Verify

**Roadmap goal:** Core backend infrastructure — MT5 connectivity, MongoDB persistence, and the
FastAPI service skeleton.

**Roadmap verify:** a script connects to live MT5 demo and streams ticks into MongoDB; the API
serves real OHLC data for the chart contract; unit tests pass on connector edge cases
(disconnect, symbol missing, market closed).

**Deliberate deviation from the roadmap wording:** the roadmap says API routes should initially
return "DB data or stubs". Per operator decision, Phase 2 registers **only routes backed by real
Phase 2 data**. Routes whose data is produced by Phases 3–4 (`/trades`, `/agent-runs`,
`/backtests`) are **not registered** in Phase 2; the Phase 1 frontend keeps serving those from its
mock layer until Phase 6. Rationale: no route ever returns fabricated data, and no stub has to be
deleted later.

---

## 2. Locked Decisions (Phase 2)

| Decision | Choice | Rationale |
|---|---|---|
| MT5 access from async app | **Dedicated MT5 worker thread** | MT5 IPC is blocking and the terminal is one shared session; one owner thread serializes all calls. |
| MongoDB driver | **PyMongo `AsyncMongoClient`** (pymongo ≥ 4.9) | Native async; Motor is end-of-life. |
| Realtime transport | **Native FastAPI WebSocket + JSON** | Emits the contract's `StreamEvent` envelopes verbatim; no new frontend dependency. |
| Dashboard auth | **`POST /auth/login` → signed bearer token** | Maps onto the existing login screen; all API routes + WS handshake require it. |
| Auth token | **Signed, time-limited** (HMAC via stdlib, `exp` claim) | Stateless, survives restart, no server-side session store. |
| Price storage | **Aggregated bars + capped raw ticks** | Bars serve charts/backtest/TimesFM; raw ticks allow recent exact replay. |
| Raw tick retention | **TTL = 90 days (~3 months)** | Operator-chosen bound; revisitable later without schema change. |
| Bar hierarchy source | **Ticks → M1 (in-process) → aggregate to M5/M15/H1/H4** | One live feed, exact control of bar boundaries, all levels from one source. |
| Ingestion host | **Inside FastAPI lifespan** | One process to launch; stops with the API. |
| Route scope | **Data-backed routes only** | See §1 deviation. |
| History | **No backfill in Phase 2**; a manual recent-window seed script | Reconciles "no backfill" with the chart-serve verify. Full pull is Phase 3. |
| MongoDB runtime | **Existing local Windows `MongoDB` service** (`localhost:27017`) | Already running; matches the local-dev-machine target. |
| Contract auth | **Extend `frontend/src/api/contract.ts` now** (additive only) | One shared contract from the start; UI wiring is Phase 6. |

---

## 3. Scope Boundary

**Phase 2 delivers:** MT5 connector (behind an interface), bar aggregation, MongoDB schema +
repositories, live ingestion pipeline, FastAPI app with data-backed routes, WebSocket broadcaster
scaffold, config service with version log, `.env` auth, structured logging + health, a manual seed
script, and the additive contract extension.

**Phase 2 does NOT deliver** (seams are prepared, behaviour is not): position sizing / Kelly /
risk gates (Phase 3), NautilusTrader / backtest runner (Phase 3), TimesFM (Phase 4), news
ingestion (Phase 4), LangGraph agents (Phase 4), the trading loop and trade-lifecycle management
(Phase 5), equity-curve snapshotting (Phase 5), frontend mock removal (Phase 6).

**Phase 2 limitations to state openly in code docs and the plan:**
- `drawdownPct` is measured against a **persisted peak equity** (see §9). Full drawdown semantics
  arrive with the Phase 3 risk engine.
- `position_update.closed` is **best-effort**: MT5 positions are polled and diffed; the matching
  closed deal is read from MT5 history when available (see §11).
- No `agent_event` is ever emitted in Phase 2 (no agents exist).
- `ticks_ohlc` contains only seeded recent history + bars accumulated live, not full broker depth.

---

## 4. Backend Module Layout

```
backend/
├── app/
│   ├── main.py                  # App factory, lifespan (DB + MT5 + ingestion wiring), routers
│   ├── settings.py              # pydantic-settings Settings loaded from .env
│   ├── logging_setup.py         # Structured logging config + request-id context
│   ├── timeutil.py              # Single MT5→UTC normalization point
│   ├── db/
│   │   ├── client.py            # AsyncMongoClient lifecycle (connect/close, ping)
│   │   ├── collections.py       # Collection-name constants + index creation
│   │   ├── models.py            # Pydantic doc models (Candle, TickDoc, Position…)
│   │   └── repositories.py      # Typed async accessors (OHLC, ticks, runtime state…)
│   ├── broker/
│   │   ├── base.py              # BrokerClient Protocol, domain types, error taxonomy
│   │   ├── mt5_worker.py        # The single worker thread: command queue + tick poll + reconnect
│   │   ├── mt5_client.py        # BrokerClient impl that marshals calls onto the worker
│   │   ├── symbols.py           # Broker symbol map (XAUUSD-VIP, USDX.) + contract metadata
│   │   └── fake.py              # In-memory BrokerClient for tests
│   ├── market/
│   │   ├── aggregator.py        # Pure tick→M1→M5/M15/H1/H4 aggregation (no IO)
│   │   ├── ingestion.py         # asyncio task: consume ticks, aggregate, persist, fan out
│   │   └── bar_warmup.py        # Rebuild in-progress bars from MT5 bars on connect
│   ├── services/
│   │   ├── account.py           # Account summary math + peak-equity tracking
│   │   ├── config_service.py    # Risk config load/save + diff → config_versions
│   │   ├── runtime_state.py     # System state (running/paused), peak equity, day baseline
│   │   └── broadcaster.py       # WS pub/sub fan-out (per-client queues)
│   └── api/
│       ├── deps.py              # Auth dependency, DB/broker/state providers
│       ├── auth.py              # Login endpoint + token issue/verify
│       ├── routes_health.py
│       ├── routes_account.py
│       ├── routes_positions.py
│       ├── routes_history.py
│       ├── routes_config.py
│       ├── routes_control.py    # Kill switch / resume
│       └── ws.py                # /ws/stream endpoint
├── scripts/
│   ├── seed_recent_history.py   # Manual recent-window seed + M5 depth measurement
│   └── (existing Phase 0 scripts)
└── tests/
    ├── test_aggregator.py
    ├── test_broker_errors.py
    ├── test_auth.py
    ├── test_account.py
    ├── test_config_service.py
    ├── test_timeutil.py
    ├── test_routes_*.py
    └── conftest.py              # Test DB + FakeBroker fixtures
```

**Hard rule:** nothing outside `app/broker/` may `import MetaTrader5`. Everything else depends on
the `BrokerClient` protocol and domain types in `app/broker/base.py`.

---

## 5. MT5 Connector

### 5.1 Worker-thread model

A single `Mt5Worker` thread owns the terminal for the process lifetime. It:

1. Runs an initialization loop with the Phase 0 retry/backoff behaviour (5 attempts, ~10s, honour
   `MT5_TERMINAL_PATH`, skip login when credentials are absent, fall back to the terminal's
   logged-in account — reuse the Phase 0 approach).
2. Pulls **command** objects off a thread-safe queue, executes them against `MetaTrader5`, and
   resolves a `concurrent.futures.Future` for each.
3. Runs a **tick poll loop** on a timer (MT5 has no push API) that detects new ticks and hands them
   to a thread-safe outbound queue for the ingestion task.

The async side (`mt5_client.py`) awaits worker futures without blocking the event loop, so FastAPI
handlers and the ingestion task share one serialized MT5 session safely.

### 5.2 Command surface (BrokerClient protocol)

Describes the operations the rest of the system may request — no more:

| Operation | Purpose | Notes |
|---|---|---|
| `connect` / `shutdown` | Lifecycle | Called by lifespan; idempotent. |
| `ensure_symbol(symbol)` | Select hidden symbols | `USDX.` is hidden by default → `symbol_select`. |
| `symbol_info(symbol)` | digits, point, contract size, tick value, volume min/step | Gold: digits 2, point 0.01, contract 100. |
| `account_info()` | balance, equity, margin, currency | Feeds account service. |
| `positions()` | Open positions with ticket, volume, price_open, sl, tp, time, profit, swap | Feeds positions route + snapshots. |
| `deals_by_time(from, to)` | Closed deals for a window | Feeds best-effort close detection + daily P&L fallback. |
| `rates_from_pos(tf, count, start)` | Bar history | Chunked < 100k (terminal MaxBars). |
| `tick_poll(interval_ms)` | New-tick detection | Internal; pushes to outbound queue. |
| `order_send_market(...)` | Market entry with SL/TP | Wrapper written now; only kill-switch/Phase 5 use it. |
| `close_position(ticket)` | Market-close one position | Used by kill switch. |
| `last_error()` | Error surfacing | Mapped into the error taxonomy. |

Domain types cross the boundary as plain dataclasses/pydantic models (`Bar`, `TickData`,
`PositionData`, `AccountData`, `SymbolSpec`) — MT5 named tuples never leak.

### 5.3 Errors, reconnect, and edge cases

A single error taxonomy in `base.py`: `BrokerUnavailable`, `BrokerAuthError`, `SymbolMissing`,
`SymbolNotSelected`, `MarketClosed`, `OrderRejected`, `TransientIpcError`.

| Condition | MT5 symptom | Behaviour |
|---|---|---|
| Terminal mid-LiveUpdate | `initialize()` → `(-10005, 'IPC timeout')` | Retry with backoff; ingestion keeps running, marks MT5 unhealthy. |
| Terminal closed | IPC failure on any call | Worker flips to reconnecting; health endpoint reports degraded; ingestion idles. |
| Symbol absent | `symbol_info` → None | Raise `SymbolMissing`; fail fast at startup with a clear message. |
| Symbol hidden (`USDX.`) | info present, `visible == False` | `symbol_select` then re-check. |
| Market closed | no new ticks; possibly stale `symbol_info_tick` | Tick poll detects no change and emits nothing; not an error. |
| Order rejected | `retcode != DONE` | Raise `OrderRejected` with retcode + comment. |

All of these are unit-tested via `fake.py` (§16), matching the roadmap verify.

### 5.4 Symbol map and time normalization

- Gold: `XAUUSD-VIP` (plain `XAUUSD` does not exist). DXY: `USDX.` (trailing dot — `USDX`/`DX` are
  unrelated instruments; never substitute).
- `symbols.py` holds the role→symbol mapping and reads live contract metadata from `symbol_info`
  at connect (never hardcode digits/point/contract size into logic).
- `timeutil.py` is the **single** conversion point. The broker's stamp base is verified empirically
  at startup (compare a fetched bar's epoch and a tick's epoch against `datetime.now(UTC)`) and the
  result logged; all stored timestamps are UTC. `ticks_ohlc.time` is Unix **seconds** (contract
  `Candle.time`); tick documents keep a BSON `datetime` for the TTL index plus epoch ms (contract
  `Tick.timestamp`).

---

## 6. Bar Aggregation

`app/market/aggregator.py` is **pure logic, no MT5/Mongo imports** — so it is trivially unit-tested
and reused unchanged by Phase 3's backtest feed.

- Input: normalized ticks (bid used as the price series; volume = tick count).
- Builds **M1** as the base bar; aggregates M1 → M5 / M15 / H1 / H4.
- Alignment uses the UTC epoch boundary (`floor(ts / tf_seconds) * tf_seconds`), matching
  `TIMEFRAME_SECONDS` in `contract.ts` so the frontend's `formingCandle` slots in exactly.
- Emits completed bars only when a boundary is crossed; exposes the current forming bar per
  timeframe. Handles: first tick, gap/weekend jump (bar closed immediately), no-tick bar
  (carry-forward or skip — chosen policy documented and tested), out-of-order/duplicate ticks.
- **Warm-up** (`bar_warmup.py`): on connect, fetch recent M1 bars from MT5 and seed the M1..H4
  accumulators so the current bars are correct immediately after a restart, instead of starting
  mid-bar from zero.

---

## 7. MongoDB Data Layer

Database name from `MONGODB_URI` (e.g. `gold_trading`). Collections below; index creation is
idempotent and runs at startup.

| Collection | Purpose | Key fields | Indexes |
|---|---|---|---|
| `ticks_ohlc` | All aggregated bars, incl. M1 | `symbol`, `timeframe`, `time` (unix s, bar open), `open/high/low/close`, `volume` | unique `(symbol, timeframe, time)`; `(timeframe, time)` for range reads |
| `ticks_raw` | Raw bid/ask ticks (recent replay) | `symbol`, `ts` (BSON UTC, TTL field), `epochMs`, `bid`, `ask` | TTL on `ts` = 90 days; `(symbol, ts)` |
| `predictions` | Schema created now; written in Phase 4 | `timestamp`, `symbol`, forecast, quantiles, agent refs, final signal | `(timestamp)` |
| `trades` | Schema created now; written in Phase 5 | `entry/exit time & price`, `lots`, `sl`, `tp`, `rationale`, `pnl`, `riskInputs`, `outcome`, `agentRunId` | `(closedAt)`, `(openedAt)`, `(agentRunId)` |
| `equity_curve` | Schema created now; written in Phase 5 | `timestamp`, `balance`, `equity`, `openExposure`, `drawdownPct` | `(timestamp)` |
| `agent_logs` | Schema created now; written in Phase 4 | `runId`, `agent`, `input`, `output`, `latencyMs`, `model` | `(runId)`, `(timestamp)` |
| `config_versions` | Risk/strategy parameter history | `changedAt`, `diffs[]`, `reason` | `(changedAt)` |
| `runtime_state` | Singleton operational doc | `_id='runtime'`, `systemState`, `pausedAt`, `pausedReason`, `peakEquity`, `dayBaseline`, `dayKey` | `_id` |

Notes:
- Bars are **upserted** on `(symbol, timeframe, time)`, so re-seeding and warm-up are idempotent.
- `ticks_raw` uses a **TTL index** (`expireAfterSeconds = 90*86400`) per the operator's 3-month
  retention — changeable later by editing one index definition, no schema migration.
- Collections whose writers are later phases are **created (with indexes) now**, so Phase 4/5 do
  not need DDL work and the audit-trail shape is frozen early.
- `trades` / `agent_logs` / `predictions` / `equity_curve` document models live in `models.py` and
  mirror the contract types exactly, so Phase 3–5 writers and the Phase 6 readers agree by
  construction.

---

## 8. Ingestion Pipeline

`app/market/ingestion.py` — one asyncio task started in the lifespan, stopped cleanly on shutdown.

Flow:

1. Consume ticks from the worker's outbound queue (bounded).
2. Normalize via `timeutil`; feed the aggregator.
3. Persist: append raw tick to `ticks_raw`; upsert each completed bar (M1→H4) to `ticks_ohlc`.
   Writes are batched/coalesced to avoid a Mongo round-trip per tick.
4. Fan out to the broadcaster: a `tick` event per tick; the forming + last-completed M5 candle and
   account snapshot on the snapshot cadence (§11).
5. Track ingestion health metrics: last tick time, bars written, queue depth → exposed on `/health`.

Cadence (configurable via settings): tick poll ~250 ms; raw tick persistence batched; account /
position snapshot emission ~2 s (matching the mock stream the frontend already renders).

Startup order in the lifespan: DB connect + indexes → MT5 worker connect → symbol select →
bar warm-up → start ingestion → start broadcaster → yield → stop ingestion → worker shutdown →
DB close. A failure in the MT5 step degrades (API still serves DB data and `/health` reports it)
rather than preventing boot, except a genuinely missing gold symbol which fails fast.

---

## 9. Runtime State & Account Service

`services/runtime_state.py` — the single owner of mutable operational state, persisted to
`runtime_state` so it survives restart:

- `systemState` (`running` / `paused`), `pausedAt`, `pausedReason`.
- `peakEquity` — running max of equity, for `drawdownPct`.
- `dayBaseline` + `dayKey` — equity at the start of the current server day, for `dailyPnl`. Chosen
  over deal-summing because it is robust to MT5 deal-history quirks.

`services/account.py` maps MT5 + runtime state onto the contract's `AccountSummary`:

| Field | Derivation |
|---|---|
| `balance`, `equity` | `account_info()` |
| `openRiskPct` | Σ over open positions of `abs(entry − sl) × contract × lots ÷ equity × 100` (positions without SL contribute 0; documented) |
| `dailyPnl` | `equity − dayBaseline` |
| `drawdownPct` | `(peakEquity − equity) ÷ peakEquity × 100`, floor 0 |
| `dailyLossCapPct`, `drawdownGatePct`, `openRiskCapPct` | from the current `RiskConfig` (not hardcoded) |

`services/positions.py` (in `account.py` or split) maps MT5 positions to the contract `Position`:
ticket→`id`, type→`direction`, volume→`lots`, price_open→`entry`, sl/tp, time→`openedAt` (ms),
`profit + swap`→`pnl`, plus `currentPrice` and `pnlPct` from the latest tick/account price.

---

## 10. Config Service

`services/config_service.py` owns `RiskConfig` (contract shape, `DEFAULT_RISK_CONFIG` as the seed
doc):

- `get()` → current config (seeded with defaults on first run, stored in a `config` singleton doc
  or in `runtime_state`; one explicit location documented).
- `save(cfg, reason)` → compute field-level diffs, persist the new config, append a
  `config_versions` document (`changedAt`, `diffs[]` `{param, from, to}`, `reason`), and return the
  contract `ConfigVersion`.
- Validation via a pydantic model mirroring `RiskConfig` (ranges: percentages 0–100, `kellyFraction`
  0–1, `atrPeriod` ≥ 1, `coolingOffHours` ≥ 0) so the API rejects nonsense before it reaches Mongo.
- Config changes notify the broadcaster so control surfaces reflect new caps immediately.

---

## 11. FastAPI App, Routes & WebSocket

`app/main.py` builds the app with the lifespan, CORS for the Vite dev origin, structured logging
middleware, and routers. Route table (all under `/api`, all requiring auth except health/login):

| Method + path | Contract method | Phase 2 status |
|---|---|---|
| `POST /auth/login` | *(new — §14)* | **Real** — validates `.env` credentials, returns signed token |
| `GET /health` | — | **Real** — liveness |
| `GET /health/ready` | — | **Real** — DB ping, MT5 connected, last-tick age, ingestion queue depth |
| `GET /api/account/summary` | `getAccountSummary` | **Real** — §9 |
| `GET /api/positions` | `getPositions` | **Real** — §9 |
| `GET /api/history?timeframe=` | `getHistory` | **Real** — reads `ticks_ohlc`; timeframe validated against contract union |
| `GET /api/risk-config` | `getRiskConfig` | **Real** |
| `PUT /api/risk-config` | `saveRiskConfig` | **Real** — body `{config, reason}` → `ConfigVersion` |
| `GET /api/config-versions` | `getConfigVersions` | **Real** |
| `POST /api/kill-switch` | `triggerKillSwitch` | **Real (scoped)** — set `paused`, flatten all open positions via connector market-close, emit `system_state` |
| `POST /api/resume` | `resumeTrading` | **Real** — clear `paused` (manual re-enable), emit `system_state` |
| `WS /ws/stream` | `StreamEvent` union | **Real** — §11.1 |
| `/api/trades`, `/api/agent-runs`, `/api/backtests*` | `getTrades`, `getAgentRuns`, `startBacktest`, `getBacktestRun`, `getBacktestHistory` | **Not registered** — Phase 3/4 (§1). Frontend keeps mocks until Phase 6. |

Errors return a consistent JSON envelope (`{error: {code, message, detail?}}`); broker errors map
to `503`, validation to `422`, auth to `401`.

### 11.1 WebSocket `/ws/stream`

- Auth at handshake via `?token=` (browsers cannot set headers on `WebSocket`); reject before
  accept if invalid.
- Per-client bounded queue fed by the broadcaster; a slow client is dropped rather than stalling
  ingestion.
- Emits the contract's envelopes exactly:
  - `tick` — every polled tick.
  - `account_snapshot` — cadence ~2 s, with `account`, `formingCandle` (live M5) and
    `lastCompletedCandle` (the M5 bar that just closed, else null).
  - `position_update` — on polled position-set change; `closed` populated best-effort from MT5
    deal history when a ticket disappears (roadmap note: full lifecycle is Phase 5).
  - `system_state` — new additive event (§14) on kill switch / resume and on config-driven pause.
  - `agent_event` — **never** in Phase 2.
- Heartbeat/ping at a fixed interval; clients that fail N pings are disconnected.

---

## 12. Auth

`app/api/auth.py` + `app/api/deps.py`:

- `POST /auth/login` accepts `{username, password}`, compares against `DASHBOARD_USERNAME` /
  `DASHBOARD_PASSWORD` using `hmac.compare_digest` (constant-time), and returns
  `{token, expiresAt}`.
- Token: `base64url(payload) . base64url(HMAC-SHA256(secret, payload))` with `payload =
  {sub, iat, exp}`. Secret from `DASHBOARD_TOKEN_SECRET`; if unset, derive deterministically from
  `DASHBOARD_PASSWORD` (documented local-dev fallback, logged as a warning). TTL from
  `DASHBOARD_TOKEN_TTL_HOURS` (default 12).
- Verification dependency (`require_auth`) parses `Authorization: Bearer`, checks signature and
  `exp`, and is applied to every `/api` route; `/health` and `/auth/login` are exempt.
- WS uses the same verify function against the `token` query parameter.
- No user store, no refresh, no roles — single operator, per PRD. Token revocation is by TTL.

---

## 13. Logging & Observability

- `logging_setup.py`: structured logs (timestamp, level, logger, message, plus optional
  `request_id`, `ticket`, `symbol`, `timeframe` fields); one configurable formatter/level from
  settings; no third-party logging dependency.
- Request middleware assigns a request id, logs method/path/status/duration, and echoes the id in
  the response header.
- Domain events logged at appropriate levels: connect/reconnect, symbol select, bar flush counts,
  ingestion stalls, kill switch, config change, auth failure.
- `/health/ready` is the machine-readable summary: `{db: ok|error, mt5: ok|degraded|error,
  lastTickAgeMs, ingestionQueueDepth, barsWritten}`.

---

## 14. Frontend Contract Extension (additive)

`frontend/src/api/contract.ts` gains, without changing or removing anything:

| Addition | Shape | Purpose |
|---|---|---|
| `LoginRequest` | `{username, password}` | Login body |
| `LoginResponse` | `{token, expiresAt}` | Login result |
| `AuthApi.login(req)` | → `Promise<LoginResponse>` | New interface (or methods added to `TradingApi`) |
| `SystemStateEvent` | `{type: 'system_state', state: SystemState}` | Kill switch / resume over WS |
| `StreamEvent` union | + `SystemStateEvent` | Additive member |

Also documented in the contract header: the future real client attaches `Authorization: Bearer
<token>` to every REST call and passes `?token=` on the WS URL. No frontend component, store, or
mock file changes in Phase 2 — this is contract-only.

---

## 15. Seed Script & M5 Depth Measurement

`backend/scripts/seed_recent_history.py` (manual, operator-run, idempotent):

- Uses the same session helper style as Phase 0.
- Pulls a **recent window** (default 30 days, `--days` override) of M5, M15, H1, H4 for
  `XAUUSD-VIP` (and DXY bars for `USDX.`), chunked below the 100k MaxBars cap, and **upserts** into
  `ticks_ohlc`. Safe to re-run.
- Also **measures and reports M5 history depth** (Phase 0 measured only M15/H1/H4) and writes the
  result into `docs/operations/broker-facts.md`, since Phase 3 backtesting needs the real M5 range.
- Explicitly out of scope: pulling the full available range, and any raw-tick backfill.

Reconciliation with the roadmap: this script is what makes `GET /api/history` serve real OHLC for
the chart contract without an automatic startup network dependency and without committing Phase 2
to the full Phase 3 backfill.

---

## 16. Testing Strategy

Unit tests are pure/logic-first; IO is faked or pointed at a throwaway local test database.

| Area | Tests |
|---|---|
| Aggregator | M1 build from ticks; M5/M15/H1/H4 rollovers; boundary alignment vs `TIMEFRAME_SECONDS`; first tick; gap/weekend jump; no-tick bar policy; duplicate/out-of-order ticks |
| Connector errors | Each taxonomy case via `FakeBroker`: disconnect/IPC timeout, symbol missing, symbol hidden→select, market closed (no ticks = no error), order rejected retcode |
| Time normalization | Broker epoch vs UTC for bars and ticks; DST-free handling; ms/s correctness for contract fields |
| Auth | Login ok/bad credentials; constant-time compare path; token issue/verify; expired token rejected; tampered signature rejected; WS `?token=` accept/reject |
| Account service | `openRiskPct`, `dailyPnl` (baseline reset), `drawdownPct` (peak tracking, floor 0); caps come from config not constants |
| Config service | Diff computation (`from`→`to` per changed field); version log append; validation rejects out-of-range values; no-op save yields empty diffs |
| Runtime state | Persistence/reload of `systemState`, `peakEquity`, day baseline across a simulated restart |
| Routes | Each registered route via `httpx.AsyncClient`: shapes match the contract field-for-field, auth enforced (401 without token), timeframe validation (422), 503 mapping for broker errors |
| Repositories | Upsert idempotency on `(symbol, timeframe, time)`; TTL + unique index existence; range queries |

Test infrastructure: a `conftest.py` providing (a) a dedicated `gold_trading_test` database with
per-test collection cleanup (the local Mongo service is already running), (b) a `FakeBroker`
fixture, (c) an app fixture with auth overridden. No test requires live MT5 — the live path is a
manual smoke check (§17, build step 10).

`ruff` and `mypy --strict` clean (mypy already scoped to `app`).

---

## 17. Build Order

Each step ends with `pytest` green and the API bootable; no long broken stretches.

| # | Step | Verify |
|---|---|---|
| 1 | `settings.py`, `logging_setup.py`, `timeutil.py`; bump `pymongo>=4.9`; update `.env.example` (token secret/TTL, CORS, ingestion cadence) | Settings load from `.env`; unit tests for time normalization; `ruff` + `mypy` clean |
| 2 | `broker/base.py` taxonomy + domain types; `symbols.py`; `fake.py` | Error-taxonomy and symbol-map unit tests pass against the fake |
| 3 | `mt5_worker.py` + `mt5_client.py` (command queue, tick poll, reconnect/backoff) | Live smoke: connect, account_info, positions, chunked rates for `XAUUSD-VIP`; `USDX.` select works |
| 4 | `market/aggregator.py` (pure) + thorough tests; `bar_warmup.py` | Aggregator boundary/gap/no-tick tests pass; warm-up reproduces the current MT5 bar from recent M1 |
| 5 | `db/client.py`, `collections.py`, `models.py`, `repositories.py` | Index creation idempotent against the local service; upsert idempotency + range-query tests pass |
| 6 | `market/ingestion.py` wired into a lifespan skeleton (`main.py`) | Script/step: live ticks land in `ticks_raw`; completed bars appear in `ticks_ohlc` (roadmap verify part 1) |
| 7 | `services/runtime_state.py`, `account.py`, `config_service.py` | Account-summary and config-diff/version unit tests pass; peak equity survives a simulated restart |
| 8 | `api/auth.py`, `deps.py`, `routes_health.py`, `routes_account.py`, `routes_positions.py`, `routes_history.py`, `routes_config.py` | Route tests: contract-shaped responses, 401 without token, real OHLC served from `ticks_ohlc` (roadmap verify part 2) |
| 9 | `services/broadcaster.py`, `api/ws.py`, `routes_control.py` (kill switch/resume) | A WS client receives `tick` + `account_snapshot`; kill switch flattens + pauses and both emit `system_state`; resume restores |
| 10 | `scripts/seed_recent_history.py`; run it; manual live smoke of the full stack | Seed upserts recent M5/M15/H1/H4; M5 depth recorded in `broker-facts.md`; chart endpoint returns a populated series; connector edge cases confirmed (roadmap verify part 3) |
| 11 | Additive `contract.ts` extension; final `ruff` + `mypy --strict` + `pytest` pass | Contract still typechecks in the frontend (`npm run build`), nothing else in the frontend changed |

---

## 18. Dependencies & Environment

**Add/changed (backend `pyproject.toml`):**
- `pymongo` → `>=4.9` (AsyncMongoClient). Keep `fastapi`, `uvicorn[standard]` (supplies WebSocket
  support), `pydantic`, `pydantic-settings`, `MetaTrader5`, `python-dotenv`.
- Dev: add `httpx` (async route tests). `pytest`, `pytest-asyncio`, `ruff`, `mypy` already present.
- No new runtime dependency for auth (stdlib HMAC), logging (stdlib), or WebSockets.

**`.env` additions (and `.env.example`):**
- `DASHBOARD_TOKEN_SECRET` (falls back to a value derived from `DASHBOARD_PASSWORD` if absent —
  warning logged)
- `DASHBOARD_TOKEN_TTL_HOURS` (default 12)
- `CORS_ORIGINS` (default the Vite dev origin, e.g. `http://localhost:5173`)
- `TICK_POLL_MS` (default 250), `RAW_TICK_TTL_DAYS` (default 90), `ACCOUNT_SNAPSHOT_MS` (default
  2000)

---

## 19. Definition of Done (Roadmap Verify Mapping)

| Roadmap verify | Where satisfied |
|---|---|
| Script connects to live MT5 demo | §17 step 3 (worker + client live smoke) |
| Streams ticks into MongoDB | §17 step 6 (`ticks_raw` + `ticks_ohlc`) |
| API serves real OHLC for the chart contract | §15 seed + §17 step 8 (`/api/history`) |
| Unit tests on connector edge cases (disconnect, symbol missing, market closed) | §16, §17 step 2 |

Plus, per this plan: all registered routes return contract-shaped data under auth; the WS stream
delivers `tick` + `account_snapshot`; the kill switch round-trips pause/flatten/resume; config
changes are version-logged; `ruff`, `mypy --strict`, and `pytest` are clean; the frontend contract
extension typechecks without any other frontend change.

---

## 20. Risks & Operational Notes

- **MT5 has no push API** — ticks are polled; a sub-second poll is a deliberate trade-off. If poll
  cost proves high, raise the interval; the aggregator is unaffected.
- **Terminal LiveUpdate breaks IPC** (`-10005 IPC timeout`, recorded in `broker-facts.md`) — the
  reconnect/backoff in §5.3 is not optional; it is the normal operating condition during updates.
- **One terminal session is shared** — running other MT5 Python tools concurrently will interleave
  with this process. The worker serializes our own calls but cannot protect against external ones;
  keep other tools off the terminal while the backend runs.
- **Hedging account** (`1147396` is hedging mode) — the same symbol can be long and short at once;
  position handling must be per-ticket, never per-symbol, from the start.
- **Broker time base** is not assumed — it is verified at startup and normalized in one module; if
  the empirical check disagrees with Phase 0 notes, the check wins and `broker-facts.md` is updated.
- **`USDX.` is required for Phase 4** — ingesting it now (hidden-symbol select + bars) removes a
  Phase 4 prerequisite at near-zero cost.
- **Kill switch is real on demo** — Phase 2's kill switch genuinely market-closes open positions.
  Expected on the demo account; noted so it is never mistaken for a mock.
- **Deferred writers** — `predictions`, `trades`, `agent_logs`, `equity_curve` are schema-only in
  Phase 2. Their indexes exist; their routes do not. This is intentional and is the seam Phases 3–5
  plug into.
