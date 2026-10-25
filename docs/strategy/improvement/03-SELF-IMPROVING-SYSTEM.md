# 03 — Self-Improving System (learn from every loss, without curve-fitting)

**Created:** 2026-10-08

The owner asked for a strategy that "improves on every loss and tweaks its own strategy." This document explains the safe way to do that, and the trap to avoid.

---

## 1. The trap, stated plainly

> **Re-optimizing parameters after every losing trade is curve-fitting.**

It is momentum-chasing on your own P&L. A single loss is mostly noise; changing the strategy because of it fits the noise and guarantees you fail out-of-sample. The same applies to:

- **End-to-end RL for entries** (DQN/PPO): non-stationarity breaks the stationarity assumption, huge sample needs, nearly impossible to validate, catastrophic overfit. Even the FX RL literature only works by *switching among pretrained experts*, never learning entries end-to-end.
- **LLM-as-decision-maker with a self-invented policy**: already proven harmful here (postmortem RC-2).
- **TimesFM point path as a signal**: coin flip (48.8%).

## 2. The safe way: learn a *filter*, not the strategy

The correct mental model:

> You do **not** update the strategy from a loss. You update a **supervised classifier** that maps pre-trade context → probability the primary signal wins. The label is the outcome. The model is retrained on a growing, purged dataset. A single loss changes nothing; a **cohort** of losses in a **context** raises the filter's rejection rate for that context.

That is real learning, and it is not curve-fitting because the update is a **calibrated probability validated with purged CV**, not a hand-tuned rule.

```
PRIMARY (frozen)        -> direction + entry/SL/TP         (detector v2)
META-FILTER (weekly)    -> P(win | context)                 (LightGBM)
SIZER (per trade)       -> size = f(P(win), vol)            (risk engine)
REGIME GATE (daily)     -> allow/skip per vol regime        (regime.py)
BANDIT (monthly)        -> weight among 2-3 primaries       (optional)
```

- The primary is **never** changed by a loss.
- The filter is refit weekly/monthly with **purged walk-forward**; never on the trade that just closed.
- The bandit only reallocates *weight* among a tiny fixed set of primaries.
- Everything is logged so the chain is replayable.

---

## 3. Meta-labeling — the concrete recipe

**Why this is exactly your problem:** the postmortem shows the detector found a direction that was sometimes fine, but there was **no rule to decline the trade**. Meta-labeling's thesis (de Prado): let the primary maximize **recall**; let a second binary model maximize **precision**. It works precisely when the primary has a *modest, regime-dependent* edge — which is the honest description of your detector. Crucially, **meta-labeling cannot create an edge**; it can only filter/size bets the primary already generates.

### 3.1 Labels — triple-barrier (recompute from `ticks_ohlc`)

For every historical detector candidate at t₀:

- PT = entry + side·(k·stop_distance), k ∈ {1.0, 2.0}
- SL = entry − side·(1.0·stop_distance)
- Vertical barrier = N bars (e.g. 8 M15 = 2h)
- `meta = 1` if PT touched first (or vertical-bar outcome positive), else 0.
- **Pessimistic tie-break**: if one bar touches both PT and SL, count as SL.
- Use **uniqueness weights** (`sample_weight`) because overlapping labels share future bars.

### 3.2 Features — all computable at signal time

| feature | source | why |
|---|---|---|
| ATR percentile (20/252d) | `ticks_ohlc` | vol regime conditions the momentum effect |
| session / hour (UTC) | bar time | your data: London/NY ≫ Asian; 22:00 worst |
| day of week | bar time | your data: Tue/Thu/Fri win, Mon/Wed lose |
| distance from session extreme (×ATR) | M15 window | captures the "shorting into the low" error |
| consecutive higher-lows / lower-highs | M15 | the Sep-24 structure |
| **TimesFM direction + terminal band width percentile** | `predictions` | the *correct* use of the forecaster: a feature |
| **agent directions + disagreement flag** | `agent_logs` | forecast-vs-technical disagreement was the real signal |
| **trailing primary hit-rate** | `trades` (shifted!) | a primary in a losing streak is likelier to produce another loser |
| realized vol 5/20-bar | M15 | regime |
| minutes to next USD-high event | `calendar_history` | event risk |
| DXY change / correlation state | `ticks_ohlc` (USDX.) | macro context |

**Look-ahead hygiene:** every feature must be shifted so it only sees bars ≤ t₀; the trailing hit-rate must exclude the current trade.

### 3.3 Model

- `LightGBM` / `GradientBoostingClassifier(max_depth=3, n_estimators≈200)`, small and regularized.
- Train with **purged walk-forward**; tune the decision threshold on **train only** (reading it off the test block is the classic subtle leak).
- **Shuffled-label gate:** permute labels, refit, confirm OOS AUC collapses to ≈0.5. If not, you have leakage.

### 3.4 Sizing from P(win)

- Hard threshold: take if P ≥ 0.55.
- **Linear ramp (recommended default):** `size = clip((P − 0.45)/(0.65 − 0.45), 0, 1)` — smooth, calibration-tolerant.
- Kelly-style: `clip(2P − 1, 0, 1)` — theoretically optimal, punishes miscalibration.

### 3.5 The Sep-24 counterfactual

A filter trained on *distance-from-low*, *higher-lows count*, *forecast-vs-technical disagreement*, and *vol regime* would very likely have rejected all four Sep-24 shorts (entered after the low, at successively higher prices, forecaster saying "up"). That is the mechanism that was missing.

---

## 4. Regime gate (safe, causal)

- **Volatility terciles** (ATR percentile): the simplest causal regime feature. Top tercile → momentum allowed; bottom tercile → mean-reversion or stand-down.
- **Online change-point / HMM:** acceptable *only* with the **forward algorithm** (causal filtering). Smoothed or Viterbi states at inference are look-ahead and will inflate backtest results. Expect **modest** gains (Sharpe +0.02–0.1 in published studies), not transformative.

---

## 5. Bandits for strategy selection (optional, later)

When you have 2–3 primaries (e.g. trend-follow, range-fade, event-fade), use a **non-stationary bandit** — sliding-window or discounted Thompson sampling — to reallocate weight monthly. Published OOS gains are real but modest (~20% Sharpe uplift vs fixed weights in one study). Do **not** use a bandit to tune parameters; use it only to weight whole primaries.

---

## 6. What "improving on every loss" actually means here

| naive reading | correct reading |
|---|---|
| one loss → change a threshold | one loss → one row in the training set |
| loss streak → tighten stops | loss streak → filter confidence in this context drops |
| recent trades → re-fit everything | recent cohort → weekly refit of the filter, purged |
| LLM reads the loss and rewrites the prompt | LLM never touches the decision path |

The weekly cadence is what makes it "self-improving" without overfitting: the model sees a growing, purged history and its rejection rate adapts to context. You can log, for every rejected candidate, *why* the filter rejected it and *what would have happened* — a clean, auditable feedback loop.

---

## 7. Validation gate (non-negotiable)

Before any filter ships:

1. Purged/combinatorial CV across the full 2024-02 → 2026-10 history.
2. Report **OOS precision lift**, the **filtered trade count**, and the **change in expectancy** — not just Sharpe.
3. **Shuffled-label** sanity check collapses to AUC ≈ 0.5.
4. Walk-forward must not be dramatically worse than CPCV (if it is, the DGP is less stationary than assumed → be more conservative).

See [`05-IMPLEMENTATION-ROADMAP.md`](./05-IMPLEMENTATION-ROADMAP.md) for where each piece lands in code.
