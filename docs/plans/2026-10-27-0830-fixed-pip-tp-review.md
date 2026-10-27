# Plan — 08:30-broker fixed-pip take-profit: measured, and why it cannot be "guaranteed"

**Date:** 2026-10-27
**Status:** Plan ready — no code or config changed yet. Live from trade 1 (demo account), no shadow phase.
**Scope:** one entry per day at 08:30 broker (05:30 UTC) on `XAUUSD-VIP`; demo account
**Related:** [`2026-10-27-session-transition-skip-and-exit-review.md`](2026-10-27-session-transition-skip-and-exit-review.md),
[`2026-10-25-session-transition-0630.md`](2026-10-25-session-transition-0630.md),
[`docs/operations/broker-facts.md`](../operations/broker-facts.md)

**Reproduce:** `backend/scripts/session_transition_study.py` for the anchor/exit tables;
the 08:30 pip tables come from the same M5/M15 store (probe scripts `st_0830_pips.py`,
`st_0830_v2.py`, `st_0830_v3.py`, `st_0830_v5.py`, kept in the temp workspace; lift to
`backend/scripts/` if this is re-run).

---

## 1. The number you asked for

Mean absolute move from the **08:30** price to the **09:15** price, broker clock, in pips
(1 pip = $0.01, VT definition), n = 39 complete weekdays (2026-08-31 → 2026-10-27):

| Statistic | Requested window | Full history (2025-04-23 → now, n=388) |
|---|---|---|
| mean \|move\| | **872 pips** ($8.72/oz) | 841 pips |
| median \|move\| | 789 | 555 |
| p10 / p90 | 115 / 1,664 | 98 / 1,849 |
| max | 2,565 | 9,640 |
| signed mean | +126 (56% up days) | +25 (52% up days) |
| 45-min high-low range, mean | 1,696 | 1,656 |
| max favourable up / down, mean | 934 / 762 | 793 / 863 |

Two sanity checks that the bar data is right: the range is **1.94x** the mean |move|, and a
driftless walk predicts exactly 2x — and the mean |move| is **0.80 sigma** (sigma = 1,105
pips), which is the textbook ratio. The numbers are trustworthy. **The use you want to make
of them is not.**

### 1.1 The average is not stable enough to hard-code anyway

Monthly mean |move|, same store: 238 pips (2025-07) → 2,228 pips (2026-03). A 9.4x spread.
Any fixed TP calibrated on "the average" is mis-calibrated within weeks, and the whole
strategy's P&L becomes a bet on volatility regime, not on direction.

---

## 2. What an "average pips" take-profit structurally costs

The target is kept by decision (§6.1). This section is the bill, measured, so the forward test
is scored against the right number.

**(a) Both sides get touched at that size, every day.** TP = 872 pips (the mean), no stop:

| | P(price reaches +872 within 45 min) | P(reaches -872) | P(either) |
|---|---|---|---|
| requested window | **0.46** | **0.36** | **0.79** |

A 46%/36% split on a 39-day sample is noise. The target being reachable tells you nothing
about which way. At TP = 300 pips it is exactly symmetric: **0.72 up / 0.72 down**. That is
the whole problem in one line.

**(b) Hitting the TP often is not profit.** TP = 300 pips, no stop, time exit 09:15,
entry 08:40 after the 10-minute body (n=383, cost 48 pips):

| TP (pips) | win rate | EV per trade |
|---|---|---|
| 150 | 81% | **−44 pips** |
| 200 | 77% | −67 |
| 250 | 72% | −66 |
| 300 | 69% | −64 |
| 400 | 62% | −68 |

An 81% win rate that still loses money. The misses are not small: worst single day **−13,130
pips** ($131/oz) — 50x the target. "Cash out at the average" has no bound on the other side.

**(c) Add a normal stop and it gets worse, not better.** TP 250 with the shipped 0.75 x ATR
stop (488 pips): win **35%**, EV **−219 pips** per trade. The barrier ratio 250:488 needs a
**(488)/(250+488) = 66%** hit rate to break even; the signal delivers 35%.

**(d) The maths, so it is not just this dataset.** TP = X, SL = X, driftless walk: P(win) is
exactly 1/2 for any X (optional stopping). Break-even needs `0.5 + cost/(2X)`; at X = 300 and
cost 48 that is **58%**. TP 250 / SL 488 needs 66%. Every version of the idea reduces to one
question: *is direction better than 50/50?*

### 2.1 The exact structure chosen on 2026-10-27: TP 872 + time exit, whichever first

Fixed target 872 pips, hard time exit 09:15, stop variants, direction = 10-min body (the
rule baseline the judge must beat), n=388, cost 48 pips:

| Stop | full-TP rate | any-profit rate | EV/trade | worst day | 2025 / 2026 |
|---|---|---|---|---|---|
| **300 fixed** | **17.0%** | 33% | **−39** | **−348** | −74 / −9 |
| 436 fixed | 19.6% | 39% | −53 | −484 | −89 / −23 |
| 600 fixed | 21.1% | 43% | −58 | −648 | −89 / −31 |
| 872 fixed (1:1) | 22.7% | 48% | −61 | −920 | −81 / −44 |
| 0.75 x ATR (mixed) | 22.4% | 44% | −47 | −4,746 | −57 / −38 |
| none | 23.5% | 50% | −71 | −13,167 | −72 / −70 |

Break-even, from §6.4: a trade must reach the **full 872** on `(300 + 48) / 1172 = 29.7%` of days.
The rule baseline manages **17.0%**. The judge's whole job is to close that gap — and the "33%
win rate" in the same row is the trap: it counts 09:15 partials, not targets.

Two things fall out of this table:

1. **The stop width barely matters; the target is what costs.** Every fixed-stop variant sits
   between −39 and −61 pips. The target is ~0.8 sigma, so a symmetric barrier is a coin flip and
   the cost is the whole loss.
2. **A fixed pip target with an ATR-scaled stop is a volatility bet.** When ATR is $2 the stop is
   150 pips; when ATR is $60 it is 4,500 pips against an 872-pip target, which is unreachable.
   That is the source of the −4,746 worst day. Fixed pips on both sides is the coherent version
   and cuts the tail 13x (−348 vs −4,746) for a small EV gain.

---

## 3. Is direction better than 50/50 at 08:30 broker? No.

Tested on 18 months (n = 382-388), entry strictly after the signal bar closes, repo cost model,
no look-ahead:

| Rule at 08:30 (prior bars only) | TP | win | EV/trade |
|---|---|---|---|
| previous M15 body | 200 | 76% | −158 pips |
| previous M15 body | 300 | 68% | −160 |
| previous M15 body | 500 | 57% | −197 |
| Asian-range break (00:00-08:30) | 300 | — | negative |
| gap vs previous day 09:15 | 300 | — | negative |

| Rule at 08:40 (10-min body) | TP | win | EV/trade |
|---|---|---|---|
| 10-min body | 150 | 81% | −44 pips |
| 10-min body | 300 | 69% | −64 |
| 10-min body, body > 50% of range | 300 | 67% | −104 |
| fade 10-min body | 250 | 51% | −454 |

And with symmetric barriers (TP = SL = 300, 10-min body, entry 08:40): win **48%**, EV
**−56 pips** = exactly minus the cost. With 0.75 x ATR stop and no TP, EV is +0.03R to +0.12R
depending on the exit hour — inside the ±0.19R to +0.40R noise band that a 26-anchor placebo
sweep already showed, so it is not evidence of an edge at this hour specifically.

**Direction-free version (no forecast needed).** OCO bracket: buy-stop and sell-stop 50-150
pips either side of the 08:30 open, whichever fills first, symmetric TP/SL, other side
cancelled, honest one-bar confirmation fill (n=388):

| trigger / TP=SL | win | EV/trade |
|---|---|---|
| 50 / 400 | 48% | −57 pips |
| 100 / 400 | 49% | −56 |
| 100 / 500 | 50% | −40 |
| 150 / 300 | 49% | −49 |

Identical at every combination, and the same or worse at placebo hours 02:30, 04:30, 10:30,
12:30, 14:30, 16:30, 18:30 (−47 to −105 pips). **08:30 is not a special hour; the bracket is
just paying the spread.** (An earlier pass showed +108 pips here — that was a same-bar
trigger→TP fill artifact. It did not survive a one-bar confirmation.)

### 3.1 Can *anything* known at 08:30 predict the direction? Measured: no.

Eleven candidate features a chartist or an LLM would read off the chart at 08:30 — position
inside the 00:00-08:30 range, distance to the overnight high/low, last M15 body, gap vs the
previous 21:00 close, previous US-session return, previous day's same-window return, vol
regime (ATR/price), last 1h and 4h return, day of week.

**Walk-forward** (expanding window, train on every month before the test month, 383 days):

| Test | Result |
|---|---|
| Directional accuracy, barrier days (n=234) | **50.0%** |
| Single best feature (overnight-range position) | 55.6% ± 7.3pp at n=178 |
| Logistic model, TP 300, no stop | −36 pips/trade (2025 +36, 2026 −99) |
| Logistic model, TP 300 / SL 300 | −145 pips/trade |
| Always long / always short, TP 300 | −70 / −95 pips/trade |

A single 2026 hold-out split first showed 67.9% on 84 barrier days. It was luck: the
month-by-month walk-forward is 50.0%, and the model's own confidence buckets are not monotonic.
**The direction is not in the price history.** That is the finding, not a modelling failure.

---

## 4. What 08:30 broker actually is (context, not a veto)

Broker is fixed UTC+3, so 08:30 broker = **05:30 UTC** all year = 06:30 UK summer / 05:30 UK
winter. London cash opens 07:00-08:00 UTC. So this is **90-150 minutes before the London open**,
not 30-90. Published intraday gold work puts the variance minimum exactly there (Frei 2013;
Vu 2026: widest hour 13:00-14:00 UTC, quietest 21:00-22:00). The "range you can tap" at 08:30
is the pre-open drift, not the London impulse.

Published support for the rules that would have to carry the direction call is weak: Asian-range
break picks the side ~50/50 and holds to the close ~55% (Forge, 1-min XAUUSD 2016-2026); a
pre-registered London-breakout test on 169 days landed at +1.5 standard errors and was killed
by its own rule. None of this is enough to overcome a 58% break-even.

---

## 4b. The SL-lock idea ("at +100 pips, move the stop to +100")

Measured, 08:30 broker, entry 08:40, direction = 10-min body, SL 0.75 x ATR, exit 09:15,
n=388. `lock X` = once the trade is X pips in profit, the stop moves to entry + X:

| TP | lock off | lock 50 | lock 100 | lock 150 | lock 200 |
|---|---|---|---|---|---|
| 300 | −45 | −50 | −46 | −47 | −48 |
| 600 | −44 | −51 | −46 | −47 | −48 |
| 872 | −47 | −51 | −46 | −47 | −48 |
| none | **+16** | −51 | −46 | −47 | −48 |

Win rate does exactly what you expect: 63% → **89%** (lock 50), 82% (lock 100), 76% (150),
72% (200). Worst single day improves from −4,746 to −3,203 pips. And **EV falls in every
single cell**, including the only one that was positive.

Why: the mean |move| is 872 pips and mean MFE is 934, so a 100-pip giveback gets touched on
most winners. The lock sells the tail and buys frequency — and in a fixed-TP structure the
tail *is* the profit. The same test on a different entry anchor gives the same answer (+87 → −29
at lock 100), so this is not an artifact of the 08:30 hour.

**Verdict:** the lock is a **risk tool, not an edge tool**. It is correct if you want a
smoother equity curve and can pay ~0.5-1.0 pip/trade in expectancy for it; it is wrong if the
goal is profit. Do not combine it with a 872-pip target — the target is almost never reached,
so you are running a 100-pip system with a 872-pip label.

---

## 5. Options

| # | Option | Pros | Cons | Verdict |
|---|---|---|---|---|
| **A** | Fixed-pip TP at 08:30, direction from a rule (prev M15 body / 10-min body) | simple, one trade/day, matches the observed range | measured −44 to −219 pips/trade across every TP and rule; needed 58-66% win, delivered 34-48% | **Reject** |
| **B** | Fixed-pip TP, no stop, hold until target hit | very high win rate (81%+); psychologically pleasant | unbounded tail: worst −13,130 pips = 50x target; one day erases a quarter; negative EV | **Reject** |
| **C** | Direction-free OCO bracket at 08:30 | no forecast needed; removes the "get direction right" problem entirely | −40 to −65 pips/trade at every setting; no better than placebo hours | **Reject** |
| **D** | LLM (Gemini/GPT/Opus/Kimi) as direction judge at 08:30 | can read news/regime context; cheap to try; not architecturally blocked | walk-forward on the same features a chartist would read = **50.0%**; cannot be backtested; needs **381 days** to distinguish 55% from 50% at 95% — 1.5 years at one trade/day, and 4,900 for 52%; an LLM's output is not reproducible, so the forward test cannot be re-run | **Rejected — not reproducible, so it can never be scored** |
| **E** | Jev as entry/direction judge | can be used as an entry judge — the code restricts it, the model does not; already integrated, bounded output, reproducible (pinned version + hashed prompt) | same 50.0% information problem: it reads the same chart, and nothing in this repo has found an edge there | **Chosen — live (demo), min size, §6** |
| **F** | SL-lock ("at +100 pips move stop to +100") | win rate 63% → 82-89%; worst day −4,746 → −3,203 pips | EV falls in every cell, including the only positive one (+16 → −46) | **Risk tool, not an edge — not used** |
| **G** | No direction call: bracket, always-long, or don't trade | no model needed | bracket −40 to −65 pips/trade; always-long −70; not trading earns nothing | **Rejected** |


---

## 6. The plan — live entry judge, demo account, one trade/day

**Decision (2026-10-27): no shadow phase. The entry judge goes live on the demo account from
the first trade.** The account holds no real capital, so "live" buys the one thing a shadow log
cannot: real fills, real spread, real slippage, and the real scheduler path (bar timing,
single-flight, calendar gate). It does **not** buy evidence — 30 demo trades prove nothing
statistically, so the rules below are about *stopping bad ideas cheaply*, not about earning
permission to start.

**6.1 Entry — 08:30 broker**

| Setting | Value | Why |
|---|---|---|
| `entryTimeBroker` | **`08:30`** | decided anchor; signal window = the two M5 bars 08:30-08:40, entry at the second bar's close |
| `exitTimeBroker` | **`09:15`** | the window the 872-pip average was measured over; validator requires exit > entry + 10 min |
| `takeProfitPips` | **`872`** | the measured mean move, kept by decision. Hit first → done for the day |
| `slPips` | **`300`** | fixed 300 pips ($3.00/oz). Measured best of the stop variants and 13x smaller tail than 0.75xATR (§2.1) |
| `takeProfitR` | blank | retired for this strategy; `takeProfitPips` takes precedence when both are set |
| `minBodyAtr` | **`0.0`** | the judge decides; a second filter would make the result unattributable. `NO_TRADE` *is* the filter |

**Exit rule: TP 872 pips or 09:15, whichever comes first.** One trade per day; after the TP fills
the runner does nothing until tomorrow. Within a single M5 bar that touches both levels, the
**stop wins** — the conservative assumption the study already uses, and the only one that cannot
flatter the result.

**This is a decision against the §2 evidence, deliberately.** With a rule-based direction the
same structure measures **−39 pips/trade** (§2.1); the entry judge has to overcome ~39 pips of
structural cost before it earns anything. Written down now so no later result is judged against
a friendlier bar.


**6.2 The judge (Jev, one bounded call, one trade/day)**

- Positioned as an **entry judge** — a separate use of the model from the existing exit path,
  not a change to it.
- Inputs, all available at 08:30: last 12 M5 bars and the 00:00-08:30 range, ATR(14, M15) and its
  20-day percentile, previous-day close and previous US-session return, DXY + US 10y direction
  over the same window, minutes to the next red-calendar event, day of week. Nothing after 08:40.
  Same feature set as the §3.1 baseline so the two are comparable.
- Output, strictly: `LONG | SHORT | NO_TRADE` + confidence 0-1 + one-line reason. No sizing, no
  stop, no target.
- Pinned model version, temperature 0, prompt text hashed into the `setup_decisions` row, so every
  trade is re-derivable. `NO_TRADE` is a first-class answer — expected often (41% of days never
  reach a 300-pip barrier at all).
- If Jev times out or returns unparseable output → `NO_TRADE`, never a default side. A silent
  fallback to "long" is how a judge quietly becomes a coin flip with extra steps.

**6.3 Exits — and the answer on mid-trade stops**

**No SL adjustment mid-trade.** The stop stays at its 300-pip level. The trade ends in exactly
three ways, whichever fires first: **TP at 872 pips**, **stop at 300 pips**, or the **09:15 time
exit**. Nothing moves the stop, ever, for this strategy.

Note the asymmetry that follows and is intended: a winner pays +872, a loser costs −300. That is
the structure you asked for, and it needs **29.7%** of trades to reach the full target just to
break even after cost (`(300 + 48) / 1172`). The rule baseline reaches it on **17.0%** of days, so
the judge has to nearly double the full-target rate before this structure pays — see §2.1 for the
whole surface. Partial profits at 09:15 do not count towards that number; they are what makes a
"33% win rate" coexist with −39 pips.

Measured, 08:30 entry, n=388 (§4b): every lock variant lowers EV, including the only positive
cell (+16 → −46 pips at lock 100), while raising the win rate to 82-89%. It is a risk tool, not
a profit mechanism. If drawdown matters more than expectancy later, it gets revisited
deliberately — not silently shipped as "profit protection".

Two live-config facts this depends on, checked today:

- `trailingStopEnabled = **False**` in the live risk config, so nothing moves the stop now.
- If it is ever set to `true`, `main.py` wires it into `LifecycleConfig.trailing_enabled` and
  `_trail_one` runs for **every** open position with **no method gate** — ST legs included. That
  is a landmine: flipping a global flag for the main strategy would silently start trailing ST
  trades at 2.0 x ATR with a 10-point break-even buffer. Any future trailing work must gate on
  `method == "session_transition"` first.

**6.4 Risk and stopping rules (fixed before trade 1)**

- Size: `riskPerTradePct` as configured on the demo account; minimum lots. One ST trade per day,
  no re-entry after a stop on the same day.
- **The metric is the full-target hit rate**, not the win rate. With TP 872 / SL 300 and 48 pips
  of cost, break-even is `p = (300 + 48) / (872 + 300) = 29.7%` — call it **30%**. Anything above
  that is real, anything below is a slow leak, and a 70% win rate made of 09:15 partials is still
  a leak.
- Review checkpoints, pre-registered:
  - **30 trades** — is the judge trading, and is the log complete (side, confidence, hash,
    outcome, which exit fired)? A judge that only ever says `NO_TRADE` or only `LONG` is broken,
    not cautious.
  - **60 trades** — kill if the full-target rate is **< 22%**. At 10-13 successes in 60 the interval
    is wide, so this is a spend-control rule, not a verdict: the point is to stop paying for a
    hypothesis that cannot reach 30%, not to prove anything.
  - **120 trades** — continue only at **≥ 30%**; below that, stop and keep the log.
  - **381 trades** — the real decision: the rate plus its confidence interval has to sit above
    30% net of the *measured* spread.
- Hard floor: cumulative **−5% of balance** at any point → stop the strategy and review, regardless
  of trade count.
- Nothing gets scaled up on a hot streak; the sample-size arithmetic does not care about streaks.

**6.5 What not to build**

- No SL-lock / trailing / break-even move on this strategy (§4b, §6.3).
- No second entry window, no extra symbol, no sizing changes until 381 trades.
- No re-entry after the TP or the stop has fired on the same day.


---

## 7. Manual intervention from MT5 (you are watching the trade yourself)

Verified against the running code, not assumed:

| Your action in MT5 | What the code does | Log |
|---|---|---|
| **Close the trade yourself** | Runner's 09:15 pass gets `closed=False`, logs "already closed by broker/manual", marks the ticket done so it never re-sends. The reconcile pass sees the ticket gone from the broker → `_resolve_missing` → matches the deal → `record_close(close_reason="broker-close")` with the real fill price, real P&L, MFE/MAE and R, and links it back to the decision row | `broker-close`: matched deal … — the trade counts, honestly |
| **Move SL/TP yourself** | `position.sl` is broker truth and becomes the working stop; `initialSl` stays frozen at open so `rMultiple` stays honest. Trailing is off (§6.3), so nothing reverts your edit | `modify` (yours) or none |
| **Close half the position** | **Not reconciled.** The ticket survives, so `_resolve_missing` never runs and the leg keeps the original `lots`. R, P&L attribution and open risk are then overstated for the remainder | nothing — silent |
| **Open your own gold trade** | Adopted as `externally-opened` and managed like any other; the ST runner filters `method == session_transition`, so it will **never** close your manual trade at 09:15 | `adopt` |
| **Close, then want back in the same day** | Blocked by design: `_handled_date` permits one decision per broker day. The runner will not re-enter until tomorrow | — |
| **Close during a broker hiccup** | Deal history unreadable → leg stays open and retries. If it never resolves, the close is recorded as `unknown-exit` with `pnl=0.0`, `rMultiple=0.0` | `unknown-exit` |

**Two things to fix before this goes live, both small:**

1. **Volume reconciliation.** On each reconcile, if `position.volume < leg.lots`, record a `note` and update the leg's lots (or split it), so R and open risk track the remainder. Without it, a single partial close silently corrupts the forward test — the one number this whole plan is being judged on.
2. **`unknown-exit` must not count as a loss.** Tag those rows and exclude them from the full-target rate, or a broker-history lag will quietly look like a losing trade. Target rate = `exit_price >= entry + 872` (any close reason), so a manual close just below the target counts as a miss, which is correct.

**Operating rule while you have your hands on it:** every manual close is a recorded data point, so close whatever you like — but do not manually enter a second trade and then count it in the stats. The forward test only measures what the judge decided.

---

## 8. Open items

- **Live spread at 08:30 broker** is unmeasured. Everything above uses the repo model
  (`spread 0.30` + `slippage 0.08/side` + commission = 48 pips round trip). Because the target is
  wide and the stop is tight, cost moves the bar directly: break-even is
  `p = (300 + cost) / 1172` — **29.7%** at 48 pips, **32.4%** at 80 pips. Pre-London fills on a
  market entry are the number to measure first.
- **Pip definition:** "1 pip = $0.01" is VT's quoting convention, not a market standard. All
  figures here are in that unit, so `872 pips = $8.72/oz`; at 0.01 lots (1 oz) that is $8.72 per
  trade — the numbers are small in dollars no matter how large they look in "pips".
- **2026-10-27 entry** remains correctly skipped; see the companion plan.
- **Calendar gate:** 08:30-09:15 broker may fall inside the red-news blackout on CPI/NFP/FOMC
  days. If it does, the judge never fires on exactly the days its direction call would be most
  interesting. Decide before code: block (current behaviour, and the evidence supports blocking)
  or trade at reduced size. Recommendation: block, and log the blocked day so the sample is
  explicit about what it excludes.
- **Slot conflict:** ST and the main strategy can both want a position at 08:30. `maxPositionsPerSymbol`
  decides; confirm the live value before wiring the entry judge, otherwise the judge's trade can
  be silently dropped by a risk gate and the log will look like `NO_TRADE`.

---

## 9. Implementation checklist (for when code changes are approved — not now)

Facts gathered while writing this plan, so the next session does not re-discover them:

| File | What it needs |
|---|---|
| `backend/app/db/models.py` (~124) | `SessionTransitionConfig`: add `entryJudgeMode` (`off`/`live`), `takeProfitPips: int \| None`, `slPips: int \| None`, + judge model id. `takeProfitPips` takes precedence over `takeProfitR` when set; defaults keep every existing config valid |
| `backend/app/session_transition/strategy.py` | `decide_signal` currently owns the direction; the judge must replace the direction, with `NO_TRADE` → `Skip("judge-no-trade")`. Stop/target distances become pip-based; stop wins a same-bar tie. Keep the deterministic path untouched for study parity |
| `backend/app/session_transition/runner.py` | build the judge input from bars that are closed at 08:30; enforce one call per day; treat timeout/unparseable as `NO_TRADE`; treat TP fill as terminal for the day |
| `backend/app/live/exit_judge.py` (~301) | reuse `apply_decision` parsing/bounds for the entry call — same strict JSON contract, same timeout discipline |
| `backend/app/live/lifecycle.py` (~696) | the exit-judge branch currently applies to **all** methods, ST included. With Jev on the entry, exclude ST from the *exit* judge so each leg has exactly one model call and the outcome is attributable |
| `backend/app/live/lifecycle.py` (~1463) | `_trail_one` has no method gate; `main.py:233` wires `trailingStopEnabled` globally. Gate on `method == "session_transition"` before anyone enables trailing |
| `backend/scripts/session_transition_study.py` | add `--entry 08:30 --exit 09:15` to the documented examples so §2/§3 reproduce in one command |
| `backend/app/live/lifecycle.py` (~1138 `/ ~1050) | manual-intervention gap §7: reconcile a shrinking `position.volume` against `leg.lots` and record it (partial close), otherwise R and open risk go stale |

Live config to change when code lands (one write to Mongo `config/_id="risk"`):
`sessionTransition = {entryTimeBroker: "08:30", exitTimeBroker: "09:15", minBodyAtr: 0.0,
takeProfitPips: 872, slPips: 300, takeProfitR: null, entryJudgeMode: "live"}` — and remember the
scheduler resolves cutoffs at wiring, so **restart the backend** after the change.
