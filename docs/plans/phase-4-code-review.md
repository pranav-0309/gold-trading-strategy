# Phase 4 AI Integration — Code Review Report

**Date:** 2026-09-17
**Scope:** Uncommitted Phase 4 work vs `docs/plans/phase-4-ai-integration.md`
(new `backend/app/forecast/`, `backend/app/news/`, `backend/app/llm/`,
`backend/app/agents/`, `backend/app/services/pipeline.py`,
`backend/app/api/routes_agents.py`, `backend/scripts/run_pipeline_once.py`,
plus modified `settings.py`, `main.py`, `db/models.py`, `db/collections.py`,
`.env.example`, `pyproject.toml`)
**Verification performed:** full suite `548 passed`, `ruff check` clean,
`mypy --strict` clean (28 source files), zero frontend diff, no `contract.ts` change.
Subagent dispatch was unavailable (Task tool cancelled), so this is a direct manual review.

## Verdict

Solid, well-isolated implementation. Hard rules hold, fail-closed discipline is real,
tests are meaningful. **No Critical security hole.** One **Important concurrency bug**
(single-flight guard is racy), two **Important validation gaps** (Trader ATR math and TP
side never enforced), and one **Important config inconsistency** (LLM settings bypass).
The rest are Minor/hardening notes.

## Verified positives (do not "fix")

- Hard rules hold: `timesfm3`/`torch` imported only lazily inside
  `forecast/timesfm_service.py:166`; `langgraph` only in `agents/graph.py:21`;
  `risk_node.py` imports nothing from `app.llm` (verified by grep).
- All four agent routes behind `require_auth` (`routes_agents.py:34`).
- `pass` vs `veto` semantics preserved end-to-end
  (`risk_node.py:92-94`, `graph.py:191-197` — trader reason preferred over generic risk label).
- Fail-closed paths: calendar stale, news degraded, forecast failure, LLM outage →
  `pass`, never un-gated trade. Backstop persists even on unexpected exception
  (`pipeline.py:478-523`).
- `risk_node.py` correctly maps trader-pass/invalid proposal to `pass`, never `veto`.

---

## Important findings

### I1. Single-flight guard is racy — overlapping triggers queue instead of 409
**File:** `backend/app/services/pipeline.py:363-378`

```python
lock = _flight_lock()
if lock.locked():      # check ...
    raise PipelineBusyError(setup_id)
...
async with lock:       # ... then acquire (TOCTOU)
```

Two coroutines on the same loop can both observe `locked() == False`, then serialize
on `async with lock`: the second waits 30–90 s behind the first instead of failing fast
with 409, then runs sequentially once the marker is released. The Mongo marker
(`claim_pipeline_run`) only helps across processes/restarts, not this race — the second
caller is already parked inside `async with` before it ever reaches `claim`.
**Fix:** non-blocking acquire (e.g. `if lock.locked(): busy`, else use
`asyncio` try-lock / hold the lock via `lock.acquire()` without await suspension
between check and acquire), or rely on the Mongo marker as the single source of truth
by claiming *before* touching the in-process lock.

### I2. Trader ATR math is prompt-only — never validated
**Files:** `backend/app/agents/trader.py:146-147`, `graph.py:146-150`, `risk_node.py:108-127`

`resolved` config is discarded (`_ = resolved`); `expected_sl_tp()` and
`TraderConfig.from_strategy_params()` exist but are **only referenced in tests**
(grep confirms zero production callers). The LLM's `entry/sl/tp` pass straight through
to `run_risk`, which builds `TradeIdea(sl_distance=|entry-sl|, price=entry)` and sizes
purely on risk-$. A hallucinating model proposing a 650-wide stop still sizes (tiny lots)
and yields `trade`. Plan §8.2 says "SL from ATR × multiplier … same constants Phase 3 uses".
**Fix:** after `parse_trader`, recompute `expected_sl_tp(direction, entry, atr, config)`
and reject (→ `pass trader-unavailable` or clamp + flag) when deviation exceeds tolerance;
wire `TraderConfig.from_strategy_params(detector params)` so constants can't drift.

### I3. No TP-side / R:R sanity check — negative-expectancy proposals can pass
**Files:** `backend/app/agents/trader.py:204-213`, `backend/app/agents/risk_node.py:98-112`

`run_risk` validates `entry/sl > 0` but never looks at `tp`: a `trade` with TP on the
wrong side of entry (long with `tp < entry`) or TP inside the spread passes the gate as
long as sizing survives. The engine prices risk from SL distance only.
**Fix:** in `run_trader` or `run_risk`, require TP on the profitable side and
`tp_distance >= k * sl_distance` (or at minimum `tp != entry` + correct side), else `pass`.

### I4. LLM/news/forecast config bypasses `Settings` — dual source of truth
**Files:** `backend/app/llm/config.py:71-105`, `backend/app/services/pipeline.py:347-357`,
`backend/app/news/calendar.py:50-56`, `backend/app/news/currents.py:65-71`,
`backend/app/forecast/windows.py:68-79`, `backend/app/settings.py:98-178`

`Settings` gained the full Phase 4 surface (§11), but the pipeline resolves everything
via `AgentLLMConfig.from_env()` / `CalendarConfig.from_env()` / `CurrentsConfig.from_env()` /
`ForecastConfig.from_env()` reading `os.environ` directly. Consequences:
- `Settings` values (and anything a future Phase 6 UI writes via `ConfigService`/DB) never
  reach the pipeline; only process env does.
- `PIPELINE_MAX_CONCURRENT` (`settings.py:168`) is dead — the runner hardcodes single-flight.
- `AgentLLMConfig.price_table` is never populated from env — only flat
  `LLM_PRICE_PER_1K_*` apply, despite plan §11 per-model estimates.
- `PROMPT_VERSION` env override weakens the "bump only by deliberate edit" audit pinning.
**Fix:** single wiring function that builds all Phase 4 configs from `Settings`
(passed via `ContextDep`/script), keeping `from_env()` as test fallback only; either wire
or remove `PIPELINE_MAX_CONCURRENT`; document `price_table` population or drop the field.

### I5. `llm-unavailable` early exit skips forecast + calendar freeze, mislabels flags
**File:** `backend/app/services/pipeline.py:556-584`

When `OPENROUTER_API_KEY` is absent, the runner returns before step 3/2: no `predictions`
document is written (violates "every forecast persisted, success or named failure"),
and `forecast_degraded=True, calendar_stale=True, news_degraded=True` are asserted without
measuring anything. The transcript records a pass with zero provenance.
**Fix:** run forecast + calendar/news freeze first (they don't need the LLM key), persist
both, then short-circuit the graph — or document the deviation and record
`forecast_ref=None` explicitly with reason `llm-unavailable-pre-freeze`.

### I6. TimesFM singleton is first-call-wins — later config changes silently ignored
**File:** `backend/app/forecast/timesfm_service.py:271-280`, `backend/app/services/pipeline.py:599`

`get_singleton(forecast_config)` caches the first instance forever; every later
`run_pipeline_for_setup` passes a fresh `ForecastConfig` that is silently dropped
(quantiles, horizon, checkpoint changes require a process restart).
**Fix:** key the singleton by config, or detect config drift and rebuild with a warning log.

### I7. Long-poll trigger route awaits 30–300 s with no polling protocol
**File:** `backend/app/api/routes_agents.py:118-169`, `backend/app/services/pipeline.py:63`

`POST /api/agent-runs/run` awaits the full run (30–90 s nominal, `GRAPH_TIMEOUT_S=300`).
HTTP clients/proxies routinely time out at 30–60–120 s; on disconnect the run may cancel
mid-flight or orphan (marker then blocks triggers for up to 15 min via stale reclaim).
Plan §10 accepts "no polling for v1", but this is the most likely operator-visible failure.
**Fix (Phase 5 or now):** return 202 + run id immediately and let `GET` poll, or at minimum
document timeout expectations and verify disconnect behaviour (cancel vs orphan) in a test.

---

## Security notes (no Critical; fix at leisure)

### S1. Raw exception/provider text persisted into served provenance
**Files:** `pipeline.py:204-207` (`news-error: {exc}`), `currents.py:249,256,296`
(`currents-http-{status}: {text[:200]}`, `currents-unreachable: {exc}`)

Degraded reasons flow into `agent_logs.provenance` → served by
`GET /api/agent-runs/{id}`. Provider response snippets and exception strings can carry
paths, hostnames, or reflected credentials. Single-operator threat model keeps this Minor,
but sanitize: persist error *codes* (`currents-http-500`) and log full text server-side only.

### S2. `OPENROUTER_BASE_URL` / `CALENDAR_FEED_URL` are unauthenticated SSRF knobs
**Files:** `settings.py:104-106,136-139`, `pipeline.py:148-149`, `calendar.py:153-165`

Overridable server-side fetch targets with no allowlist and no response-size cap; a large
calendar JSON is held fully in memory (`response.json()`). Operator is trusted, so Minor —
but add a byte cap + content-type check on the calendar fetch, and note mirrors must be
explicitly allowlisted in Phase 6 UI work.

### S3. Unbounded LLM output parsed with greedy brace-span
**File:** `backend/app/llm/parsing.py:87-100`

`_extract_object` slices `find("{")..rfind("}")` and `json.loads` the whole span with no
length/depth guard; the LLM is an untrusted third party. A multi-MB or deeply-nested body
burns CPU inside the request path. Add a raw-length cap (e.g. 8–16 KB, rationales are ≤500
chars) before parsing; reject oversize as `MalformedResponse`.

### S4. Auth/error-envelope handling is correct — one residual
**File:** `routes_agents.py:34,128-168`

Router-level `require_auth` covers all four routes; 409/404/422/503 mapping follows the
Phase 2 convention. Residual: `run_pipeline_for_setup` can raise `ValueError`
(`_build_risk_inputs`, missing equity/spec) which has no mapped handler on this router —
surfaces as 500 rather than 422. Either validate earlier (route returns 422 when
broker snapshot missing — already covered) or map `ValueError` → 422 in the trigger.

---

## Minor correctness / edge cases

1. **Dead constant:** `MARKER_STALE_AFTER_MS` (`pipeline.py:60`) is never passed;
   `claim_pipeline_run` uses its own default `900_000`. Reference the constant at the call
   site or delete one.
2. **Backstop mislabels flags:** `_backstop` (`pipeline.py:520-522`) asserts all-degraded
   unconditionally. Prefer `True` only for unknown, or record `reason`-scoped flags.
3. **`_risk_step` input hash ignores TP** (`graph.py:104`): `risk:{decision}:{entry}:{sl}` —
   two proposals differing only in TP share a hash. Include TP (and reason) in the hash.
4. **Forecast-degraded analyst keeps `error_code=None`** (`forecast_node.py:129-145`):
   degraded-forecast step has `error_code=<forecast error>` on the *step* but
   `AnalystResult.error_code=None`, so "≥1 analyst valid" counting treats a max-uncertainty
   stub as a real analyst. Intended (trader should proceed), but the dual channel
   (`output.forecastDegraded` + step `error_code`) is easy to misread — assert the trader's
   `llm-unavailable` gate counts it as valid explicitly in a test.
5. **`_to_bundle` bias mapping** (`routes_agents.py:64`): `"bullish" if setup.bias == "long"
   else "bearish"` — a neutral-bias setup with a directional flag would mislabel; harmless
   today (neutral returns no setup) but assert `setup.bias in ("long","short")`.
6. **Detector rescan cost:** `_resolve_setup` runs up to 96 full `detector.evaluate` calls
   plus H4/H1 list filters per candidate on every trigger (route *and* script). Fine at
   3–15 runs/day, but log scan latency; consider caching the latest flag.
7. **Rate limiter is per-instance, reset every run** (`currents.py:174-212,319`):
   `fetch_all` makes 4 sequential live calls (queries = 4, under the 5/min budget), but the
   bucket never accumulates across runs since the client is constructed per run. Either make
   it process-wide or document that the 5/min cap only bounds single-run bursts.
8. **`predictions/latest` sorts by `timestamp` (seconds, bar time)** (`forecast/repository.py:79-84`,
   `routes_agents.py:203-215`): ties on the same bar are arbitrary, units (s) differ from
   agent runs (ms), and shape is undocumented (diagnostic). Fine — just note the unit
   mismatch for any Phase 6 consumer.
9. **`symbolDxy` vs `symbol_dxy` naming** (`forecast/repository.py:56`): additive key uses
   `symbolDxy` while neighbouring keys are `maxBarTime/lastCloses/checkpointId` — consistent
   camelCase, no action; flagging only so Phase 5 doesn't "normalize" it into a migration.
10. **Naive-datetime handling** (`news/cache.py:41-45`, `news/windows.py:60-63`,
    `currents.py:131-148`): naive treated as UTC in three duplicated helpers. Correct
    (PyMongo returns naive UTC), but extract one shared `_as_utc` to avoid drift.
11. **`_env_int` via `int(float(...))`** (`currents.py:41-45`, `macro.py:24-28`,
    `technical.py:25-30`): silently accepts `"60.9"` → `60`. Use strict `int(str)` for
    minute/count knobs or document truncation.
12. **Script spec defaults** (`scripts/run_pipeline_once.py:44-51`): paper `SymbolSpec`
    diverges from the broker registry (route path uses live spec). A veto/trade mismatch
    between script and route for the same setup is possible — log the spec source on the run.

## Efficiency (all good, one watch item)

- TimesFM: single `(2, context)` `predict_batch`, one forward pass (`use_symmetric_averaging=False`),
  `asyncio.to_thread` offload, lazy singleton — matches plan. No per-series loop found.
- Graph fan-out (technical/forecast/macro parallel) confirmed in `graph.py:158-163`.
- Cache-first news + calendar `should_refresh` gate confirmed; no N+1 queries spotted
  (single `find_one` per cache key, one `insert_one` per forecast/run).
- **Watch:** `_resolve_setup` + forecast + 4 LLM calls + 4 Currents queries happen *serially*
  in `_run_once` (forecast → calendar → news → graph). Calendar fetch and news fetch are
  independent — `asyncio.gather` them to shave seconds off the 30–90 s budget.

## Test coverage assessment

Meaningful, not ceremonial: malformed/truncated/prose-wrapped fixtures, DXY gap ≤2 vs abort,
stale-feed degradation, single-flight `RunBusy`, cost rollup, risk purity, parity. Gaps to close:
- No test for I1 race (two concurrent `run_pipeline_for_setup` → second gets `PipelineBusyError`
  without waiting). Add with two tasks + slow graph stub.
- No test binding `TraderConfig.from_strategy_params` into the pipeline (I2) — the function is
  dead code until wired.
- No test asserting TP-side validity (I3).
- No test for trigger-route client timeout/orphan behaviour (I7).
- `test_module_imports_without_timesfm_or_torch` exists — keep it; add the symmetric
  `langgraph`-isolation and `risk_node`-imports-no-`app.llm` import-graph tests if not already
  present (plan §12 requires the latter — verify it's in the suite).

## Suggested fix order

1. I1 (concurrency) + I7 (trigger protocol) — operator-visible reliability.
2. I2 + I3 (trader validation) — money-adjacent correctness.
3. I4 (Settings wiring) + I6 (singleton drift) — config integrity.
4. I5 (early-exit provenance) + S1–S4 hardening.
5. Minor items + watch-item `asyncio.gather` for calendar/news.
