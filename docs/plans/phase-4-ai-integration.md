# Phase 4 — AI Integration (TimesFM + News + LangGraph Agents)

Plan for building Phase 4 per `docs/product/implementation-roadmap.md`, against the strategy
rules in `docs/product/gold-trading-strategy-prd.md`, the broker facts in `docs/operations/broker-facts.md`,
the shapes frozen in `frontend/src/api/contract.ts`, and the seams prepared by
Phases 2–3 (`app/risk/session.py` blocked-window list, `app/strategy/detector.py`
setup trigger, `predictions` + `agent_logs` schemas in `app/db/models.py`).

This phase builds the **intelligence layer that fires only on flagged setups** — the
deterministic Phase 3 detector stays the sole trigger; TimesFM, calendar/Currents
ingestion, and the five-agent LangGraph pipeline produce a gated (or vetoed) proposed
trade. No live loop, no order placement, no equity snapshotting — Phase 5 composes
this phase's pipeline with the Phase 3 gate and the Phase 2 connector.

**Operator decisions that override or pin down the roadmap wording (binding for the implementer):**

| Roadmap says | This plan does | Why |
|---|---|---|
| `timesfm[torch]` (no variant pinned) | **TimesFM 3.0 via PyPI `timesfm>=3.0[torch]`, checkpoint `google/timesfm-3.0-pytorch`, torch CPU, in-process singleton** | Latest release (Aug 2026): native multivariate, single-forward-pass horizon, 330M params. The forecaster interface (§5) stays version-agnostic so a future upgrade is a checkpoint + config change, not a rewrite. |
| Economic calendar "free calendar API / scraped ForexFactory" | **Faireconomy/FF XML+JSON feed (`ff_calendar_thisweek.json`) as the single source, file+Mongo cached** | No API key, no signup, gold-relevant USD events included, widely used by retail bots. One source means one parser to test. |
| LLM model unspecified ("model/provider = config") | **Config-driven with a plan-pinned default (§7.1)** — not left blank | The implementer must have a working default on day one; the operator can change it from config without a code edit. |
| Pipeline concurrency unspecified | **Single-flight: 1 active pipeline run; overlapping triggers return 409 + logged skip** | LLM runs take 30–90s; setups are 3–15/day so overlap is rare but must fail safe, mirroring the Phase 3 one-run backtest cap. |
| Agent routes scope unclear | **Register real `GET /api/agent-runs*` + `POST /api/agent-runs/run` now** | Same rationale as Phase 3 §2: testable via API long before Phase 6; frontend keeps mocks until Phase 6. |

---

## 1. Goal & Verify

**Roadmap goal:** TimesFM forecasting, news ingestion, and the LangGraph multi-agent
pipeline — firing only on setups flagged by the Phase 3 detector.

**Roadmap verify:** pipeline runs on demand against a real flagged setup; end-to-end a
setup produces agent transcripts in MongoDB and a gated (or vetoed) proposed trade;
cost per pipeline run measured and reasonable; unit tests cover agent output parsing
and malformed-LLM-response handling.

**Phase 4 verify (concrete):** `pytest` green including the new forecast/news/agent
suites (no test touches the network, GPU weights, or live MT5); a script (or the new
`POST` route) runs the full pipeline on demand against the most recent real detector
flag from stored `ticks_ohlc` bars; the run persists one `predictions` document and a
complete `agent_logs` transcript shaped as the contract `AgentRun` (steps, outcome
`trade|pass|veto`, optional `proposedTrade`); per-run USD cost and latency are
recorded and reported; crafted malformed-LLM and provider-outage scenarios fail safe
to `pass`/`veto`, never to an un-gated trade.

---

## 2. Locked Decisions (Phase 4)

| Decision | Choice | Rationale |
|---|---|---|
| TimesFM serving | **In-process singleton, lazy-loaded, torch CPU** | One local Windows machine, one operator, ≤15 runs/day. No Triton/Sidecar/HTTP service for v1 — an HTTP hop adds failure modes for zero concurrency benefit. Blocking inference runs in a worker thread so the asyncio loop never stalls. |
| TimesFM checkpoint | **`google/timesfm-3.0-pytorch` via PyPI `timesfm>=3.0` with the `torch` extra** (implementer confirms latest stable 3.x at build time; record exact package + checkpoint in the run record) | Latest stable release with a published torch path on PyPI and Hugging Face; matches the PRD's TimesFM 3.0 / 330M / 1T-points description exactly. |
| Forecast horizon | **12 M15 bars (≈3h) from a 512-bar M15 context window** | Covers the day-trading holding horizon (M15 entries, H1 structure). 512 = 16× the v3 context patch length (32), so no padding; 12-bar horizon is well within the v3 horizon patch (64). Both values are config, not constants. |
| Forecast inputs | **Bivariate joint targets: XAUUSD-VIP M15 + USDX. M15, timestamp-aligned, one `predict_batch` call** | TimesFM 3.0 natively forecasts multiple targets in a single forward pass — the PRD "XAU/USD and DXY jointly" requirement maps onto one `(2, context)` input, no per-series loop, no autoregressive patch-by-patch compounding. |
| Calendar source | **Faireconomy weekly JSON feed, cached** (§6.1) | Free, keyless, includes NFP/FOMC/CPI + USD high-impact events. |
| News headlines | **Currents API, `language=en`, cached + rate-limited** (§6.2) | PRD-mandated source; cache keeps the 30–90s pipeline from paying a fresh API call per agent retry. |
| Agent orchestration | **LangGraph (`langgraph` PyPI, pinned), one-shot graph per trigger, no persistent checkpointer** | Each run is an independent event (setup → verdict). Durability comes from Mongo `agent_logs`, not graph checkpoints — fewer moving parts. |
| LLM transport | **OpenRouter OpenAI-compatible `/chat/completions` via `httpx`, provider abstraction = opaque `model` string** | PRD requirement: switching models is a config edit. No provider-specific SDK code anywhere. |
| Risk authority | **Risk Manager Agent is pure code wrapping the Phase 3 `RiskEngine`; it never calls an LLM** | PRD hard rule. The Trader agent proposes; the Risk agent disposes, using live account + engine gates. |
| Pipeline entry | **Only the Phase 3 detector output (plus bar snapshots) may trigger a run** | Roadmap + PRD event-driven cost design (~$1–5/day). No timer, no tick trigger, no manual "force trade" path. |
| Cost accounting | **Per-run token usage + estimated USD recorded on every run, even on failure** | Roadmap verify demands measured cost; silent spend is a bug. |
| Route scope | **Real agent-run routes registered now** (§10) | Testable early; frontend still mocked until Phase 6. |
| Contract changes | **None in Phase 4** (§10.1) | The contract `AgentRun`/`AgentStep` shapes already cover what the pipeline persists and serves. Agent/LLM config stays backend-only until Phase 6 needs UI for it. |

---

## 3. Scope Boundary

**Phase 4 delivers:** TimesFM forecaster service + `predictions` writer; economic-calendar
ingestion feeding the Phase 3 session-filter seam; Currents API client with cache;
OpenRouter client with provider abstraction; LangGraph five-agent pipeline (technical,
forecast, macro, trader, deterministic risk); pipeline runner service with single-flight
guard; `agent_logs` persistence shaped as contract `AgentRun`; real `/api/agent-runs*`
routes; agent/LLM/forecast settings + env keys; cost-per-run accounting; an on-demand
trigger script.

**Phase 4 does NOT deliver** (seams prepared, behaviour not): the 24/5 scheduler and
trade-lifecycle management (Phase 5), order placement through the connector (Phase 5 —
the pipeline returns a *proposed* trade, nothing is sent), equity-curve snapshotting
(Phase 5), WebSocket `agent_event` emission over the live stream (Phase 5/6 wiring —
the event shape exists in the contract but Phase 4 only persists runs), frontend mock
removal (Phase 6), VectorBT sweeps or TimesFM 3.0 migration (future, interface-ready).

**Limitations to state openly in code docs and the plan:**

- TimesFM 3.0 is a **forecasting input, not a trade instruction** (PRD). Its
  direction + uncertainty feed the Forecast and Trader agents alongside technicals and
  news — a confident forecast alone never produces a trade; the risk gate still vetoes.
- CPU inference latency (tens of seconds) is acceptable **only** because the pipeline
  runs on M15-bar-close events with 30–90s latency tolerance (PRD). This design never
  supports tick-level entries.
- The calendar feed is a **third-party free endpoint with no SLA**; every consumer must
  work correctly when the feed is stale or unreachable (fail-closed to wider no-trade
  behaviour, §6.1), never by assuming fresh data.
- Backtests in Phase 4 do **not** include LLM agents (non-deterministic, costly). The
  deterministic strategy backtest from Phase 3 stays the statistical backbone; agent
  quality is judged from live-demo transcripts in Phase 5+, not from backfilled LLM runs.

---

## 4. Backend Module Layout

```
backend/
├── app/
│   ├── forecast/
│   │   ├── interface.py     # Forecaster protocol + ForecastResult type (engine-agnostic)
│   │   ├── timesfm_service.py  # Singleton loader + preprocess → infer → quantiles (only torch-touching module)
│   │   ├── windows.py       # Rolling context builder from OhlcRepository (alignment, gaps) — pure except repo read
│   │   └── repository.py    # predictions persistence (every forecast, traded or not)
│   ├── news/
│   │   ├── calendar.py      # Faireconomy fetch + parse → HighImpactEvent list — pure parse, IO isolated
│   │   ├── windows.py       # Events → blocked-window list feeding risk/session.py seam — pure
│   │   ├── currents.py      # Currents API client: fetch gold/USD headlines — IO isolated
│   │   ├── cache.py         # Mongo-backed headline + calendar cache with TTL
│   │   └── keywords.py      # Gold/USD query set + event allowlist (NFP/FOMC/CPI + USD high-impact)
│   ├── llm/
│   │   ├── client.py        # OpenRouter chat client (httpx): timeout/retry/usage capture — only HTTP-touching module
│   │   ├── config.py        # AgentLLMConfig: per-agent model strings + generation params, from Settings/DB
│   │   ├── prompts.py       # Versioned prompt templates per agent (PROMPT_VERSION logged per run)
│   │   ├── parsing.py       # Strict JSON extraction + validation of agent outputs — pure, heavily tested
│   │   └── fake.py          # Scripted FakeLLM for tests (mirrors broker/fake.py pattern)
│   ├── agents/
│   │   ├── state.py         # TradingState definition + setup-input bundle type
│   │   ├── technical.py     # Technical Agent node: indicators + price-action summary (deterministic prep + LLM synthesis)
│   │   ├── forecast_node.py # Forecast Agent node: TimesFM output → direction + uncertainty (LLM interpretation)
│   │   ├── macro.py         # Macro/News Agent node: calendar status + headline sentiment (LLM synthesis)
│   │   ├── trader.py        # Trader/Synthesis Agent node: proposed trade or pass + rationale (LLM, schema-pinned)
│   │   ├── risk_node.py     # Risk Manager Agent node: wraps Phase 3 RiskEngine — NO LLM import allowed
│   │   ├── graph.py         # LangGraph wiring: fan-out → trader → risk gate (only langgraph-touching module)
│   │   └── repository.py    # agent_logs persistence + AgentRun-shaped reads for routes
│   ├── services/
│   │   └── pipeline.py      # run_pipeline_for_setup(): single-flight guard, orchestration, cost rollup, outcome mapping
│   ├── api/
│   │   └── routes_agents.py # GET /api/agent-runs*, POST /api/agent-runs/run — auth-gated, thin over runner
│   └── db/
│       └── (models.py extended only if Phase 2/3 prediction/agent-log schemas miss fields — additive, §11)
├── scripts/
│   ├── run_pipeline_once.py # On-demand trigger: latest real detector flag → pipeline → prints run id + outcome + cost
│   └── (existing Phase 0–3 scripts)
└── tests/
    ├── test_forecast_windows.py
    ├── test_timesfm_service.py   # interface-level with stubbed weights; no real checkpoint in tests
    ├── test_calendar.py
    ├── test_news_windows.py
    ├── test_currents_client.py   # httpx mock transport; cache + rate-limit behaviour
    ├── test_llm_parsing.py
    ├── test_llm_client.py        # mock transport: timeout/retry/usage capture
    ├── test_agents_graph.py      # full graph with FakeLLM + stub forecaster: happy/veto/malformed paths
    ├── test_pipeline_runner.py   # single-flight, persistence, cost rollup, failure mapping
    ├── test_routes_agents.py
    └── conftest.py               # extended: FakeLLM, stub forecaster, scripted setup bundle, test DB
```

**Hard rules:** nothing outside `app/forecast/timesfm_service.py` may import `timesfm`
or `torch`. Nothing outside `app/agents/graph.py` may import `langgraph`. Nothing
outside `app/llm/client.py` and `app/news/currents.py` performs LLM/news HTTP. Nothing
inside `app/agents/risk_node.py` may import anything from `app/llm/` — it wraps the
Phase 3 engine only. Nothing inside `app/risk/` or `app/strategy/` is modified except
through their existing public functions (the calendar feeds the existing
blocked-window parameter; no signature changes without a plan amendment).

---

## 5. TimesFM Forecasting Service

### 5.1 Interface (checkpoint-agnostic by construction)

`forecast/interface.py` defines the `Forecaster` protocol and `ForecastResult`: given an
aligned bivariate series, return point forecasts per horizon step plus quantile bands,
the checkpoint id + `PROMPT`/code version, inference latency, and the exact context
range consumed (symbol, timeframe, bar count, max bar time). Every consumer (Forecast
agent, `predictions` writer, future Phase 5 loop) depends on the protocol, never on
TimesFM classes. A 3.0 migration later means a new implementation of the same protocol.

### 5.2 Context windows (`forecast/windows.py`)

- Reads M15 bars for `XAUUSD-VIP` and `USDX.` through the existing `OhlcRepository`
  (`get_range`), so the forecaster consumes exactly what ingestion wrote and what the
  backtest read — third consumer of one source.
- Aligns the two series on bar-open timestamps (inner join); DXY gaps (index CFD
  session quirks) are handled by an explicit policy fixed here: **forward-fill at most
  24 consecutive bars, otherwise abort the window with a named error** (no silent
  long-fill across a DXY halt; the pipeline then records a forecast-skipped run).
  The budget is 24 because ``USDX.`` halts daily through the rollover while gold
  trades on: routine closures are 8 bars, longer closings run 9–12, and holiday
  eves reach 13 (measured 2026-09-24 over 2.7 y), while genuine multi-day halts are
  197–293 bars — 24 clears every benign closure with margin and still aborts a real halt.
  A 512-bar context always spans one closure.
- Defaults: **512 context bars, 12-bar horizon**, both from settings (`TIMESFM_CONTEXT_BARS`,
  `TIMESFM_HORIZON_BARS`). Context stays a multiple of the v3 patch length (32).
  Short history (< context) → named error, not zero-padding.
- Input transform (documented, tested): closes → log-returns for model input is the
  specified default; inverse-transform back to price space for the stored point
  forecast. TimesFM 3.0 natively returns **9 quantiles (10th–90th percentile)** per
  target per step; the repository stores the configured subset, default
  **0.10 / 0.50 / 0.90** (`TIMESFM_QUANTILES`).
- The two series are passed as **joint targets** `(2, context)` in a single
  `predict_batch` call (XAU row 0, DXY row 1). No covariates for v1 — the covariate
  slots (past-only / past-future) are a documented future extension, e.g. session
  flags or calendar-event indicators once live behaviour is observed.

### 5.3 Service (`forecast/timesfm_service.py`)

- Process-wide lazy singleton built on the v3 evaluator API (`TimesFM3Evaluator`
  with a `ModelConfig` pointing at the cached `google/timesfm-3.0-pytorch`
  checkpoint, `device="cpu"`, batch size 1–16 for v1): first inference loads weights
  once (from the HF cache; no download inside request handling — a startup/script
  warm-up step verifies the checkpoint is cached and logs its id). Model stays in
  eval mode on CPU.
- v3 generates the **entire horizon in one forward pass** (Contiguous Patch Masking —
  no autoregressive patch loop), which is the reason CPU inference stays inside the
  30–90s pipeline budget despite 330M params. Inference still executes in a dedicated
  worker thread (`asyncio.to_thread` from the async runner) so the FastAPI loop never
  blocks.
- Every inference — success or named failure — returns a result object the repository
  persists: point + quantiles, horizon, context provenance, latency, checkpoint id.
  **Failures persist too** (error code, no forecast values), so silent forecast gaps
  are impossible to miss in review.

### 5.4 Persistence (`forecast/repository.py`)

- One document per forecast in `predictions`, including: timestamp, symbols, context
  range, horizon, point/quantile arrays, checkpoint id, latency, linked setup id /
  agent-run id when the forecast was made for a pipeline run (null for ad-hoc/script
  forecasts). Matches the PRD "every forecast, even if not traded" rule and the
  existing Phase 2 schema (extended additively only if a field is missing).

---

## 6. News & Macro Ingestion

### 6.1 Economic calendar (`news/calendar.py` + `news/windows.py`)

- Source: Faireconomy weekly JSON feed (default URL in settings, overridable). Fetch
  at most every `CALENDAR_REFRESH_HOURS` (default 6); store raw payload + fetch time in
  Mongo via `news/cache.py` so restarts and offline periods keep serving the last good
  copy with a recorded `asOf` age.
- Parser (pure, unit-tested): keep **USD high-impact** events; the gold-critical subset
  (NFP employment situation, FOMC decision/minutes, CPI) is matched by title keywords
  in `news/keywords.py`. Each event yields name + UTC start.
- `news/windows.py` (pure) converts events to the **blocked-window list shape the
  Phase 3 `risk/session.py` already accepts**: default **±30 minutes around release**
  (`CALENDAR_BLOCK_MINUTES_BEFORE/AFTER`, configurable), with reason strings naming
  the event. No Phase 3 signature changes — Phase 4 is the first real producer for a
  seam Phase 3 built.
- Failure semantics (fail-closed, tested): stale cache beyond `CALENDAR_MAX_AGE_HOURS`
  (default 48) or unreachable feed → the window builder emits a named degradation that
  the Macro agent reports AND the runner treats as "calendar unknown": the Risk node
  still gates on last-known windows, and the run record flags `calendarStale: true`.
  Never silently trade blind.

### 6.2 Currents headlines (`news/currents.py` + `news/cache.py` + `news/keywords.py`)

- Client: `httpx` against the Currents API `search` endpoint with `CURRENTS_API_KEY`
  from env; query set fixed in `keywords.py` (gold, XAU, dollar index, Fed/rate
  wordings for gold relevance); `language=en`, `pageSize` capped (default 20 per
  query), `sortBy=published_desc`.
- Cache: Mongo collection `news_cache` (new; indexed by query-hash + fetchedAt, TTL
  `CURRENTS_CACHE_MINUTES` default 60). Pipeline runs read cache first; at most one
  live fetch per cache window no matter how many retries/agents ask.
- Rate-limit: token-bucket in-process (default ≤5 requests/min) + graceful
  downgrade to cached-or-empty with a recorded `newsDegraded` flag. Empty headlines
  never blocks the pipeline — the Macro agent reports "no fresh headlines" and the
  Trader proceeds with technicals + forecast only, all of it logged.

---

## 7. OpenRouter Client + Agent Configuration

### 7.1 Provider abstraction (`llm/client.py` + `llm/config.py`)

- Single `chat_json()` operation: POST OpenRouter `/chat/completions` with
  `model` passed through opaquely (format `provider/model`), `response_format`
  requesting JSON, timeout `OPENROUTER_TIMEOUT_S` (default 60), up to 2 retries on
  429/5xx/timeout with backoff. Returns parsed JSON + usage (`prompt_tokens`,
  `completion_tokens`) + latency. Non-JSON or schema-invalid responses return a typed
  `MalformedResponse` error, never an exception leak — every agent node maps that to
  a safe downgrade (§8.4).
- Auth: `Authorization: Bearer OPENROUTER_API_KEY`; optional `HTTP-Referer`/`X-Title`
  headers from settings. Base URL overridable (`OPENROUTER_BASE_URL`) for mirrors —
  the only provider knob besides the model string.
- `AgentLLMConfig` (from settings, overridable per agent): default model pinned by
  this plan to **`anthropic/claude-sonnet-4`** unless the operator edits
  `AGENT_DEFAULT_MODEL` before build — chosen as the cost/capability point behind the
  PRD ~$1–5/day estimate at 3–15 runs/day. Per-agent overrides
  (`AGENT_MODEL_TECHNICAL`, …_FORECAST, …_MACRO, …_TRADER) default to the same value;
  temperature per agent (analysts low, trader low — determinism preferred over
  creativity in v1). Model id + `PROMPT_VERSION` are recorded on every logged step.

### 7.2 Prompts (`llm/prompts.py`)

- One versioned template per LLM agent (technical, forecast, macro, trader). Each
  template's required input sections and exact JSON output schema are specified here
  (field names, enums, numeric ranges); the implementation agent writes the prose, but
  the prose must not widen the schema. `PROMPT_VERSION` (e.g. `phase4-v1`) is bumped
  only by deliberate edit and is stored on every `agent_logs` step for auditability.
- Output schemas are deliberately narrow: direction enums, confidence 0..1,
  capped rationale string length — wide enough for the audit view, narrow enough that
  `llm/parsing.py` can validate strictly.

### 7.3 Parsing (`llm/parsing.py` + `llm/fake.py`)

- Strict extraction: strip code fences, parse JSON, validate against the node schema
  (unknown fields dropped + logged, missing/out-of-range fields → `MalformedResponse`).
  Fence-less, prose-wrapped, truncated, and wrong-enum fixtures are all unit-tested —
  this file is the roadmap's "malformed-LLM-response handling" verify in code form.
- `FakeLLM` serves scripted per-agent JSON (plus scripted malformed/timeout faults)
  so the entire graph is testable with zero network.

---

## 8. LangGraph Multi-Agent Pipeline

### 8.1 `TradingState` (`agents/state.py`)

Shared state object carried through the graph (fields, not code): setup bundle
(detector output: bias, direction, trigger price, timeframe, reason codes, triggering
bar times), bar snapshot refs (-the M15/H1/H4 windows the detector saw, passed by
value so agents reason about frozen data), TimesFM result slot, calendar-status +
headline slots, per-agent output slots (technical summary, forecast interpretation,
macro sentiment), trader proposal slot, risk verdict slot, run metadata (run id,
triggeredAt, model ids, prompt version, latency/cost accumulators, degradation flags).

### 8.2 Nodes

| Node | Kind | Inputs → outputs | Notes |
|---|---|---|---|
| Technical | LLM + deterministic prep | H4/H1/M15 snapshot + indicator values (EMA/RSI/ATR/levels computed with the shared Phase 3 functions) → trend/level/momentum summary JSON | Deterministic indicator prep reuses `strategy/indicators.py` + `levels.py` — agents never recompute indicators their own way. |
| Forecast | LLM interpretation of `ForecastResult` | Point + quantile bands + horizon → direction, expected move, uncertainty 0..1 | Prompt pins the reading: wide bands = low conviction; forecast never overrides a contrary H4 bias without saying so. |
| Macro/News | LLM synthesis | Calendar status (blocked? next event) + cached headlines → event-risk flag + sentiment | Empty/stale inputs are valid inputs with explicit flags, per §6. |
| Trader/Synthesis | LLM, schema-pinned | Three analyst outputs + trigger price + ATR → `proposedTrade {direction, entry, sl, tp}` or `pass` + rationale | SL from ATR × configured multiplier, TP = SL × configured R:R (same constants Phase 3 uses); lots are NOT set here — sizing is the Risk node's job. |
| Risk Manager | **Pure code, no LLM** | Proposal + live account snapshot + RiskConfig + blocked windows + Kelly stats → `trade {lots, …}` / `pass` / `veto` + violation struct | Thin wrapper over the Phase 3 `RiskEngine` + session filter; fixed gate order from Phase 3 §5.3 reused verbatim. |

### 8.3 Graph (`agents/graph.py`)

Fan-out: Technical + Forecast + Macro run **in parallel** (LangGraph parallel branches);
their outputs join into Trader; Trader's proposal flows into the Risk node; the Risk
node is terminal. TimesFM inference runs **once, before the graph**, and its result is
injected into state (the Forecast node interprets, never re-invokes — one costly
inference per pipeline run, never per retry).

### 8.4 Failure mapping (every row unit-tested)

| Fault | Behaviour | Outcome |
|---|---|---|
| TimesFM named failure (gap/short-history/inference error) | Forecast node receives the error object; reports max uncertainty | Trader must justify proceeding without forecast; run flagged `forecastDegraded` |
| One analyst LLM malformed/timeout (after retries) | That analyst slot = `unavailable` with error code; others proceed | Trader proceeds if ≥1 analyst valid, else `pass`; never veto-mask — outcome is `pass` (abstain), not `veto` (blocked) |
| Trader malformed/timeout | No proposal | `pass` with reason `trader-unavailable` |
| Risk node veto | Proposal dies with structured violation | `veto` + gate id/observed/threshold (same struct Phase 3 persists) |
| Risk node pass-through sizing | Proposal gains lots via §5.1 sizing | `trade` + full `proposedTrade` incl. lots |
| OpenRouter outage (all retries exhausted pre-graph) | Graph never starts | Run recorded as `pass` with `llm-unavailable`; cost 0 tokens; alert-level log |

`pass` vs `veto` semantics are load-bearing for the audit view: `pass` = "no edge /
missing input, abstain"; `veto` = "edge claimed but risk forbids". Conflating them is
a test-failure-class bug.

### 8.5 Logging (every step → `agent_logs`)

`agents/repository.py` persists per run: run id, triggeredAt, setup bundle, per-agent
`{input-hash, output JSON, model, promptVersion, latencyMs, tokens, estimatedUsd}`,
forecast ref (prediction id), calendar/headline provenance (`asOf` ages, degraded
flags), final outcome + proposal/violation. Reads reshape exactly to the contract
`AgentRun` (`steps[]` as `AgentStep`, outcome enum, `proposedTrade` when `trade`).

---

## 9. Pipeline Runner Service

`services/pipeline.py` owns `run_pipeline_for_setup(setup, *, reason)`:

1. **Single-flight guard** (in-process lock + `runtime_state` marker so a restart
   can't orphan it): an active run → new trigger returns the 409-style `RunBusy`
   result and logs the skipped setup id. No queue for v1.
2. **Freeze inputs**: load the M15/H1/H4 windows the detector saw + account snapshot
   + RiskConfig + Kelly stats + blocked windows (calendar-derived, §6.1) — all
   recorded on the run for reproducibility.
3. **Forecast**: TimesFM inference in a worker thread; persist to `predictions`
   (success or named failure); inject into state.
4. **Graph**: run the LangGraph pipeline with per-node timeouts; accumulate
   latency/tokens/USD (pricing table from settings, `LLM_PRICE_PER_1K` per model —
   estimated, labelled as such until measured against OpenRouter invoices).
5. **Risk close-out**: the Risk node's verdict maps to the contract outcome; a
   `trade` verdict carries the fully-sized proposal (lots from the engine, SL/TP from
   the trader's ATR math, re-validated by the engine — engine wins any disagreement).
6. **Persist + return**: full transcript to `agent_logs`; summary (run id, outcome,
   proposal, cost, latency, degradation flags) returned to the caller and logged at
   info level (one line per run: outcome + cost — the operator's spend ticker).

No MT5 writes, no position changes, no broadcaster emissions in Phase 4 — the runner
returns data; Phase 5 decides what to execute.

---

## 10. FastAPI Routes (real, registered now)

All under `/api`, all requiring the Phase 2 bearer auth; errors use the existing JSON
envelope (validation → 422, busy → 409, provider/DB failure → 503/502 mapped per the
Phase 2 convention).

| Method + path | Contract method | Behaviour |
|---|---|---|
| `POST /api/agent-runs/run` | *(trigger; UI wiring in Phase 6)* | Body: `{setupId?}` — without id, uses the latest detector flag recomputed from stored bars (re-runs the Phase 3 detector over the most recent closed bars and takes the latest accept). Starts the runner (§9); while a run is active returns 409. Returns the completed `AgentRun` (runs are 30–90s; the route awaits completion — no polling protocol for v1). |
| `GET /api/agent-runs` | `getAgentRuns` | Newest-first run summaries with `AgentRunFilter` (`from/to/outcome`) as query params; steps included (they are the audit value), proposal included when `trade`. |
| `GET /api/agent-runs/{id}` | *(detail)* | Full run: setup bundle + steps + forecast ref + provenance flags. 404 on unknown id. |
| `GET /api/predictions/latest` | *(additive, diagnostic)* | Latest `predictions` doc (point + bands + provenance) for operator inspection. Small, read-only, no contract impact. |

### 10.1 Contract note

**No `contract.ts` changes in Phase 4.** `AgentRun`, `AgentStep`, `ProposedTrade`,
and the `getAgentRuns` signature already describe what the routes serve; the trigger
and predictions-latest endpoints have no frontend surface until Phase 6. The plan
forbids the implementer from touching any frontend file — the same "contract-only,
additive, no views" discipline as Phases 2–3, taken here to its minimum (zero diff).

---

## 11. Config & Settings Additions

- `Settings` gains (all with defaults; all documented in `.env.example`): `OPENROUTER_API_KEY`
  (required — boot logs a clear error if absent but the app still starts; only pipeline
  triggers fail), `OPENROUTER_BASE_URL`, `OPENROUTER_TIMEOUT_S` (60),
  `AGENT_DEFAULT_MODEL` (§7.1 default) + four per-agent overrides,
  `CURRENTS_API_KEY` (required for live headlines; absent → `newsDegraded` path, not a
  boot failure), `CURRENTS_CACHE_MINUTES` (60), `CALENDAR_FEED_URL`,
  `CALENDAR_REFRESH_HOURS` (6), `CALENDAR_MAX_AGE_HOURS` (48),
  `CALENDAR_BLOCK_MINUTES_BEFORE/AFTER` (30/30), `TIMESFM_MODEL_ID`,
  `TIMESFM_CONTEXT_BARS` (512), `TIMESFM_HORIZON_BARS` (12),
  `TIMESFM_QUANTILES` (`0.1,0.5,0.9`), `PIPELINE_MAX_CONCURRENT` (1),
  `LLM_PRICE_PER_1K_*` pricing estimates per configured model.
- New Mongo collection `news_cache` (TTL on `fetchedAt`); `predictions` / `agent_logs`
  schemas extended **additively only** if a §5/§8 field has no home (new optional
  fields with defaults; existing docs migrate silently).
- `RiskConfig` is **unchanged** — the calendar feeds the existing blocked-window
  parameter. If the implementer believes a risk-config field is needed, that is a plan
  amendment to raise with the operator, not a unilateral addition.

---

## 12. Testing Strategy

Pure/logic-first; IO faked or pointed at the throwaway `gold_trading_test` database.
**No test requires live MT5, network access, the TimesFM checkpoint, or an OpenRouter
key** — the live path is a manual on-demand run (§13, final step).

| Area | Tests |
|---|---|
| Forecast windows | XAU/DXY alignment incl. DXY gaps (≤8 fill vs abort); short-history abort; 512/12 defaults honoured; provenance (bar counts, max bar time) recorded |
| TimesFM service | Interface conformance with stubbed weights (shapes, quantiles ordered, latency recorded); failure modes (short history, gap abort, inference exception) → named errors; singleton loads once |
| Calendar | Parser fixtures (NFP/FOMC/CPI matched, low-impact ignored, timezone → UTC); window math (±30 default, boundaries); stale/unreachable feed → degraded flags, never silent |
| Currents client | Mock-transport fetch + cache-hit (no second HTTP) + TTL expiry refetch; rate-limit spillover serves cache; key absent → degraded path |
| LLM parsing | Fenced/unfenced/truncated/prose-wrapped/wrong-enum fixtures per agent schema; unknown fields dropped+logged; missing/out-of-range → `MalformedResponse` |
| LLM client | Mock transport: auth header, timeout, 429→retry→success, 500×3→typed error, usage passthrough, latency measured |
| Graph | Full graph on FakeLLM + stub forecaster: happy→`trade` with sized lots; risk-violation→`veto` with gate struct; malformed trader→`pass`; one-analyst-down→proceeds; all-LLM-down→`pass`+`llm-unavailable`; forecast-error→`forecastDegraded` flag |
| Risk node purity | Static assertion: `risk_node.py` imports nothing from `app.llm` (import-graph test); engine disagreement resolved in engine's favour on crafted proposals |
| Runner | Single-flight: second trigger while running → `RunBusy`+skip logged; cost rollup arithmetic (tokens→USD per pricing table); failure at each stage maps to §8.4 outcome; transcript persisted even on failure |
| Routes | Each agent route via `httpx.AsyncClient`: contract-shaped responses, 401 without token, 422 on bad filter, 409 when busy, 404 on unknown id |
| Parity | Detector output fed to runner vs fed to Backtrader strategy on the same scripted bars → identical setup identity (the trigger both consumers share) |

`ruff` and `mypy --strict` clean (mypy already scoped to `app`; new `langgraph`,
`timesfm`, `torch` imports get explicit version pins so type-stub drift is visible).

---

## 13. Build Order

Each step ends with `pytest` green and the API bootable; no long broken stretches.
TimesFM weight download happens once, manually, before step 4 — never inside tests.

| # | Step | Verify |
|---|---|---|
| 1 | `news/keywords.py` + `news/calendar.py` (fetch + pure parse) + `news/windows.py` + `news/cache.py` | Calendar fixtures parse to expected events/windows; stale-feed degradation tests green |
| 2 | `news/currents.py` (client + cache + rate-limit) | Mock-transport tests green: cache-hit makes no HTTP, TTL refetch works, key-absent degrades |
| 3 | `llm/config.py` + `llm/prompts.py` (schemas + versions) + `llm/parsing.py` + `llm/fake.py` | All malformed fixtures map correctly; schemas pinned; fake serves scripted + fault modes |
| 4 | `llm/client.py` (OpenRouter via mock transport) + TimesFM checkpoint warm-up (manual download + cache check) | Retry/timeout/usage tests green; warm-up script logs checkpoint id without running inference |
| 5 | `forecast/windows.py` + `forecast/interface.py` + `forecast/repository.py` | Alignment/gap/provenance tests green against test DB; `predictions` writes verified |
| 6 | `forecast/timesfm_service.py` (singleton + thread offload) with stubbed weights in tests | Interface-conformance + named-failure tests green; manual smoke: one real inference on stored bars, latency logged |
| 7 | `agents/state.py` + analyst nodes (technical/forecast/macro) on FakeLLM | Node tests: indicator reuse (no private recompute), uncertainty pinning, degraded-input reporting |
| 8 | `agents/trader.py` + `agents/risk_node.py` (engine wrapper, LLM-import-free) + import-graph purity test | Trader schema tests green; risk node vetoes/sizes identically to direct engine calls on crafted proposals |
| 9 | `agents/graph.py` + `agents/repository.py` (AgentRun-shaped persistence) | Full-graph matrix (§12) green; stored runs reshape to contract `AgentRun` field-for-field |
| 10 | `services/pipeline.py` (single-flight, cost rollup) + `scripts/run_pipeline_once.py` | Runner tests green; script runs the pipeline on the latest real detector flag from stored bars (real TimesFM + real or stubbed LLM per operator's key availability) |
| 11 | `api/routes_agents.py` + wire into `main.py`; Settings + `.env.example` additions; `news_cache` collection + any additive model extensions | Route tests green (auth/validation/409/404); frontend `npm run build` untouched (zero frontend diff); `ruff` + `mypy --strict` clean |
| 12 | End-to-end on demand: flagged setup → transcript in Mongo + gated/vetoed proposal + measured cost | Roadmap verify: run id + outcome + per-agent latency/cost table reported to the operator; malformed/outage drills fail safe (§8.4) |

---

## 14. Dependencies & Environment

**Add (backend `pyproject.toml`, all pinned with lower bounds confirmed at build time):**
`timesfm[torch]>=3.0` (pulls `torch>=2.0` CPU — warn: multi-GB install with weights;
document the long first `uv sync`; Python requirement is 3.10+, satisfied by the
repo's 3.12), `langgraph`, `langchain-core` (LangGraph's state dependency),
`httpx` already present (reused for OpenRouter + calendar + Currents — no new HTTP lib),
`beautifulsoup4`/`lxml` only if the implementer finds the JSON feed needs an HTML
fallback (default: no parser dependency; JSON first).

**`.env` additions (and `.env.example`):** `OPENROUTER_API_KEY` (required for runs),
`OPENROUTER_BASE_URL`, `OPENROUTER_TIMEOUT_S`, `AGENT_DEFAULT_MODEL` + four
`AGENT_MODEL_*` overrides, `CURRENTS_API_KEY`, `CURRENTS_CACHE_MINUTES`,
`CALENDAR_FEED_URL`, `CALENDAR_REFRESH_HOURS`, `CALENDAR_MAX_AGE_HOURS`,
`CALENDAR_BLOCK_MINUTES_BEFORE/AFTER`, `TIMESFM_MODEL_ID`, `TIMESFM_CONTEXT_BARS`,
`TIMESFM_HORIZON_BARS`, `TIMESFM_QUANTILES`, `PIPELINE_MAX_CONCURRENT`,
per-model `LLM_PRICE_PER_1K_*` estimates.

---

## 15. Definition of Done (Roadmap Verify Mapping)

| Roadmap verify | Where satisfied |
|---|---|
| Pipeline runs on demand against a real flagged setup | §13 steps 10 + 12 (script + `POST` route over stored real bars through the real detector) |
| Setup produces agent transcripts in MongoDB | §8.5 + §9 (per-agent I/O/latency/model/cost in `agent_logs`, shaped as `AgentRun`) |
| Gated (or vetoed) proposed trade | §8.2 Risk node (engine wrapper) + §8.4 outcome mapping; `trade` carries engine-sized lots, `veto` carries the gate struct |
| Cost per pipeline run measured and reasonable | §9 cost rollup + per-run log line; §13 step 12 reports the table to the operator against the ~$1–5/day PRD envelope |
| Unit tests: output parsing + malformed-LLM handling | §12 LLM-parsing + graph-fault rows; §13 steps 3 + 9 |

Plus, per this plan: every forecast persisted (success or named failure); calendar
windows flowing into the untouched Phase 3 seam; single-flight guard with 409 + skip
log; Risk node provably LLM-free; zero frontend diff; `ruff`, `mypy --strict`, and
`pytest` clean.

---

## 16. Risks & Operational Notes

- **TimesFM install weight.** `timesfm[torch]` + CPU torch is gigabytes and slow to
  install on Windows; the plan isolates it to one module and stub-weights in tests so
  only step 6+ needs the real checkpoint. If install pain threatens the phase, the
  fallback is keeping the interface + stub and deferring weight warm-up — the graph,
  news, and LLM work never block on it.
- **TimesFM 3.0 API newness.** The `timesfm3` evaluator API (`TimesFM3Evaluator` /
  `ModelConfig` / `predict_batch`) is newer and less battle-tested than the 2.x
  `from_pretrained` path. Mitigations: all TimesFM imports isolated to
  `timesfm_service.py`, all consumers depend on the `Forecaster` protocol, and the
  warm-up smoke test (§13 step 6) exercises the real checkpoint before any pipeline
  work builds on it. If the v3 API proves painful on Windows CPU, the fallback is a
  2.5 checkpoint behind the same protocol — the graph, news, and LLM work never block.
- **Free calendar feed fragility.** No SLA, format changes without notice. Mitigations:
  cached last-good with recorded age, fail-closed degradation flags, parser fixtures
  versioned against a saved sample response so a feed change shows up as a test
  failure, not a silent behaviour change.
- **LLM non-determinism in the audit trail.** Same setup rerun may yield different
  rationales. Mitigation: frozen input snapshots + model/prompt versions per step make
  each run reproducible *as a record* even though re-execution isn't bit-identical —
  that is the auditability standard for this phase.
- **Spend discipline.** 3–15 runs/day at Sonnet-class pricing stays inside the PRD
  envelope, but a stuck retry loop or verbose prompt can 10× a run. Mitigations:
  per-node timeouts, retry cap of 2, capped rationale lengths, per-run cost log line,
  and the single-flight guard preventing run pile-up.
- **No backtest coverage for agents.** Deliberate (§3): LLM runs are judged on
  demo-transcript quality in Phase 5+, never on backfilled "agent backtests" that
  would burn spend for statistically meaningless N. The Phase 3 deterministic backtest
  remains the quantitative backbone.
- **Kill-switch interplay.** The pipeline never pauses or resumes the system itself;
  it *reads* paused state through the engine like everything else. A paused system
  still records runs (outcome `veto`, reason `system-paused`) so operator-initiated
  pauses leave a complete transcript gap-free.
- **Deferred writers untouched:** `trades` and `equity_curve` remain schema-only;
  the pipeline writes `predictions` + `agent_logs` only. Phase 5 owns execution and
  lifecycle writes.

(End of file)
