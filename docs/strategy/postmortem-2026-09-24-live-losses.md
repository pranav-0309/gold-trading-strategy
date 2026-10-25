# Post-Mortem: 2026-09-24 Live Losses (4/4 Shorts) — Why It Happened, What's Broken, How to Fix It

> **Execution tracker:** all fixes from this document are planned and tracked in [`remediation-plan.md`](./remediation-plan.md) — the method matrix (multi-agent / forecaster-only / detector-only / fixed-fusion), the phased rollout (mechanical fixes → TimesFM calibration → method abstraction → exit geometry), and the frontend method-selector design. This file is frozen research; the plan is the living document.
> **Correction (2026-09-26):** §6's "web_fetch_exa failing 100% of attempts" claim came from the macro agent's own rationale prose and is wrong — stored tool-call data shows 5 of 32 calls (16%) with per-URL `MCP -32602` errors inside otherwise-valid batches. See remediation-plan.md P0-1. LLM self-reports about its own tools are unreliable; trust `tool_calls` data.

**Date of analysis:** 2026-09-25
**Sources:** MongoDB (`trades`, `agent_logs`, `llm_usage`, `predictions`, `backtest_runs`, `news_cache`, `config`, `loop_state`), full backend code read, market bar data from `ticks_ohlc`, and 4 parallel research subagents (GLM-5.3 Flash via Ollama Cloud) covering: strategy detector, agent pipeline, backtest corpus, and data-pipeline integrity.
**Confidence marking:** every claim below is either (a) verified from code+DB, or (b) explicitly marked **GUESS/UNSURE**. No hallucinated numbers — everything quantified was computed directly from the database.

---

## 1. Executive Summary

On Sep 24, 2026 (15:30–17:45 UTC), the live loop placed **4 M15 short trades**, all stopped out, **−$128.36 total** (−27.88, −31.08, −37.64, −31.76; 0.02 lots each).

The market context: gold fell from ~4320 to a **4244 low at 15:00 UTC, then V-reversed +50 points to 4295 by 01:30** the next day. The system shorted *into and after* the bottom — at 4250.35 (twice, 65 seconds apart), 4271.01, and 4258.94 — because **every layer of the system was structurally incapable of recognizing the reversal**:

1. **The deterministic detector is trend-following-only and forbids counter-trend entries** (`wrong-bias` in `app/strategy/detector.py:159-162`). No divergence, exhaustion, structure, or extension filter exists anywhere.
2. **The H4 bias was intraday-immutable that day**: it required an H4 *close* above EMA20 (4314.87); the rally high was ~4295. Short bias was mathematically locked in until the next day regardless of intraday action.
3. **The one agent that was right — the forecast (TimesFM interpretation said "up" in the first run, "flat/up" after) — was architecturally muted**: its prompt teaches it to discount itself ("wide bands = low conviction"), the uncertainty number is an uncalibrated LLM invention (0.85–0.9 is the model's steady-state answer, not a degradation flag), and the trader prompt contains **zero rules** for handling analyst disagreement. The trader LLM invented its own fusion policy each run ("carries little weight", "neither confirms nor contradicts" — two different policies in two runs of the same setup).
4. **There is no position/setup dedup and no per-symbol cap**: 3 pipeline runs fired on the *identical* setup (`M15@1790262900000`, trigger 4250.35) within 2 minutes; 2 filled. Nothing anywhere marks a setup as "already traded".
5. **The macro agent was the loudest wrong voice** — systematically bearish (confidence exactly 0.62 in every run) from ≤48h-old hawkish headlines, while its `web_fetch_exa` tool failed in 100% of attempts; and in one trade the macro output was rejected as malformed (rationale >500 chars — a bug fixed later that same day at 19:58) and the trader proceeded anyway at 0.55 confidence with "Macro unavailable."

Separately, the backtest corpus (64 runs, 3,727 trades analyzed) shows the strategy's edge is **short-only and modest**, longs bleed everywhere, **52% of losing trades travel ≥0.5R in favor before stopping out** (TP at 2R is the marginal constraint), and the risk gates are inert at the realized 0.01–0.02-lot sizing (median risk/trade ≈ **$21 = 0.021% of the $100k backtest equity** — the 1% riskPct is never the binding constraint; the 10% notional cap is).

And a pure observability bug: **the production wiring never passes the trade writer to `place_order`** (`main.py:737-743`), so all 4 trades were "adopted" as externally-opened with `session: "unknown"`, `setupId/agentRunId/riskInputs: null`, and zero MAE/MFE — the trade↔agent-run linkage you'd want for this exact investigation had to be reconstructed by matching entry/SL/TP values by hand.

---

## 2. The Four Trades — Timeline and Ground Truth

### 2.1 Trade records (from `trades` collection)

| Ticket | Opened (UTC) | Dir | Lots | Entry | SL | TP | Closed | Exit | PnL | Outcome |
|---|---|---|---|---|---|---|---|---|---|---|
| 744344319 | 15:30:50 | short | 0.02 | 4250.24 | 4264.18 | 4222.70 | 16:15:39 | 4264.18 (SL) | −27.88 | loss |
| 744349575 | 15:31:55 | short | 0.02 | 4248.64 | 4264.18 | 4222.70 | 16:15:39 | 4264.18 (SL) | −31.08 | loss |
| 744901742 | 17:16:19 | short | 0.02 | 4267.98 | 4286.80 | 4239.43 | 00:04:48 (+1d) | 4286.80 (SL) | −37.64 | loss |
| 745006083 | 17:45:51 | short | 0.02 | 4258.81 | 4274.69 | 4227.43 | 18:26:14 | 4274.69 (SL) | −31.76 | loss |

All four: `externallyOpened: true`, `session: "unknown"`, `setupId: null`, `agentRunId: null`, `riskInputs: null`, `mae/mfe: 0.0`. Total: **−$128.36**.

### 2.2 Market around the trades (from `ticks_ohlc`, M15 bars)

```
14:30  O 4266 → C 4256   (selloff into the low)
14:45  low 4252.4
15:00  (bar gap — data notes below*) low ~4244  ← THE BOTTOM
15:15  C 4250.31  ← trigger bar #1 (closed 15:30) — setup M15@1790262900000
15:30  C 4255.21  (bounce underway)
16:15  bar high 4288.4  ← both trade #1 and #2 stopped at 4264.18 here
17:00  C 4271.08  ← trigger bar #3 (closed 17:15) — entry 4271.01
17:15  C 4263.03
17:30  C 4258.94  ← trigger bar #4 (closed 17:45) — entry 4258.81
18:15  C 4274.61  (rally continues)
00:45  (+1d) high 4295.7  ← trade #3 stopped at 4286.80 on this leg
```
*The 15:00 M15 bar is missing from `ticks_ohlc` (one bar gap at the exact bottom — noted; not investigated further, flagged in §7).

Gold never made a new low after 15:00. Every entry was a short *after* the bottom had printed, at successively higher prices (4250 → 4251 → 4268 → 4259), i.e., the system kept fading a rally that had already invalidated the short thesis (no new low, three consecutive higher lows).

### 2.3 What each agent said in each trade run (from `agent_logs`)

| Run | Time (UTC) | Forecast (glm-5.3-flash) | Macro (deepseek-v4.1-flash) | Technical (glm-5.3-flash) | Trader (glm-5.3) | Risk |
|---|---|---|---|---|---|---|
| 70c32634 | 15:30:01 | **up** +0.112%, unc. 0.85 | bearish 0.62 | short 0.62 | **trade short**, conf 0.58 | approved, 0.02 lots |
| 9c98f677 | 15:30:59 | **up** +0.112%, unc. 0.85 | **malformed** (rationale >500ch) → "unavailable" | short 0.62 | **trade short**, conf 0.55 — "Macro unavailable. Net: marginal edge, low conviction short" | approved, 0.02 lots |
| 56961972 | 17:15:03 | **flat** −0.032%, unc. 0.90 | bearish 0.62 | short 0.60 | **trade short**, conf 0.58 | approved, 0.02 lots |
| 323fc1b6 | 17:45:03 | **flat** +0.026%, unc. 0.85 | bearish 0.62 | short 0.62 | **trade short**, conf 0.60 | approved, 0.02 lots |

Plus a **fifth run** on the same setup: 5ddd1b67 at 15:32:14 — identical inputs to the two 15:30 runs — where the trader *passed* (conf 0.3). Three pipeline runs on the same trigger within 2¼ minutes; two traded. That's sampling variance on an undefined decision policy, plus missing dedup (§4.3).

**The forecast agent was directionally right in all four runs and was dismissed every time.** Gold closed Sep 24 at ~4265 and ran to 4295 overnight. The macro agent's bearishness came from real headlines (Fed hike bets, DXY strength — genuinely published Sep 22–24), but those headlines lag the intraday reversal: the "gold breaks 50-day support" story *was* Sep 24's news; the market had already priced it by 15:00 UTC.

---

## 3. Root Causes — Verified, in Order of Impact

### RC-1. The detector cannot see reversals — trend-following by construction, counter-trend forbidden

Verified in `app/strategy/detector.py`:
- Bias (H4): EMA20 vs EMA50 on the last two *closed H4 bars*; price test uses the last closed **H4** close (`detector.py:84-88`) — intraday price action cannot flip it until an H4 bar closes above EMA20. With EMA20 = 4314.87, the rally high 4295.7 was ~19 points short of flipping. **Short bias was locked all day.** The `ema-separation` neutral valve (0.05 × H4-ATR ≈ ~1 USD) is inert on gold.
- Confirmation (M15): bearish rejection candle = upper wick ≥ 40% of range (`candles.py:24-32`) + RSI in [30, 55]. **This is exactly the candle shape a V-bottom bounce prints** — every pullback wick at a round number qualifies as a fresh short.
- `wrong-bias` (detector.py:159-162) **actively blocks** counter-bias signals. There is no path to a long until the H4 bias flips. No divergence, no exhaustion, no HH/HL structure, no extension ("distance from the low") check exists anywhere in `app/strategy/`.
- The level gate is nearly vacuous: round numbers every **$10** (`levels.py:58-61`, `round_step=10.0`) with a 0.25×ATR touch tolerance (±~$2). Almost any price is "at a level." All four entries sat at round numbers (4250.35→4250, 4271.01→4270, 4258.94→4260).

### RC-2. The trader prompt has no decision policy — the LLM invents one per run

Verified in `app/llm/prompts.py:45-51`. The **entire** trader system prompt:

> "You are the Trader/Synthesis agent in an XAU/USD day-trading pipeline. You receive the three analyst outputs plus trigger price and ATR. Propose a trade only when the evidence clears the bar; otherwise pass. ..."

- **No rule exists for forecast-vs-technical disagreement.** No uncertainty threshold. "The bar" is undefined. The observed weighting ("0.85 uncertainty … carries little weight") is the model's own invention, and it differed between runs of the *same setup* ("neither confirms nor contradicts" in 323fc1b6).
- The forecast agent's own prompt teaches self-discounting: "Wide bands mean low conviction: say so. A confident forecast alone never overrides a contrary H4 bias without an explicit justification" (prompts.py:21-22) — **but the forecast agent is never given the H4 bias**, so that instruction is dead code in practice. The forecast LLM itself wrote "no H4 bias provided to confirm" in its rationale.
- The `uncertainty` field is **not computed from anything** — grep confirms it appears only in the schema/parsing. 0.85–0.9 is the forecast LLM's steady-state self-report (a 1.0 appears only on the hard-degraded `dxy-gap-abort` path). It is an uncalibrated, unactionable number that the trader then used as its justification for dismissal.
- The band "width-sum ≈ 1042" statistic fed to the forecast agent (forecast_node.py:115-125) is the q0.1↔q0.9 gap **summed over all 12 horizon bars** — not a terminal spread. The terminal 80% band was ~161 points over 3 hours (wide, but ~6× smaller than the number the prompt weaponizes).
- **The trader never sees the detector's bias/direction**, the raw forecast point path, the quantile bands, or any candles. Its entire world is: 3 analyst JSON blobs + trigger price + ATR (trader.py:171-175, prompts.py:149-155). The technical agent likewise sees only a frozen indicator summary (technical.py:71-106).
- **Trader confidence is consumed by nothing.** It is stored and dropped — the sized proposal carries direction/entry/sl/tp/lots only (graph.py:233-239); grep for `confidence` in `app/risk/` returns zero hits. There is no minimum-confidence gate.

### RC-3. No dedup, no per-symbol/per-direction position gate → stacked shorts

Verified:
- `_precheck` (scheduler.py:1067-1105) gates only paused/stopped/halt/session/calendar/gate-probe. `_scan_once` receives `active_tickets` (scheduler.py:857) and **never looks at them**. No cooldown, no "already traded this setup" memory — the only cooldown in the codebase is the drawdown-gate's 24h cooling-off, which in live is never even populated (`main.py:222-261` doesn't thread `drawdown_cooldown_until`).
- The open-risk cap (3%) is per-ticket and never netted (engine.py:63-80) — at 0.02 lots × ~$14 SL × 100 contract ≈ $28 risk per trade against ~$2.8k live equity, **~3 stacked shorts fit under the cap**. There is no direction check anywhere in the risk chain.
- Within one process lifetime the same bar cannot re-fire through the loop scan (BarTracker anchor discipline, bars.py:122-126; superseded logic scheduler.py:750-776). **How the same setup fired 3× is not 100% settled** — the two candidate mechanisms from the code:
  1. **Process restart → BarTracker cold-start re-promotes every closed bar** (bars.py:96-103) → the 15:15 bar (still the newest closed at ~15:31) re-scanned → second run → second order. The backend runs under `--reload` (AGENTS.md), and `loop_state.cycle = 10780` with `skipCount = 19,881` indicates many restarts/skips over the deployment's life. **GUESS (most consistent with the 65-second gap) but unconfirmed without uvicorn logs.**
  2. The ambiguous-failure double-send window in `place_order` (orders.py:448-479): on a retryable IPC fault, the reconcile read `_new_fill_since` swallows broker errors and returns None, then the market send retries — if the first send actually filled but the reconcile also failed, the position doubles. Both orders would carry the same comment. **GUESS — needs the order comments/MT5 journal to confirm.**
- The API trigger path (`routes_agents.py:160-236`) also has zero dedup and resolves "latest accept wins" over up to 96 stored M15 closes — but that path never places orders (it only persists runs), so it cannot explain a duplicate fill, only duplicate *runs*.

> **Update (2026-09-27):** RC-3's mechanism-1 guess is now **confirmed**: `bars.py:96-103` cold-start re-promotes every closed bar, and `TimeframePollState`/`BarTracker` are in-memory only (`bars.py:49-56,129-135`), so a `--reload` restart re-scans the newest closed bar (15:15 on Sep 24). Mechanism-2 is **hardened, not eliminated**: `_new_fill_since` now warns instead of silently swallowing the reconcile read failure (`orders.py:268-275`), making an ambiguous-send double-send observable in the journal. The P0-4 persisted `lastTradedSetupId` dedup (`scheduler.py:1051-1064,1539-1542`; `repository.py:494-506`; `models.py:394-398`) survives restarts and **closes the restart-rescan duplicate path**. The double-send race is the sole unresolved candidate; settling it needs the MT5 journal order comments on tickets 744344319/744349575 and uvicorn logs around 15:31 (both would carry the same comment, so raw deal entries are required) — unavailable here. Mechanism-3 (API trigger) is excluded: it places no orders.

### RC-4. One analyst down ≠ abstention (and macro was down more often than you think)

Verified: by design (§8.4), one failed analyst flows through as an "unavailable" slot and the trader proceeds on the other two (macro.py:1-6, graph.py:9-12, trader.py:242-250). Only all-three-down short-circuits to `pass`.
- Run 9c98f677: macro rejected as malformed (`rationale` >500 chars — the pre-fix behavior; commit `2a16d36` at Sep 24 **19:58** changed reject→truncate, *after* these trades). The trader then wrote "Macro unavailable. Net: marginal edge, low conviction short" — **and still traded**. Nothing requires a higher bar when an analyst is missing.
- Macro error census across all runs in `agent_logs`: 9 malformed, 4 provider-error, 11 OK — and the same commit `2a16d36` fixed a second macro bug ("Macro tool loop exhausted… always hit the budget"), meaning **before Sep 24 19:58 the macro agent was effectively running on a partially-broken tool loop**. In every Sep-24 run its `web_fetch_exa` calls failed ("validation errors" — exact cause **GUESS**: invalid-args shape vs bad-payload; the per-call `tool_calls` args in agent_logs would settle it), so macro verdicts came from search snippets alone.
- The `news_degraded: "news-unavailable: currents-removed"` flag on every run is a **hardcoded stub** (`pipeline.py:316-324`) — Currents was removed and never replaced; the flag is permanent and audit-only (nothing branches on it). It does NOT mean Exa was broken: the macro agent's own Exa *search* worked (headline cache populated 11:30→07:15 across Sep 24–25).

### RC-5. Provenance flags and calendar didn't protect — and weren't supposed to

- `forecast_degraded`, `news_degraded`, `calendar_stale` are **audit-only** — grep confirms no code branches on them. A fully-degraded pipeline can still trade.
- The calendar pipeline was healthy: the feed (faireconomy, keyless) genuinely contained **0 USD-high-impact events** that week (verified in the cached payload: USD rows were Low/Medium only — claims, home sales, speeches). The parser filters strictly `country==USD and impact==high` (keywords.py:51-53). **A high-volatility reversal day with no scheduled USD-high release is precisely the case this seam cannot protect against** — and nothing records that condition distinctly. **GUESS/UNSURE:** the exact Sep-24-era payload was overwritten by later fetches (upsert), so "0 USD-high rows *during* the trades" is inferred from the current feed, not proven for that hour.
- The earlier `dxy-gap-abort` forecast failures (4 runs, Sep 23 07:39–07:42 UTC) were a *different, already-fixed* issue: pre-fix fill-budget of 8 vs routine DXY rollover halts (up to 13 missing bars); commit `2a16d36` raised the budget to 24 and every run since has `forecast_degraded: false`. USDX. data coverage itself is healthy (M15 from 2024-02-20 to now; only routine rollover gaps).

### RC-6. Trade→run linkage is broken by missing wiring (observability, not causative — but it blinded this post-mortem)

Verified: `_record_fill()` in orders.py:262-286 persists legs **with full linkage** (`setup_id`, `agent_run_id`, `session`) — but only if a `trades` writer is passed. **The production call site doesn't pass it**:

```python
# main.py:737-743
return await place_order(
    proposal, broker=broker, current_price=current_price,
    gates=gates,
    max_entry_slippage_points=settings.max_entry_slippage_points,
)   # ← no trades=, no audit=
```

So every fill is invisible to the store until the next lifecycle pass (~5s) "adopts" it as externally-opened — with `session` hardcoded to `"unknown"` (lifecycle.py:65,631), `openedAt` stamped with the *adoption* time instead of the broker's `PositionData.time_ms`, and MAE/MFE never computed (all live close sites pass the 0.0 defaults; only backtest computes them — runner.py:473-497). The linkage is recoverable post-hoc (all 4 adopted tickets match their pipeline proposals' entry/SL/TP to ~$0.01) but is not recorded. `rMultiple` is 0.0 on live legs for the same reason.

---

## 4. Backtest Corpus — What 64 Runs / 3,727 Trades Say

(Computed directly from `backtest_runs`; 50 unique configs after dedup; pooled stats from my own queries cross-checked against the backtest subagent's.)

### 4.1 The headline: the edge is short-only; longs bleed everywhere

Pooled across all runs (my computation):

| Direction | n | Win rate | Net PnL |
|---|---|---|---|
| long | 1,351 | **0.312** | **−$4,968** |
| short | 2,376 | **0.470** | **+$18,856** |

In 14 of 15 mixed-direction configs, the long book is negative (−134 to −975 USD). Every "profitable run" you saw (the 18–22-trade, WR 0.6–0.67, +$274…+$449 cluster) is **100% short, Aug 31→Sep 18 window** — a period when gold fell −1.9% (4,461.93 → 4,378.28) and the H4 bias stayed bearish, so zero long setups fired. **The narrow-window "money printing" is one bearish fortnight + no longs, not a parameter discovery** — the atrPeriod sweep 2→50 over that window all prints +$274…449, which is parameter insensitivity born of window selection. Wilson 95% CI on the flagship 0.667 WR (12/18) is [0.44, 0.84] — statistically indistinguishable from the 392-run's short WR 0.42.

### 4.2 Exit geometry: the 0.5R round-trip is the dominant failure mode

Across all 1,902 pooled losing trades:
- **Median losing MFE = 0.52R** — the median loser traveled *halfway to TP* before reversing.
- 51.6% of losers went ≥0.5R in favor; 23.3% went ≥1.0R in favor (would have won at 1:1 RR).
- Only 7.8% of losers never went anywhere (<0.1R) — **entries are not mistimed**; the exit shape is the problem.
- Wins are structural: median win R = +1.956 (full TP minus costs), payoff ratio ≈1.8–1.9 always. In the 392-run, 242 of 244 losses are exact stop-outs.

So: TP at 2.0R (3.0×ATR away) is the binding constraint. **The system routinely captures ~0.5R of favorable movement and gives 100% of it back.** This is the single highest-leverage fix candidate: a break-even move at ~0.5–1.0R, a partial TP, or a 1:1 RR variant would have converted ~23% of losers to winners (at the cost of capping winners at 1R — a genuine tradeoff to backtest, not a free lunch).

### 4.3 Position sizing: the risk knobs are inert — the notional cap rules

- `maxPositionPct = 10%` → max lots ≈ 0.0227 at gold ~$4,400 → **everything trades 0.01–0.02 lots**. The nominal `riskPct = 1%` budget (~$1,000/trade → ~0.9 lots) is never the binding constraint.
- Median actual risk per trade ≈ **$21 = 0.021% of the $100k backtest equity**. Consequently: maxDD across the whole corpus is **0.85%**, the 4% daily-loss and 5% drawdown gates **never trip** (worst realized day −$191; worst loss streak 13 ≈ −$314), and Kelly is decorative — `kellyFraction=0` doesn't stop trading, it floors to the 0.01 minimum after 20 trades (verified pattern in the data: exactly 20 trades at 0.02 lots then 372 at 0.01).
- Empirical confirmation the knobs are inert: riskPct 1/5/10 and kelly 0.10/0.25/0.50 over the same window produce **identical netPnl** (295.7 and 449.4 respectively).
- **This also means backtest P&L magnitudes are ~45× understated vs a real 1%-risk deployment** — good for safety in trials, but it also means the backtests never exercised the gates that live trading will eventually hit. At true 1% sizing, a 13-loss streak = −13%.

### 4.4 Sessions and hours

- Asian session: WR 0.33, −$2,074 pooled (the worst cell: asian-in-July-window WR 0.23, −$319). London +$9,250 (WR 0.49), New York +$6,711 (WR 0.41, but negative in the broad-window runs).
- Worst hours (UTC): **22:00 (WR 0.11, −$13.2/trade)**, 07:00 (WR 0.18), 02:00–04:00, 13:00, 18:00. Best: 08:00–12:00 (London), 20:00 (WR 0.65), 23:00.
- The Sep-24 live entries fell at 15:30 and 17:15–17:45 — hours that pooled positive (+$5.9/trade) but were mildly negative restricted to broad-window configs (hour 17: −$534, WR 0.31 in broad runs). **The live losses were not an unlucky hour; they were direction + regime.**
- Days: Mon −$522, Wed −$1,119 lose; Tue +$7,142, Thu +$4,002, Fri +$1,890 win.

### 4.5 Live-vs-backtest parity gaps (compounding the live losses)

1. **Direction source differs**: backtest trades the *detector's* direction (bt_strategy.py:374-376); live direction is whatever the *trader LLM* votes — nothing validates `proposal.direction == setup.bias` (and the trader never even sees the bias).
2. **Concurrency differs**: backtest holds exactly one simulated position at a time; live allows up to ~3 stacked same-direction positions under the 3% open-risk cap. Sep 24's 65-second double-entry is impossible in backtest by construction.
3. The pipeline's risk inputs carry **no open positions** (`RiskInputs.positions=()` default, risk_node.py:46; `_build_risk_inputs` never sets them) — sizing during the run ignores already-open risk; only the order-time revalidation catches it.
4. `drawdown_cooldown_until` and `kelly_pct` are threaded in backtest but never in live wiring (main.py:222-261).

These mean backtest results **overstate** live safety: the same detector + LLM will stack positions live that backtest never simulates.

---

## 5. Why It Didn't Predict Correctly — The Honest Answer

It's worth separating three things:

1. **The deterministic layer had no chance.** Short bias was locked by H4 EMAs; rejection-wick-at-round-number + RSI-band logic *rewards* shorting V-bottom bounces. Nothing in the detector encodes "the low is in" (no structure shift, no failed-low test, no extension filter). This is a strategy-design gap, not a bug.
2. **The ML layer actually got it right — and was silenced by design.** TimesFM's point path said up/flat with wide bands; the forecast agent translated it honestly and then dutifully self-discounted per its prompt; the trader had no fusion rule and invented a discounting policy on the spot. The 0.85 "uncertainty" was never calibrated against realized forecast error — it's a number the forecast model makes up, which the trader model then treats as meaningful. **We do not know whether TimesFM's bands are well-calibrated for this regime — nobody has scored them against realized bars. (Flagged as an open item, §7.)**
3. **The macro layer was confidently wrong from lagged data.** Real Sep-24 headlines ("gold breaks 50-day support", "Fed hike bets rise") describe what *already happened* by 15:00 UTC. The macro agent treats 48h-old headlines as current sentiment, and with `web_fetch` broken all day it never got article depth. Its constant 0.62 confidence across all runs is itself suspicious (an uncalibrated number repeated verbatim).

A fourth, smaller factor: **process variance**. The same setup produced "trade" twice and "pass" once within 2 minutes (temp 0.2). Without a defined decision policy, the same evidence yields different trades — which also means the strategy is not reproducible from its own logs.

---

## 6. Recommended Fixes (ranked by expected impact ÷ effort)

### Tier 1 — Decision-quality (do first)

| # | Fix | Rationale | Where |
|---|---|---|---|
| F1 | **Define the trader fusion policy in the prompt** (or in code): e.g., "if forecast direction contradicts the trade and expected_move_pct > X%, either pass or require technical+macro confidence ≥ Y"; or make the trader a *rule-bound* synthesizer with LLM-veto only | The trader currently invents a different policy per run; the correct forecast was dismissed 4/4 | prompts.py:45-51 |
| F2 | **Calibrate the forecast before trusting/dismissing it**: score TimesFM direction + band coverage over the stored history (`predictions` has 25 docs already; extend to a rolling eval) and replace the invented `uncertainty` with a computed band-width percentile | Turns "0.85 uncertainty" from a vibe into a statistic | forecast_node.py, new eval script |
| F3 | **Fix the width-sum statistic**: report the *terminal* band spread (or per-bar spread), not the 12-bar sum, and give the forecast agent the H4 bias so its "never override the H4 bias" rule is usable | 1042 vs actual 161 points — a 6× overstated number drives the self-discounting | forecast_node.py:115-125 |
| F4 | **Minimum-confidence gate + missing-analyst policy**: e.g., no trade below conf 0.6, and no trade when any analyst is unavailable (or require 3/3 present for a trade, 2/3 only for pass) | Run 9c98f677 traded "marginal edge, low conviction" with macro dead | trader prompt or risk node |

### Tier 2 — Strategy logic (backtest before deploying)

| # | Fix | Rationale | Where |
|---|---|---|---|
| F5 | **Exit redesign**: backtest break-even move at 0.5–1.0R, partial TPs, trailing, and RR 1.0/1.5/2.0 variants — the median loser gives back 0.52R of favorable excursion | Highest-leverage edge improvement per the MFE data | bt_strategy.py |
| F6 | **Reversal/exhaustion filter for the detector**: e.g., N-bar low made + K consecutive higher-lows blocks new shorts (or requires structure-break); distance-from-extreme check (don't short within X×ATR of the session low after a failed-low) | The exact failure mode of Sep 24 | detector.py |
| F7 | **Long-book honesty**: either gate longs (asian hours especially) or acknowledge the edge is short-biased in this regime; consider asymmetric RSI bands per session | Longs: WR 0.31, −$4,968 pooled | params.py, session filter |
| F8 | **Level gate is near-vacuous**: increase `round_step` (e.g., 25/50) or require the level to be a *tested* swing (rejection at a level that held ≥2 times), not just any round number | Any price is "at a level" today | levels.py, params.py |

### Tier 3 — Live-loop safety & observability (quick, mechanical)

| # | Fix | Rationale | Where |
|---|---|---|---|
| F9 | **Per-setup dedup + per-symbol/per-direction position cap** (e.g., max 1 open position per symbol; refuse a new entry while any same-direction position is open, or require the prior trade's outcome first) | 3 runs / 2 fills on one setup in 2 minutes; stacked shorts into a rally | scheduler `_precheck`, risk engine |
| F10 | **Wire the trade writer**: pass `trades=` (+ `audit=`) at the main.py call site so fills are recorded with setupId/agentRunId/session at placement — and stop self-adopting | RC-6; this report needed manual proposal-matching | main.py:737-743 |
| F11 | **Session + timestamps on adopt**: use `session_for_timestamp(position.time_ms)` and `opened_at_ms=position.time_ms` in `_adopt_new_fills` | `session: unknown` + wrong openedAt on all 4 | lifecycle.py:607-636 |
| F12 | **Compute live MAE/MFE** (bar-window high/low vs entry, same as backtest runner.py:473-497) and rMultiple on close | All live legs have 0.0/0.0 | lifecycle close sites |
| F13 | **Investigate the restart/dedup question**: pull uvicorn/MT5 journal logs for Sep 24 ~15:31 and check the order comments on tickets 744349575 (same setup as 744344319?) — then add a persisted last-traded-setup marker (loop_state) if restart-rescan is confirmed | RC-3's mechanism is the one unresolved GUESS | ops + loop_state |

### Also noted (smaller, worth knowing)

- The cost estimate table is ~10× too high for the current models (estimate $0.078 vs gateway-actual $0.0068 per run) — fine, but the UI cost audit is misleading.
- `PROMPT_VERSION = "phase4-v1"` never bumped despite the prompt text changing (7b3717a added tool prompts; 2a16d36 changed parsing) — bump it so transcripts stay interpretable.
- `loop_state.parityMismatchCount = 59` with `parity_check_enabled` defaulting to False — the parity check is off, so these 59 came from somewhere worth understanding (possibly older runs with the check on). **UNSURE.**
- The 15:00 UTC M15 bar (the bottom itself) is missing from `ticks_ohlc` — worth a data-quality check on the ingestion pipeline for that hour.
- Macro's `web_fetch_exa` failing 100% of attempts with "validation errors" all day — dump `agent_logs.steps[macro].output.tool_calls[].args` to identify the exact arg-shape mismatch; it means macro has been running on snippets-only depth.

---

## 7. Open Questions (explicitly not answered)

1. **What fired runs #2 and #3 on the same setup at 15:30:59 and 15:32:14?** The agent logs don't record the caller. Candidates: loop restart-rescan (bar still newest-closed), or the API trigger route (which persists runs but doesn't place orders). The 15:30:59 run *traded*, so the duplicate fill mechanism (restart-rescan vs double-send race) still needs uvicorn/MT5-journal evidence. **GUESS: restart-rescan.**
2. **Are TimesFM's quantile bands calibrated for this gold regime?** Nobody has scored predicted-vs-realized coverage. If the 80% terminal band of ±80 points is genuinely where 80% of outcomes land, "wide bands" is just the vol regime; the forecast agent's self-discounting would be mis-calibrated *in the other direction*. Requires a calibration backtest over stored `predictions` + `ticks_ohlc`.
3. **Was the Sep-24 calendar truly 0-USD-high *at trade time*?** The cache payload from that exact window was overwritten by later fetches. Inferred from the current feed.
4. **Why is 15:00's M15 bar missing?** One-bar gap at the exact V-bottom. Not investigated; recommend a data-quality pass.
5. **Would the trader LLM's policy change with a reworded forecast rationale?** We observed 5 transcripts where it consistently discounts wide-band forecasts; whether that's stable across prompt variants is untested (flagged by the pipeline subagent, and I agree).

---

## 8. Appendix: Evidence Index

- 4 trade docs + 24 agent_logs runs + 120 llm_usage docs + 25 predictions — MongoDB `gold_trading`.
- Full LLM step transcripts for the 4 trade runs dumped to `C:\Users\ACER\AppData\Local\Temp\opencode\trade_runs_full.json` (all 5 steps × 4 runs, including tool-call previews).
- Backtest summary JSON at `C:\Users\ACER\AppData\Local\Temp\opencode\backtest_summary.json`.
- Key files: `app/strategy/detector.py`, `app/strategy/levels.py`, `app/strategy/params.py`, `app/llm/prompts.py`, `app/agents/trader.py`, `app/agents/forecast_node.py`, `app/live/scheduler.py`, `app/live/orders.py`, `app/live/lifecycle.py`, `app/main.py`, `app/services/pipeline.py`, `app/risk/engine.py`, `app/backtest/runner.py`, `app/backtest/bt_strategy.py`.

*Subagent contributions: detector/entry-logic trace; agent-pipeline/trader forensics (including the git-timeline finding that the malformed-rationale rejection was fixed at 19:58 the same day); backtest corpus statistics (MFE/MAE, sizing, Kelly, sessions); data-pipeline integrity (adopt path, news/calendar/DXY, MAE/MFE). All four ran on GLM-5.3 Flash (Ollama Cloud) with read-only DB access; their findings were cross-verified against my own direct queries and code reads. Discrepancies: none material; the one disagreement (duplicate-fill mechanism) is flagged as unresolved in §7.1.*