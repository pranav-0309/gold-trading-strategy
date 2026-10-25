# 01 — Diagnosis and Evidence

**Created:** 2026-10-08 · Mongo `gold_trading` · all numbers recomputed from the database unless cited to code.

This document is the *evidence*. Every claim has a number or a `file:line`. Read it alongside [`postmortem-2026-09-24-live-losses.md`](../postmortem-2026-09-24-live-losses.md), which covers the Sep-24 incident in detail; this doc extends and updates it with the **full 16-trade live book** and the **235-run backtest corpus**.

---

## 1. The live book: 16 trades, 16 short, −$346.56

| ticket | dir | lots | entry | sl | tp | opened (UTC) | closed | PnL $ | outcome | session | linked |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 744344319 | short | 0.02 | 4250.24 | 4264.18 | 4222.70 | 09-24 15:30 | 09-24 16:15 | −27.88 | loss | unknown | no |
| 744349575 | short | 0.02 | 4248.64 | 4264.18 | 4222.70 | 09-24 15:31 | 09-24 16:15 | −31.08 | loss | unknown | no |
| 744901742 | short | 0.02 | 4267.98 | 4286.80 | 4239.43 | 09-24 17:16 | 09-25 01:11 | −37.64 | loss | unknown | no |
| 745006083 | short | 0.02 | 4258.81 | 4274.69 | 4227.43 | 09-24 17:45 | 09-24 18:26 | −31.76 | loss | unknown | no |
| 749308259 | short | 0.02 | 4280.26 | 4291.87 | 4252.73 | 09-25 13:45 | 09-25 16:00 | −23.22 | loss | unknown | no |
| 749422608 | short | 0.02 | 4268.72 | 4288.65 | 4249.29 | 09-25 14:01 | 09-25 15:59 | −39.86 | loss | unknown | no |
| 750113483 | short | 0.02 | 4274.95 | 4289.76 | 4245.33 | 09-25 15:46 | 09-25 15:59 | −29.62 | loss | unknown | no |
| 750358315 | short | 0.02 | 4287.68 | 4306.54 | 4257.71 | 09-25 16:16 | 09-27 23:01 | **+59.94** | **win** | unknown | no |
| 755373395 | short | 0.02 | 4149.93 | 4161.86 | 4126.15 | 09-28 11:15 | 09-28 12:05 | −22.28 | loss | london | yes |
| 757859716 | short | 0.02 | 4139.16 | 4153.37 | 4110.64 | 09-28 19:01 | 09-29 10:57 | −38.48 | loss | newyork | yes |
| 770736537 | short | 0.02 | 4159.40 | 4170.82 | 4136.41 | 10-01 08:15 | 10-01 10:34 | −19.24 | loss | london | yes |
| 772981126 | short | 0.02 | 4165.65 | 4180.69 | 4135.57 | 10-01 16:45 | 10-01 17:30 | −30.80 | loss | newyork | yes |
| 787089752 | short | 0.02 | 4125.98 | 4137.20 | 4103.56 | 10-06 04:15 | 10-06 07:14 | −22.18 | loss | asian | yes |
| 795282718 | short | 0.02 | 4109.47 | 4122.69 | 4083.03 | 10-07 17:00 | 10-07 17:10 | −27.66 | loss | newyork | yes |
| 795660232 | short | 0.02 | 4108.94 | 4121.30 | 4084.36 | 10-07 19:00 | 10-08 01:00 | −24.80 | loss | newyork | yes |
| 797406036 | short | 0.02 | 4126.09 | 4135.98 | 4106.52 | 10-08 05:45 | open | 0 | open | asian | yes |

**Aggregates**

| metric | value |
|---|---|
| direction split | **short 16 / long 0** |
| closed win / loss | **1 / 14** (1 open) |
| win rate | **6.7%** |
| total net PnL | **−$346.56** |
| avg win / avg loss | +$59.94 / −$29.04 (payoff 2.06) |
| average R (agent-linked trades) | **≈ −1.03R** |
| linkage gaps | `setupId`/`agentRunId` null on **8/16**; `mae`/`mfe`/`rMultiple` zero on 9/16 |
| close reason | broker-stop on all 15 closed — the system never managed an exit |

**Interpretation:** a pure −1R×N + one +2R profile. It is a short-only machine run through a period when gold rose **+36%** ($4,100 → $5,585). This is not bad luck; it is a directional design defect.

---

## 2. The backtest corpus: 235 runs, and why the "profit" is fake

Pooled across all embedded trades (n = 10,522):

| metric | value |
|---|---|
| win rate (all / decided) | 35.3% / 41.9% |
| pooled net PnL | +$338,752 (raw, pre-clip) |
| avg win / avg loss | +$767 / −$488 (payoff 1.57) |
| breakeven WR at 1.57 | 38.9% (actual 41.9% → razor-thin) |
| mean R / trade | **+0.059R** |
| long book | WR 33.8%, net **−$0.03R/trade** |
| short book | WR 36.2%, net **+$0.10R/trade** |

The pooled number looks positive only because it pools **in-sample curve-fits**. Window by window:

| window | runs | mean netPnl | positive runs |
|---|---|---|---|
| 2025-09-24 → 2026-03-24 | 6 | +21,736 | **6/6** |
| 2025-09-24 → 2026-09-24 | 6 | +21,736 | **6/6** |
| 2026-09-01 → 2026-09-25 | 6 | +12,289 | 6/6 |
| 2026-03-24 → 2026-09-24 | 6 | +6,458 | 2/6 |
| 2025-11-01 → 2026-09-24 | 12 | +3,766 | 11/12 |
| 2026-04-30 → 2026-09-24 | 58 | +2,800 | **16/58** |
| 2026-08-31 → 2026-09-18 | 43 | +325 | 41/43 |
| **2026-07-14 → 2026-09-24** | **54** | **−4,561** | **0/54** |
| 2026-07-14 → 2026-07-21 | 5 | −3,025 | 0/5 |
| 2026-07-29 → 2026-09-24 | 10 | −703 | 3/10 |

**Total: 234 runs, pooled mean +$1,448, median −$139, 126/234 negative.**

The three decisive facts:

1. **Every "best" window overlaps the Jan-2026 gold spike** ($3,443 → $5,585). Remove that move and the strategy has nothing.
2. **Within the "best" window (2026-04-30), only 16 of 58 runs make money** — and the winners are a specific sub-window, not a parameter discovery.
3. **The single window 2026-07-14 is 0/54** — a complete wipeout across every configuration tested. Any parameter that "works" on one window fails on another; that is the definition of no edge.

Also: **41 of 235 runs are literal re-runs** (identical config, identical netPnl, up to 7×), so the apparent corpus is smaller than it looks.

### 2.1 Parameter "edges" are confounds

| param | n | mean netPnl | verdict |
|---|---|---|---|
| `riskReward=2.0` | 171 | +3,232 | but rr=1.0/1.5 only ever ran on the two losing windows |
| `riskReward=1.0` | 32 | −3,720 | confounded |
| `trailingStop=False` | 167 | +3,038 | trailing=True only on losing windows |
| `atrSlMultiplier` | 235 | — | **zero variation (always 1.5)** — never tested |

Within 2026-04-30: rr=2.0 → +8,590 vs rr=1.0 → −2,364. The RR "edge" is inseparable from the window. This is **multiple-testing selection bias**, full stop.

---

## 3. Exit geometry: the dominant, provable defect

Pooled losing trades (n = 5,157), MFE in R:

| losers reaching ≥ X R before stopping | share |
|---|---|
| ≥ 0.25R | **69.9%** |
| ≥ 0.50R | **46.4%** |
| ≥ 0.75R | 28.6% |
| ≥ 1.00R | **16.8%** |
| ≥ 2.00R | 0.1% |

- Median losing-trade MFE = **0.468R** (mean 0.589R).
- Median losing-trade MAE = 1.242R → losers stop at/just past −1R, no early cut.
- Winners: mean MFE 2.085R, realized **+1.619R** → capture ratio 0.838 (TP at 2R loses ~19% to slippage/gap).
- **Every run** has `breakEvenAtR=None`, `partialTpFraction=None`, `partialTpAtR=None`.

**Conclusion:** ~46% of losers were at least +0.5R in profit and ~17% were at least +1R before reversing to a full stop. The single highest-leverage, lowest-risk change is a break-even move at ~0.5–1.0R and/or a partial TP. This must be validated with CPCV (doc 05) because capping winners is a real trade-off — but the MFE distribution says the current geometry is dominated.

---

## 4. Risk engine: the knobs are inert

`app/risk/engine.py:170-175`:

```python
effective_pct = risk_cap if kelly_pct is None else min(risk_cap, kelly_pct)
budget = equity * effective_pct / 100.0
raw_lots = budget / (idea.sl_distance * spec.contract_size)
max_lots = equity * max_pos_pct / 100.0 / (idea.price * spec.contract_size)   # 10%
raw_lots = min(raw_lots, max_lots)   # <- this always wins
```

- With gold ~$4,400 and `maxPositionPct=10%`, `max_lots ≈ 0.0227`. Everything trades 0.01–0.02 lots.
- Median realized risk/trade ≈ **$21 = 0.021% of a $100k equity** — the 1% budget is ~45× larger and never binds.
- Consequence: the 4% daily-loss and 5% drawdown gates **never fire in backtest**, so they are untested; `kellyFraction=0` doesn't stop trading, it floors to 0.01 lots after 20 trades.
- **No per-direction / per-symbol cap**; `open_risk_usd` (`engine.py:63-80`) sums per-ticket risk and never nets it, so up to ~3 stacked same-direction shorts fit under the 3% cap. This is exactly what happened live.
- **Backtest P&L magnitudes are ~45× understated** vs a real 1%-risk deployment; a 13-loss streak at true sizing = **−13%**.

This is why "change riskPct to 0.5" produces identical results: riskPct is decorative while the notional cap binds.

---

## 5. The AI decision layer: broken and non-predictive

From 50 `agent_logs` runs:

| signal | value |
|---|---|
| macro errored / missing | **13/50 = 26%** (9 malformed, 4 provider-error) |
| news degraded | **29/50 = 58%** |
| forecast degraded (`dxy-gap-abort`) | 4/50 |
| technical error | 4/50 |
| pipeline abstains | **37/50 = 74%** |
| risk engine "errors" logged | 37/50 (mostly the deterministic no-op path) |
| trader confidence | 24 runs ≤ 0.30, opens only 0.55–0.61 |
| setup bias | **short 50/50** |

Directional accuracy vs the realized 12-bar move:

| analyst | accuracy |
|---|---|
| forecast (up/down) | **45.2%** (14/31) |
| technical (long/short) | **42.5%** (17/40) |
| trader opens | **25.0%** (4/16) |
| technical agrees with setup dir | 86% (it just echoes the bias) |
| forecast agrees with setup dir | **0%** (setup is always short) |

The trader prompt (`app/llm/prompts.py:48-54`) contains **no decision rule**: "Propose a trade only when the evidence clears the bar" — with "the bar" undefined. The LLM invented a different fusion policy on repeated runs of the *same* setup, and the correct forecast was dismissed every time.

LLM cost: **$0.27 total** over 262 calls, 33% with null cost (failed calls). Macro (`deepseek-v4.1-flash`) burns **61%** of the budget and is the most error-prone agent.

---

## 6. TimesFM: coin-flip direction, unusable bands

From 51 `predictions` scored against realized M15 closes:

| metric | value |
|---|---|
| directional hit rate @ 12 bars | **48.8%** (20/41) — a coin flip |
| 80% band covered the entire realized path | 78% |
| per-bar 80% coverage at bar +1 | 0.805 (nominal) |
| per-bar 80% coverage at bar +7…+12 | **1.000** |

The band is near-nominal one bar out, then **explodes to 100% coverage by bar +7** — the horizon quantiles are so wide they carry no information. Latency ≈98s per forecast. This confirms the postmortem's open question §7.2: TimesFM is **not** a usable confidence or veto signal as-is. It can be a *feature* (band width as a vol proxy), never a trigger.

---

## 7. Live config drift (a real, fixable bug)

The live risk singleton (`config._id="risk"`) contains:

```json
{ "atrPeriod": 3, "riskReward": 2.0, "atrSlMultiplier": 1.5,
  "trailingStopEnabled": false, "strategyMethod": "detector_only", ... }
```

But the live detector uses `StrategyParams()` (defaults), i.e. **`atr_period = 14`**:

- `resolve_strategy_params()` returns `StrategyParams()` (`app/main.py:198-207`).
- `backtesting` only overrides `atr_period` when `atrPeriod != 14` (`app/backtest/runner.py:818-819`).

So the operator-set `atrPeriod=3` **does nothing in live or backtest** (the backtest `params.atrPeriod` is echoed into the doc but the detector uses the resolved `StrategyParams`). This is a silent config lie. The `detector_only` live path also builds SL/TP from the **live `RiskConfig`** (`scheduler.py:552-557`) while the detector's own ATR uses 14 — a subtle mix.

**Action:** persist one live `StrategyParams` document, make `resolve_strategy_params()` read it, and remove `atrPeriod` from `RiskConfig` (or wire it) so there is exactly one source of truth. Re-verify backtest↔live parity after.

---

## 8. Live ↔ backtest parity gaps that make live worse than backtest

1. **Direction source**: backtest trades the detector direction; live (`multi_agent`) trades whatever the trader LLM votes — and nothing validates `proposal.direction == setup.bias`. (Under `detector_only` this gap is closed; keep it.)
2. **Concurrency**: backtest holds one position at a time; live stacked up to 3 same-direction shorts under the 3% open-risk cap (all 16 live losses were shorts; several overlapped).
3. **Risk inputs**: the pipeline's `RiskInputs.positions=()` default — sizing during a run ignores already-open risk.
4. **Entry timing**: live enters at market 30–300s after the trigger close with a 50-point staleness budget; backtest enters at the trigger close.
5. **Trailing**: live needs persisted entry ATR/SL or it silently skips trailing; backtest always has it.

---

## 9. Cost model: unverified

`app/backtest/costs.py` uses `spread=0.35 USD`, `slippage=0.10 USD/side`, `commission=0.0`, all explicitly labelled **ESTIMATE**. `docs/operations/broker-facts.md` documents symbols and history depth but **no measured spread/slippage/commission/min-lot/stop-level**. Before trusting any net number, measure these from MT5 (tick spread + deal slippage + commission) and re-run. Round-trip cost at the current estimate ≈ **$55/lot**; at 0.02 lots that is ~$1.10/trade — small now, but it dominates any attempt to scale size.

---

## 10. Top findings, condensed

1. Live book: **16 short / 0 long, 1W-14L, −$346.56, −1.03R** in a +36% gold bull market.
2. Backtest profit is **window selection**: 126/234 runs negative; 0/54 on the 2026-07-14 window; 41 duplicate re-runs; no OOS.
3. **Long book loses** (33.8% WR) but the sample is thin and the loss is a regime artifact, not proven.
4. **~46% of losers reach ≥+0.5R** before stopping; no break-even/partial/trailing is ever enabled.
5. **Risk never binds** — the 10% notional cap rules; gates never fire; no directional cap; 45× understated sizing.
6. **The decision layer is non-predictive** (analyst accuracy 25–45%) and abstains 74%; macro fails 26%, news degraded 58%.
7. **TimesFM is a coin flip with unusable bands** (48.8% direction; band 100% wide by bar +7).
8. **Live config lies**: `atrPeriod=3` in Mongo vs 14 used by code.
9. **Live is structurally worse than backtest**: LLM direction, stacked positions, no open-risk in pipeline, late entries.
10. **Costs are unmeasured placeholders.**

See [`02-TARGET-ARCHITECTURE.md`](./02-TARGET-ARCHITECTURE.md) for the redesign and [`05-IMPLEMENTATION-ROADMAP.md`](./05-IMPLEMENTATION-ROADMAP.md) for the build plan.
