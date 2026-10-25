# Strategy Improvement — Orchestrator Final Report

**Scope:** all phases (0–7) of `docs/strategy/improvement/05-IMPLEMENTATION-ROADMAP.md`,
implemented and adversarially reviewed, then evaluated on real full-history data
(`XAUUSD-VIP` M15/H1/H4, **2024-02-20 → 2026-10-08**, 61,984 M15 bars), equity 100k,
measured costs (`spread 0.275`, `slippage 0.10` USD/side).

Every phase passed the mandatory gate: build → adversarial review → implement the
review's fixes → full suite green. Baseline was 1012 tests; final is **1157 passed**.

---

## 1. What shipped, by phase

### Phase 0 — stop the bleeding + honest backtest
- 0.1 Same-direction refusal (`SchedulerConfig.refuse_same_direction`) + `max_open_positions=1`.
- 0.2 `atrPeriod` single source of truth (`StrategyParams.atr_period`); `RiskConfig.atrPeriod`
  removed; `ConfigService.get_strategy_params()` persistence.
- 0.4 Measured broker costs → `docs/operations/broker-facts.md` (`DEFAULT_SPREAD_USD=0.275`,
  `DEFAULT_SLIPPAGE_USD=0.10`).
- Fixed drawdown-gate deadlock (pre-existing, unmodified `risk/engine.py`): cooldown-then-
  reset-peak semantics via pure `resolve_drawdown_state`; live persisted latch
  `RuntimeStateDoc.drawdownCooldownUntil`; wired through `main.py`, `live/orders.py`,
  `services/pipeline.py`, `backtest/bt_strategy.py`. **Verified**: full-history run went
  from a 2.5-year entry freeze to 1,225 trades.

### Phase 1 — validation machinery (the blocker)
- New pure `app/backtest/validation.py`: purged/embargoed CV, CPCV, PBO (CSCV), Deflated
  Sharpe, shuffled-label gate, uniqueness weights.
- Runner: fixed holdout (`HOLDOUT_START_UTC=2026-07-01`), `config_hash`, `duplicate_of`,
  deduplicated corpus.
- **Bug found & fixed during Phase 2 verification**: `pbo_cscv` ignored its `n_splits`
  argument and enumerated half the raw columns → `MemoryError` on the real ~30-month grid.
  Rewritten to standard CSCV (equal contiguous blocks, cap 16, largest non-degenerate
  block count); regression tests pin the partition + large-column case. Adversarially
  re-reviewed (2 P2s fixed: degenerate 2-block collapse, `n_paths<2` contract).

### Phase 2 — detector v2
- New pure `app/strategy/regime.py` + `adx()`; regime gate wired into `detector.evaluate`
  (last gate, reason codes `regime-range`/`regime-event`, `event_windows`), all default-off.
- Exhaustion gates, counter-trend path, de-vacuumed levels — all opt-in knobs with parity tests.
- `scripts/sweep_detector_filters.py` made CV-aware (CPCV OOS + PBO/DSR + monthly window table).

### Phase 3 — exit redesign
- Added the roadmap 3.3 **time stop** (`StrategyParams.time_stop_bars`, event `"time"` closes
  at bar close after N bars; SL/TP take precedence) with 3 new tests.
- `scripts/sweep_exits.py` now selects by the **CPCV OOS R distribution (mean, P5) + PBO/DSR,
  never peak PnL**, adds the time-stop axis and a `--design ofat` default (the full 72-way
  factorial is ~36h of single-flight backtests on the real window).

### Phase 4 — LightGBM meta-label filter
- Pure `app/meta/model.py` (feature registry, LightGBM→GradientBoosting fallback, purged
  walk-forward + train-only threshold, shuffled-label gate, `size_from_pwin` ramps),
  `app/meta/service.py` (lazy cached artifact, degrades to `None`), `scripts/build_meta_dataset.py`
  (triple-barrier labels, 22 features), `scripts/train_meta.py`, `risk/engine.py` `p_win`
  sizing seam + `RiskConfig.metaFilterMode` (default `off`).
- Trained on **3,115 rows** (one per setup). Honest result: **OOS AUC 0.509 (k1) / 0.518 (k2)
  vs shuffled ~0.508** — near-zero edge, because the live AI/agent collections are empty
  (live never ran). Ships **inert** so it can be re-evaluated once live agent outputs exist.

### Phase 5 — risk rebuild
- 5.1 `maxPositionPct` 10 → 150 (catastrophe guard; field bound 100 → 200) so `riskPerTradePct` binds.
- 5.2 Volatility targeting (`volatilityTargetDailyPct` + `volatility_target_scale`, clamped).
- 5.3 Fractional Kelly from the filter's `P(win)` (`kellyFromPwin` + `kelly_fraction_from_pwin`).
- 5.4 `portfolioHeatPct` / `perDirectionOpenRiskCapPct` / `maxPositionsPerSymbol` vetoes.
- 5.5 New `scripts/mc_risk.py` (Monte-Carlo bootstrap).
- All knobs default `None`/`False` → engine output byte-identical when unset.
- Adversarially reviewed; **1 P1 + 5 P2 fixed**: heat cap now *replaces* gate-4's threshold
  (was unreachable), engine `maxPositionPct` fallback 10 → 150, NaN-safe vol scale,
  frontend default + client bound, `mc_risk` NaN filter.

### Phase 6 — demote AI to features
- `app/meta/features.py` exposes `agent_direction`, `timesfm_direction`,
  `timesfm_band_width_percentile`, `forecast_vs_technical_disagreement`.
- Forecast node uses **terminal** band width (not the 12-bar sum) and a **computed**
  band-width-percentile `uncertainty` (replacing the LLM-invented value); default method is
  `detector_only`, so no LLM can set direction/size. Covered by `test_ai_demotion.py`.

### Phase 7 — bandit over primaries (built, shipped inert)
- **Built and shipped inert**, mirroring the Phase-4 meta-filter pattern. A non-stationary
  (sliding-window / discounted) Thompson bandit reweights the three primaries
  (`trend` / `range_fade` / `event_fade`) monthly — whole primaries only, never parameters:
  - `app/bandit/primary.py` — the `Primary` enum + total causal `classify_primary(regime)`
    (TREND→trend, RANGE→range_fade, HIGH_VOL_EVENT→event_fade).
  - `app/bandit/thompson.py` — the pure non-stationary core. One `decay` knob (`1.0` = hard
    sliding window of the newest `window` outcomes; `<1` = geometric discount, newest most),
    a per-arm Beta posterior, Thompson allocation. **Cold arms (`< min_observations`) are
    never sampled — held at exactly `1.0`** so an unproven primary is never sized up.
  - `app/bandit/service.py` — persisted state + `record` / `refresh` / `multiplier` /
    `weights`. `mode="off"` is fully inert and draw-free; `multiplier` reads the persisted
    snapshot (deterministic between refreshes), never a live draw.
  - `RiskConfig.primaryWeightMode` (`"off"` default) + `engine.evaluate(primary_multiplier=...)`:
    an optional per-primary size multiplier that may **boost or shrink** within the caller's
    band (`[0.5, 1.5]`); gates 4/6 re-check the resized risk/notional so a boost can never
    bypass a cap. Off or unsupplied → byte-identical to pre-Phase-7.
  - `PrimaryWeightsDoc` + `PrimaryWeightsRepository` (`primary_weights` singleton) + the
    monthly driver `scripts/bandit_refresh.py` (labelled outcomes → refresh → persist).
- **Inert by construction:** `primaryWeightMode="off"` and no production caller passes a
  multiplier — exactly the Phase-4 `p_win` shape. Promotion to live needs (a) the
  range-fade/event-fade primaries actually trading and (b) wiring a trade's primary (its
  causal regime at entry) into the outcome feed; until then the bandit is a no-op.
- The mandatory phase review ran twice: the first found two **P1s** (cold arms could be
  Thompson-sized up to 1.5× in a *mixed* set; `__init__` drew an unseeded snapshot on the
  off path) — both fixed, re-verified correct-and-complete by a second review, no new bug.
  Suite: **1157 passed**.


---

## 2. Empirical results (the honest part)

### Detector-filter sweep (CPCV OOS, 6×2 = 15 folds; PBO over the monthly grid)

| variant | n | win | netPnl | OOS mean R | OOS P5 | PBO | DSR |
|---|---|---|---|---|---|---|---|
| **baseline** | 1225 | 37.3% | **+22,069** | 22.28 | −37.15 | 0.746 | 0.743 |
| distance X=1.0 ATR | 892 | 36.2% | +7,113 | 7.08 | −16.62 | 0.746 | 0.429 |
| round_step 25 | 842 | 37.1% | +1,249 | 11.61 | −23.65 | 0.746 | 0.563 |
| all + rs25 + regime | 122 | 36.9% | +227 | 1.39 | −10.11 | 0.746 | 0.339 |

**Every Phase-2 filter reduces net PnL and OOS mean; baseline wins on every metric.**
Grid PBO 0.746 = high overfit risk. → all Phase-2 gates ship **default-off**.

### Direction asymmetry

| variant | n | netPnl | expectancy | short net | long net | DSR |
|---|---|---|---|---|---|---|
| baseline | 1225 | +22,069 | 18.0 | +28,515 | −6,447 | 0.908 |
| shorts only | 456 | +41,400 | 90.8 | +41,400 | 0 | 0.768 |

Shorts-only doubles dollars but **lowers DSR** (fewer trades → wider per-fold dispersion), so
the remedy is a **per-direction exposure cap** (Phase 5.4), not a hard `allowLongs=False`.

### Meta-label filter
OOS AUC 0.509 (k1) / 0.518 (k2) vs shuffled ~0.508 → **no usable edge** with the available
(live-empty) features. Documented negative result; pipeline shipped for later re-evaluation.

### Risk sizing (Monte-Carlo P95 maxDD, exit criterion P95 < 30% / ruin < 1%)

| risk/trade | mean maxDD | P95 maxDD | P99 maxDD | ruin | verdict |
|---|---|---|---|---|---|
| 1.0% | 34.9% | 54.0% | 62.5% | 0.0% | FAIL |
| 0.5% | 19.0% | 31.1% | 37.8% | 0.0% | marginal FAIL |

**The strategy's natural per-trade risk needs ≤ ~0.4–0.5% risk/trade** to hold P95 maxDD under
30% — below the current 1% default. (Bootstrap assumes i.i.d. trades → conservative.)

### Phase 3 exit sweep
Baseline row confirmed the post-mortem signature on the full window (1,225 trades, 37.3% win,
+22,069, maxDD 16.6%; 54.9% of losers reached ≥0.5R, 27.5% ≥1.0R). The OFAT grid ran to
completion; full table + CPCV OOS/PBO/DSR in `docs/handoffs/strategy-improvement-handoff.md`.

**Headline (corrected run):** the **time stop (`time_stop_bars=16`)** is the recommended
lever — net PnL ×2.4 (22,069 → 52,615) *and* lower maxDD (16.6% → 13.4%), with the best OOS
tail (P5 −25.45 R) and best DSR (0.555) of the grid. **Partial TP (`0.5@1R`)** posts the
highest raw net (67,304, maxDD 10.2%) but a weaker OOS per-trade edge (DSR 0.438) — its
headline is flattered by equity-compounding, which selection ignores. **Break-even is the
poison**: every variant adding it is negative, including the otherwise-winning time stop.
Baseline keeps the highest OOS mean R but the worst tail — tail is what counts.

**P0 caught by the mandatory adversarial review and fixed:** the runner's replay
(`app/backtest/runner.py`, `_simulate`) only treated `sl`/`tp`/`flatten-close` as closes, so the
new `"time"` event never cleared a time-stopped position — dropping the next real entry and
booking its close against the phantom position. This corrupted *only* the two time-stop rows;
all `ts=None` rows were unaffected. Fix is one token (`"time"` added to the set) plus regressions
`test_runner_replay_books_time_stop_close` and
`test_runner_replay_partial_and_time_stop_same_bar` (both fail before the fix). The full grid was
**re-run after the fix**; `sweeps_p3_exits_BUGGY.txt` is kept for provenance only.

**Follow-up (documented, not built):** `time_stop_bars` (like `break_even_at_r`/`partial_tp_*`)
ships default `None` and is *not yet live-wired*; flipping the `StrategyParams()` default now
would break backtest↔live parity. Live wiring + the default flip is the next increment.


---

## 3. Verification status

- `uv run pytest -q` → **1157 passed**.
- `uv run ruff check app tests scripts/sweep_exits.py` → only the 5 pre-existing errors
  (`app/llm/*`, `app/news/__init__.py`, `app/settings.py`).
- `uv run mypy app` → only the 4 pre-existing errors (`app/llm/tools.py`, `app/settings.py`,
  `app/llm/client.py`); none in Phase files.
- Frontend `npm run lint` clean (1 pre-existing warning); `npm run build` succeeds.
- Pre-existing unowned issues unchanged: ruff 5 (`app/llm/*`, `app/news/__init__.py`,
  `app/settings.py`), mypy 4, 25 pre-existing unformatted files.

## 4. Key decisions
1. **All new strategy/risk knobs default to today's behaviour.** Nothing changes live unless an
   operator opts in — the parity invariant holds by construction. The empirical sweeps justify
   *not* changing the detector defaults (baseline beats every filter).
2. **The one deliberate default change is Phase 5.1** (`maxPositionPct` 10 → 150) so risk binds;
   it is a catastrophe guard, not a sizing lever, and is now mirrored in the frontend contract.
3. **The meta-filter and the bandit are honest builds, not silent no-ops:** the filter is
   trained and inert (near-zero OOS edge, so `metaFilterMode` stays `off`); the bandit is
   built and inert (`primaryWeightMode` stays `off`, no caller supplies a weight) because only
   one primary trades today. Both carry the numbers that explain why they are off.
4. **The drawdown deadlock fix is the highest-impact change** — it un-froze a 2.5-year entry
   freeze and made the whole backtest corpus meaningful.
