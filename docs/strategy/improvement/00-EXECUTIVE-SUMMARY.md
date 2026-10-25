# Gold Trading Strategy — Improvement Program

**Created:** 2026-10-08
**Scope:** Full diagnostic of the XAUUSD-VIP trading system (detector, AI agents, TimesFM, risk engine, backtest, live loop) with a concrete plan to turn it into a system that can actually make money.
**Evidence base:** live Mongo `gold_trading` (16 trades, 235 backtest runs, 50 agent runs, 51 forecast predictions, 262 LLM calls), full backend code read, and web research. Every number below is computed from the database or quoted from code with `file:line`.

---

## The one-paragraph verdict

The system is **not "an AI strategy that underperforms"** — it is a **trend-following detector locked to an H4 EMA bias that spent the entire live period short in a secular gold bull market**, with **no filter to reject bad trades**, an **exit geometry that gives back the edge**, **risk knobs that never bind**, and **backtests that only look profitable on the particular date windows they were run on**. The AI agents and TimesFM never had a defined job, and the one time the forecaster was right it was structurally ignored. All five defects are fixable, and the fix does not depend on AI agents at all.

The live book tells the story in one line:

> **16 live trades · 16 short · 0 long · 1 win / 14 losses · −$346.56 · −1.03R average — while gold rose from ~$4,100 to ~$5,585 across the same period.**

---

## What is actually wrong (ranked by impact)

| # | Defect | Evidence | Fix |
|---|---|---|---|
| 1 | **No edge validation — backtest profit is a window-selection artifact** | 126/234 runs negative; the "best" windows all span the Jan-2026 gold spike; the 2026-07-14 window is **0/54 positive**; no out-of-sample holdout anywhere; 41 duplicate re-runs | Purged/combinatorial CV + walk-forward holdout + PBO/DSR gate (doc 05) |
| 2 | **The detector can only trade with the H4 EMA trend; it shorted into a bull market all year** | live = 100% short; `detector.py:149-153`; `wrong-bias` blocks counter-trend (`detector.py:304-309`); H4 bias only flips on an H4 *close* beyond both EMAs | Add regime gate + a counter-trend/structure-break path; drop the trend-only constraint (doc 02) |
| 3 | **No filter — a correct forecast was discarded 4/4 times on Sep 24** | postmortem §RC-2; trader prompt has no decision rule (`prompts.py:48-54`); confidence computed then never consumed; 46% of losers were ≥+0.5R in profit before reversing | **Meta-labeling**: keep the detector, add a supervised "take/skip" filter (doc 03) |
| 4 | **Exit geometry caps the edge** | median loser reaches **+0.47R** MFE; 16.8% reach ≥1.0R; every run has `breakEvenAtR=None`, `partialTpFraction=None`, `trailingStopEnabled=False` | Break-even at 0.5–1.0R, partial TP, RR sweep — validated with CPCV (doc 02) |
| 5 | **Risk is decorative — the notional cap binds, not risk** | `maxPositionPct=10%` → ~0.02 lots → median risk/trade ≈ 0.02% of equity (`engine.py:170-175`); no per-direction/per-symbol cap | Size by risk; cap same-direction exposure; portfolio heat (doc 02) |
| 6 | **The decision layer is broken and non-predictive** | macro errored 26% of runs, news degraded 58%, pipeline abstains 74%; analyst direction accuracy: forecast 45%, technical 42.5%, trader 25%; TimesFM 48.8% with unusable bands | Demote LLMs/TimesFM to **features** for the filter; never let them own direction or sizing (docs 03, 05) |
| 7 | **Live config drift: `atrPeriod=3` in the live risk config** while all code defaults to 14 | `config.atrPeriod=3` in Mongo; `resolve_strategy_params()` returns `StrategyParams()` (14) (`main.py:198-207`) | Decide one value; persist live `StrategyParams`; re-verify parity (doc 05) |

---

## The target system in one diagram

```
                    ┌──────────────────────────────────────────────┐
                    │  PRIMARY (frozen, deterministic, cheap)       │
                    │  detector v2: session + volatility regime     │
                    │  -> direction, entry, SL, TP                  │
                    └──────────────────────┬───────────────────────┘
                                           │ candidate trades
                    ┌──────────────────────▼───────────────────────┐
                    │  META-FILTER  (learns from every loss)        │
                    │  LightGBM: P(win | context)                   │
                    │  features: vol regime, session, distance from │
                    │  extreme, forecast/agent disagreement, streak,│
                    │  news proximity, TimesFM band width           │
                    └──────────────────────┬───────────────────────┘
                                           │ P(win)
                    ┌──────────────────────▼───────────────────────┐
                    │  SIZER (risk binds) + REGIME GATE (causal)    │
                    │  size = f(P(win), vol); heat cap; 1/symbol    │
                    └──────────────────────┬───────────────────────┘
                                           │
                              ordered to broker / backtest
      LLM agents + TimesFM  -->  FEATURES ONLY (never decide)
```

---

## Read this in order

| Doc | What it gives you |
|---|---|
| [`01-DIAGNOSIS-AND-EVIDENCE.md`](./01-DIAGNOSIS-AND-EVIDENCE.md) | Every number: live PnL, backtest window bias, exit-geometry distribution, agent accuracy, TimesFM calibration, config drift |
| [`02-TARGET-ARCHITECTURE.md`](./02-TARGET-ARCHITECTURE.md) | The redesigned detector, exits, risk, and how the four strategy methods map to it |
| [`03-SELF-IMPROVING-SYSTEM.md`](./03-SELF-IMPROVING-SYSTEM.md) | The meta-labeling + regime-gate + bandit design that "learns from every loss" **without curve-fitting** |
| [`04-RESEARCH-AND-REFERENCES.md`](./04-RESEARCH-AND-REFERENCES.md) | What actually works in gold intraday, what is a myth, with citations |
| [`05-IMPLEMENTATION-ROADMAP.md`](./05-IMPLEMENTATION-ROADMAP.md) | Phased, file-by-file plan with verification steps — start here to build |

---

## The 5 things to do first (two weeks)

1. **Kill the bleeding.** Live config `strategyMethod` is already `detector_only` — good. But set a **regime gate**: do not trade the H4 bias when the bias has been one-directional for N sessions into a counter-move, and **cap same-direction positions at 1** (`main.py` scheduler wiring already supports `max_open_positions`). This alone would have prevented all 16 live losses' *compounding* (though not the first).
2. **Fix the backtest to be honest.** Add a **fixed holdout** (e.g. never optimize on 2026-07+) and stop tuning on one window. Report PBO/DSR. (doc 05, Phase 0.)
3. **Build the meta-label filter as an offline experiment** on the data you already have (`ticks_ohlc` + `agent_logs` + `predictions`). This is the single highest-value change and can be validated before touching live. (doc 03.)
4. **Fix exit geometry** with a proper CPCV sweep: break-even at 0.5R, partial TP at 1R, RR ∈ {1.0, 1.5, 2.0}.
5. **Reconcile the `atrPeriod=3` drift** and write one persisted live `StrategyParams`.

> **Honest expectation:** a *modest, regime-dependent* edge (OOS Sharpe ~0.5–1.0 after costs if the filter and exits work), not a money printer. The largest gains come from **filter + exits + correct sizing**, not from a new indicator or more AI.
