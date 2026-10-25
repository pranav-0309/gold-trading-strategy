# 05 — Implementation Roadmap

**Created:** 2026-10-08 · File-by-file, phased plan with verification gates. Start here to build.

Conventions: repo is `backend/` (FastAPI, `uv`) + `frontend/`. Verify backend with `uv run pytest -q`, `uv run ruff check app tests`, `uv run mypy app`. Never edit `tests/conftest.py`. Restart the backend after any `.env` change; never commit `.env`/secrets. All new strategy code must live in pure modules (no MT5/Mongo/FastAPI imports) so backtest and live share it.

---

## Phase 0 — Stop the bleeding + make the backtest honest (days 1–3)

**Goal:** no new capital at risk; no decision made on a biased backtest.

| # | Task | Where | Verify |
|---|---|---|---|
| 0.1 | Confirm `strategyMethod=detector_only` and set `max_open_positions=1` explicitly in wiring; refuse a new entry while any same-direction position is open | `app/main.py` scheduler wiring; `app/live/scheduler.py:_precheck` | a manual double-trigger test yields one fill |
| 0.2 | Fix config drift: persist one live `StrategyParams` doc; make `resolve_strategy_params()` read it (or force 14 everywhere and delete `atrPeriod` from `RiskConfig`) | `app/main.py:198-207`; `app/db/models.py:131,170` | `atrPeriod` appears in exactly one place; parity test passes |
| 0.3 | Add a **fixed holdout window** to the backtest harness (e.g. never report a result without also reporting the untouched holdout). Add a duplicate-config guard so re-runs don't inflate the corpus | `app/backtest/runner.py` | corpus report excludes dupes |
| 0.4 | **Measure real costs** from MT5 (tick spread, deal slippage, commission, swap) and write them into `docs/operations/broker-facts.md`; update `costs.py` defaults | `app/backtest/costs.py:17-33`; `docs/operations/broker-facts.md` | numbers match a live sample |

**Exit criteria:** live can no longer stack positions; one honest config; real costs.

---

## Phase 1 — Honest evaluation machinery (week 1)

**Goal:** every future change is judged by OOS distribution, not a point estimate.

| # | Task | Where |
|---|---|---|
| 1.1 | Implement **purged/combinatorial CV** over the trade timeline (embargo + purge, uniqueness weights) | new `backend/app/backtest/validation.py` (pure) |
| 1.2 | Compute **PBO** and **Deflated Sharpe Ratio** for a config set | same module |
| 1.3 | Report the **distribution** of OOS equity curves + per-window table (the format in doc 01 §2) | `app/backtest/stats.py`, backtest API payload |
| 1.4 | **Shuffled-label gate** helper for the meta-model | `app/backtest/validation.py` |

**Exit criteria:** you can run any config set and get PBO/DSR + an OOS curve distribution. **Do not proceed until this exists** — otherwise you cannot tell a real edge from a window artifact.

---

## Phase 2 — Regime gate + detector v2 (weeks 1–2)

| # | Task | Where | Notes |
|---|---|---|---|
| 2.1 | New pure `regime.py` → `{trend, range, high_vol_event}` from causal H4/M15 features (ADX, EMA separation, ATR percentile, calendar proximity) | new `app/strategy/regime.py` | pure; called at top of `detector.evaluate` |
| 2.2 | Gate entries: no trend entries in `range`; no new entries in `high_vol_event` | `app/strategy/detector.py` | new reason codes `regime-range`, `regime-event` |
| 2.3 | Activate + CPCV-sweep the **exhaustion/reversal gates** already built (`require_new_low_bars`, `max_consecutive_higher_lows`, `min_distance_from_extreme_atr`, `reject_near_level_entries`) | `params.py:109-114`; `detector.py:197-254` | default-off parity preserved until a sweep flips them |
| 2.4 | De-vacuum the level gate: `round_step` 25/50, `reject_near_level_entries=True` | `params.py:79,114` | |
| 2.5 | Optional counter-trend structure-break path (`counter_trend_enabled`, default off) | `detector.py` before `wrong-bias` | validate separately |
| 2.6 | Backtest↔live **parity test** for every new rule | `tests/test_live_parity.py` | mandatory |

**Exit criteria:** detector has a regime gate + exhaust filters; every rule has a parity test; results pass Phase-1 validation.

---

## Phase 3 — Exit redesign (week 2)

| # | Task | Where |
|---|---|---|
| 3.1 | CPCV sweep over `break_even_at_r ∈ {0.5, 1.0, None}`, `partial_tp_fraction/at_r ∈ {(0.5,1.0)}, {None}`, `risk_reward ∈ {1.0,1.5,2.0}`, `trailingStopEnabled ∈ {T,F}`, time-stop N ∈ {∞, 16} | `app/backtest/bt_strategy.py:216-246` (logic already exists); `params.py:83-93` |
| 3.2 | Pick the variant that maximizes OOS **expectancy distribution** (not peak PnL); record in config | `app/db/models.py` |
| 3.3 | Add a **time stop** if not present in the exit sim | `bt_strategy.py` |

**Exit criteria:** an exit policy with a defensible OOS distribution; the give-back distribution (doc 01 §3) materially improved.

---

## Phase 4 — Meta-label filter (weeks 3–4) — highest value

| # | Task | Where |
|---|---|---|
| 4.1 | **Labelling pipeline**: recompute triple-barrier labels for every historical detector candidate from `ticks_ohlc`; assign uniqueness weights | new `backend/scripts/build_meta_dataset.py` |
| 4.2 | **Feature builder**: assemble the doc 03 §3.2 features joined from `ticks_ohlc`, `predictions`, `agent_logs`, `calendar_history`, `trades` (shifted) | same script |
| 4.3 | **Train/validate**: LightGBM with purged walk-forward; threshold on train only; shuffled-label gate | new `backend/app/meta/model.py` + `scripts/train_meta.py` |
| 4.4 | **Inference hook**: expose `P(win | context)` to the risk/decision path; log every rejection with reason + counterfactual | `app/risk/` or new `app/meta/service.py`; `app/services/pipeline.py` |
| 4.5 | **Sizing**: `size = f(P(win), vol)` (linear ramp default) | `app/risk/engine.py` |

**Exit criteria:** OOS precision lift measured; filtered trade count and expectancy change reported; live path logs rejections.

> This is the change that makes the system "learn from every loss." A single loss changes nothing; a weekly purged refit adapts the rejection rate per context.

---

## Phase 5 — Risk rebuild (week 4)

| # | Task | Where |
|---|---|---|
| 5.1 | Make risk bind: raise `maxPositionPct` (100–200) so it's a catastrophe guard; size from `riskPct` | `app/risk/engine.py:170-175` |
| 5.2 | Volatility targeting at portfolio level | `app/risk/engine.py`, `app/risk/kelly.py` |
| 5.3 | Fractional Kelly fed by the **filter's** `P(win)`; cap 0.5–1% | `app/risk/kelly.py` |
| 5.4 | Per-direction / per-symbol open caps + portfolio heat ≤ 4–6% | `app/risk/engine.py:63-80,193-207` |
| 5.5 | Monte-Carlo P95 maxDD check documented | new `scripts/mc_risk.py` |

**Exit criteria:** changing `riskPct` changes position size; the daily/drawdown gates can actually fire in a stress test.

---

## Phase 6 — Demote the AI layer to features (week 5)

| # | Task | Where |
|---|---|---|
| 6.1 | Feed agent outputs + TimesFM band width into the meta-model as features (not decisions) | `scripts/build_meta_dataset.py` |
| 6.2 | Fix the forecast width statistic to **terminal/per-bar** (not the 12-bar sum) and give the forecast agent the bias | `app/agents/forecast_node.py:94-125`; `app/llm/prompts.py:115-133` |
| 6.3 | Replace the invented `uncertainty` with a computed band-width percentile | `app/agents/forecast_node.py` |
| 6.4 | If any LLM decision path is kept, give it a **written, code-owned rule**; otherwise leave `multi_agent` disabled | `app/agents/fusion.py`, `prompts.py` |

**Exit criteria:** no LLM can set direction or size; the filter's features include the AI/TimesFM outputs.

---

## Phase 7 — Optional: bandit over 2–3 primaries (later)

Only after Phases 2–5 are stable. Sliding-window/discounted Thompson to weight trend / range-fade / event-fade primaries monthly. Do not use it to tune parameters.

---

## Cross-cutting requirements

- **Parity first:** any detector/exit rule change needs a live↔backtest parity test in `tests/test_live_parity.py`.
- **Config honesty:** one source of truth per knob; if a knob is inert, delete it or wire it.
- **Observability:** log setup id, `P(win)`, features, decision, and realized outcome for every candidate (traded and rejected).
- **Docs:** update `docs/strategy/remediation-plan.md` and this folder as items land; keep the frozen postmortem frozen.
- **Frontend:** expose `P(win)`, rejection reason, and the OOS distribution in AuditView/BacktestView so the operator sees the filter working.

---

## Suggested first commits

1. `fix: single source of truth for atrPeriod; persist live StrategyParams` (0.2)
2. `feat: enforce max 1 open position and no same-direction stacking` (0.1)
3. `feat(backtest): purged/combinatorial CV with PBO/DSR reporting` (1.1–1.3)
4. `feat(strategy): causal regime gate + reason codes` (2.1–2.2)
5. `exp: exit-geometry CPCV sweep (BE/partial/RR/trail/time-stop)` (3.1)

After commit 3 you will finally know whether anything you do next is real.
