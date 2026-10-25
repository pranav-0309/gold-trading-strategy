# Phase 5 — Live Execution Loop (demo account)

Plan for building Phase 5 per `docs/product/implementation-roadmap.md`, against the strategy
rules in `docs/product/gold-trading-strategy-prd.md`, the broker facts in `docs/operations/broker-facts.md`,
the shapes frozen in `frontend/src/api/contract.ts`, and the seams prepared by
Phases 2–4 (ingestion pipeline + `BrokerClient`, risk engine + detector + session
filter, pipeline runner + single-flight guard, broadcaster + WS envelope shapes).

This phase composes everything into the **24/5 autonomous trading loop on the MT5
demo account**: scheduler → setup detector → agent pipeline → risk gate → order →
lifecycle management → equity snapshotting, with crash recovery and a live monitor
surface. No TimesFM/prompt/agent logic changes, no backtest changes, no frontend
changes — Phase 5 is composition + lifecycle + persistence + observability.

**Operator decisions (binding for the implementer, from pre-plan questions):**

| Question | Decision | Consequence for this plan |
|---|---|---|
| Loop hosting | **Asyncio task inside the FastAPI lifespan** (same process as ingestion + API) | The loop is a supervised task owned by `lifespan` like `IngestionPipeline`; shares `AppContext`/broadcaster; stops/starts with the app. No separate process, no IPC. |
| Bar-close trigger source | **Independent MT5 poll** (roadmap-literal), not ingestion events | The scheduler polls `rates_from_pos` for M5/M15/H1/H4 closes. The plan therefore requires a parity check (§6) proving polled bars equal stored `ticks_ohlc` bars, since the loop deliberately bypasses the single-source path. |
| Overlapping setups | **Single-flight skip + log (operator-confirmed)** | Parallel pipeline runs are rejected for v1: two concurrent runs would each pass the 3%-open-risk gate against the same pre-trade snapshot and could jointly breach it, double LLM spend, and race on ticket writes. Skip + logged `setupSkipped` record; parallel is a documented future option requiring an atomic gate-claim the current engine does not have. |
| Loop control API | **Add `GET /api/loop/status` + `POST /api/loop/start\|stop`** | Observable via API long before Phase 6; start/stop is distinct from the kill-switch pause (kill-switch flattens; stop halts new entries and leaves positions under lifecycle management — §10). |
| Equity snapshot cadence | **"As fast as possible" → tick-driven live equity + throttled persistence (§8)** | True per-tick Mongo writes plus per-tick `account_info` broker calls would saturate the single MT5 worker thread and the DB. The plan honours the intent (real-time display) via in-memory per-tick equity broadcast, persisted on a short throttle + every lifecycle event + periodic broker reconciliation. |

---

## 1. Goal & Verify

**Roadmap goal:** the 24/5 autonomous trading loop on the MT5 demo account, using
the same risk gate and setup detector code paths as backtesting.

**Roadmap verify:** loop runs for several days unattended on demo; every decision
traceable end-to-end (bar close → detector → agents → gate → order); forced-failure
tests (MT5 disconnect, LLM timeout, news spike) all fail safe; backtest-vs-live
behaviour spot-check on identical recent bars.

**Phase 5 verify (concrete):** `pytest` green including the new scheduler/lifecycle/
snapshot/recovery suites (no test touches live MT5, the network, or real LLM keys —
the live path is a manual multi-day demo run, §13 final step); a dry-run mode
executes the full chain on stored bars with order placement replaced by a recorder,
and every step (bar close → detector verdict → pipeline run id → gate verdict →
ticket or veto reason) links by id in Mongo; forced-failure drills (§12) fail safe
with positions flat-or-managed and the loop alive or cleanly halted, never
half-open; a spot-check script replays identical recent bars through the Backtrader
strategy and the live detector and reports identical setup/sizing decisions.

---

## 2. Locked Decisions (Phase 5)

| Decision | Choice | Rationale |
|---|---|---|
| Host | **Supervised `asyncio` task in `lifespan`** (operator decision) | Same pattern as `IngestionPipeline`: one process, structured-logging context, shutdown ordering in one place. |
| Bar source | **Independent MT5 poll per timeframe** (operator decision) | Roadmap-literal; decoupled from ingestion so a stalled ingestion task cannot silently stall trading — at the cost of a mandatory parity check (§6). |
| Poll cadence | **Every 5s, staggered per timeframe** (configurable `LOOP_POLL_INTERVAL_S`) | M5 is the fastest decision clock (M15 entries, M5 timing refinement); 5s bounds close-detection latency well under a bar while keeping worker-thread load trivial (4 small `rates_from_pos` calls). |
| Detector identity | **Call the Phase 3 `strategy/detector.py` entry point verbatim** | Backtest-to-live parity by construction — same function, same `StrategyParams` singleton the backtest persisted. |
| Pipeline entry | **Call `services/pipeline.run_pipeline_for_setup` (Phase 4 runner), not the graph directly** | Reuses the single-flight guard, cost rollup, and `agent_logs` persistence unchanged. |
| Overlap policy | **Skip + log** (operator-confirmed, §5.4) | Fail safe under 30–90s LLM latency; no queue, no parallel runs in v1. |
| Order path | **Phase 2 `BrokerClient.order_send_market` / `close_position`, plus a new `modify_position`** (§7.1) | The base protocol has no SL/TP modify — trailing/BE cannot work without it. Additive protocol extension, implemented on `Mt5Client` + `FakeBroker`. |
| Position identity | **MT5 ticket is the key everywhere** (hedging-account aware, per Phase 3) | Lifecycle records keyed by ticket, never by symbol; long+short on XAUUSD-VIP coexist. |
| Lifecycle source of truth | **MT5 positions, reconciled each cycle; Mongo `trades` is the audit mirror** | The broker owns reality; the DB owns history. Disagreements resolve in the broker's favour and are logged as reconciliation events. |
| Equity display vs persistence | **Per-tick in-memory equity broadcast; throttled persistence** (§8) | Operator's "as fast as possible" without melting the worker thread or Mongo. |
| Weekend flatten owner | **The loop calls the Phase 3 weekend predicate; closes via the lifecycle manager** | Same predicate the backtest used; real closes instead of simulated ones. |
| Calendar source | **Phase 4 `news` cache + blocked-window list, read each cycle** | No new calendar code; the loop is the second consumer of the Phase 4 seam (risk node was the first). |
| Kill-switch relation | **Reuse Phase 2 `routes_control` + `RuntimeStateService` untouched** | The loop *reads* paused state every cycle and halts entries; it never pauses/resumes itself except via the watchdog (§9). |
| Contract changes | **Additive only: loop-status shapes; no changes to existing shapes** (§10.1) | Same discipline as Phases 2–4. |

---

## 3. Scope Boundary

**Phase 5 delivers:** the scheduler task + lifecycle ownership in `lifespan`; bar-close
polling with closed-bar discipline; detector → pipeline → gate → order chain;
`BrokerClient.modify_position` addition; trade lifecycle management (open → trailing/BE
modify → close on SL/TP/time/weekend/kill) with full `trades` lifecycle persistence;
tick-driven equity engine + throttled `equity_curve` persistence + broker
reconciliation; session/calendar filter enforcement in the loop; crash-recovery
(reconcile on startup, no orphan logic); loop control + status routes; `agent_event`
+ `position_update` live emissions over the existing broadcaster/WS; dry-run mode +
spot-check + failure-drill scripts.

**Phase 5 does NOT deliver** (seams respected, behaviour not): any change to
TimesFM/agent prompts/models (Phase 4 owns them), any change to detector/risk/backtest
logic (called, never modified — disagreements are plan amendments, not unilateral
edits), frontend mock removal or dashboard work (Phase 6 — the loop only *emits*
contract-shaped events the mocks already describe), real-money or VPS deployment
(out of scope per roadmap dependency notes; demo account only).

**Limitations to state openly in code docs and the plan:**

- Closed-bar discipline means entries lag the trigger bar by one poll interval plus
  pipeline latency (30–90s); this matches the PRD latency tolerance but never
  supports intrabar entries.
- Trailing/BE modifies resolve on the poll cycle (5s granularity), not tick-exact —
  fast gold spikes can skip over a trail level between polls; the modify is still
  applied at the next cycle, logged with the slippage between intended and actual.
- Independent MT5 polling can in principle disagree with stored `ticks_ohlc` bars
  (terminal hiccup, MaxBars paging); §6 makes disagreement loud, never silent.
- The loop trades the demo account only; spread/slippage observations from this phase
  must be fed back to correct the Phase 3 backtest cost defaults (§14 notes).

---

## 4. Backend Module Layout

```
backend/
├── app/
│   ├── live/
│   │   ├── __init__.py
│   │   ├── scheduler.py      # Poll loop: bar closes → detector → pipeline → gate → order
│   │   ├── bars.py           # Per-timeframe poll state: last-closed-bar tracking, closed-bar discipline — pure except broker read
│   │   ├── parity.py         # Polled-vs-stored bar comparison (loud mismatch) — pure
│   │   ├── lifecycle.py      # Open → modify (trailing/BE) → close; MT5 reconcile each cycle
│   │   ├── orders.py         # Pre-trade revalidation + order_send wrapper (retry taxonomy, idempotency key)
│   │   ├── equity.py         # Tick-driven in-memory equity + throttled persistence + broker reconcile
│   │   ├── recovery.py       # Startup reconciliation: MT5 positions ↔ trades ↔ runtime markers
│   │   ├── watchdog.py       # Heartbeat, stall detection, fail-safe halt (pause entries, never orphan)
│   │   └── repository.py     # trades lifecycle writes + equity_curve writes + loop-state markers
│   ├── broker/
│   │   ├── base.py           # EXTENDED additively: modify_position(ticket, sl, tp) on the protocol
│   │   ├── mt5_client.py     # Real modify implementation via worker thread
│   │   └── fake.py           # Fake modify + scripted fills for tests
│   ├── api/
│   │   └── routes_loop.py    # GET /api/loop/status, POST /api/loop/start|stop — auth-gated, thin over scheduler
│   └── (risk/, strategy/, agents/, services/pipeline.py, market/, db/ — CALLED, never modified)
├── scripts/
│   ├── live_dry_run.py       # Full chain on stored bars with a recording broker (no orders)
│   ├── live_spot_check.py    # Backtrader strategy vs live detector on identical recent bars
│   ├── live_failure_drill.py # Scripted MT5-disconnect / LLM-timeout / stale-calendar drills
│   └── (existing Phase 0–4 scripts)
└── tests/
    ├── test_live_bars.py
    ├── test_live_parity.py
    ├── test_lifecycle.py
    ├── test_orders.py
    ├── test_equity.py
    ├── test_recovery.py
    ├── test_watchdog.py
    ├── test_routes_loop.py
    └── conftest.py           # extended: scripted bar series, recording broker, frozen pipeline stub
```

**Hard rules:** nothing in `app/live/` may import `MetaTrader5`, `timesfm`, `torch`,
or `langgraph` — broker access only via the `BrokerClient` protocol, AI only via the
Phase 4 runner, decisions only via the Phase 3 detector/engine. Nothing in `app/live/`
modifies `app/risk/`, `app/strategy/`, `app/agents/`, `app/llm/`, `app/forecast/`, or
`app/news/` — new files only, plus the additive `modify_position` extension and
additive `trades`/`equity_curve` writer methods.

---

## 5. Scheduler: the 24/5 Loop

### 5.1 Cycle structure (`live/scheduler.py` + `live/bars.py`)

One asyncio task, one cycle every `LOOP_POLL_INTERVAL_S` (default 5s), fixed step
order so every cycle is auditable:

1. **Heartbeat stamp** — write `loopHeartbeatMs` + cycle counter to the loop-state
   marker (the watchdog in §9 reads this; a missing stamp is the stall signal).
2. **Bar poll** — `rates_from_pos` for M5/M15/H1/H4 (latest N bars, small N); update
   per-timeframe last-closed-bar state. Closed-bar discipline: a bar is actionable
   only when a *newer* bar for that timeframe has been seen (the polled bar is
   therefore fully closed). Forming bars never reach the detector.
3. **Lifecycle pass first** — reconcile + manage open positions (§7) *before*
   considering new entries, so trailing/BE/weekend-close work even on cycles with
   no setup.
4. **Setup scan** — on every newly-closed M15 bar (the primary entry timeframe),
   assemble the trailing H4/H1/M15 windows from *polled* bars and call the Phase 3
   detector verbatim. H4/H1 closes need no separate trigger: their fresh windows
   are picked up at the next M15 close, exactly as the backtest consumed them.
5. **Gate pre-check** — before spending LLM money, run the cheap deterministic
   pre-filters: system paused? session blocked (rollover/weekend/cutoff)? calendar
   blocked-window? daily-loss/drawdown already tripped? Any `yes` → log skip with
   reason, no pipeline run, no cost. (The pipeline's own Risk node re-checks
   everything post-LLM — pre-check is spend discipline, not authority.)
6. **Pipeline trigger** — accepted setup → `run_pipeline_for_setup` (Phase 4 runner).
   `PipelineBusyError` → skip + `setupSkipped` log (§5.4). Any other runner outcome
   (`trade` / `pass` / `veto`) flows to §5.2/§5.3.
7. **Equity tick fold** — fold the latest tick into the in-memory equity engine (§8);
   throttled persistence and broker reconcile run on their own sub-cadences, not
   every cycle.

Stagger: the four timeframe polls offset within the 5s window so the worker thread
never receives all four at once; poll errors map through the broker taxonomy
(`MarketClosed` on weekends → idle-healthy, not error; `TransientIpcError` →
backoff-and-continue; `BrokerUnavailable` beyond `N` consecutive cycles → watchdog
halt, §9).

### 5.2 The `trade` path (setup → order)

A `trade` verdict from the runner carries the fully-sized proposal (lots from the
Phase 3 engine, SL/TP from the trader's ATR math, re-validated by the engine).
Before `order_send_market`, the loop performs **pre-trade revalidation** in
`live/orders.py` — the market moved during the 30–90s pipeline, so the proposal is
re-checked, not blindly executed:

- Re-run the risk-engine gates against a *fresh* account snapshot + current price
  (daily-loss/drawdown/open-risk/session/calendar could all have tripped mid-run).
- Price-staleness check: reject if `|current − proposal.entry|` exceeds
  `MAX_ENTRY_SLIPPAGE_POINTS` (configurable) — a stale entry becomes a logged
  `entry-stale` skip, never a chase.
- Idempotency: each setup carries a setup id propagated as the order comment +
  recorded before send; a retry after an ambiguous failure (timeout with unknown
  broker state) first reconciles positions to avoid double-fill.

`OrderRejected` → logged veto-equivalent with retcode/comment, no retry on
non-retryable codes; retryable IPC faults → bounded retries with backoff, then
recorded failure. Every outcome (ticket / rejection / stale-skip / revalidation
veto) links setup id → pipeline run id → ticket-or-reason in `trades` (opened leg)
and `agent_logs` (execution annotation).

### 5.3 The `pass` / `veto` / skip path

`pass`, `veto`, pre-check skips, busy-skips, and stale-skips are all first-class
records, not silence: each writes a lightweight decision row (cycle time, setup id
or `none`, detector reason codes, pipeline outcome or skip reason, cost or 0)
queryable for the audit view and the backtest-vs-live comparison. The Phase 1
audit view already renders "runs that didn't trade" — these rows are its live feed.

### 5.4 Overlap policy: single-flight skip (operator-confirmed)

Parallel pipeline runs are rejected for v1, for three load-bearing reasons:

1. **Joint risk breach.** Two concurrent runs each snapshot open risk *before*
   either order fills; each can legitimately pass the 3% cap and jointly place 6%.
   Preventing that needs an atomic reserve-and-commit around the gate — the Phase 3
   engine has no such primitive, and adding one is a risk-layer change, not a loop
   change.
2. **Ticket races.** Concurrent lifecycle passes could double-manage (double modify,
   modify-vs-close races on the same ticket) without per-ticket locking.
3. **Spend discipline.** Setups are 3–15/day; genuine overlap needs two flags within
   one 30–90s window — rare enough that skipping costs almost no edge while
   parallelising costs correctness work disproportionate to v1.

So: a flagged setup arriving while the runner's single-flight marker is held is
logged as `setupSkipped {reason: pipeline-busy, setupId}` and counted on the
loop-status payload (§10). Parallel execution is recorded as a named future option
 gated on an atomic gate-claim in the risk engine — explicitly out of v1 scope.

---

## 6. Bar Parity (the cost of the independent-poll decision)

Because the operator chose MT5 polling over ingestion events, polled bars and
stored `ticks_ohlc` bars can diverge (terminal restart mid-bar, paging gaps,
clock skew). `live/parity.py` (pure comparison) runs on every detector-triggering
close: it fetches the same window from `OhlcRepository` and compares open/high/low/
close/volume on bar-open timestamps.

- **Match** → detector proceeds; parity result (`match`, bar count) recorded on the
  decision row.
- **Mismatch** → detector still proceeds on polled bars (the broker is the trading
  truth), but the decision row is flagged `barParityMismatch: true` with the
  divergent fields, an alert-level log fires, and a counter on the loop-status
  payload increments. Persistent mismatch (configurable consecutive count) trips
  the watchdog into entry-halt (§9): trading on bars that disagree with history is
  exactly how backtest-to-live parity dies silently.

The `live_spot_check.py` script (§13) replays identical recent windows through the
Backtrader strategy and the live detector path and diffs setup identity + sizing —
the roadmap's explicit spot-check verify, runnable on demand any time behaviour is
questioned.

---

## 7. Trade Lifecycle Management

### 7.1 `modify_position`: the one protocol extension

`BrokerClient` gains `modify_position(ticket, sl, tp) -> bool` (False when the
ticket is not open — same semantics as `close_position`). `Mt5Client` implements
it on the worker thread with the standard SL/TP modify request; `FakeBroker`
implements scripted modify; retcode/taxonomy mapping follows the existing
`map_mt5_error` conventions. No other protocol changes — open and close already
exist and are reused as-is.

### 7.2 Lifecycle (`live/lifecycle.py`)

Per cycle, after reconciling MT5 positions against the open-leg `trades` records
(§9.1 covers startup; per-cycle reconcile covers fills/closes that happened
between polls):

- **New fills** (ticket in MT5, no open leg) that the loop did not place (manual
  intervention, restart gap) → adopted as `externally-opened` legs with a warning
  log: managed (trailing/close rules still apply) but flagged, never silently
  absorbed as strategy trades.
- **Missing tickets** (open leg in Mongo, absent in MT5) → closed leg resolved via
  `deals_by_time` history (the Phase 2 best-effort close-detection path): exit
  price/time/PnL from the matching deal, or `unknown-exit` with reason if history
  has no match — loud, counted, never auto-deleted.
- **Trailing/BE** — for each managed ticket, call the Phase 3 `risk/trailing.py`
  pure calculator with entry, current price, direction, entry ATR, and excursion;
  when it returns a new SL, `modify_position`. Every modify (or hold decision at
  excursion extremes — logged at debug, not info, to avoid log flood) records
  intended vs applied SL.
- **SL/TP server-side reliance** — SL/TP placed at order time are the primary
  exit; the loop's per-cycle check closes anything the broker reports closed and
  resolves the leg. The loop never "holds through" a hit stop.
- **Time exits** — weekend-flatten predicate (Phase 3 `risk/session.py`) → market-
  close all managed tickets at `weekendFlatTimeGMT` (default Friday 21:45 GMT);
  entry cutoff (21:30 GMT Friday) and Sunday reopen handled by the session filter
  in the scheduler pre-check.
- **Kill-switch** — paused state observed mid-cycle → flatten all managed tickets
  via `close_position`, then entries halt until manual re-enable (existing
  `routes_control` flow, untouched).

Every transition (open → modify → close, plus adopt/reconcile/skip events) appends
to the ticket's `trades` lifecycle array with timestamp, actor
(`loop`/`broker`/`operator`/`weekend`/`kill-switch`), price, and reason — the full
lifecycle the Phase 1 trade-detail drill-down renders.

---

## 8. Equity Engine ("as fast as possible", made safe)

The operator wants real-time equity. The plan delivers it in two layers:

1. **Live layer (in-memory, per-tick, zero broker calls).** `live/equity.py` folds
   every ingestion tick for XAUUSD-VIP into floating P&L over managed positions
   (ticket, side, volume, open price + contract size from the symbol registry):
   `equity = lastBrokerBalance + Σ floating + Σ swap`. Each fold updates an
   in-memory snapshot broadcast as an `account_snapshot`-shaped envelope over the
   existing broadcaster (Phase 6 renders it; no new transport). Cost per tick is
   microseconds — this is the "as fast as possible" display path and it never
   touches the MT5 worker thread.
2. **Persistence layer (throttled).** `equity_curve` writes happen on a short
   throttle (default `EQUITY_PERSIST_INTERVAL_S = 5`) **plus** on every lifecycle
   event (open/modify/close/reconcile) so no trade edge is ever missing from the
   curve. Each doc carries ` live: true` provenance (computed) vs `reconciled`
   (see below) so reviewers can tell them apart.
3. **Reconciliation layer (periodic broker truth).** Every `EQUITY_RECONCILE_INTERVAL_S`
   (default 60) the loop takes a real `account_info` + `positions` snapshot,
   corrects the live engine's balance/equity baseline, feeds `RuntimeStateService.
   observe_equity` (peak + day-baseline for the gates — unchanged semantics), and
   persists a `reconciled` equity doc. Drift between live-computed and
   broker-reported equity is logged and counted on the loop status; persistent
   drift trips a watchdog warning (it means the tick fold model disagrees with the
   broker — e.g. unmodelled swap/commission).

Drawdown/daily-P&L semantics stay exactly the Phase 2/3 ones (peak equity, UTC-day
baseline in `RuntimeStateService`); the equity engine only *feeds* them more often.

---

## 9. Recovery & Watchdog

### 9.1 Startup recovery (`live/recovery.py`, runs before the scheduler loop starts)

1. Load `RuntimeStateService` (running/paused, peak, baseline — survives restart
   by Phase 2 design) + loop-state marker (heartbeat, active ticket list,
   in-flight setup/pipeline-run ids).
2. Pull MT5 positions; reconcile against open-leg `trades`: adopted
   (`externally-opened`), missing (resolve via `deals_by_time` or `unknown-exit`),
   matched (resume management). No orphan logic: every broker ticket ends managed
   or explicitly closed; every open leg ends matched or resolved.
3. Reclaim checks: a stale pipeline marker is reclaimed per the Phase 4 guard
   (warning log); a `running` backtest is untouched (different subsystem).
4. Emit a `loop_recovered` summary (counts per outcome) to logs + broadcaster; the
   scheduler starts only after recovery completes. Recovery failure (broker
   unreachable at boot) → loop starts in entry-halt with lifecycle-only mode and
   retries recovery on a backoff — it manages what it can see and places nothing.

### 9.2 Watchdog (`live/watchdog.py`)

Reads the heartbeat + error counters each cycle; conditions → actions (all logged,
all visible on `GET /api/loop/status`):

| Condition | Action |
|---|---|
| Heartbeat stale (> `LOOP_STALL_MS`) | Log critical; lifespan supervisor restarts the task (restart re-runs §9.1) |
| `BrokerUnavailable` N consecutive cycles | Entry-halt (lifecycle continues); auto-resume on recovery + re-run §9.1-lite |
| Persistent bar-parity mismatch | Entry-halt until operator acknowledges via `POST /api/loop/start` |
| Persistent equity drift | Warning + `reconciled`-only mode (live layer distrusted until drift clears) |
| Drawdown/daily-loss gate tripped | Entries halt per Phase 3 semantics (24h cooling-off / rest-of-day); lifecycle continues; manual review required — the watchdog never auto-resumes gates |
| Kill-switch / paused | Flatten (via lifecycle) + full halt until manual re-enable |

The watchdog halts *entries* by default and *everything* only on kill-switch: a
halted loop must never leave positions unmanaged — that rule is stated in code
docs and tested (§12).

---

## 10. FastAPI Routes (real, registered now) + Live Emissions

All under `/api`, all requiring the Phase 2 bearer auth; errors use the existing
JSON envelope (validation → 422, busy → 409, broker/DB failure → 502/503 per the
Phase 2 convention).

| Method + path | Behaviour |
|---|---|
| `GET /api/loop/status` | Scheduler state (`running\|halted\|stopped`, reason), heartbeat age, last-closed-bar times per timeframe, open managed tickets count, parity-mismatch + skip counters, equity-drift state, pipeline-busy flag, equity snapshot age. The paper-trading monitor's data source. |
| `POST /api/loop/start` | Resume entries after a halt/stop (re-runs recovery-lite first). 409 if already running. Manual re-enable path for watchdog halts (but NOT for kill-switch pause — that stays on `routes_control`). |
| `POST /api/loop/stop` | Halt new entries; lifecycle management continues (distinct from kill-switch flatten). Body: `{reason}` (required, audit-logged). |

Paper-trading monitor emissions (existing broadcaster + `/ws/stream`, no new
transport): `agent_event` per pipeline stage (Phase 4 persists, Phase 5 emits —
the event shape already exists in the contract), `position_update` on every
lifecycle transition, `account_snapshot` on every equity fold (throttled at the
WS fan-out, not the engine — slow clients keep the bounded-drop guarantee from
Phase 2). Phase 5 emits; Phase 6 renders.

### 10.1 Contract note

Additive only: a `LoopStatus` shape + the three loop routes extend
`frontend/src/api/contract.ts`; every existing shape (`TickEvent`,
`AccountSnapshot`, `PositionUpdate`, `AgentEvent`, `Trade`, `AgentRun`) is
untouched. The implementer touches no view, store, or mock file — the Phase 2–4
discipline continues.

---

## 11. Config & Settings Additions

- `Settings` gains (all with defaults; all documented in `.env.example`):
  `LOOP_POLL_INTERVAL_S` (5), `LOOP_ENABLED` (true — false keeps the task
  installed but idle, so the API runs loop-free), `MAX_ENTRY_SLIPPAGE_POINTS`,
  `EQUITY_PERSIST_INTERVAL_S` (5), `EQUITY_RECONCILE_INTERVAL_S` (60),
  `LOOP_STALL_MS`, `BROKER_UNAVAILABLE_HALT_CYCLES`, `PARITY_MISMATCH_HALT_COUNT`,
  `EQUITY_DRIFT_WARN_PCT`, `WEEKEND_FLAT`/`FRIDAY_CUTOFF` reuse (no duplicates —
  the loop reads the Phase 3 `RiskConfig` values, it does not re-declare them).
- `RiskConfig` is **unchanged** — the loop consumes it (plus `StrategyParams`)
  through the existing config service; any new risk knob is a plan amendment.
- `trades` lifecycle array + `equity_curve` `live|reconciled` provenance are
  **additive schema extensions** (new optional fields; existing docs validate
  unchanged). New collection: `loop_state` (heartbeat, active tickets,
  in-flight ids, skip/parity counters) — small singleton, indexed by nothing but
  its fixed id.
- `.env` additions: none strictly required (loop runs on existing MT5/Mongo/auth
  keys). New keys only if the operator wants non-default cadences — all have
  defaults so a stock `.env` boots the loop immediately.

---

## 12. Testing Strategy

Pure/logic-first; IO faked (extended `FakeBroker` with modify + scripted
disconnects, recording broker for order assertions) or pointed at the throwaway
`gold_trading_test` database. **No test requires live MT5, network access, real
TimesFM weights, or an OpenRouter key** — the pipeline is stubbed at the Phase 4
runner boundary (scripted `trade`/`pass`/`veto`/timeout), exactly as Phase 4 tests
stubbed the LLM.

| Area | Tests |
|---|---|
| Bar tracking | Closed-bar promotion only on newer-bar sighting; forming bars never actionable; staggered polls; gap (missing bar) → named state, detector paused for that timeframe until resync |
| Parity | Identical series → match; crafted OHLC drift → flagged with fields; persistent-mismatch counter trips entry-halt threshold |
| Pre-trade revalidation | Fresh-gate trip mid-run → veto; price beyond slippage → `entry-stale` skip; ambiguous-timeout retry reconciles first (no double-fill on scripted duplicate) |
| Order mapping | `OrderRejected` codes → recorded, no retry; retryable IPC → bounded retries then recorded failure; idempotency comment present on every send |
| Lifecycle | Open→BE-modify→trail→close happy path on scripted ticks; weekend predicate closes all; kill-switch flattens; adopted externals flagged; missing tickets resolved via scripted deals or `unknown-exit` |
| Trailing integration | Phase 3 calculator outputs drive `modify_position` calls 1:1 (intended vs applied logged; widening never applied) |
| Equity engine | Tick-fold arithmetic vs hand-computed floating; throttle (no write within interval, write on lifecycle event); reconcile corrects baseline; drift detector fires on crafted divergence |
| Recovery | Crash-mid-position fixtures: matched/adopted/resolved counts; stale pipeline marker reclaimed; broker-down-at-boot → lifecycle-only entry-halt |
| Watchdog | Each §9.2 row: condition injected → expected action; halted loop keeps managing (positions still trailed/closed in fixtures); gates never auto-resumed |
| Skip semantics | Busy → `setupSkipped pipeline-busy`; pre-check blocks → skip with gate id; all skips counted on status payload |
| Routes | Each loop route via `httpx.AsyncClient`: contract-shaped status, 401 without token, 422 on bad body, 409 on redundant start, stop-requires-reason |
| Spot-check | Scripted bars through Backtrader strategy vs live detector+engine → identical setup identity and lots (extends the Phase 3 parity test to the live path) |

`ruff` and `mypy --strict` clean (mypy scoped to `app`; no new third-party imports
expected at all — see §14).

---

## 13. Build Order

Each step ends with `pytest` green and the API bootable; no long broken stretches.
Order is bottom-up: lifecycle before scheduler (the scheduler's first action each
cycle is the lifecycle pass, so it must exist first), persistence before routes.

| # | Step | Verify |
|---|---|---|
| 1 | `broker/base.py` + `mt5_client.py` + `fake.py`: `modify_position` + taxonomy mapping | Modify happy/non-open/retcode tests green on fake; existing broker tests untouched |
| 2 | `live/repository.py` (trades lifecycle writes, equity writes, `loop_state` marker) | Writer/reader tests green against test DB; additive schema validated against old docs |
| 3 | `live/lifecycle.py` (reconcile + trailing/BE + time/kill closes) on scripted positions | Lifecycle matrix (§12) green; every transition carries actor + reason |
| 4 | `live/equity.py` (tick fold + throttle + reconcile + drift) | Equity tests green; throttle + drift behaviour exact |
| 5 | `live/bars.py` + `live/parity.py` (poll state + closed-bar discipline + stored comparison) | Bar/parity tests green incl. mismatch flagging |
| 6 | `live/orders.py` (revalidation + send wrapper + idempotency) with stubbed runner verdicts | No-double-fill, stale-skip, and gate-recheck tests green |
| 7 | `live/scheduler.py` (cycle order §5.1 + pre-checks + skip semantics) with stubbed pipeline + recording broker | Cycle-order test: lifecycle-before-entries; every skip reason recorded + counted |
| 8 | `live/recovery.py` + `live/watchdog.py` (startup reconcile + halt matrix) | Recovery fixtures + watchdog rows green; halted loop still manages |
| 9 | `api/routes_loop.py` + wire task into `lifespan` (`LOOP_ENABLED` honoured, recovery-before-start, shutdown ordering) | Route tests green (auth/validation/409); boot with `LOOP_ENABLED=false` leaves API fully working |
| 10 | Broadcaster emissions (`agent_event` per stage, `position_update`, throttled `account_snapshot`) over existing WS | Emission tests on the broadcaster (no WS client needed); slow-client drop guarantee intact |
| 11 | `scripts/live_dry_run.py` on stored bars (recording broker, stubbed or real pipeline per key availability) | Full chain links bar → detector → run id → gate → would-be ticket, zero MT5 writes |
| 12 | `scripts/live_spot_check.py` + `scripts/live_failure_drill.py` (disconnect / LLM-timeout / stale-calendar) | Spot-check identical on recent windows; all three drills fail safe (§1 verify) |
| 13 | Settings + `.env.example` additions; `ruff` + `mypy --strict` clean; frontend `npm run build` untouched | Zero frontend diff; API bootable; docs updated with measured spread/slippage notes for Phase 3 cost defaults |

---

## 14. Dependencies & Environment

**Add (backend `pyproject.toml`):** nothing expected. The loop composes existing
subsystems (`asyncio` stdlib, `BrokerClient`, Phase 3 engine/detector, Phase 4
runner, broadcaster) — a dependency-free phase by design. If the implementer
finds a genuine need, it is a plan amendment, not a unilateral add.

**`.env` additions (all defaulted, §11):** `LOOP_POLL_INTERVAL_S`,
`LOOP_ENABLED`, `MAX_ENTRY_SLIPPAGE_POINTS`, `EQUITY_PERSIST_INTERVAL_S`,
`EQUITY_RECONCILE_INTERVAL_S`, `LOOP_STALL_MS`,
`BROKER_UNAVAILABLE_HALT_CYCLES`, `PARITY_MISMATCH_HALT_COUNT`,
`EQUITY_DRIFT_WARN_PCT`.

**Demo-account note:** the loop targets the existing MT5 demo account only. The
first multi-day run must record observed spread/slippage distributions so the
Phase 3 backtest cost defaults (currently estimates) can be corrected — file that
as a follow-up against the Phase 3 plan, not as scope creep here.

---

## 15. Definition of Done (Roadmap Verify Mapping)

| Roadmap verify | Where satisfied |
|---|---|
| Loop runs for several days unattended on demo | §13 steps 9 + 11–12 (lifespan task + dry-run + drills), then the manual multi-day demo run: heartbeat-healthy, no unhandled halts, lifecycle managed throughout |
| Every decision traceable end-to-end | §5.2/§5.3 decision rows + lifecycle arrays + `agent_logs` execution annotations, linked setup → run → gate → ticket-or-reason |
| Forced-failure tests all fail safe | §12 watchdog/recovery/order rows + §13 step 12 drills (disconnect, LLM timeout, news-spike-as-stale-calendar) |
| Backtest-vs-live spot-check on identical recent bars | §6 parity + §13 step 12 `live_spot_check.py` (setup identity + sizing identical) |

Plus, per this plan: same detector/gate code paths as backtesting (called, never
forked); halted loop never orphans positions; tick-live equity with honest
`live|reconciled` provenance; loop status observable via API; zero frontend diff;
`ruff`, `mypy --strict`, and `pytest` clean.

---

## 16. Risks & Operational Notes

- **Independent polling is the plan's chief risk (operator's choice).** Bar
  skew vs `ticks_ohlc` silently kills backtest-to-live parity — §6 exists solely
  to make that skew loud. If persistent mismatches appear in practice, the
  documented fallback is switching the bar source to ingestion events; the
  scheduler's bar-reader is isolated in `live/bars.py` so the swap is contained.
- **"As fast as possible" equity has a ceiling.** Per-tick broadcast is genuinely
  cheap, but per-tick persistence and per-tick broker reads are not — the
  three-layer design (§8) is the compromise. If Mongo write load ever matters,
  raise `EQUITY_PERSIST_INTERVAL_S` first; the live display path is unaffected.
- **LLM latency vs fast markets.** A 90s pipeline on a 5s poll loop means the
  market routinely moves past the trigger price — `entry-stale` skips will be
  common in volatile sessions. That is the design working (no chasing), not a bug;
  if skip rates look excessive after observation, the tunable is
  `MAX_ENTRY_SLIPPAGE_POINTS`, never removing the check.
- **Weekend-flatten is now real money-adjacent.** The 21:45 GMT default genuinely
  market-closes demo positions — never run the loop against an account whose
  positions must survive the weekend, and never test flatten logic outside dry-run
  before the first live demo Friday.
- **Single-flight skip under news clusters.** Correlated setups across a news
  spike will collide on the busy guard and skip; the skip log makes the cost
  visible. Parallel execution stays out of v1 per §5.4 — revisit only with an
  atomic gate-claim design.
- **Lifespan coupling.** A crashing loop task must never take down the API (and a
  crashing API takes the loop with it — accepted, single-machine v1). The
  supervisor restarts the task with recovery (§9); repeated crash-loops trip
  entry-halt with a critical log rather than hot-spinning.
- **Deferred writers untouched:** `predictions`, `agent_logs`, `backtest_runs`,
  `config_versions` gain no new writers (the loop annotates run records with
  execution refs additively at most). Phase 6 owns the frontend swap.

(End of file)
