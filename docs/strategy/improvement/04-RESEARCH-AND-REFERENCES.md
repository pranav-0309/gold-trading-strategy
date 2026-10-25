# 04 — Research: What Actually Works in Gold Intraday (and What Is a Myth)

**Created:** 2026-10-08. Web research + domain knowledge. Confidence is labelled: **[PROVEN]**, **[PLAUSIBLE]**, **[SPECULATIVE]**, **[MARKETING]**.

---

## 1. Session behaviour — risk windows, not edges

Gold's intraday volatility is a **U-shape** concentrated in open/close windows, strongest at the London and NY opens. A COMEX 5-minute study (1994–97) found absolute 5-min returns ~0.076% at the open, ~0.031% midday, ~0.060% at the close. **[PROVEN]** Modern practitioner data puts ~62–70% of the daily range inside 07:00–09:00 UTC (London, ~22%), 12:30–14:30 UTC (NY + data, ~28%), and 14:55–15:05 UTC (London PM fix, ~12% in 10 min). **[PLAUSIBLE]**

**The single most important honest finding:** the **textbook Asian-range breakout has no standalone edge.** A large-sample test (13,456 weekdays, 13 markets) of the taught rule ("after one side breaks, enter on first 15-min close back inside, stop at sweep extreme, target far side") measured:

| variant | N | win rate | median R:R | expectancy |
|---|---|---|---|---|
| every sweep, far-side target | 12,221 | 24.8% | 3.5:1 | **−0.04R** |
| every sweep, 50% target | 11,924 | 40.2% | 1.6:1 | **−0.04R** |
| swept in London | 3,950 | 27.3% | 3.0:1 | −0.01R |
| small Asian range | 6,213 | 28.4% | 3.0:1 | −0.03R |

**[PROVEN]** — zero edge before costs. "The range broke" is a fact about liquidity, not a signal. A careful London opening-range study (1,362 weekdays) found the 07:00 UTC 30-min box broke on 99.6% of days, 0.5R continuation 70.6% (CI 68.1–73.0) — but **excludes spread/slippage/stop/size**; it is a price-event rate, not an executable edge. **[PROVEN as a price event; NOT an edge]**

**Takeaway:** treat sessions as **risk windows**, not signals. Any edge must come from the filter, confirmation, vol-normalization, and exits layered on top.

---

## 2. Volatility / opening-range: where a small real edge lives

Peer-reviewed evidence of **intraday momentum in gold, conditional on high volatility:**

- For GLD, the **5th half-hour return predicts the last half-hour** with **t = 3.03, R² = 0.49%**; predictability is significant when volatility is high and insignificant when low; jumps amplify it (R² up to 3.6% in the high-jump subgroup). **[PROVEN, but small.]**
- Chinese gold/silver futures show both intraday momentum and reversal; the reversal is attributed to liquidity oversupply from uninformed traders. **[PROVEN in China; transfer to XAUUSD PLAUSIBLE.]**
- Overnight returns are significantly **positive** while intraday day returns are significantly **negative** in gold (across futures, fix, miners, ETFs) — a mild fade-the-intraday-open tilt. **[PROVEN daily structure, not an M15 edge.]**

**Archetype — "high-vol opening-range continuation, filtered":**
1. Only act when 20-day realized-vol percentile is in the **top tercile** (momentum is concentrated there).
2. Fixed UTC opening range (07:00–07:30); require a **candle close** beyond the boundary (not a wick).
3. Enter on the first M15 **pullback that holds** the broken boundary; stop 1.0–1.5×ATR.
4. Target **1.0R** (not 2R); time-stop at NY open.
5. Skip if range > 1.5×ATR (move already happened). **[PLAUSIBLE]**

---

## 3. Economic calendar — magnitude, never direction

Settled by two independent large-sample studies:

- FOMC moves gold ~**5.0×** a normal hour (median), NFP ~**2.4×**; 97.8% of FOMC meetings moved >2×; **not one** moved <1.5×. Chasing the first post-news candle continued only **45% (NFP) / 52% (FOMC)** — a coin flip. **[PROVEN]**
- The most rigorous test (660 tests, holdout 2023–26) concluded **"volatility follows the events, direction does not."** Of 580 broad tests, 29 hit p<0.05 and chance alone delivers 29. The best-looking find failed its holdout. **[PROVEN — a textbook multiple-testing trap.]**
- The pre-FOMC drift is real for **equities**, not gold/rates. **[PROVEN]**

**Rule:** the calendar is a **hard risk filter, never a signal.** Flatten/skip ±30–60 min around FOMC; halve size around NFP/CPI; never chase the first candle; expect ~1.8× normal daily range on NFP Fridays.

---

## 4. DXY / real yields — a context layer, H4/Daily only

Gold has a robust **inverse DXY correlation of roughly −0.70 over 12-month windows**, but the more useful relationship is **real yields (10Y TIPS)**: gold tracks real yields and performs best when they are negative/falling. The strongest bearish regime is "rising real yields + stronger DXY + hawkish expectations." **[PROVEN as a structural relationship]** The win-rate tables on retail sites (±68–74%) are **[MARKETING]**.

Use it as a **bias confluence on H4/Daily**, never a trigger on M15. If DXY and gold rise together for ≥3 daily closes (safe-haven decoupling), suspend the DXY bias. **[PLAUSIBLE]**

---

## 5. Trend vs mean-reversion on gold — regime-dependent

- **High vol / large jumps → intraday momentum** (§2, peer-reviewed).
- **Low vol / midday → mean-reversion**, attributed to liquidity oversupply.
- **Day returns negative, overnight positive** (Blose et al.) — a mild fade-the-open tilt.
- Gold exhibits long-memory **volatility clustering**; low-vol days are where breakout/momentum dies.

**Archetype — "volatility-regime switch":** trend/continuation when daily realized-vol is in the top tercile; midday range-fade toward session mid in the bottom tercile. Do **not** run one fixed behaviour — which is exactly your current system's flaw (a trend detector in a reversal regime).

---

## 6. Validation methodology — how not to repeat the bearish-fortnight mistake

- **Purged K-Fold:** delete training observations whose label window overlaps the test set; add an embargo after each test fold. **[PROVEN]**
- **Combinatorial Purged CV (CPCV):** split into N groups, train on each combination of the rest, assemble many full backtest paths (N=6, k=2 → 15 fits, 5 OOS equity curves). **[PROVEN]** A 2024 *Knowledge-Based Systems* study found CPCV beats walk-forward and purged k-fold on Probability of Backtest Overfitting (PBO) and Deflated Sharpe (DSR). **[PROVEN]**
- **Deflated Sharpe + PBO:** deflate Sharpe for the number of trials; compute how often your in-sample-best config lands below the OOS median. A ready sklearn-native implementation with tests exists (MIT). In their BTC example, PBO = 0.55 and **no model cleared DSR ≥ 0.95 — "reporting no edge is the correct outcome."** **[PROVEN]**
- **Run walk-forward *and* CPCV.** When walk-forward is clearly worse, the DGP is less stationary than assumed. **[PROVEN]**
- **Shuffled-label gate** before trusting any lift. **[PROVEN practice]**
- **Contrarian nuance:** at short horizons, contiguous blocked k-fold already removes most mean bias; purging buys the worst-case guarantee cheaply. But for **model selection**, use purged CV unconditionally — with naive CV the leakage-maximizing model was chosen 50/50 times, and purged CV raised true forward IC from 0.012 to 0.042. **[PROVEN]**

**Applied here:** with ~10,500 pooled trades across ~194 distinct configs, you have a **multiple-testing problem**. Fix the config set *before* looking, run CPCV over the *selection* step, and report PBO/DSR. Given the fortnight artifact, the likely honest answer is "no deployable edge" until the filter and exits are added.

---

## 7. Self-improving systems — safe vs trap

| technique | verdict | note |
|---|---|---|
| **Meta-labeling** (filter an existing primary) | ✅ safest, highest-value | see doc 03 |
| Volatility-regime gating (causal HMM/change-point/terciles) | ✅ safe if causal | modest gains; forward algorithm only |
| Bandits for *strategy selection* | ✅ realistic | reallocate weight among a tiny fixed set |
| Online learning with forgetting | ✅ safe | recursively refit with exponential decay |
| **End-to-end RL for entries** | ❌ trap | non-stationarity, sample hunger, unvalidatable |
| **Re-optimize after every loss** | ❌ curve-fitting | momentum-chasing your own P&L |
| **LLM owns fusion/sizing** | ❌ already harmful here | |
| **TimesFM point path as trigger** | ⚠️ unproven | demote to feature |

---

## 8. Risk management that changes outcomes

- Full Kelly routinely produces ~50% drawdowns — unusable. Half Kelly ≈ 75% growth at 50% vol; quarter Kelly ≈ 44% growth at 25% vol. Growth falls **steeply** above optimal (zero at 2× Kelly). Backtested edges are overestimated, so **use 0.10–0.25 Kelly** for <50 trades, 0.25–0.50 for 50–200. **[PROVEN]**
- **Volatility targeting** at portfolio level is an implicit Kelly and is robust (needs only variance). **[PROVEN]**
- **Portfolio heat ≤ 4–6%**, max 1 position/symbol, never stack same-direction blindly. Risking >5%/trade gives unacceptable ruin probability. **[PROVEN]**
- Your specific bug: `riskPct` never binds — the 10% notional cap does. Fix it (doc 02 §3).

---

## 9. What I would not chase

- Raw Asian-range breakout (−0.04R / 12,221 trades).
- Chasing the first NFP/FOMC candle (coin flip).
- Intraday DXY-"divergence" tables (marketing).
- Pre-FOMC equity drift applied to gold (doesn't exist).
- End-to-end RL entries.

---

## 10. References

**Gold sessions / breakout / seasonality**
- https://fxabsolute.com/research/xauusd-london-opening-range-backtest
- https://crtlab.pro/tools/asian-range-statistics
- https://www.pro-scalper.com/xauusd-strategies/london-session-gold-strategy
- https://goldbtc.ai/en/blog/gold-seasonality-xauusd-monthly-weekly-intraday-edges
- https://repec.udesa.edu.ar/pub/Finanzas/Journals/Journal%20of%20Futures%20Markets/Volume%2021-2001/Issue%203/4060143.pdf  (What Moves the Gold)

**Macro / DXY / yields**
- https://www.pro-scalper.com/xauusd-strategies/gold-correlation-strategy
- https://www.investing.com/analysis/why-bond-yields-matter-more-than-most-gold-traders-realize-200689046
- https://fxnx.com/en/blog/xauusd-correlation-secrets-trading-gold-via-dxy-yields

**Walk-forward / overfitting / CPCV**
- https://www.sciencedirect.com/science/article/abs/pii/S0950705124011110
- https://github.com/eslazarev/purged-cross-validation/blob/main/paper/paper.md
- https://arithmion.com/learn/en/depth-backtest-statistics/cpcv-derivation/
- https://blog.quantinsti.com/cross-validation-embargo-purging-combinatorial/
- https://purged-cv.marketmaker.cc/paper.pdf

**Meta-labeling / triple-barrier**
- https://hudsonthames.org/wp-content/uploads/2022/04/Does-Meta-Labeling-Add-to-Signal-Efficacy.pdf
- https://random-docs.readthedocs.io/en/latest/implementations/tb_meta_labeling.html
- https://mlfinpy.readthedocs.io/en/latest/Labelling.html
- https://www.edgekit.pro/docs/guides/ml-meta-labeling
- https://5x5x5x5.github.io/quant-lessons/ml/meta-labeling/

**Regime detection / bandits / adaptive**
- https://www.mdpi.com/1911-8074/13/12/311
- https://arxiv.org/html/2410.04217v2
- https://papers.ssrn.com/sol3/papers.cfm?abstract_id=4484004

**Risk / Kelly**
- https://en.wikipedia.org/wiki/Kelly_Criterion
- https://www.algogp.com/library/risk-management/kelly-criterion-guide
- https://pomegra.io/learn/library/track-e-trading-risk/risk-management/chapter-02-the-risk-of-ruin-equation/fractional-kelly

**Event studies / intraday gold**
- https://munsdeetrader.com/en/articles/gold-news-nfp-fomc-impact.html
- https://kruegeralgorithms.com/en/research/macro-events-fomc-nfp-cpi-intraday
- https://www.newyorkfed.org/medialibrary/media/research/staff_reports/sr512.html
- https://pmc.ncbi.nlm.nih.gov/articles/PMC7480318/
- http://ideas.repec.org/a/spr/jecfin/v42y2018i3d10.1007_s12197-017-9403-0.html
