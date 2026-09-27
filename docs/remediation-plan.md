# Remediation Plan: Strategy Overhaul Post 2026-09-24 Post-Mortem

**Status:** Living document — update as items complete.
**Linked research:** [`postmortem-2026-09-24-live-losses.md`](./postmortem-2026-09-24-live-losses.md) (frozen research artifact; read §3 root causes and §6 fix table first).
**Purpose:** Execution plan for every fix from the post-mortem, plus the strategy-method variation framework agreed with the operator on 2026-09-26.

---

## Guiding Principles (agreed)

1. **Every strategy method gets a deterministic decision core.** The Sep-24 failure mode was "LLM invents a fusion policy per run" — same setup produced trade/pass/trade. LLMs may write rationales and *veto*, but the decision rule must be code. This gives reproducibility, backtest↔live transferability, and explainable losses.
2. **The forecaster's brain is TimesFM, not the chat LLM.** The glm-5.3-flash "forecast agent" merely labels TimesFM's output. Upgrading that LLM changes little; the signal already exists as raw numbers in `predictions`. A forecaster-only method should read TimesFM directly with a fixed threshold — no interpretation LLM in the loop at all.
3. **"Forecaster was right 4/4" is n=4 in one regime — promising, not proof.** Two of the four forecasts were "flat" (would be non-trades under any sane threshold). Method B earns its place through the Phase 1 calibration backtest, not through the Sep-24 anecdote.
4. **Methods compete in backtest before going live.** The frontend/backtest "method" selector (operator's idea, adopted) makes each experiment isolate *entry logic* while sharing the TP/SL/sizing/risk spine.

### Correction to the post-mortem (verified 2026-09-26)

The claim "web_fetch_exa failing 100% of attempts" came from the macro agent's own rationale text — **the stored tool-call data contradicts it**: 32 `web_fetch_exa` calls in `agent_logs`, only 5 with errors (16%). The args are well-formed (`urls` list of 1–3 strings per `app/llm/tools.py:107-127`); failures are per-URL `MCP error -32602: Input validation error` embedded *inside* otherwise-successful batches. So: (a) the Exa search → macro pipeline was working better than believed; (b) the LLM's self-report about its own tools is unreliable — trust `tool_calls` data, not rationale prose; (c) the fix is per-URL error handling/isolation in `exa_tools.py`, not an args-shape redesign.

---

## Strategy Method Matrix

| Method | Decision core | LLM role | Notes |
|---|---|---|---|
| **A — multi-agent (current)** | Trader LLM free-form synthesis | Decides | Broken per post-mortem RC-2; kept only as legacy baseline until D is proven |
| **B — forecaster-only** | TimesFM terminal path vs fixed threshold: `move_pct ≥ +X% → long`, `≤ −X% → short`, else pass | **None** | Threshold X from Phase 1 calibration; TP/SL from existing ATR math |
| **C — detector-only** | Existing detector + risk engine, no LLMs | None | The parity baseline; closes the live-vs-backtest direction gap (backtest already trades detector direction; live currently trades LLM direction) |
| **D — multi-agent, fixed fusion** | Deterministic synthesizer: trade requires detector-bias direction agreement from ≥2 of (technical, macro) AND forecast non-contradiction (or forecast-contradiction requires higher consensus); LLM trader may only *veto* (pass), never initiate | Veto-only | The repaired A; macro demoted to direction *vote* + event-risk gate |

**Macro demotion (applies to D):** macro's directional record is actively harmful (lagged headlines; confidently bearish 0.62 at the exact bottom). Long-term target: macro becomes an **event-risk gate** (may block entries near high-impact USD events) and *at most* one direction vote — never the deciding voice.

---

## Phase 0 — Mechanical Fixes (do first; makes everything after measurable)

### P0-1. Exa `web_fetch` per-URL error isolation
- **What:** `_execute_fetch` (`backend/app/news/exa_tools.py:399-416`) should isolate per-URL failures inside a batch — one bad URL returns an error marker for that URL only, others fetch normally. Diagnose which URLs trigger `-32602` (likely a specific pattern — trailing-slash or paywalled-source rejection; dump the failing previews from `agent_logs` to confirm before fixing).
- **Why:** 5/32 calls lost partial or full article depth; macro ran on reduced grounding.
- **Verify:** new live runs show `web_fetch_exa` previews with no embedded MCP errors; a unit test with one bad URL in a 3-URL batch.

### P0-2. Wire the trade writer into `place_order`
- **What:** pass `trades=` (+ `audit=`) at `backend/app/main.py:737-743` so fills are recorded at placement with `setupId`/`agentRunId`/`session` — instead of the lifecycle pass self-adopting them 5s later as "externally opened" with null linkage.
- **Why:** post-mortem RC-6 — without this, every future experiment is unmeasurable (no trade↔run linkage, no per-method stats).
- **Also:** in `_adopt_new_fills` (`backend/app/live/lifecycle.py:607-636`): use `session_for_timestamp(position.time_ms)` instead of `_UNKNOWN_SESSION`, and `opened_at_ms=position.time_ms` instead of adoption time. (Classifier already exists in `app/backtest/runner.py:194-208` — lift it to a shared module rather than duplicating.)
- **Verify:** next live fill appears with `lifecycle[0].kind == "open"`, correct session, populated setupId/agentRunId; the adopt path only fires for genuinely external MT5 positions.

### P0-3. Live MAE/MFE + rMultiple
- **What:** compute bar-window MAE/MFE vs entry on close (same math as backtest, `app/backtest/runner.py:473-497`) and rMultiple = pnl/risk-basis; pass them at the three live close sites (`lifecycle.py:683-693, 710-720, 763-773`).
- **Why:** all live legs currently show 0.0/0.0 — the single most valuable per-trade diagnostics (exit-geometry analysis) are unavailable live.
- **Verify:** a live trade's close record shows non-zero mae/mfe proportional to its excursion history.

### P0-4. Per-setup dedup + position caps in the live scheduler
- **What:**
  - Persist last-traded-`setupId` in `loop_state`; `_scan_once`/`_precheck` skips a setup already traded (survives restarts — kills the restart-rescan duplicate path, post-mortem RC-3).
  - Max **1 open position per symbol** (configurable knob, default 1) enforced in `_precheck` via `active_tickets` (already passed in, never read — scheduler.py:857).
  - Optional: refuse same-direction entries while a same-direction position is open (stricter; revisit after exit-geometry work).
- **Why:** 3 pipeline runs / 2 fills on one setup in 65s; stacked shorts into a rally.
- **Verify:** backtest-invariant — restart the backend mid-bar and confirm no re-fire; unit test for the cap.

### P0-5. Diagnose the Sep-24 duplicate mechanism (investigation, timeboxed)
- **What:** pull uvicorn/MT5 journal logs for Sep 24 ~15:31; compare order comments on tickets 744344319 vs 744349575. Settle restart-rescan vs double-send (`orders.py:448-479` ambiguous-reconcile window) vs API-trigger.
- **Why:** P0-4's dedup should cover all paths, but if the double-send race is confirmed, `_new_fill_since` (orders.py:244-259) needs to *not* swallow broker errors on the reconcile read.
- **Verify:** root cause identified or explicitly closed as "unreproducible; dedup makes it moot".

### P0-6. Small hygiene fixes
- `PROMPT_VERSION` bump ("phase4-v2") — prompt text changed twice without a bump (commits 7b3717a, 2a16d36); transcripts must stay interpretable. `backend/app/llm/config.py:22`.
- Investigate the missing 15:00 UTC M15 bar (Sep 24, the exact bottom) — data-quality pass on ingestion for that hour.
- `loop_state.parityMismatchCount: 59` with parity check disabled by default — understand where 59 came from (UNSURE: possibly older runs with the check enabled).
- Fix the ~10× cost-estimate table (`llm/config.py:26-27`) or surface `cost_usd_actual` in the UI instead.
- Replace the `_load_news` stub's permanent `news_degraded` flag (`pipeline.py:316-324`): with Exa working, either restore a real headline freshness check or drop the flag so it stops crying wolf.

---

## Phase 1 — TimesFM Calibration (decides Method B's fate with data)

**Goal:** replace "the forecaster was right 4/4" (anecdote) with measured hit-rate/coverage (evidence).

### P1-1. Build the calibration harness
- New script `backend/scripts/evaluate_forecast.py` (pattern: existing `scripts/run_pipeline_once.py`):
  - For each stored `predictions` doc, join to realized M15 bars from `ticks_ohlc`.
  - Metrics: direction hit-rate (point path terminal vs realized, at 3h/6h horizons), quantile coverage (do 80% of outcomes land inside the q0.1–q0.9 band? 50% inside q0.5 band? — per-horizon-bar), terminal band width vs realized absolute move, and a simple execution sim: "follow the path with ATR TP/SL" P&L after costs.
- 25 stored predictions is a thin sample → extend by running TimesFM inference over rolling historical windows (the checkpoint `google/timesfm-3.0-pytorch` is already in the repo; reuse `app/forecast/windows.py` + `timesfm_service.py`).

### P1-2. Derive Method B's threshold + the computed uncertainty
- The `uncertainty` field must become **computed, not LLM-invented**: replace it with a band-width percentile vs the model's own historical distribution (e.g., "terminal 80% band is at the 62nd percentile of your last 200 forecasts").
- Choose threshold X for Method B from the calibration data (e.g., the move-pct cutoff that maximizes expectancy after costs). Pre-register the decision rule: **if direction hit-rate at the 12-bar horizon is not clearly >50% with positive expectancy after costs, Method B is dead** — record the verdict either way in this file.

### P1-3. Fix the forecast summary statistic
- `build_forecast_summary` (`app/agents/forecast_node.py:115-125`): report the **terminal** band spread (and/or per-bar spread), not the 12-bar width-*sum* (1042 vs actual ~161 points — a 6× overstated number that drives the forecast agent's self-discounting).
- Pass the H4 bias into the forecast prompt so its "never override a contrary H4 bias" instruction is actually usable (currently dead code — the agent literally wrote "no H4 bias provided to confirm" in its rationale).

---

## Phase 2 — Method Abstraction (the operator's frontend button)

### P2-1. Backend: method plumbing
- Add `strategyMethod: str` to `RiskConfig` (`app/db/models.py`) with values `multi_agent | forecaster_only | detector_only | fixed_fusion` — **resolves per setup like the rest of risk config** (edits apply to the next trade; no restart), version-logged via the existing `ConfigService` audit trail.
- Trade records + backtest run params gain a `method` field (tag every trade with the method that produced it — this is why P0-2 must land first).
- Backtest: `BacktestParams` gains optional `method` (default `multi_agent` for legacy runs). The backtest engine branches:
  - `detector_only`: exactly the current engine (it already trades detector direction).
  - `forecaster_only`: run TimesFM over the window (P1-1 harness gives this for free) + threshold rule + ATR TP/SL + existing risk gates.
  - `fixed_fusion`: needs a replayable representation of the LLM analyst votes — see P2-3 caveat.
- The live scheduler resolves the method per setup and routes: `detector_only`/`forecaster_only` skip the LLM pipeline entirely (cost drops to $0/run); `multi_agent`/`fixed_fusion` go through the graph.

### P2-2. Frontend: selector surfaces (integration points mapped — see appendix)
- **Settings view:** new "Strategy Method" card next to Agent Configuration (`SettingsView.tsx`, after line 83) using the existing radix `Select` wrapper (`src/components/ui/select.tsx`; pattern: `ParamsForm.tsx:268-302`). Persisted via `useAppStore.saveRiskConfig` (store path, NOT the LoopControlCard direct-API pattern). Add `strategyMethod` to `VersionLog.tsx` `PARAM_LABELS` (line 17-27) so diffs render nicely. Card copy must state the effect-timing ("applies to the next setup") — no existing UI pattern communicates restart-vs-per-trade, so copy it explicitly.
- **Backtest view:** "Method" `Row` + `Select` in `ParamsForm.tsx` (clone the Bias-TF select at lines 268-284), threaded through `DEFAULT_PARAMS` (`BacktestView.tsx:29-40`) and the presets' `apply` spread. Echo the method in `StatsPanel.tsx`'s `Param` rows.
- **Contract:** add `StrategyMethod` union + `STRATEGY_METHODS` const to `contract.ts` (idiom: `TradingSession`/`TRADING_SESSIONS` at lines 27-34); make the field optional-with-default on `BacktestParams` (`method?: StrategyMethod`) so old run rows don't break — note `autoBackfill` was added required and is consumed as `?? true`; don't repeat that.

### P2-3. Caveat to design around: LLM-in-backtest reproducibility
- `fixed_fusion` in *backtest* would re-run the technical/macro LLMs per historical setup — slow, costly (~$0.007–0.08/run), and non-deterministic. Options (decide when P2 starts):
  1. Backtest `fixed_fusion` with the LLM seats replaced by deterministic proxies (technical = indicator snapshot rules; macro = calendar gate only) — honest about what's being tested: the *fusion rule*, not the LLM votes.
  2. Replay stored live agent transcripts where they exist (tiny sample).
  3. Only ever backtest C and B; treat D as live-only with careful forward-testing.
- Recommendation: start with option 1 — it tests the fusion rule cheaply and deterministically; LLM-veto behavior gets forward-tested live in the trial phase.

---

## Phase 3 — Exit Geometry & Detector Improvements (backtest before deploying)

### P3-1. Exit variants sweep (highest expected P&L impact per post-mortem §4.2)
- Median loser travels **0.52R in favor** before stopping; 23.3% of losers would win at 1:1 RR. Sweep per method:
  - Break-even move at +0.5R / +0.75R / +1.0R (with and without the existing `breakEvenBufferPoints` buffer).
  - Partial TP (e.g., 50% off at +1R, rest runs).
  - ATR trailing (the `trailingStop` plumbing already exists in backtest).
  - RR 1.0 / 1.5 / 2.0.
- Note the tradeoff: wins are structurally TP hits (median +1.956R); RR 1.0 caps winners. Let the sweep decide per method.

### P3-2. Detector reversal/exhaustion filter (the exact Sep-24 failure mode)
- Candidates (backtest each; the bar is "does it improve pooled expectancy without killing the short edge"):
  - **Failed-low rule:** no new shorts until price makes a new low OR M bars pass (the Sep-24 shorts all came after 4244 without a new low).
  - **N-bar structure check:** K consecutive higher-lows blocks same-direction trend entries.
  - **Distance-from-extreme:** don't short within X×ATR of the rolling session low after a rejection off it.
  - **Re-test requirement:** the level must have been *tested and held* ≥2 times, not just any round number.
- Level-gate tightening (P3-2's last item generalizes post-mortem F8: `round_step` 10 → 25/50, or tested-swing-only levels).

### P3-3. Long-book and session honesty
- Longs: WR 0.31, −$4,968 pooled. Either gate longs (asian hours worst), use asymmetric session RSI bands, or accept the strategy is short-biased in this regime and document it.
- Hours: block or downweight 22:00 (WR 0.11), 07:00, 02:00–04:00 UTC; the `sessionWindows` filter already supports this.
- Days: Mon/Wed negative pooled — note, low priority, likely regime noise (UNSURE).

---

## Phase 4 — Live Trial Protocol

1. Deploy P0 fixes; run **Method C (detector-only)** live first — it's the parity baseline, zero LLM cost, and validates the whole P0 observability stack (linkage, sessions, MAE/MFE) with the least moving parts.
2. Promote whichever of B/C/D wins the Phase 1–3 backtests to a live A/B window (weeks, not days; ≥30 trades per method before judging — the flagship 18-trade run's WR CI was [0.44, 0.84], a reminder of how small samples lie).
3. Every live trade must be attributable: method tag + setupId + agentRunId + session + MAE/MFE (all delivered by P0-2/P0-3/P2-1).
4. Keep the post-mortem discipline: any losing cluster ≥3 trades triggers the same forensic pass (agent transcripts + bar truth + gates), appending findings here.

---

## Execution Order & Dependencies

```
P0-1 Exa fix ──────────────┐ (independent)
P0-2 trades= wiring ────────┼── P2-1 method tagging (needs linkage)
P0-3 live MAE/MFE ─────────┘
P0-4 dedup + position cap ──── (independent, do before ANY further live runs)
P0-5 duplicate forensics ───── (timeboxed; P0-4 likely makes it moot)
P0-6 hygiene ───────────────── (parallel anytime)
P1-1 calibration harness ──── P1-2 threshold + B verdict ─── P2-1/P2-2 method B/C/D wiring
P1-3 forecast stat fix ─────── (before any further multi-agent live runs)
P3-1 exit sweep ────────────── (after P2 backtest branching exists; sweep per method)
P3-2 detector filters ──────── (after P2; needs the method branch to test fairly)
```

**Suggested first work session:** P0-2 + P0-4 (make live measurable and safe), P0-1 (Exa), then P1-1 (the harness unlocks the biggest decision: does Method B deserve to exist).

---

## Appendix: Frontend Integration Map (from sub-agent survey, 2026-09-26)

- **Contract:** `src/api/contract.ts` — `RiskConfig` 297-307, `BacktestParams` 326-339, `ConfigDiff` 412-424 (string values already supported in diffs), `TradingApi` methods 452-457. Idiom for unions: `TradingSession`/`TRADING_SESSIONS` 27-34. Additive-optional field precedent: `Trade.closeReason?` 271-276; cautionary tale: `autoBackfill` added required but consumed as `?? true` (`ParamsForm.tsx:314`).
- **Settings:** `SettingsView.tsx` card layout (Risk Controls 42, Agent Config 80, VersionLog 114); `RiskEditor.tsx` draft/dirty/save pattern 149-196, `FIELDS` table 23-70, `trailingStopEnabled` special-row pattern 211-230 (the enum-row template); store `src/store/app.ts` `saveRiskConfig` 156-173 (optimistic + server re-fetch to surface backend clamps); REST `src/api/real/rest.ts:100-112` (`PUT /api/risk-config` body `{config, reason}`).
- **Backtest:** `BacktestView.tsx` `DEFAULT_PARAMS` 29-40, `params` local state 66, `run()` 111-116; `ParamsForm.tsx` `patch` 165, presets 40-77 (spread carries new fields), `Select` usage 268-302 (the clone target), validation gates 187-193; results echo `StatsPanel.tsx:118`.
- **Version log:** `VersionLog.tsx` `PARAM_LABELS` 17-27 (add the new key), `DiffChip` 35-50 (string-safe).
- **Select component:** `src/components/ui/select.tsx` (radix wrapper, exports 180-191).
- **Restart-vs-per-trade:** NO existing UI pattern communicates effect-timing; the method card must state "applies to the next setup" in copy. Do NOT copy `LoopControlCard`'s direct-API bypass — use the store path.
- Backend parity flags: live and backtest both use `StrategyParams()` defaults today (AGENTS.md) — the method field must resolve per-trade in live and per-run in backtest without breaking that parity invariant.

## Open Items Carried from Post-Mortem §7

- What fired the duplicate 15:30:59 run (P0-5 will settle).
- TimesFM band calibration → P1 answers.
- Sep-24 calendar payload at trade time (overwritten in cache) — accepted as unknowable unless we start persisting dated calendar snapshots (small P0-6 candidate: cache `_id` keyed by fetch date, don't upsert-overwrite).
- Missing 15:00 UTC M15 bar → P0-6.
- Whether the trader LLM's discounting policy is stable across prompt variants → answered implicitly by Method D (policy moves to code; the LLM stops having a policy).