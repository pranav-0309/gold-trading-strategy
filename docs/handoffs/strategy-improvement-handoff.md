# Strategy Improvement — Orchestrator Handoff

**File:** `docs/handoffs/strategy-improvement-handoff.md`
**Created:** 2026-10-08
**From:** analysis session (diagnosis + research complete)
**To:** the next agent, acting as **orchestrator** — you own planning, sequencing, delegation, and final integration.
**Status:** research/design complete; implementation not started.

---

## 1. Mission

Turn the XAUUSD gold trading system from a losing, trend-locked short machine into a **validated, risk-bounded, self-improving system**. The owner has approved doing **everything** in the plan below, **including the LightGBM meta-label filter**.

You are the orchestrator: break the work into phases, spawn subagents where parallelisable, integrate, and **do not ship anything that has not passed the validation gates in §7.**

## 2. Required reading (in this order)

All under `docs/strategy/improvement/`:

1. `00-EXECUTIVE-SUMMARY.md` — verdict, top defects, 5 first actions.
2. `01-DIAGNOSIS-AND-EVIDENCE.md` — every number (live book, backtest window bias, exit geometry, agent accuracy, TimesFM calibration, config drift).
3. `02-TARGET-ARCHITECTURE.md` — detector v2, exits, risk, method mapping, exact config deltas.
4. `03-SELF-IMPROVING-SYSTEM.md` — meta-labeling recipe (the LightGBM filter), regime gate, bandits, validation.
5. `04-RESEARCH-AND-REFERENCES.md` — external evidence and citations.
6. `05-IMPLEMENTATION-ROADMAP.md` — the phased, file-by-file build plan with verification steps.

Also read `docs/strategy/postmortem-2026-09-24-live-losses.md` (frozen incident analysis) and `docs/strategy/remediation-plan.md` (what was already fixed).

Do **not** re-do the diagnosis. It is done and evidenced. Your job is to build.

## 3. The diagnosis in five lines (so you never lose the thread)

1. Live: **16 trades, 16 short, 0 long, 1W/14L, −$346.56, −1.03R** during a +36% gold bull market.
2. Backtest "profit" is **window selection**: 126/234 runs negative, 0/54 on the 2026-07-14 window, no out-of-sample holdout.
3. **~46% of losers reached ≥+0.5R** in profit before stopping out; break-even/partial/trailing are disabled in every run.
4. **Risk never binds** — a 10% notional cap rules; no per-direction cap; live stacked shorts.
5. **The AI decision layer is non-predictive** (analyst accuracy 25–45%, pipeline abstains 74%, TimesFM 48.8%) and must be demoted to features, never deciders.

## 4. Deliverable

A working system with:
- A deterministic **primary** (detector v2: regime gate + de-vacuumed levels + activated exhaustion filters).
- A **CPCV-validated exit policy** (break-even / partial TP / RR / trailing / time stop).
- **Risk that binds** (risk-based sizing, per-symbol & per-direction caps, portfolio heat).
- A trained **LightGBM meta-label filter** (`P(win | context)`) with a leakage-safe training pipeline, weekly-retrain design, and OOS precision-lift evidence.
- **AI/TimesFM demoted to numeric features** of that filter (optional inputs; the system must work without them).
- An **honest evaluation harness** (purged/combinatorial CV, PBO, Deflated Sharpe, walk-forward, shuffled-label gate).
- Frontend/audit surfaces for `P(win)`, rejection reasons, and OOS distributions.

## 5. Work breakdown (phases, from doc 05 — execute in order)

Use this as your master plan; expand into tickets per phase.

- **Phase 0 — Stop the bleeding + honest backtest.** `max_open_positions=1`; no same-direction stacking; fix the `atrPeriod` config drift (one source of truth); fixed holdout; measure real broker costs and write them to `docs/operations/broker-facts.md`.
- **Phase 1 — Validation machinery (BLOCKER).** `app/backtest/validation.py`: purged/embargoed CV, CPCV, PBO, DSR, shuffled-label gate. **Nothing downstream is trustworthy until this exists.**
- **Phase 2 — Detector v2.** New pure `app/strategy/regime.py`; wire regime gate into `detector.evaluate`; CPCV-sweep the exhaustion gates and level settings; optional counter-trend path (default off); parity tests for every new rule.
- **Phase 3 — Exit redesign.** CPCV sweep of `break_even_at_r`, `partial_tp_*`, `risk_reward`, `trailingStopEnabled`, time stop. Choose by OOS expectancy distribution, not peak PnL.
- **Phase 4 — LightGBM meta-label filter (approved, build it).** Label pipeline (triple-barrier from `ticks_ohlc`), feature builder, purged walk-forward training, inference hook, sizing from `P(win)`, rejection logging.
- **Phase 5 — Risk rebuild.** Risk-based sizing with a high catastrophe-only notional guard; volatility targeting; fractional Kelly fed by `P(win)`; per-direction/symbol caps; portfolio heat; Monte-Carlo P95 maxDD.
- **Phase 6 — Demote AI to features.** Feed agent outputs + TimesFM band width into the filter; fix the forecast width statistic and give the forecast agent the bias; replace invented `uncertainty` with a computed band-width percentile.
- **Phase 7 — Bandit over primaries.** BUILT, shipped inert (non-stationary Thompson over trend / range-fade / event-fade; `RiskConfig.primaryWeightMode` defaults `off`). Activates only once the range-fade/event-fade primaries actually trade and a trade's primary is wired into the outcome feed.

## 6. Key files by phase

| Phase | Primary files |
|---|---|
| 0 | `app/main.py` (scheduler wiring, `resolve_strategy_params`), `app/live/scheduler.py`, `app/db/models.py`, `app/backtest/costs.py`, `docs/operations/broker-facts.md` |
| 1 | new `app/backtest/validation.py`, `app/backtest/stats.py`, `app/backtest/runner.py` |
| 2 | new `app/strategy/regime.py`, `app/strategy/detector.py`, `app/strategy/params.py`, `app/strategy/levels.py`, `tests/test_live_parity.py` |
| 3 | `app/backtest/bt_strategy.py`, `app/strategy/params.py`, `app/risk/trailing.py`, `app/db/models.py` |
| 4 | new `scripts/build_meta_dataset.py`, `scripts/train_meta.py`, new `app/meta/model.py`, `app/meta/service.py`, `app/services/pipeline.py`, `app/risk/engine.py` |
| 5 | `app/risk/engine.py`, `app/risk/kelly.py`, `app/main.py` |
| 6 | `app/agents/forecast_node.py`, `app/llm/prompts.py`, `app/agents/fusion.py` |

## 7. Validation gates (enforce these — they define "done")

1. **Purged/combinatorial CV** across the full 2024-02 → 2026-10 history; report the OOS equity-curve **distribution**, per-window table, **PBO**, and **DSR**. A single point estimate is not acceptable evidence.
2. **Walk-forward** must not be dramatically worse than CPCV (if it is, the DGP is less stationary than assumed — be conservative).
3. **Shuffled-label gate**: permuted labels must collapse meta-model OOS AUC to ≈0.5.
4. **Parity**: every detector/exit rule change needs a live↔backtest parity test (`tests/test_live_parity.py`).
5. **Costs measured**, not estimated, before any net result is trusted.
6. **Meta-filter must show OOS precision lift** and report filtered-trade count + expectancy change. If it does not, keep the deterministic rule filter and say so plainly.

**Go/no-go:** if after Phases 1–3 the holdout expectancy is still ≤ ~0R, escalate to the owner before building the filter on top — the honest finding would be that the primary has no edge.

## 8. Guardrails (do not violate)

- Trade decisions are **deterministic** (detector + risk). LLMs/TimesFM may only contribute **features**; they must never set direction, entry, size, or exits.
- Never re-optimize from a single loss, never tune parameters off one date window. Learning happens only via the purged, weekly-refit filter.
- Preserve the frozen postmortem; update the living `remediation-plan.md` as items land.
- Do not edit `tests/conftest.py` (foundation-owned).
- Never commit `.env`, tokens, or passwords. Never point live trading at a non-demo account.
- Keep new strategy logic in pure modules (no MT5/Mongo/FastAPI/Backtrader imports) so backtest and live share it — this is an existing invariant.

## 9. Repo commands / verification

Backend (from `backend/`):
- Setup: `uv sync --group dev`
- Tests: `uv run pytest -q` (asyncio auto; `test_db` skips if Mongo unreachable)
- Lint/format/types: `uv run ruff check app tests` · `uv run ruff format --check app` · `uv run mypy app`
- Run: `uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload`
- Scripts: `uv run python scripts/<name>.py`

Frontend (from `frontend/`): `npm install` then `npm run dev`; verify with `npm run build` and `npm run lint`.

Mongo: `mongodb://localhost:27017`, db `gold_trading`. Collections of interest: `ticks_ohlc` (OHLC bars, symbol `XAUUSD-VIP`), `predictions` (TimesFM), `agent_logs` (50 runs), `trades`, `backtest_runs`, `calendar_history`, `config` (risk singleton), `loop_state`.

Domain gotchas: gold symbol is `XAUUSD-VIP`; DXY is `USDX.` (trailing dot significant); MT5 is Windows-only; single-flight design returns `409`; restart the backend after `.env` changes.

## 10. Suggested first commits

1. `fix: single source of truth for atrPeriod; persist live StrategyParams` (Phase 0)
2. `feat: enforce max 1 open position; no same-direction stacking` (Phase 0)
3. `feat(backtest): purged/combinatorial CV with PBO/DSR reporting` (Phase 1 — the blocker)
4. `feat(strategy): causal regime gate + reason codes` (Phase 2)
5. `exp: exit-geometry CPCV sweep (BE/partial/RR/trail/time-stop)` (Phase 3)

## 11. Definition of done

- All phases complete with the §7 gates green and evidence attached.
- The meta-filter is trained, leakage-safe, and its OOS precision lift is documented (or its rejection is documented).
- No AI component can influence direction/size/exits.
- `docs/strategy/remediation-plan.md` updated; results reported to the owner as distributions, not single numbers.

Start by reading §2, then execute §5 in order, enforcing §7 at every gate.

## 12. Empirical findings log (full history, real data)

Window: `2024-02-20 .. 2026-10-08`, `XAUUSD-VIP` M15/H1/H4, equity 100k, costs measured
(`DEFAULT_SPREAD_USD=0.275`, `DEFAULT_SLIPPAGE_USD=0.10`). Drawdown gate uses
cooldown-then-reset-peak semantics.

### Phase 2 — detector-filter sweep (CPCV OOS, 6×2 = 15 folds; PBO over monthly grid)

| variant | n | win | netPnl | expectancy | short net | long net | OOS mean | OOS P5 | PBO | DSR |
|---|---|---|---|---|---|---|---|---|---|---|
| **baseline** | 1225 | 37.3% | **+22,069** | 18.0 | +28,515 | −6,447 | 22.28 | −37.15 | 0.746 | 0.743 |
| distance X=1.0 ATR | 892 | 36.2% | +7,113 | 8.0 | +12,213 | −5,100 | 7.08 | −16.62 | 0.746 | 0.429 |
| round_step 25 | 842 | 37.1% | +1,249 | 1.5 | −6,490 | +7,739 | 11.61 | −23.65 | 0.746 | 0.563 |
| all + rs25 + regime | 122 | 36.9% | +227 | 1.9 | −5,486 | +5,713 | 1.39 | −10.11 | 0.746 | 0.339 |

**Conclusion:** every Phase-2 filter *reduces* net PnL and OOS mean; baseline wins on
every metric. PBO 0.746 for the whole grid = high overfit risk, so the filter variants
are not trustworthy improvements. Keep all Phase-2 gates **default off** (they ship as
opt-in knobs with parity tests, not as new defaults).

### Phase 2 — direction asymmetry (the real signal)

| variant | n | win | netPnl | expectancy | short net | long net |
|---|---|---|---|---|---|---|
| baseline (longs on) | 1225 | 37.3% | +22,069 | 18.0 | +28,515 | −6,447 |
| **shorts only** (`allowLongs=False`) | 456 | 36.8% | **+41,400** | 90.8 | +41,400 | 0 |

**Conclusion:** the long side is a persistent drag; disabling it almost doubles net PnL
and sharply lifts per-trade expectancy (the freed capital compounds the shorts).
**But it is not a clean risk-adjusted win:** on the same CPCV basis the baseline has
*higher* DSR (0.908 vs 0.768) — shorts-only trades fewer times (456 vs 1225), so its
per-fold OOS dispersion is larger even though each trade is better. This is why the
Phase-5 remedy is a **per-direction exposure cap** (reduce long exposure, keep optional
longs) evaluated on the same CV basis, not a hard `allowLongs=False` flip.

### Phase 4 — meta-label filter

22-feature dataset built by replaying the detector loop (3,115 rows = one per setup),
triple-barrier labels (k∈{1,2}). Purged walk-forward, train-only threshold:

| label | OOS AUC | shuffled AUC | verdict |
|---|---|---|---|
| `label_k1` | 0.509 | 0.508 | no edge |
| `label_k2` | 0.518 | 0.507 | marginal (0.011 lift) |

Top features: `realized_vol_5`, `dist_from_session_extreme_atr`, `dxy_change`,
`realized_vol_20`, `atr_percentile_252d`. **Conclusion:** with the live AI/agent
collections empty (`predictions`/`agent_logs`/`trades` never populated — live never
ran), the meta-model has near-zero edge over the detector. It ships inert (`metaFilterMode=off`)
with the full pipeline (build → train → size seam) in place so it can be re-evaluated
once live agent outputs exist (Phase 6). Documented as an honest negative result.

### Bug fixed during Phase 2 verification

`validation.pbo_cscv` ignored its `n_splits` parameter and enumerated half the raw
columns → `MemoryError` at ~30 monthly paths (the real sweep grid). Fixed to standard
CSCV (equal contiguous blocks, cap 16, prefer the largest non-degenerate block count);
regression tests pin the partition and the large-column case.

### Phase 3 — exit redesign (time stop added, CPCV-selected)

Added the roadmap 3.3 **time stop** (`StrategyParams.time_stop_bars`, `None` = off,
event `"time"` closes at the bar close after N closed bars; SL/TP take precedence).
`sweep_exits.py` is now CPCV-aware — it selects by the OOS R distribution (mean, P5)
and reports PBO/DSR, never by peak PnL — and adds a `--design ofat` default (baseline +
one axis at a time + one combo ≈ 9 variants) because the full 72-way factorial is
~36h of single-flight backtests on the real window. In progress; results appended below
when the run completes.

### Phase 5 — risk rebuild

Made risk bind (roadmap 5.1–5.4): `maxPositionPct` 10 → 150 (catastrophe guard, field
bound 100 → 200), optional volatility targeting (`volatilityTargetDailyPct`),
fractional Kelly fed by the filter's `P(win)` (`kellyFromPwin`), and additive
post-gate vetoes `per_direction_risk` / `portfolio_heat` / `max_symbol_positions`
(all default `None`/`False` → byte-identical engine output; parity pinned by a test).
New `scripts/mc_risk.py` (Monte-Carlo bootstrap).

**Monte-Carlo P95 maxDD (roadmap 5.5)** on the full-history baseline (1,225 trades),
exit criterion P95 maxDD < 30% / ruin < 1%:

| risk/trade | mean maxDD | P95 maxDD | P99 maxDD | ruin | verdict |
|---|---|---|---|---|---|
| 1.0% | 34.9% | 54.0% | 62.5% | 0.0% | FAIL |
| 0.5% | 19.0% | 31.1% | 37.8% | 0.0% | marginal FAIL |

**Conclusion:** the natural per-trade risk of this strategy needs **≤ ~0.4–0.5%
risk/trade** to keep the P95 bootstrap maxDD under 30% — materially below the current
1% default. This is the sizing conclusion Phase 5 exists to surface. (The bootstrap
assumes i.i.d. trades and so overstates path dependence vs the real autocorrelated
sequence; treat it as a conservative upper bound.)

### Phase 3 — exit sweep results (OFAT, full history 2024-02-20..2026-10-08, CPCV)

Raw run: `backend/sweeps_p3_exits.txt` (**corrected, post-P0-fix**). Selection is by the
OOS R distribution, never peak PnL. Equity 100k, XAUUSD-VIP. The buggy pre-fix run is
kept as `sweeps_p3_exits_BUGGY.txt` for provenance only.

**P0 found by the Phase 3 adversarial review and fixed:** `app/backtest/runner.py`'s
replay (`_simulate`) only treated `("sl","tp","flatten-close")` as closes, so the new
`"time"` event never cleared a time-stopped position — the next real entry was dropped
and its later close booked against the phantom position. This corrupted **only** the two
time-stop rows (`ts=16`, combo); all `ts=None` rows were unaffected (rows 1–7 reproduce
bit-for-bit). Fix is one token (`"time"` added to the set). Regression tests:
`test_runner_replay_books_time_stop_close` + `test_runner_replay_partial_and_time_stop_same_bar`
(both fail before the fix). Suite: **1121 passed**.

| variant | n | win | netPnl | maxDD | oosMean R | oosP5 | DSR |
|---|---|---|---|---|---|---|---|
| baseline (be=None pt=None trail=off rr=2) | 1225 | 37.3% | 22,069 | 16.64% | 22.28 | −37.15 | 0.543 |
| be=0.5R | 1796 | 8.5% | −9,620 | 10.30% | −108.63 | −143.13 | 0.000 |
| be=1.0R | 1396 | 23.9% | −8,970 | 14.31% | −17.48 | −65.61 | 0.008 |
| pt=0.5@1R | 1225 | 37.2% | **+67,304** | **10.17%** | 14.05 | −27.97 | 0.438 |
| rr=1.0 | 1606 | 53.6% | −7,464 | 19.09% | 4.60 | −28.46 | 0.191 |
| rr=1.5 | 1345 | 43.4% | 11,898 | 12.60% | 9.54 | −28.61 | 0.278 |
| trail=on | 1432 | 33.6% | −12,670 | 17.35% | −41.72 | −78.63 | 0.000 |
| **ts=16** | 1470 | 42.8% | **+52,615** | 13.44% | 21.32 | **−25.45** | **0.555** |
| combo (be=1.0+pt+ts=16) | 1558 | 43.9% | −10,933 | 14.35% | −28.11 | −68.17 | 0.000 |

Grid PBO = 0.008 (identical across rows — a grid-level property, not discriminative).

**Reading (corrected):** `time_stop_bars=16` is the recommended exit lever: it lifts
net PnL ~2.4× (22,069 → 52,615) *and* lowers maxDD (16.6% → 13.4%), with the best OOS P5
(−25.45 R) and best DSR (0.555) of the grid. Baseline has a marginally higher OOS mean R
(22.28 vs 21.32) but a far worse tail (−37.15 R P5) — the tail is what matters. Partial TP
(`pt=0.5@1R`) posts the highest raw net (67,304) and lowest maxDD (10.17%) but a weaker
OOS per-trade edge (14.05 R, DSR 0.438); its headline net is likely flattered by
equity-compounding, which is exactly why selection ignores peak PnL. **Break-even stays
the poison** — every variant adding it is negative, including the otherwise-winning time
stop (combo −10,933).

**Follow-up (documented, not built):** `time_stop_bars` (like `break_even_at_r`/`partial_tp_*`)
ships default `None` and is *not yet live-wired* — nothing in `app/live/` or
`services/pipeline.py` reads it. Flipping the `StrategyParams()` default to 16 now would
break backtest↔live parity; live wiring (bar-count + broker close) + the default flip is
the next increment.

### Phase 7 — bandit over primaries (built, shipped inert)

The roadmap's optional Phase 7 is **built and shipped inert**, mirroring the Phase-4
meta-filter pattern. A non-stationary (sliding-window / discounted) Thompson bandit
reweights three primaries — `trend` / `range_fade` / `event_fade` — monthly, whole
primaries only, never parameters:

- `app/bandit/primary.py` — `Primary` enum + total causal `classify_primary(regime)`
  (TREND→trend, RANGE→range_fade, HIGH_VOL_EVENT→event_fade).
- `app/bandit/thompson.py` — the pure core: one `decay` knob (`1.0` = hard sliding window,
  `<1` = geometric discount, newest most), a per-arm Beta posterior, Thompson allocation.
  **Cold arms (`< min_observations`) are never sampled — exactly `1.0`** so an unproven
  primary is never sized up.
- `app/bandit/service.py` — persisted state + `record` / `refresh` / `multiplier` /
  `weights`. `mode="off"` is fully inert and draw-free; `multiplier` reads the persisted
  snapshot (deterministic between refreshes), never a live draw.
- `RiskConfig.primaryWeightMode` (`"off"` default) + `engine.evaluate(primary_multiplier=...)`:
  an optional size multiplier that may boost or shrink within `[0.5, 1.5]`; gates 4/6
  re-check the resized risk/notional, so a boost can never bypass a cap. Off/unsupplied →
  byte-identical to pre-Phase-7.
- `PrimaryWeightsDoc` + `PrimaryWeightsRepository` (`primary_weights` singleton) + the
  monthly driver `scripts/bandit_refresh.py`.

**Inert by construction:** `primaryWeightMode="off"` and no production caller passes a
multiplier (exactly the Phase-4 `p_win` shape). Promotion to live needs (a) the
range-fade/event-fade primaries actually trading and (b) wiring a trade's primary (its
causal regime at entry) into the outcome feed; until then it is a no-op. The mandatory
phase review ran twice: the first found two **P1s** (cold arms could be Thompson-sized in a
*mixed* set; `__init__` drew an unseeded snapshot on the off path) — both fixed and
re-verified correct-and-complete, no new bug. Suite: **1157 passed**.



