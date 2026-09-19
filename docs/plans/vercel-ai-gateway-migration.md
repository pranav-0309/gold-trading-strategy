# Vercel AI Gateway migration plan — high reasoning for all agents

## 1. Goal

Switch LLM transport from OpenRouter to Vercel AI Gateway, keeping the
OpenAI-compatible `/chat/completions` wire format, and set high
reasoning for every agent.

Requested mapping (user-confirmed):

| Agent | Model (gateway ID) | Reasoning |
|---|---|---|
| macro | `deepseek/deepseek-v4.1-flash` | high |
| technical (chart) | `zai/glm-5.3-flash` | high |
| forecast | `zai/glm-5.3-flash` | high |
| trader | `zai/glm-5.3` | high |

## 2. Research findings (verified Sep 2026)

### 2.1 Gateway transport — OpenAI-compatible, drop-in
- Base URL: `https://ai-gateway.vercel.sh/v1`, auth `Authorization: Bearer $AI_GATEWAY_API_KEY`.
  Sources: Vercel AI Gateway docs (Chat Completions + Responses reasoning pages),
  gateway model pages for `deepseek-v4-flash` (V4 family reference), `zai/glm-5.3-flash`, `zai/glm-5.3`.
- Our `OpenRouterClient` already POSTs `{model, messages, temperature,
  response_format/tools}` to `{base}/chat/completions` with Bearer auth —
  only base URL + key + model strings need to change. No SDK switch required.
- Model IDs confirmed on gateway:
  - `deepseek/deepseek-v4.1-flash` (macro; operator-confirmed)
  - `zai/glm-5.3-flash` (1M ctx, multimodal, tool use + structured output)
  - `zai/glm-5.3` (1M ctx, text-only flagship)
- Caveat: resolved — operator confirmed macro ID as `deepseek/deepseek-v4.1-flash`.
  No catalog fallback needed.

### 2.2 Reasoning IS configurable through the gateway — YES
- Gateway Chat Completions accepts a `reasoning` object:
  `reasoning: { effort: none|minimal|low|medium|high|xhigh|max }`
  (mutually exclusive with `reasoning.max_tokens`). It maps to each provider's
  native config. AI SDK 7 shorthand (`reasoning: 'high'`) stops at `xhigh`;
  raw HTTP accepts `max` too.
- Native controls (for direct-provider reference, gateway translates):
  - DeepSeek V4 (official `thinking_mode` docs): `thinking: {type: enabled/disabled}`
    + `reasoning_effort: low|high|max` (default thinking enabled/high;
    `medium→high`, `xhigh→high`). Thinking mode ignores `temperature/top_p`.
  - GLM-5.3 / 5.3-Flash (Z.ai docs, rechecked Sep 2026): forced thinking —
    `thinking.type` only `enabled`, effort `low|high|max`. No "off".
    Recommended: `temperature: 1, top_p: 0.95, reasoning_effort: max`,
    `thinking: {type: enabled, clear_thinking: false}`.
- User decision (asked, answered): **high reasoning for all agents**.
  Gateway path = `reasoning: {effort: "high"}` on every request; optionally also
  send native `reasoning_effort: "high"` + `thinking: {type: "enabled"}`
  passthrough since gateway forwards unknown OpenAI-compatible fields to most
  providers (verify in step 5; keep gateway `reasoning.effort` as source of truth).

### 2.3 Is high-reasoning "quickly possible"? YES
- Change is ~15–30 lines in `backend/app/llm/client.py` (add reasoning fields
  to both `chat_json` and `chat_with_tools` payloads) + per-agent config
  plumbing in `config.py`/`settings.py`. No new deps, no new client class.
- One gotcha to handle in the same edit: current code always sends
  `temperature` 0.2–0.3. DeepSeek thinking ignores it; GLM wants ~1.0.
  Plan below makes temperature overridable per agent (defaults: macro 1.0,
  others 1.0 for GLM per vendor rec — or omit entirely for DeepSeek).

## 3. Code changes

### Step 0 — Confirm exact model IDs (done: operator-provided)
- Macro: `deepseek/deepseek-v4.1-flash`; technical/forecast: `zai/glm-5.3-flash`;
  trader: `zai/glm-5.3`. Optionally re-check `GET /v1/models` before first live run.

### Step 1 — `backend/app/llm/config.py`
- Add `AI_GATEWAY_BASE_URL = "https://ai-gateway.vercel.sh/v1"`.
- Keep `OPENROUTER_*` constants for backward compat but change defaults:
  `DEFAULT_MODEL` → `zai/glm-5.3-flash` (safe cheap default),
  base URL default → gateway.
- Add per-agent reasoning fields, e.g.
  `reasoning_effort_{technical,forecast,macro,trader}: str = "high"`,
  with `reasoning_for(agent)` accessor + validation against
  `{none,minimal,low,medium,high,xhigh,max}`.
- Optionally add per-agent `temperature` already exists — change defaults for
  GLM/DeepSeek (1.0) or add `omit_temperature` flag for DeepSeek.
- Extend `from_env()` (`AGENT_REASONING_TECHNICAL`, … + `AI_GATEWAY_API_KEY`
  fallback to `OPENROUTER_API_KEY`) and `from_settings()`.
- Update price-table defaults to gateway rates (§2.1) or leave estimates with
  TODO.

### Step 2 — `backend/app/settings.py`
- Add `ai_gateway_api_key`, `ai_gateway_base_url` (default gateway URL);
  keep `openrouter_*` as deprecated aliases (read both, gateway wins).
- Add `agent_reasoning_{technical,forecast,macro,trader}: str = "high"`.
- Adjust `agent_default_model` default + docstrings; update `_OPTIONAL_FIELDS`.
- Verify: `test_settings.py` defaults updated.

### Step 3 — `backend/app/llm/client.py` (core, ~20 lines)
- In `chat_json` payload add:
  ```python
  "reasoning": {"effort": self._config.reasoning_for(agent)},
  # native passthrough for DeepSeek/Z.ai (gateway forwards):
  "reasoning_effort": self._config.reasoning_for(agent),
  "thinking": {"type": "enabled"},
  ```
- Same three keys in `chat_with_tools` loop payload.
- Temperature: omit when model is DeepSeek (`deepseek/` prefix) or send
  per-agent configured value (1.0 for GLM). Simplest: always send configured
  temperature (defaults updated to 1.0) — DeepSeek ignores it harmlessly.
- Keep `response_format: {type: json_object}` for `chat_json`; keep tools loop
  as-is (gateway supports tool use for all three IDs; DeepSeek V4 Flash +
  GLM-5.3-Flash + GLM-5.3 all tagged tool-use capable).
- Auth header: `Bearer {ai_gateway_key or openrouter_key}`.
- Verify: extend `test_llm_client.py::test_auth_header_and_body_shape` to assert
  `reasoning.effort == "high"`.

### Step 4 — `.env.example` + operator `.env`
- Replace `OPENROUTER_*` block with:
  ```
  AI_GATEWAY_API_KEY=...
  AI_GATEWAY_BASE_URL=https://ai-gateway.vercel.sh/v1
  AGENT_DEFAULT_MODEL=zai/glm-5.3-flash
  AGENT_MODEL_MACRO=deepseek/deepseek-v4.1-flash
  AGENT_MODEL_TECHNICAL=zai/glm-5.3-flash
  AGENT_MODEL_FORECAST=zai/glm-5.3-flash
  AGENT_MODEL_TRADER=zai/glm-5.3
  AGENT_REASONING_TECHNICAL=high
  AGENT_REASONING_FORECAST=high
  AGENT_REASONING_MACRO=high
  AGENT_REASONING_TRADER=high
  ```
- Keep old `OPENROUTER_*` lines commented as deprecated fallback.

### Step 5 — Live verification (manual, 15 min)
- `python backend/scripts/verify_env.py` (update script to check gateway key).
- Single `chat_json("macro", …)` against gateway with a mock-safe prompt;
  assert 200, JSON body, `usage` present, latency logged.
- One `chat_with_tools` round for macro (Exa tools) — gateway must preserve
  `tool_calls` shape.
- If gateway strips `reasoning_effort`/`thinking`, drop them and keep only
  `reasoning.effort` (still max).

### Step 6 — Tests + docs
- Update `test_llm_client.py`, `test_tool_loop.py`, `test_settings.py`,
  `test_agents_nodes.py` for new defaults/env names.
- Update `frontend/src/components/settings/AgentConfigCard.tsx` MODELS list +
  labels (gateway IDs, "Vercel AI Gateway" key label) — display-only, no persist.
- Update `docs/plans/phase-4-ai-integration.md` §7.1 references (OpenRouter →
  gateway) or add short addendum; update `backend/scripts/live_dry_run.py`
  key check (`openrouter_api_key` → gateway key with fallback).

## 4. Risks / notes
- Cost: high reasoning burns output tokens (reasoning counts toward output).
  GLM-5.3 flagship is priciest ($1.40–$4.40/M); Flash tiers are cheap.
  Watch first invoices; per-model price table should be filled in.
- Latency: high thinking increases time-to-first-token; pipeline 300s budget
  still holds but macro (tool loop × high reasoning) is the long pole — keep
  `OPENROUTER_TIMEOUT_S`/loop budgets, raise only if timeouts appear.
- `response_format: json_object` + tools combo: unchanged behavior expected on
  gateway, but verify per Step 5 since some models reject strict-json + tools.
- Zero code changes needed to prompts or parsing — JSON schemas untouched.

## 5. Success criteria
1. `GET /v1/models` confirms the 3 IDs; `.env` pins them.
2. `pytest backend/tests/test_llm_client.py backend/tests/test_settings.py` green.
3. Manual gateway `chat_json` + `chat_with_tools` calls return valid JSON with
  `reasoning.effort=high` in the sent payload.
4. Pipeline dry run (`live_dry_run.py --pipeline auto --use-db`) reaches LLM
  stage without `llm-unavailable`.
