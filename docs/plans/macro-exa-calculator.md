# Plan: Agentic Exa Search for Macro + Calculator Tool for Forecast (v2)

> Status: PLAN ONLY — no code changed yet.
> v2 rewrite per user: NO pre-fetch into prompt. Macro searches by itself via tools. Forecast gets a calculator tool. Trader stays deterministic.
>
> Locked decisions:
> - Exa tools = `web_search_exa` + `web_fetch_exa` + `web_search_advanced_exa`. NO `agent_run` (hard block).
> - Domains = ALL 14 (Tier 1+2+3, see §3.1).
> - Fetch = full bodies, not headlines-only (top-3 fetch per search).
> - Macro = agentic tool loop (model calls search/fetch itself, instructed via system prompt).
> - Forecast = `calculate_expected_move_pct` tool the model must call; deterministic fallback if it skips.
> - Trader = deterministic engine levels (unchanged — LLM outputs no numbers).

## 1. Goal

1. **Macro** (`backend/app/agents/macro.py`) becomes a tool-using agent: it decides its own queries, calls Exa search (normal + advanced) and fetch tools mid-reasoning, then emits `{sentiment, event_risk, confidence, rationale}` grounded in what it actually read.
2. **Forecast** (`backend/app/agents/forecast_node.py`) gets a `calculate_expected_move_pct` tool so `expected_move_pct` is computed exactly, not hallucinated — while keeping the model in the loop as requested.
3. **Trader** keeps deterministic `entry/sl/tp` (engine-computed, LLM outputs direction/conviction only) — no change from v1 plan, still the safest option.

## 2. Current State (verified in code)

- Pipeline: `START -> [technical, forecast, macro] -> trader -> risk -> END` (`backend/app/agents/graph.py`).
- `OpenRouterClient.chat_json(agent, system, user)` (`backend/app/llm/client.py`) is the ONLY LLM transport. No `tools=` support today. `response_format: json_object` only.
- Macro today: frozen `CalendarSnapshot` + `NewsResult` (Currents, 20 headlines) rendered to text → one LLM call → `parse_macro`. No tools.
- Forecast today: frozen TimesFM summary → one LLM call → `{direction, expected_move_pct, uncertainty, rationale}` with hand-computed pct.
- Trader today: LLM returns `entry/sl/tp`; `validate_trader_levels()` ±25% guard (`agents/trader.py`).
- `Settings` + `.env.example` own env; `AgentLLMConfig.from_settings()` is the pattern (I4). Tests use `FakeLLM` (`llm/fake.py`) with `script(agent, json)`.

## 3. Locked Decisions

### 3.1 Domains — all 14

`EXA_INCLUDE_DOMAINS` (in `news/keywords.py`):

```python
EXA_INCLUDE_DOMAINS = (
    # Tier 1 — wires + official
    "reuters.com", "bloomberg.com", "federalreserve.gov", "bls.gov", "forexfactory.com",
    # Tier 2 — markets press
    "wsj.com", "ft.com", "cnbc.com", "marketwatch.com", "investing.com",
    # Tier 3 — gold/FX specific
    "kitco.com", "fxstreet.com", "dailyfx.com", "goldprice.org",
)
```

Review after 1 week: if Tier 3 proves clickbaity, demote to search-only (no fetch) or drop. Decision logged in PR.

### 3.2 Tools exposed (allowlist = exactly 4)

| Tool | Who can call it | Purpose |
|------|-----------------|---------|
| `web_search_exa` | macro only | Quick ordinary search (`query`, `numResults`). |
| `web_search_advanced_exa` | macro only | Filtered search (`query`, `includeDomains`, `startPublishedDate`, `maxAgeHours`, `highlights`). Preferred for trading — freshness + domain pinning. |
| `web_fetch_exa` | macro only | Fetch 1–3 article bodies by URL/ID → clean markdown for grounding `rationale`. |
| `calculate_expected_move_pct` | forecast only | `(point_last - last_close)/last_close*100`, clamped [-10,10]. Exact decimal math in Python. |

`agent_run` is NEVER registered, NEVER forwarded. The executor rejects any `agent_run` call by name (defense in depth even if the model hallucinates it). Grep test guards this.

### 3.3 Agentic (not pre-fetch) — what changes vs v1

v1 plan pre-fetched Exa in `pipeline.py` and pasted headlines into the prompt. **v2 deletes that.** Instead:

- `pipeline.py` only builds a **tool executor** (authenticated MCP client) and injects it via `GraphDeps`.
- The **model** decides queries, calls tools mid-reasoning, reads results, then emits final JSON.
- Currents headlines + calendar status remain as **fallback context** in the prompt (so macro still works with no Exa key), but Exa results are NEVER pre-pasted — they arrive as `tool` messages inside the loop.
- All tool calls + results are recorded in `StepRecord.output.tool_calls` for `agent_logs` audit.

## 4. Architecture

```text
GraphDeps (new fields)
 ├─ exa_executor: ExaMCPToolExecutor | None   (macro tools)
 └─ calc_executor: CalcToolExecutor (or shared ToolExecutor)  (forecast tool)

macro.run_macro(calendar, news_fallback, llm, llm_config, tools=exa_executor)
 └─ llm.chat_with_tools("macro", system_w_tool_instructions, user_w_calendar+currents_fallback,
                        tools=[web_search_exa, web_search_advanced_exa, web_fetch_exa])
     ├─ assistant → tool_calls(search) → executor → MCP https://mcp.exa.ai/mcp → tool results
     ├─ assistant → tool_calls(fetch top URLs) → executor → MCP → article bodies
     └─ assistant → final JSON {sentiment, event_risk, confidence, rationale}

forecast.run_forecast(result, llm, llm_config, tools=calc_executor)
 └─ llm.chat_with_tools("forecast", system, user_w_point_paths,
                        tools=[calculate_expected_move_pct])
     ├─ assistant → tool_calls(calculate_expected_move_pct{last, point_last}) → python → {pct}
     └─ assistant → final JSON {direction, expected_move_pct(=tool value), uncertainty, rationale}
```

Transport: `ExaMCPToolExecutor` speaks MCP Streamable-HTTP to `EXA_MCP_URL` with `x-api-key` header, calling only the 3 allowed MCP tools. MCP SDK (`mcp` python package) is primary; the executor isolates transport in one method so a direct `POST https://api.exa.ai/search` fallback is a ~20-line swap.

## 5. Implementation Steps

### Phase A — Tool plumbing (shared)

**A1. New `backend/app/llm/tools.py`** (~150 lines, pure schemas + executor protocol):

- `ToolSpec(name, description, parameters: dict)` OpenAI-compatible definitions for the 4 tools (JSON Schema for args).
- `ToolExecutor` protocol: `async def execute(name: str, args: dict) -> str` (returns tool-result string, never raises — errors become `"error: <code>"` strings so the model can adapt).
- `ALLOWLIST = {"web_search_exa", "web_fetch_exa", "web_search_advanced_exa", "calculate_expected_move_pct"}`. Any other name → `"error: tool-not-allowed"`.
- `CalcToolExecutor`: implements `calculate_expected_move_pct{last_close: float, point_last: float}` → `"{\"expected_move_pct\": 0.812}"` computed as `(point-last)/last*100`, clamped, rounded to 3 decimals. Pure, no network. Rejects non-positive prices with error string.

**A2. Extend `backend/app/llm/client.py`** — add `chat_with_tools()` alongside existing `chat_json()` (do NOT modify `chat_json` — technical/trader keep using it):

```python
async def chat_with_tools(self, agent, system, user, *, tools: list[dict],
                          execute, max_iters: int = 4, model=None) -> ChatResultWithCalls
```

- Sends `tools=` + `tool_choice="auto"` + `response_format: json_object` on the final turn only (OpenRouter/OpenAI pattern: when `tool_calls` present, response is tool calls; when absent, parse as final JSON).
- Loop: POST → if `tool_calls` and iters left → `execute(name, args)` for each (bounded concurrency 3) → append `assistant(tool_calls)` + `tool` messages → re-POST. If no `tool_calls` → return final `ChatResult` + recorded `tool_calls` log.
- Guards: `max_iters=4` (macro: ~2 searches + 1-2 fetches; forecast: 1 calc), per-call timeout = existing `openrouter_timeout_s`, total loop budget 120s (inside 300s graph budget). On transport/HTTP error mid-loop → raise same typed `LLMError` as today (node maps to `unavailable`).
- `ChatResultWithCalls = ChatResult + tool_calls: tuple[ToolCallRecord(name, args, result_preview, latency_ms)]`. Full results stored; preview capped at 2000 chars in the step log, full text in `agent_logs` extras (cap 16KB per existing `MAX_LLM_RAW_CHARS`).
- `FakeLLM` (`llm/fake.py`): add `script_tools(agent, turns: list)` — canned `tool_calls` then final JSON — so node tests can simulate agentic runs with zero network.

**A3. New `backend/app/news/exa_tools.py`** (~280 lines, the MCP bridge):

- `ExaToolConfig(frozen)`: `api_key, mcp_url (default with ?tools=web_search_exa,web_fetch_exa,web_search_advanced_exa), timeout_s=15.0, max_results=10, max_age_hours=48, include_domains=EXA_INCLUDE_DOMAINS, max_fetch_urls=3, cache_minutes=30`. `from_env()` (`EXA_API_KEY`, `EXA_MCP_URL`, `EXA_MAX_RESULTS`, `EXA_MAX_AGE_HOURS`, `EXA_CACHE_MINUTES`, `EXA_MAX_FETCH_URLS`) + `from_settings(settings)`.
- `ExaMCPToolExecutor(config, transport=None, cache=None)` implementing `ToolExecutor.execute`:
  - `web_search_exa{query, numResults?}` → MCP `tools/call` → return `"[{title} | {url} | {snippet}]..."` (cap 10, snippet 300 chars).
  - `web_search_advanced_exa{query, includeDomains?, startPublishedDate?, maxAgeHours?, numResults?}` → same, defaults `includeDomains=EXA_INCLUDE_DOMAINS`, `maxAgeHours=EXA_MAX_AGE_HOURS`. This is the DEFAULT the macro instructions push the model toward.
  - `web_fetch_exa{urls: list[str] (max 3)}` → MCP fetch → clean markdown per URL capped ~3000 chars each.
  - `agent_run` or anything else → `"error: tool-not-allowed (agent_run is disabled)"`, logged as warning. Never forwarded to MCP.
  - Caching: reuse `NewsCache` with `exa:` key prefix on search results (fetch bodies are NOT cached — always live). `None` cache = live-or-empty.
  - Rate limit: reuse `_RateLimiter(5/min)` pattern. Never raises: timeouts/429/5xx/bad-payload → `"error: exa-<code>; use currents fallback"` string so the model degrades gracefully in-loop.
- Hard rule: the literal `agent_run` MUST NOT appear as a callable tool; only in the blocklist + test.

**A4. Settings + env** (`settings.py`, `.env.example`):

- New: `exa_api_key (repr=False)`, `exa_mcp_url` (default with 3-tool filter), `exa_cache_minutes=30`, `exa_max_results=10`, `exa_max_age_hours=48`, `exa_max_fetch_urls=3`, `macro_max_tool_iters=4`, `forecast_max_tool_iters=2`. Add `exa_api_key` to `_OPTIONAL_FIELDS`.
- `.env.example` documents all + the allowlist rule (only default MCP URL or allowlisted mirror — same SSRF posture as calendar feed).

### Phase B — Macro becomes agentic

**B1. `backend/app/llm/prompts.py` — new `MACRO_TOOL_SYSTEM` addition** (append to existing `MACRO_SYSTEM`, no schema change):

```text
You have live web-search tools. Use them before answering:
1. Call web_search_advanced_exa 1–2 times with queries like "gold price Fed decision",
   "XAU/USD outlook", "US dollar index". Always set includeDomains to the
   provided list and maxAgeHours <= 48.
2. Then call web_fetch_exa once with the top 2–3 URLs to read full article bodies.
3. Currents headlines + calendar in the prompt are FALLBACK context (may be stale).
   Prefer what you fetched via tools when they conflict.
4. If every tool returns error:, say so in rationale and answer from fallback context.
5. Finish with the single JSON object only — no prose, no fences.
Final JSON: {"sentiment": ..., "event_risk": ..., "confidence": ..., "rationale": ...}
```

- `build_macro_prompt()` gains a `tool_hint: str` block listing the domain allowlist + freshness default so the model doesn't invent them.
- `PROMPT_VERSION` stays `phase4-v1` (no schema change; prose-only instruction append — note in PR).

**B2. `backend/app/agents/macro.py` — `run_macro(..., tools: ToolExecutor | None)`**:

- New optional param `tools` (executor). When `None` (tests, no key) → legacy single `chat_json` path (unchanged behavior).
- When present → `chat_with_tools("macro", system, user, tools=[3 exa specs], execute=tools.execute, max_iters=config.max_tool_iters)`.
- Parse final JSON with existing `parse_macro` (unchanged). On `MalformedResponse`/loop exhaustion → `unavailable` (existing §8.4 path).
- `StepRecord.output` extras: `tool_calls: [{name, args, preview, latency}]`, `tools_used: bool`, `exa_degraded: bool` (true when all tool results were error strings). `MacroConfig` gains `max_tool_iters=4`.
- No signature break for old callers: `tools=None` default.

**B3. `backend/app/agents/graph.py` + `pipeline.py`**:

- `GraphDeps` gains `exa_tools: ToolExecutor | None` (built once per run in `pipeline._run_once` from `ExaToolConfig.from_settings`, `None` when `EXA_API_KEY` absent). Passed to `run_macro`. No `_load_exa` pre-fetch (v1 step deleted — do NOT implement it).
- `_load_news` (Currents) STAYS as fallback context. Provenance gains `exa_tools_used: bool` + `exa_tool_calls: int` (additive).

### Phase C — Forecast calculator tool

**C1. `backend/app/llm/prompts.py` — `FORECAST_SYSTEM` append**:

```text
You have a calculator tool calculate_expected_move_pct. You MUST call it once
with {"last_close": <XAU last from summary>, "point_last": <last XAU point value>}
before answering. Use its returned expected_move_pct verbatim in your final JSON.
Do not compute the percentage yourself.
```

- `build_forecast_summary()` keeps rendering `last closes` + `point path` (the numbers the model feeds to the tool). No pre-computed pct in the prompt (the model must call the tool — that's the point).

**C2. `backend/app/agents/forecast_node.py` — `run_forecast(..., tools)`**:

- New optional `tools` param (defaults to a local `CalcToolExecutor()` so the tool works even with no Exa key).
- Calls `chat_with_tools("forecast", ..., tools=[calc spec], max_iters=2)`.
- After parse: VALIDATE `output.expected_move_pct` against deterministic recompute (`compute_expected_move_pct()` pure helper — keep from v1 plan as the validator). If `|llm - truth| > 1e-6` (model skipped the tool / edited the number) → override with truth + record `move_pct_corrected: true`, `llm_move_pct` in step extras. This keeps the tool-first design with a deterministic safety net.
- Failure path unchanged (`success==False` → flat/0.0/1.0, no LLM call).

**C3. Keep `expected_move_pct` in schema** (answers the earlier open question): YES keep — now it carries the tool's value, and `llm_move_pct` vs final gives the drift signal for free.

### Phase D — Trader (no change, deterministic)

- Implement v1 Phase B exactly: LLM outputs `{decision, direction, confidence, rationale}`, Python computes `entry/sl/tp` via `expected_sl_tp()`. No calculator tool for trader (engine math is already exact; adding a tool would only add failure modes).

## 6. Data Flow (v2, agentic)

```text
_run_once
 ├─ TimesFM → forecast node → (model CALLS calculate_expected_move_pct) → {direction, pct=tool, uncertainty}
 ├─ calendar + Currents fallback ──> macro node ── model CALLS web_search_advanced_exa ×1-2 ── model CALLS web_fetch_exa ──> {sentiment, event_risk, confidence, rationale*}
 ├─ technical (unchanged, no tools)
 └─ trader (LLM direction only → engine levels) → risk → persist (steps include tool_calls)
```

*Macro rationale must cite fetched URLs (e.g. "per reuters.com/... Fed..."), enforced by prompt instruction.

## 7. Failure & Safety Matrix

| Fault | Behavior |
|-------|----------|
| `EXA_API_KEY` absent | `exa_tools=None` → macro legacy `chat_json` path on Currents fallback; `exa_tools_used=False`; run continues |
| Tool returns `error: exa-*` | Model instructed to fall back to Currents context and note it in rationale; loop continues |
| Model never calls tools (max_iters exhaust with no calls, just JSON) | Accept the JSON (it answered from fallback) but mark `tools_used=False`; do NOT fail the run |
| Tool loop exceeds `max_iters` | Take last assistant message; if not valid JSON → `unavailable` (existing path) |
| `agent_run` hallucinated by model | Executor returns `error: tool-not-allowed`; warning logged; model must use the 3 search tools |
| Forecast skips calculator | Deterministic validator overrides pct + flags `move_pct_corrected`; run continues |
| Calc args non-numeric / non-positive | Tool returns error string; model retries once, else validator fills truth |
| MCP transport down / slow | Per-tool 15s timeout; error string in-loop; total macro tool budget ~60s, forecast ~20s, inside 300s graph budget |
| Any exception in executor | Caught → error string, never raises into graph |

## 8. Out of Scope

- `agent_run` (excluded + blocklisted + grep-tested).
- Calculator/Exa tools for `technical`, `trader`, `risk` (macro + forecast only).
- Changes to TimesFM, calendar feed, Currents client, frontend, live loop execution.
- `PROMPT_VERSION` bump (instruction appends only, no schema change — revisit in review if wording is judged meaning-changing).

## 9. Verification

1. `pytest backend/tests/test_exa_tools.py backend/tests/test_tool_loop.py backend/tests/test_agents_nodes.py backend/tests/test_agents_graph.py backend/tests/test_llm_parsing.py backend/tests/test_routes_agents.py -q` green.
2. `rg "agent_run" backend/app/news/exa_tools.py backend/app/llm/tools.py` → only blocklist + test hits, zero callable registrations.
3. Macro test with `FakeToolExecutor` (canned search→fetch→final JSON): assert model sequences calls correctly, final `MacroOutput` parsed, `tool_calls` logged (2 searches + 1 fetch).
4. Macro test with error-string tools: assert falls back to Currents, `exa_degraded=True`, valid JSON still emitted.
5. Forecast test: model that skips calc → pct overridden to truth, `move_pct_corrected=True`. Model that calls calc → pct equals tool value exactly.
6. Trader test: proposal levels exactly `expected_sl_tp()` (unchanged from v1).
7. Live sandbox: one run with real `EXA_API_KEY` → `agent_logs` macro step shows `tools_used=True`, fetched URLs in rationale, `tool_calls.length >= 2`.

## 10. File Touch List (exact)

New:

- `backend/app/llm/tools.py` (ToolSpec, allowlist, CalcToolExecutor)
- `backend/app/news/exa_tools.py` (ExaMCPToolExecutor, ExaToolConfig)
- `backend/tests/test_exa_tools.py` (MCP mock transport, blocklist, cache, rate-limit)
- `backend/tests/test_tool_loop.py` (chat_with_tools loop, max_iters, FakeLLM script_tools)

Edit:

- `backend/app/llm/client.py` (add `chat_with_tools`, `ChatResultWithCalls`, `ToolCallRecord`)
- `backend/app/llm/fake.py` (add `script_tools`)
- `backend/app/llm/prompts.py` (MACRO_TOOL_SYSTEM append + tool_hint, FORECAST calc instruction, TRADER deterministic text from v1)
- `backend/app/llm/parsing.py` (TraderOutput strip from v1; forecast unchanged)
- `backend/app/news/keywords.py` (add `EXA_QUERIES`, full 14-domain `EXA_INCLUDE_DOMAINS`)
- `backend/app/settings.py` (+ `exa_*`, `macro_max_tool_iters`, `forecast_max_tool_iters`)
- `backend/.env.example` (same vars documented)
- `backend/app/agents/macro.py` (`tools` param, tool loop path, step extras, `MacroConfig.max_tool_iters`)
- `backend/app/agents/forecast_node.py` (`tools` param, `compute_expected_move_pct` validator, step extras)
- `backend/app/agents/trader.py` (v1 deterministic levels — unchanged design)
- `backend/app/agents/graph.py` (`GraphDeps.exa_tools`)
- `backend/app/services/pipeline.py` (build executor per run, inject; NO pre-fetch; provenance `exa_tools_used/exa_tool_calls`)
- Tests: `test_agents_nodes.py`, `test_agents_graph.py`, `test_llm_parsing.py`, `test_pipeline_runner.py`
- Docs: `docs/plans/phase-4-ai-integration.md` §6.2 note
