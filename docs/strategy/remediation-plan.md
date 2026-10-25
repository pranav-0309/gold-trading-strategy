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
- **Status: DONE (2026-09-27).** Diagnosis from stored `agent_logs` **overturned the plan's premise**: it was **not** 5/32 partial, and **not** URL-dependent — **all 83 URL sections across 32 calls errored** with `-32602 … Invalid arguments … path ["urls"] … Required`. The real root cause: `_execute_fetch` sent `{"url": cleaned}` while Exa's MCP schema requires `{"urls": [cleaned]}` (matching the tool spec in `app/llm/tools.py:107-127`), so **every** fetch failed and the error surfaced *inside* a 200 `result` (not the JSON-RPC `error` member), which the old code flattened to `exa-bad-payload`.
  - **Root-cause fix:** `{"urls": [cleaned]}` (one line).
  - **Isolation/hardening (the plan's ask):** per-URL error markers preserved; `_mcp_call` now retains the MCP code/detail (e.g. `error: exa-mcp--32602: …`); a trailing `fetch-summary: N ok, M error` line makes partial failure visible in previews; whole-call `error:` only for invalid args.
  - Tests: 3-URL batch with one failing URL, JSON-RPC error member preserved, all-URLs-error not a whole-call error, args-validation, and an outgoing-args contract guard (`assert sent_args == {"urls": [...]}`).

### P0-2. Wire the trade writer into `place_order`
- **What:** pass `trades=` (+ `audit=`) at `backend/app/main.py:737-743` so fills are recorded at placement with `setupId`/`agentRunId`/`session` — instead of the lifecycle pass self-adopting them 5s later as "externally opened" with null linkage.
- **Why:** post-mortem RC-6 — without this, every future experiment is unmeasurable (no trade↔run linkage, no per-method stats).
- **Also:** in `_adopt_new_fills` (`backend/app/live/lifecycle.py:607-636`): use `session_for_timestamp(position.time_ms)` instead of `_UNKNOWN_SESSION`, and `opened_at_ms=position.time_ms` instead of adoption time. (Classifier already exists in `app/backtest/runner.py:194-208` — lift it to a shared module rather than duplicating.)
- **Verify:** next live fill appears with `lifecycle[0].kind == "open"`, correct session, populated setupId/agentRunId; the adopt path only fires for genuinely external MT5 positions.
- **Status: DONE (2026-09-27).** `main.py` `_trade_fn` now passes `trades=store` + `opened_at_ms=utc_to_epoch_ms(now_utc())` to `place_order`, so fills are recorded at placement with full linkage. `_record_fill` derives a valid session from `opened_at_ms` when `proposal.session` is the literal `"live"`. The session classifier was lifted to `app/risk/session.py` (`TradingSession`, `session_for_timestamp`) and `backtest/runner.py` now re-exports it (no duplication). The adopt path uses `session_for_timestamp(position.time_ms)` and `opened_at_ms=position.time_ms`, so genuinely-external fills are labelled honestly. `audit=` deliberately left unwired (only `InMemoryOrderAudit` exists; a long-lived process would leak).

### P0-3. Live MAE/MFE + rMultiple
- **What:** compute bar-window MAE/MFE vs entry on close (same math as backtest, `app/backtest/runner.py:473-497`) and rMultiple = pnl/risk-basis; pass them at the three live close sites (`lifecycle.py:683-693, 710-720, 763-773`).
- **Why:** all live legs currently show 0.0/0.0 — the single most valuable per-trade diagnostics (exit-geometry analysis) are unavailable live.
- **Verify:** a live trade's close record shows non-zero mae/mfe proportional to its excursion history.
- **Status: DONE (2026-09-27).** All three live close sites (`_resolve_missing` deal-matched + unknown-exit, `_flatten`) now pass `r_multiple`/`mfe`/`mae`. `LifecycleManager` gained optional `bars_fn` + `contract_size`; excursions use the backtest math (entry→exit M15 bar window, `× lots × contract_size`, short mirrored) and `r_multiple = pnl / (lots·|entry−sl|·contract_size)`. Wired in `main.py` from `OhlcRepository.get_range` (ms→s bridged) + the gold spec. No reader / failed read / unknown spec ⇒ excursions `0.0`, rMultiple still computed; the close path never raises.

### P0-4. Per-setup dedup + position caps in the live scheduler
- **What:**
  - Persist last-traded-`setupId` in `loop_state`; `_scan_once`/`_precheck` skips a setup already traded (survives restarts — kills the restart-rescan duplicate path, post-mortem RC-3).
  - Max **1 open position per symbol** (configurable knob, default 1) enforced in `_precheck` via `active_tickets` (already passed in, never read — scheduler.py:857).
  - Optional: refuse same-direction entries while a same-direction position is open (stricter; revisit after exit-geometry work).
- **Why:** 3 pipeline runs / 2 fills on one setup in 65s; stacked shorts into a rally.
- **Verify:** backtest-invariant — restart the backend mid-bar and confirm no re-fire; unit test for the cap.
- **Status: DONE (2026-09-27).** `LoopStateDoc` gained `lastTradedSetupId`/`lastTradedAtMs` (additive; heartbeat does not clobber them — pinned by test); `LoopStateRepository.record_traded_setup` upserts them. `_scan_once` skips a duplicate setup before any LLM/order spend (persisted ⇒ survives the confirmed restart-rescan cold start, `bars.py:96-103`). `SchedulerConfig.max_open_positions` (default 1) enforced in `_precheck` against `active_tickets` (documented as a global cap — the loop is single-symbol). The marker is written **only on a real fill** (`_record_trade`), so a rejected/failed order does not dedup a still-viable setup. New skip reasons `position-cap`/`setup-duplicate`. The stricter same-direction cap is deferred per the plan's wording.

### P0-5. Diagnose the Sep-24 duplicate mechanism (investigation, timeboxed)
- **What:** pull uvicorn/MT5 journal logs for Sep 24 ~15:31; compare order comments on tickets 744344319 vs 744349575. Settle restart-rescan vs double-send (`orders.py:448-479` ambiguous-reconcile window) vs API-trigger.
- **Why:** P0-4's dedup should cover all paths, but if the double-send race is confirmed, `_new_fill_since` (orders.py:244-259) needs to *not* swallow broker errors on the reconcile read.
- **Verify:** root cause identified or explicitly closed as "unreproducible; dedup makes it moot".
- **Status: DONE (investigation closed), 2026-09-27.**
  - **Confirmed — restart-rescan (mechanism 1).** `update_poll_state` cold start (`bars.py:96-103`) "seed[s] the whole closed prefix rather than gapping on any historical hole" and returns every closed bar as `newly_closed`, adopting the newest as anchor:
    ```python
    # bars.py:96-103
    anchor = state.last_closed_time
    if anchor is None:
        # Cold start: seed the whole closed prefix rather than gapping on any
        # historical hole inside the fetched window. The forming bar stays out.
        if closed:
            state.status = "synced"
            state.last_closed_time = closed[-1].time
            return PollOutcome(state.timeframe, tuple(closed), forming, "synced", closed[-1].time)
    ```
    `TimeframePollState`/`BarTracker` are in-memory only (`bars.py:49-56` dataclass; `bars.py:129-135` `_states` dict built per process — no persistence anywhere in the module), so after a restart `last_closed_time is None` and the newest already-closed bar is re-promoted and re-scanned. On Sep 24 the 15:15 bar was still the newest closed at ~15:31, and the backend runs under `uvicorn --reload` (AGENTS.md); the post-mortem's `loop_state.cycle=10780` / `skipCount=19881` show many restarts, consistent with the 65-second gap between the two fills. **This is the mechanism the evidence supports.**
  - **Hardened — ambiguous-send reconcile (`orders.py`).** `_new_fill_since` no longer swallows the read failure silently; the `BrokerError` is logged at warning level before returning `None` (control flow unchanged — the caller still retries on backoff):
    ```python
    # orders.py:268-275
    try:
        current = await broker.positions()
    except BrokerError as exc:
        logger.warning(
            "Ambiguous-send reconcile read failed; treating as no fill",
            extra=log_extra(symbol=symbol, error=str(exc)),
        )
        return None
    ```
    (Function body `orders.py:258-279`; the warning is at `271-274`. The post-mortem's stale `orders.py:244-259` reference predates the added docstring/warning.) "Reconcile unreadable" is now distinguishable in the journal from "no fill found".
  - **Closed — P0-4 persisted dedup.** `_scan_once` checks the persisted marker after the cheap pre-checks and before any LLM/order spend (`scheduler.py:1051-1064`) and reads `lastTradedSetupId` defensively via `getattr` (`scheduler.py:1250-1262`). The marker is written **only on a real fill** (`_record_trade`, `scheduler.py:1539-1542`) through `LoopStateRepository.record_traded_setup` (`repository.py:494-506`, a single `$set` that preserves heartbeat/counters) and is a first-class `LoopStateDoc` field (`models.py:394-398`, `lastTradedSetupId` + `lastTradedAtMs`). Because it is persisted in `loop_state`, it survives process restarts — so the cold-start re-promotion can no longer re-fire a setup that already traded. The companion `max_open_positions` cap (default 1) is enforced in `_precheck` against `len(active_tickets)` (`scheduler.py:1462-1464`; config field at `299-302`). **The restart-rescan duplicate path is therefore moot.**
  - **Residual unknown — the ambiguous-send double-send race (mechanism 2).** The branch in `place_order` is unchanged in structure (`orders.py:463-512`): on a retryable IPC fault it reconciles via `_new_fill_since`, and if no new fill is seen it sleeps and **re-sends**. If the first `order_send_market` actually filled *and* the reconcile read itself failed, the retry can double the position. That path is now *observable* (warning above) but **not eliminated**. Settling which mechanism produced the second fill requires the MT5 journal order comments on tickets **744344319 / 744349575** — note both would carry the **same** `live-<setupId>` comment by construction (`build_order_comment`, `orders.py:203-214`), so matching comments do *not* discriminate and a raw journal deal/timestamp entry is needed — plus uvicorn `--reload` logs around 15:31. **Neither is available in this environment.**
  - **Excluded — API-trigger path (mechanism 3).** `routes_agents.py:160-252` recomputes the detector over stored bars and runs `run_pipeline_for_setup` in a background task (`204-235`). It has no dedup, but it **never places an order**: `place_order` is reachable only from the scheduler's injected trade fn (`make_orders_trade_fn`, `scheduler.py:569-594`, wired in `main.py:761`). So this path can explain a duplicate *run*, never a duplicate *fill*.
  - **Closure: unreproducible without broker/uvicorn logs; dedup makes the restart path moot; double-send hardened and observable.**

### P0-6. Small hygiene fixes
- `PROMPT_VERSION` bump ("phase4-v2") — prompt text changed twice without a bump (commits 7b3717a, 2a16d36); transcripts must stay interpretable. `backend/app/llm/config.py:22`.
- Investigate the missing 15:00 UTC M15 bar (Sep 24, the exact bottom) — data-quality pass on ingestion for that hour.
- `loop_state.parityMismatchCount: 59` with parity check disabled by default — understand where 59 came from (UNSURE: possibly older runs with the check enabled).
- Fix the ~10× cost-estimate table (`llm/config.py:26-27`) or surface `cost_usd_actual` in the UI instead.
- Replace the `_load_news` stub's permanent `news_degraded` flag (`pipeline.py:316-324`): with Exa working, either restore a real headline freshness check or drop the flag so it stops crying wolf.
- **Status: DONE (2026-09-27).**
  - **`PROMPT_VERSION`** → `phase4-v2` (`llm/config.py:22`); no other literal existed (all steps read the constant).
  - **Cost table recalibrated.** Least-squares fit over 50 gateway-actual `llm_usage` docs for `zai/glm-5.3-flash` gives **prompt $0.00015/1K, completion $0.00050/1K** (~$0.15/M, ~$0.50/M) — replaces the Sonnet-class 0.003/0.015 (≈10× high). `settings.py` defaults + `.env.example` updated to match so `from_settings()` and `from_env()` agree; `price_table` override intact.
  - **`_load_news` flag.** The stub's permanent `degraded=True` / `"currents-removed"` is gone → empty, **non-degraded** (`degraded=False`, reason `None`); real headline outages are already signalled on the macro step's `output.exa_degraded`. Verified nothing branches on `news_degraded` (audit-only).
  - **Parity-count 59** = historical residue: `record_parity_mismatch` is only reachable when `stored_bars_fn` is set, which requires `parity_check_enabled`, default `False` since commit `8c946d8`; before that commit the check ran unconditionally. No unconditional increment exists today; the marker is monotonic with no reset (recommendation: clear on operator start — not applied, `main.py`/`scheduler.py` churn).
  - **Missing 15:00 bar — root cause fixed.** `IngestionPipeline._persist` batched ticks+bars in one `try`, so a Mongo failure dropped the completed bar permanently. Now the completed-bar group persists **independently** of the tick batch with a bounded retry (`_BAR_WRITE_ATTEMPTS = 2`) and a distinct `dropped_bars` counter + `bar_times` log on exhaustion (tick drops keep `dropped_batches`). `discarded_ticks` is now surfaced. Aggregator still never synthesises zero-tick bars (correct).
  - **Dated calendar snapshots (new).** `NewsCache.save_calendar` now *also* upserts one archive row per UTC fetch day (`calendar_history` collection, key `…:YYYY-MM-DD`, same-day refetch replaces) so the Sep-24-at-trade-time payload is recoverable after later overwrites; `load_calendar`/`CalendarWindowCache.read()` semantics unchanged; `list_calendar_snapshots()` + `CalendarWindowCache.calendar_snapshots()` expose it. (Follow-up: no route surfaces it yet.)

---

## Phase 1 — TimesFM Calibration (decides Method B's fate with data)

**Goal:** replace "the forecaster was right 4/4" (anecdote) with measured hit-rate/coverage (evidence).

### P1-1. Build the calibration harness
- New script `backend/scripts/evaluate_forecast.py` (pattern: existing `scripts/run_pipeline_once.py`):
  - For each stored `predictions` doc, join to realized M15 bars from `ticks_ohlc`.
  - Metrics: direction hit-rate (point path terminal vs realized, at 3h/6h horizons), quantile coverage (do 80% of outcomes land inside the q0.1–q0.9 band? 50% inside the q0.5 band? — per-horizon-bar), terminal band width vs realized absolute move, and a simple execution sim: "follow the path with ATR TP/SL" P&L after costs.
- 25 stored predictions is a thin sample → extend by running TimesFM inference over rolling historical windows (the checkpoint `google/timesfm-3.0-pytorch` is already in the repo; reuse `app/forecast/windows.py` + `timesfm_service.py`).
- **Status: DONE (2026-09-27).** Harness built and run against real local data. Verdict recorded under P1-2.

### P1-2. Derive Method B's threshold + the computed uncertainty
- The `uncertainty` field must become **computed, not LLM-invented**: replace it with a band-width percentile vs the model's own historical distribution (e.g., "terminal 80% band is at the 62nd percentile of your last 200 forecasts").
- Choose threshold X for Method B from the calibration data (e.g., the move-pct cutoff that maximizes expectancy after costs). Pre-register the decision rule: **if direction hit-rate at the 12-bar horizon is not clearly >50% with positive expectancy after costs, Method B is dead** — record the verdict either way in this file.
- **Status: DONE (2026-09-27) — Method B NOT supported; computed uncertainty shipped.**
  - **Computed uncertainty (shipped):** `run_forecast` now overrides the LLM's `uncertainty` with a band-width percentile when the model's recent history is available (wired from `pipeline.py` via `ForecastResult.band_width_history`, derived from the last 200 stored successful `predictions`). Step provenance: `uncertainty_source` = `"computed-band-percentile"` | `"llm"`, plus `llm_uncertainty` and `band_width_percentile`. Percentile = fraction of history widths ≤ the current terminal width; higher = wider band = more uncertainty.
  - **Method B verdict — `Method B NOT supported`** (harness `scripts/evaluate_forecast.py`, real local data):
    - 25 stored usable predictions.
    - 12-bar direction hit-rate **0.4783** (Wilson 95% CI **[0.292, 0.670]**) → **not clearly > 50%**.
    - Quantile coverage: **cov_80 = 0.9795** (nominal 0.80 — band ~13× wider than realized moves), **cov_50 = 0.3390** (nominal 0.50 — under-confident).
    - Terminal band median **152.61** vs realized |move| median **11.78**.
    - Execution sim: 23 trades, win-rate **0.391**, expectancy **0.210** (threshold 0).
    - Best threshold **0.075%** → expectancy **6.894** on only **7 trades**.
    - Pre-registered rule: Method B supported **only if** 12-bar Wilson-95 low > 0.50 **and** positive expectancy after costs. Observed low = 0.292 ≤ 0.50 → **rule fails**.
  - **Consequence:** the Method B *plumbing* still gets built per P2-1 (so the operator can run it in backtest), but it is **not recommended** by the data — the 7-trade "best" is a thin, fragile slice, not evidence.

### P1-3. Fix the forecast summary statistic
- `build_forecast_summary` (`app/agents/forecast_node.py:115-125`): report the **terminal** band spread (and/or per-bar spread), not the 12-bar width-*sum* (1042 vs actual ~161 points — a 6× overstated number that drives the forecast agent's self-discounting).
- Pass the H4 bias into the forecast prompt so its "never override a contrary H4 bias" instruction is actually usable (currently dead code — the agent literally wrote "no H4 bias provided to confirm" in its rationale).
- **Status: DONE (2026-09-27).** `terminal_band_width` reports the last-horizon-bar q0.1↔q0.9 spread (never a sum); the detector's H4 bias is threaded through `run_forecast(bias=...)` / `build_forecast_prompt(bias=...)` into the prompt.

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
- **Status: DONE (2026-09-27).** `RiskConfig.strategyMethod` (`StrategyMethod` Literal, default `multi_agent`, resolves per setup via the same `config_service.get()` the trade fn uses) + `TradeDoc.method` + `OrderProposal.method` + `BacktestParams.method` (default `multi_agent`). Method is stamped on backtest provenance (`{"method": …}`), agent-run provenance (`RunProvenance.method`), and trade records.
  - **Live routing:** `detector_only` skips the pipeline and builds the proposal straight from the detector setup (cost 0); `forecaster_only` runs TimesFM only (injectable `forecast_fn`, wired in `main.py`), applies the threshold, trades only when the direction matches the detector setup, fail-closed (zero LLM calls); `multi_agent`/`fixed_fusion` go through the graph.
  - **`fixed_fusion` synthesizer** (`app/agents/fusion.py`, pure/testable): trade requires ≥2 of {technical, macro} to agree with the **detector-bias** direction AND no forecast contradiction; the LLM trader may only **veto** (never initiate); deterministic confidence; full `rule_trace` for audit. `multi_agent` is behaviorally unchanged (guard test).
  - **`forecaster_only` threshold** `DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT = 0.075` (from the P1-1 harness best-threshold), docstring records the "Method B NOT supported" verdict.
  - **Backtest branches:** `detector_only` = current engine (parity baseline); `fixed_fusion` = deterministic proxies (technical = detector bias, macro = calendar/session gate, forecast = real TimesFM stream when supplied else neutral — the fusion *rule* is tested, not LLM votes; documented in the `bt_strategy` docstring); `forecaster_only` **without** a supplied forecast stream raises a clear `BacktestValidationError` pointing at `scripts/evaluate_forecast.py` (the plan's P2-3 option 3 — honest, not faked).

### P2-2. Frontend: selector surfaces (integration points mapped — see appendix)
- **Settings view:** new "Strategy Method" card next to Agent Configuration (`SettingsView.tsx`, after line 83) using the existing radix `Select` wrapper (`src/components/ui/select.tsx`; pattern: `ParamsForm.tsx:268-302`). Persisted via `useAppStore.saveRiskConfig` (store path, NOT the LoopControlCard direct-API pattern). Add `strategyMethod` to `VersionLog.tsx` `PARAM_LABELS` (line 17-27) so diffs render nicely. Card copy must state the effect-timing ("applies to the next setup") — no existing UI pattern communicates restart-vs-per-trade, so copy it explicitly.
- **Backtest view:** "Method" `Row` + `Select` in `ParamsForm.tsx` (clone the Bias-TF select at lines 268-284), threaded through `DEFAULT_PARAMS` (`BacktestView.tsx:29-40`) and the presets' `apply` spread. Echo the method in `StatsPanel.tsx`'s `Param` rows.
- **Contract:** add `StrategyMethod` union + `STRATEGY_METHODS` const to `contract.ts` (idiom: `TradingSession`/`TRADING_SESSIONS` at lines 27-34); make the field optional-with-default on `BacktestParams` (`method?: StrategyMethod`) so old run rows don't break — note `autoBackfill` was added required and is consumed as `?? true`; don't repeat that.
- **Status: DONE (2026-09-27).** `contract.ts` has `StrategyMethod` + `STRATEGY_METHODS`, `RiskConfig.strategyMethod`, `DEFAULT_RISK_CONFIG.strategyMethod = 'multi_agent'`, and `BacktestParams.method?` (optional). Settings: `RiskEditor` (at `components/settings/RiskEditor.tsx`) gained the enum row (radix `Select`, differs-dot, "applies to the next setup" caption) with `NumericRiskKey` fixed to exclude `strategyMethod`; dirty/defaults memos include it; `VersionLog.PARAM_LABELS` maps it. Backtest: `ParamsForm` Method row, `BacktestView.DEFAULT_PARAMS.method`, `StatsPanel` echo. Persistence rides the existing store `saveRiskConfig` path (no direct-API bypass). `npm run build` + `npm run lint` pass.

### P2-3. Caveat to design around: LLM-in-backtest reproducibility
- `fixed_fusion` in *backtest* would re-run the technical/macro LLMs per historical setup — slow, costly (~$0.007–0.08/run), and non-deterministic. Options (decide when P2 starts):
  1. Backtest `fixed_fusion` with the LLM seats replaced by deterministic proxies (technical = indicator snapshot rules; macro = calendar gate only) — honest about what's being tested: the *fusion rule*, not the LLM votes.
  2. Replay stored live agent transcripts where they exist (tiny sample).
  3. Only ever backtest C and B; treat D as live-only with careful forward-testing.
- Recommendation: start with option 1 — it tests the fusion rule cheaply and deterministically; LLM-veto behavior gets forward-tested live in the trial phase.
- **Status: DONE (2026-09-27) — option 1 adopted.** Backtest `fixed_fusion` uses deterministic proxies (technical = detector bias; macro = the engine's calendar/session gate, no sentiment vote; forecast = the real TimesFM terminal direction when a `forecast_stream` is supplied, else neutral). No LLM is ever called in backtest. Provenance records `decision_core: "fixed_fusion"` + the proxy set; the fusion *rule* (consensus gating + forecast-contradiction veto) is what is exercised. Determinism pinned by a two-run identical-book test. `forecaster_only` backtest without a stream raises a clear error rather than faking one.

---

## Phase 3 — Exit Geometry & Detector Improvements (backtest before deploying)

### P3-1. Exit variants sweep (highest expected P&L impact per post-mortem §4.2)
- Median loser travels **0.52R in favor** before stopping; 23.3% of losers would win at 1:1 RR. Sweep per method:
  - Break-even move at +0.5R / +0.75R / +1.0R (with and without the existing `breakEvenBufferPoints` buffer).
  - Partial TP (e.g., 50% off at +1R, rest runs).
  - ATR trailing (the `trailingStop` plumbing already exists in backtest).
  - RR 1.0 / 1.5 / 2.0.
- Note the tradeoff: wins are structurally TP hits (median +1.956R); RR 1.0 caps winners. Let the sweep decide per method.
- **Status: DONE (2026-09-27) — machinery shipped; sweep recommends KEEPING the current exit shape.**
  - New validated `StrategyParams`: `break_even_at_r`, `partial_tp_fraction`, `partial_tp_at_r` (defaults `None` ⇒ byte-identical to before; pinned by a default-invariance test + the existing parity test). `app/risk/trailing.py` extended (`break_even_at_r`; `None` ⇒ 1R as before). Partial TP implemented lookahead-safely in `roll_sim_position`/`_simulate`; `rMultiple` stays on the original risk basis; MAE/MFE over the full entry→final-exit window.
  - Harness `backend/scripts/sweep_exits.py` (grid: BE none/0.5/0.75/1.0R × partial none/(0.5@1R) × trailing on/off × RR 1.0/1.5/2.0).
  - **Observed (150-day window, 2026-04-30→09-24):** `rr=2.0, no BE, no partial` wins on net P&L **+31,703** and expectancy **+293.5/trade** (108 trades, medWinR 1.96). BE at 0.5R is destructive (−239/trade, 0% WR — scratches winners); partial@1R caps winners (+16/trade); RR ordering is 2.0 > 1.5 > 1.0 consistently.
  - **Verdict:** the post-mortem's "TP at 2.0R is the binding constraint" does **not** survive this data — the 0.5R-loser-reach stat came from a different (live/short-only) regime; this window is gold's run-up. **Keep rr=2, no BE, no partial**; the knobs exist for per-method retesting (the harness supports `--from/--to` for a short-biased sub-window).

### P3-2. Detector reversal/exhaustion filter (the exact Sep-24 failure mode)
- Candidates (backtest each; the bar is "does it improve pooled expectancy without killing the short edge"):
  - **Failed-low rule:** no new shorts until price makes a new low OR M bars pass (the Sep-24 shorts all came after 4244 without a new low).
  - **N-bar structure check:** K consecutive higher-lows blocks same-direction trend entries.
  - **Distance-from-extreme:** don't short within X×ATR of the rolling session low after a rejection off it.
  - **Re-test requirement:** the level must have been *tested and held* ≥2 times, not just any round number.
- Level-gate tightening (P3-2's last item generalizes post-mortem F8: `round_step` 10 → 25/50, or tested-swing-only levels).
- **Status: DONE (2026-09-27) — machinery shipped; sweep says KEEP ALL FILTERS OFF (honest negative).**
  - New validated `StrategyParams` knobs (all default-off/non-breaking; byte-identical invariance pinned): `require_new_low_bars`/`require_new_high_bars` (`no-new-extreme`), `max_consecutive_higher_lows`/`max_consecutive_lower_highs` (`structure-reversal`), `min_distance_from_extreme_atr` (`too-close-to-extreme`), and `reject_near_level_entries` (tested-swing-only levels via `levels.find_levels(require_tested=True)`). Gate order documented: `… → wrong-bias → too-close-to-extreme → no-new-extreme → structure-reversal` (counter-bias still reports `wrong-bias`; distance precedes the others).
  - Harness `backend/scripts/sweep_detector_filters.py` (baseline / each filter / all).
  - **Observed (75-day incident window incl. Sep 24):** baseline expectancy **−229.4**; each filter alone is **worse** (−301.2 distance … −542.5 tested levels); all-together **−1,023**. Regime-dependent elsewhere (bear half: structure/distance beat baseline; bull half: all underperform). A bar-by-bar detector audit confirms every filter **strictly reduces** setups (63 → 36–49); the engine's apparent trade-count *rises* only because removing a long-lived loser unmasks later setups. **No filter improves pooled expectancy without harming the short book ⇒ all default-off.** The value delivered is the validated machinery + the negative result.

### P3-3. Long-book and session honesty
- Longs: WR 0.31, −$4,968 pooled. Either gate longs (asian hours worst), use asymmetric session RSI bands, or accept the strategy is short-biased in this regime and document it.
- Hours: block or downweight 22:00 (WR 0.11), 07:00, 02:00–04:00 UTC; the `sessionWindows` filter already supports this.
- Days: Mon/Wed negative pooled — note, low priority, likely regime noise (UNSURE).
- **Status: DONE (2026-09-27) — policy knobs shipped; recommendation is ACCEPT + DOCUMENT the short bias; defaults unchanged.**
  - New validated `StrategyParams`: `allow_longs` (`long-disabled`), `blocked_hours_utc` (backtest-only hour block), `session_rsi_bands` (typed `SessionRsiBand(session, side, min, max)` — replaces a `(session, side)` RSI zone while the trigger hour is in that session). Defaults preserve behavior (invariance test + `DecisionRecord`-level noop test).
  - Harness `backend/scripts/sweep_sessions.py`.
  - **Observed (150-day window, 108 baseline trades):** longs = 17 trades, net −$634; shorts = 91 trades, net +$32,336 — directionally the post-mortem's short-bias. But the long sample is far too thin to gate, the named hour blocks either collapse the sample (`{2,3,4}`/union → 32 trades = a different strategy) or move net P&L within window noise, and `london_ny_only` *hurts* (27 trades, +4,765). A 60-day window flips `no_longs` from −2.4k to +11k — i.e. unstable.
  - **Verdict:** no candidate policy dominates robustly ⇒ **accept the short bias, document it, leave defaults unchanged** (parity invariant intact); the knobs exist for a future, better-sampled regime (`blocked_hours_utc` is backtest-only — live promotion is a deliberate separate decision).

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

- ~~What fired the duplicate 15:30:59 run (P0-5 will settle).~~ **CLOSED 2026-09-27 (P0-5).** Restart-rescan confirmed in `bars.py` cold start; `_new_fill_since` hardening makes the ambiguous-send path observable; P0-4's persisted `lastTradedSetupId` dedup closes the restart-rescan duplicate path. Only the double-send race remains theoretically open, unreproducible without MT5 journal order comments on tickets 744344319/744349575 + uvicorn `--reload` logs (~15:31). See P0-5's Status block.
- ~~TimesFM band calibration~~ **ANSWERED 2026-09-27 (P1-1/P1-2).** 25 stored predictions: 12-bar hit-rate 0.478 (Wilson-95 [0.292, 0.670]); cov_80 = 0.9795 (band ~13× too wide), cov_50 = 0.3390; **Method B NOT supported**. Uncertainty is now a computed band-width percentile. Harness: `scripts/evaluate_forecast.py`.
- ~~Sep-24 calendar payload at trade time (overwritten in cache)~~ **FIXED 2026-09-27 (P0-6).** `NewsCache.save_calendar` now also writes one dated archive row per UTC fetch day (`calendar_history`), so the payload survives later overwrites; `list_calendar_snapshots()` retrieves it. (Follow-up: no route surfaces it yet.)
- ~~Missing 15:00 UTC M15 bar~~ **FIXED 2026-09-27 (P0-6).** Root cause was `_persist` batching ticks+bars in one `try` (a Mongo failure dropped the bar permanently). Completed bars now persist independently with a bounded retry and a distinct `dropped_bars` signal.
- Whether the trader LLM's discounting policy is stable across prompt variants → answered implicitly by Method D (policy moves to code; the LLM stops having a policy).

---

## Implementation Summary (2026-09-27)

All remediation items are implemented and the full backend suite + frontend build pass. Headline status:

| Phase | Items | Status |
|---|---|---|
| P0 mechanical | P0-1 … P0-6 | **DONE** (P0-1 root cause was `{"url":…}` vs required `{"urls":[…]}` — every fetch failed, not 5/32) |
| P1 calibration | P1-1, P1-2, P1-3 | **DONE** — Method B **NOT supported** by the data; uncertainty now computed |
| P2 method abstraction | P2-1, P2-2 | **DONE** — 4 methods resolve per setup live / per run backtest; frontend selector shipped |
| P3 exit + detector | P3-1, P3-2, P3-3 | **DONE** — machinery shipped; three sweeps returned **honest negatives** (keep current exits, keep filters off, accept short bias) |
| P4 live trial | protocol | **READY** — start with Method C (detector-only) as planned |

**Verification:** `uv run pytest -q` → **1012 passed**; `uv run mypy app` → 4 errors (all pre-existing at HEAD parity); `uv run ruff check app tests` → 5 errors (all pre-existing at HEAD, untouched files); frontend `npm run build` ✓ + `npm run lint` ✓ (1 pre-existing warning).

---

## Post-Implementation Code Review (2026-09-27)

An independent adversarial review of the whole change set found **0 P0 / 1 P1 / 5 P2 / 5 P3** real defects. All were fixed and pinned with tests:

| # | Sev | Finding | Fix |
|---|---|---|---|
| 1 | P1 | Live `rMultiple` was computed against the **trailed** stop (BE/trailing overwrites `sl`), not the entry-time risk basis — nonsense R on every moved-stop trade, breaking live↔backtest parity | freeze `initialSl` at open (`db/models.py`, `repository.py`, `lifecycle.py`); `_entry_sl()` prefers it; both close sites + flatten use it |
| 2 | P2 | Live ATR trailing/BE was **dead** — entry ATR was never persisted, so `_trail_one` always skipped (`trailingStopEnabled` a silent no-op live) | `OrderProposal.atr`/`sl_distance` (populated in `build_order_proposal`/`build_detector_proposal`) → `riskInputs` at `_record_fill`; `_entry_atr` reads it |
| 3 | P2 | `max_open_positions` failed **open** on a DB read error (unreadable list looked empty) | `run_cycle(tickets_unavailable=…)` → `_precheck` records a `tickets-unavailable` fail-closed skip (`main.py` sets it on read failure) |
| 4 | P2 | `detector_only`/`forecaster_only` SL/TP used `StrategyParams` defaults, ignoring the operator `RiskConfig` — method switch silently changed geometry | `risk_config_fn` injected into the scheduler; `build_detector_proposal` uses `engine.sl_distance_from_atr`/`tp_distance`; shared spine with backtest |
| 5 | P2 | `fixed_fusion` backtest mis-voted an exactly-flat forecast as `long` (contradicting a short setup), unlike live | flat-band mapping in the proxy (`fusion.py`/`runner.py`) so flat is non-contradicting, matching live |
| 6 | P2 | `_refresh_method` did an un-throttled config read every 5s cycle (and a misleading comment) | folded into the throttled `_refresh_gate_probe` (`GATE_PROBE_REFRESH_S`) — one read, not three |
| 7 | P3 | `Trade.method` served by the backend but absent from the frontend contract | `Trade.method?: StrategyMethod` added (`contract.ts`) |
| 8 | P3 | `graph.build_graph` silently treated any unknown method as `multi_agent` | `_GRAPH_METHODS` + fail-fast `ValueError`; `detector_only`/`forecaster_only` are scheduler-routed |
| 9 | P3 | `TradeStore` protocol drifted from `record_open`'s new `method` kwarg | protocol + in-memory double updated |
| 10 | P3 | dedup read re-validated the whole `loop_state` doc every scan | `last_traded_setup_id()` projection read |
| 11 | P3 | duplicated assert block in `test_exit_variants.py` | de-duplicated (strongest set kept) |

**Bonus (found while fixing #3/#4):** a real pre-existing **write-ordering race** in `market/history_backfill.py` — `_report_progress` fire-and-forgot the async progress callback (`create_task`), so a backfill progress write could land *after* the runner's final provenance write and clobber it (intermittent `provenance["backfill"]` missing). Fixed by awaiting the callback; regression test added (`test_async_on_progress_is_awaited_before_returning`).