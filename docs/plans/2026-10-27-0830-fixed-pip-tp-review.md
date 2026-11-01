# Plan — Session transition: 08:30 broker entry, live Jev direction judge, fixed-pip target

**Date:** 2026-10-27
**Status:** §9.1–§9.5 done 2026-10-27. Code shipped and the live demo config applied through the
audited `ConfigService` (08:30 / 09:15 / TP 872 / SL 300 / judge live, `minBodyAtr 0.0`). Live from
trade 1 (demo account), no shadow phase.
**Scope:** one `session_transition` entry per day at 08:30 broker (05:30 UTC) on `XAUUSD-VIP`; demo account.
**Related:** [`2026-10-25-session-transition-0630.md`](2026-10-25-session-transition-0630.md),
[`docs/agent/strategy.md`](../agent/strategy.md),
[`docs/operations/broker-facts.md`](../operations/broker-facts.md)

> This is the **only** operative plan for `session_transition`. It absorbs the 2026-10-27 skip/exit
> review, whose detailed case narrative now lives in git history (`41214e9`); its dead parts — the
> 05:30 anchor, the 07:45 exit, the shadow phase — are recorded in §13 so nobody re-applies them.

---

## 1. Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-10-25 | Strategy shipped: 06:30 broker, 10-min momentum, 0.4 ATR body filter | Phase 0 evidence, §11 |
| 2026-10-26 | Anchor edited to 05:30 broker + 06:45 exit + 2R TP | **Wrong premise:** believed the broker clock followed UK DST. It does not (§2) |
| 2026-10-27 | Skip on 2026-10-27 confirmed **correct**, not a bug | Body 0.383 ATR vs 0.400 threshold; the trade would have been −1R (§3) |
| 2026-10-27 | Anchor settled at **08:30 broker**; entry 08:40 | Owner decision. Note §4.7: the same hour measures +0.004R on the old signal |
| 2026-10-27 | **Live** Jev entry judge from trade 1, no shadow phase | Demo account, no capital at risk; shadow cannot produce fills or the real scheduler path (§6.2) |
| 2026-10-27 | **Keep** the fixed pip target: TP 872 / time 09:15, whichever first | Owner decision, against §4.2–§4.3 evidence, accepted with the cost written down |
| 2026-10-27 | **No** SL adjustment mid-trade | Every lock variant lowers EV (§4.6) |
| 2026-10-27 | Stop is a fixed **300 pips**, not 0.75 x ATR | A fixed target with a volatility-scaled stop is a volatility bet: worst day −4,746 vs −348 (§4.3) |

---

## 2. Broker clock — US-DST dependent, and why that matters

> **Correction (2026-11-01):** the broker announced server time moving GMT+3 → GMT+2 when US
> DST ends, so the offset is **not** fixed year-round. `MT5_SERVER_UTC_OFFSET_HOURS` is 3 in US
> summer and 2 in US winter, and 08:30 broker is 05:30 UTC in summer / 06:30 UTC in winter. The
> "no 1-hour discontinuity" evidence below was circular — the market's own schedule is
> server-local, so bars always look continuous under a constant shift. Everything else in this
> plan stands; re-check the UTC equivalence before changing the anchor.

- The server clock is **UTC+3 through US summer**, verified live on 2026-10-27 (04:55:51 UTC → tick time
  07:55:50) and corroborated by 18 months of stored bars with **no 1-hour discontinuity** at
  either the EU or US DST boundary. Stored bars are shifted onto the server clock in
  `app/broker/mt5_worker.py`; the runner converts with `MT5_SERVER_UTC_OFFSET_HOURS=3`.
- Therefore **08:30 broker = 05:30 UTC all year** = 06:30 UK summer / 05:30 UK winter = 09:30 UAE.
  The UK changing clocks does not move this, and neither does the US.
- The 2026-10-26 edit moved the anchor to 05:30 broker (= 02:30 UTC) because someone read the
  original "06:30" as British local time. It is not: it is broker time. That edit is the reason
  the 2026-10-27 signal window looked "early".
- Only `WEEKEND_FLAT` / `FRIDAY_CUTOFF` live in `GMT`; never re-declare broker times as UK times.
- §9.2 adds a boot check so a silent broker offset change cannot shift every window by an hour.

---

## 3. The 2026-10-27 skip (case record)

| Item | Value |
|---|---|
| Config that day | `entryTimeBroker=05:30`, `exitTimeBroker=06:45`, `minBodyAtr=0.4`, `slAtrMultiple=0.75`, `takeProfitR=2.0` |
| Signal window | 05:30–05:40 broker = 02:30–02:40 UTC |
| `body = close(2nd) − open(1st)` | **−2.4899** |
| ATR(14, M15) at cutoff | **6.5047** → threshold **2.6018** |
| Filter | `abs(body) < 0.4 x ATR` → **0.383 < 0.400 ATR** → `Skip("flat-open")` |
| Direction it would have taken | short, entry ~4012.8, stop ~4017.7 |
| What price did | 06:35 broker high **4019.08** → stop out, **−1R** |
| 06:45 close (counterfactual) | 4015.52 → −0.55R had the stop not fired first |

The skip was a **saved loss**, not a missed profit. The "obvious" 06:00 low was only visible
afterwards; no rule in the system predicted exiting there, and inventing one after the fact is
how a losing week gets mistaken for a winning strategy.

Live evidence: `setup_decisions` holds exactly **2** ST rows (2026-10-26, 2026-10-27), both
`st-skip flat-open`; `trades` holds **0** ST trades. Everything below is forward testing, not a
track record.

---

## 4. What the data says

In-sample 2025-04-23 → 2026-10-27, `XAUUSD-VIP` M5/M15 from the local store, repo cost model
(`app/backtest/costs.py` defaults: spread $0.275 + slippage $0.10/side + no measured commission =
**$0.475 ≈ 48 pips** round trip; 1 pip = $0.01). Earlier drafts of this line wrote "spread 0.30 +
0.08/side + commission", which summed to 0.46 — the figures below use the code, not that prose.

### 4.1 The 872-pip average move (the number this plan is built on)

08:30 → 09:15 broker, 39 complete weekdays (2026-08-31 → 2026-10-27):

| Statistic | Requested window | Full history (n=388) |
|---|---|---|
| mean \|move\| | **872 pips** ($8.72/oz) | 841 |
| median \|move\| | 789 | 555 |
| p10 / p90 | 115 / 1,664 | 98 / 1,849 |
| max | 2,565 | 9,640 |
| signed mean | +126 (22/39 up = 56%) | +25 (52%) |
| 45-min high-low range, mean | 1,696 | 1,656 |
| mean favourable excursion up / down | 934 / 762 | 793 / 863 |

Two checks that the bars are right: range / mean-|move| = **1.94** where a driftless walk predicts
exactly 2.0, and mean-|move| = **0.80 sigma** (sigma = 1,105). The statistics are sound.

**Stability caveat:** monthly mean |move| runs 238 pips (2025-07) → 2,228 (2026-03), a 9.4x spread.
A hard-coded 872 is calibrated to the current regime and will drift.

### 4.2 What a fixed barrier structurally costs

Both sides are reachable at that size, so reaching it says nothing about direction:

| Target | P(price reaches +T in 45 min) | P(reaches −T) | P(either) |
|---|---|---|---|
| 872 (the mean) | 0.46 | 0.36 | 0.79 |
| 300 | 0.72 | 0.72 | 1.00 |

Driftless-walk arithmetic: with TP = SL = X, P(win) = 1/2 exactly, for any X, and break-even is
`0.5 + cost/(2X)`. With TP 300 and cost 48 that is **58%**. TP 250 / SL 488 needs 66%. The whole
question is whether direction beats 50/50.

### 4.3 The structure this plan actually uses: TP 872 + 300 stop + 09:15

Fixed target 872, hard time exit 09:15 whichever comes first, direction = the deterministic
10-minute body (the baseline the judge must beat), n=388:

| Stop | full-TP rate | any-profit rate | EV/trade | worst day | 2025 / 2026 |
|---|---|---|---|---|---|
| **300 fixed** | **17.0%** | 33% | **−39 pips** | **−348** | −74 / −9 |
| 436 fixed | 19.6% | 39% | −53 | −484 | −89 / −23 |
| 600 fixed | 21.1% | 43% | −58 | −648 | −89 / −31 |
| 872 fixed (1:1) | 22.7% | 48% | −61 | −920 | −81 / −44 |
| 0.75 x ATR (mixed) | 22.4% | 44% | −47 | **−4,746** | −57 / −38 |
| none | 23.5% | 50% | −71 | −13,167 | −72 / −70 |

Three readings:

1. **Break-even is 29.7%** of trades reaching the full 872 — `(300 + 48) / 1172`. The rule baseline
   manages **17.0%**. The judge's job is to close that gap.
2. **The stop width barely moves EV; the target does.** Everything sits between −39 and −61 pips.
3. **A fixed target with an ATR-scaled stop is a volatility bet.** At ATR $60 the stop is 4,500
   pips against an 872 target that is unreachable — that is the −4,746 day. Fixed pips on both
   sides cuts the tail 13x for a small EV gain.

Same structure but no stop at all, for completeness: TP 150/200/250/300/400 gives win rates
81/77/72/69/62% at EV −44/−67/−66/−64/−68 pips. **A high win rate is not profit**; the misses pay
the whole adverse move, worst single day −13,130 pips.

### 4.4 Direction at 08:30 is not predictable from the price history

Eleven features a chartist or an LLM would read at 08:30: position in the 00:00–08:30 range,
distance to the overnight high/low, last M15 body, gap vs the previous 21:00 close, previous US
session return, previous day's same-window return, vol regime (ATR/price), last 1h and 4h returns,
day of week.

**Walk-forward** (expanding window, train on all months before the test month, 383 days):

| Test | Result |
|---|---|
| Directional accuracy, barrier days (n=234) | **50.0%** |
| Best single feature (overnight-range position) | 55.6% ± 7.3pp at n=178 |
| Model, TP 300, no stop | −36 pips/trade (2025 +36, 2026 −99) |
| Model, TP 300 / SL 300 | −145 pips/trade |
| Always long / always short, TP 300 | −70 / −95 pips/trade |

A single 2026 hold-out first showed 67.9% on 84 days; the month-by-month walk-forward killed it,
and the model's own confidence buckets are not monotonic. **This is the finding, not a modelling
failure** — and it is why the judge must be logged and scored rather than admired.

### 4.5 Direction-free alternatives are also negative

OCO bracket, buy-stop and sell-stop either side of the 08:30 open, honest one-bar confirmation
fill, n=388: trigger/TP=SL of 50/400 → 48% win, −57 pips; 100/400 → 49%, −56; 100/500 → 50%, −40;
150/300 → 49%, −49. Placebo hours 02:30, 04:30, 10:30, 12:30, 14:30, 16:30, 18:30 are the same or
worse (−47 to −105). An earlier +108 reading was a same-bar trigger→TP fill artifact.

### 4.6 The SL-lock idea: measured, and it lowers EV

08:30 entry, 10-min body, SL 0.75 x ATR, exit 09:15, n=388. `lock X` = once +X pips in profit,
stop moves to entry + X:

| TP | lock off | lock 50 | lock 100 | lock 150 | lock 200 |
|---|---|---|---|---|---|
| 300 | −45 | −50 | −46 | −47 | −48 |
| 600 | −44 | −51 | −46 | −47 | −48 |
| 872 | −47 | −51 | −46 | −47 | −48 |
| none | **+16** | −51 | −46 | −47 | −48 |

Win rate does exactly what it promises: 63% → **89%** (lock 50), 82% (100), 76% (150), 72% (200);
worst day improves −4,746 → −3,203. **EV falls in every cell.** Mean MFE is 934 pips, so a 100-pip
giveback is touched on most winners: the lock sells the tail and buys frequency, and in a fixed
target the tail *is* the profit. Same answer on a different anchor (+87 → −29 at lock 100).

**Verdict: a risk tool, not an edge tool.** If drawdown matters more than expectancy later, revisit
deliberately — never ship it as "profit protection".

### 4.7 Carried over from the retired 05:30 system (still binding on how we judge this one)

| Finding | Number | Why it still matters |
|---|---|---|
| Exit length is the big lever | 06:45 exit +0.079R → 07:45 +0.310R (PF 1.52, t 2.21, n=168) | Capping winners early is the failure mode; it informed the 09:15 choice |
| A 2R take-profit costs edge | 2.0R +0.144R vs none +0.310R; 3.0R +0.347R | Supports "no early cash-out" logic, and flags that our fixed target is a compromise |
| The edge lives in the tail | 42% win, 32% ≥1R, 10% ≥3R, top 10 winners = 29% of gross | Any judge that cuts winners at +0.5R destroys it |
| Body filter peak at 0.4 | 0.0 +0.076, 0.2 +0.163, 0.3 +0.260, **0.4 +0.310**, 0.5 +0.255, 0.6 +0.135 | We now set 0.0 because the judge decides (§6.1) — that is a deliberate, unmeasured trade-off |
| Previous-M15 rule alone has no edge | −0.002R, n=381; as an AND-filter +0.548R but n=88, in-sample | Do not re-propose it as the direction engine |
| **The anchor itself is noise** | 16-anchor sweep at fixed 125-min hold: −0.187 to +0.400, only 2 clear t>2. **05:30 UTC (= 08:30 broker) = +0.004R, t 0.03** | The chosen hour is an owner decision, not a measured edge. Recorded so the next result is not oversold |
| Realistic shape | ~42% win, worst losing streak 6, ~2.2 trades/week | A five-day quiet stretch is normal, not a bug |

---

## 5. Options considered

| # | Option | Pros | Cons | Verdict |
|---|---|---|---|---|
| **A** | Fixed-pip TP, direction from a rule (prev M15 / 10-min body) | simple, one trade/day, matches the observed range | −44 to −219 pips/trade across every TP and rule; needs 58–66% win, delivers 34–48% | **Reject** |
| **B** | Fixed TP, no stop, hold to target | 81%+ win rate | unbounded tail (−13,130 pips = 50x target), negative EV | **Reject** |
| **C** | Direction-free OCO bracket | removes the direction problem | −40 to −65 pips at every setting; no better than placebo hours | **Reject** |
| **D** | Chat LLM (Gemini/GPT/Opus/Kimi) as direction judge | can read news/regime; cheap | unreproducible, so it can never be scored; needs 381 trades to separate 55% from 50% | **Reject** |
| **E** | **Jev as live entry judge**, pip target + time exit | reproducible (pinned version, temp 0, hashed prompt); already integrated; bounded output | no measured edge yet; the structure starts 39 pips/trade behind | **Chosen — §6** |
| **F** | SL-lock / break-even move | win rate 63→89%, smaller worst day | EV down in every cell, including the only positive one | **Risk tool only — not used** |
| **G** | Nothing: log 08:30 and don't trade | zero risk | no income, no fills, no scheduler evidence | **Rejected** (owner wants live) |

Why the judge is Jev and not a chat model: reproducibility. A chat model's answer changes between
runs even at temperature 0 across versions, so a forward test cannot be re-derived. Jev runs
pinned, with a strict JSON contract, a timeout and a deterministic fallback. That is the only
reason it is allowed in the order path.

---

## 6. The plan

### 6.1 Configuration

| Setting | Value | Why |
|---|---|---|
| `entryTimeBroker` | **`08:30`** | decided anchor; signal window = the two M5 bars 08:30–08:40, entry at the second bar's close |
| `exitTimeBroker` | **`09:15`** | the window the 872-pip average was measured over; validator requires exit > entry + 10 min |
| `takeProfitPips` | **`872`** | the measured mean move, kept by decision. Hit first → done for the day |
| `slPips` | **`300`** | fixed 300 pips ($3.00/oz). Best measured stop variant, 13x smaller tail than 0.75xATR (§4.3) |
| `takeProfitR` | blank | retired for this strategy; `takeProfitPips` takes precedence when both are set |
| `minBodyAtr` | **`0.0`** | the judge decides; a second filter would make the result unattributable. `NO_TRADE` *is* the filter |
| `notifySkips` | `true` | skips and `NO_TRADE` days should be visible, not silent |

**Exit rule: TP 872 pips or 09:15, whichever comes first.** One trade per day; after the TP fills
the runner does nothing until tomorrow. Inside a single M5 bar that touches both levels the
**stop wins** — conservative, and the same assumption the study uses (a live broker may fill the
resting TP first, which biases the study slightly against us: 1 trade in 388).

The global 16-bar (4 h) time stop does **not** clip this trade: entry 08:40 + 4 h = 12:40 broker,
well past the 09:15 exit.

**This is a decision against the §4 evidence, deliberately.** The same structure measures −39
pips/trade with a rule-based direction, and needs a 29.7% full-target rate against a 17.0%
baseline. Written here so no later result is judged against a friendlier bar.

### 6.2 The judge (Jev, one bounded call, one trade/day)

- Positioned as an **entry judge** — a separate use of the model from the existing exit path, not
  a change to it.
- Inputs, all available at 08:30: the last 12 closed M5 bars and the 00:00–08:30 range, ATR(14, M15)
  and net change, last 1 h / 4 h returns, minutes to the time exit, day of week. Nothing after
  08:40. Same feature set as §4.4 so the judge and the baseline stay comparable.
  **As built (2026-10-27):** `build_entry_state` sends the bar-derived subset only. Deliberately
  not wired: DXY / US-10y direction (needs a second feed inside the runner), minutes to the next
  red-calendar event (the calendar gate has already blocked those days before the judge is
  consulted — see §10), and the 20-day ATR percentile (needs a 20-day bar read at entry). ATR
  itself is still an input, so the volatility context is not absent, just coarser.
- Output, strictly: `LONG | SHORT | NO_TRADE` + confidence 0–1 + one-line reason. No sizing, no
  stop, no target. The answer replaces **both** the side and the `minBodyAtr` filter.
- Pinned model version, `ENTRY_PROMPT_HASH` over the question text *and* the model id, written to
  the `setup_decisions` row as `entryJudgePromptHash` (with mode, direction, confidence, reason
  and the model actually reported by the gateway), so every trade is re-derivable. `NO_TRADE` is a
  first-class answer — expected often (41% of days never reach even a 300-pip barrier).
- Timeout or unparseable output → `NO_TRADE`, **never** a default side. A silent fallback to "long"
  is how a judge quietly becomes a coin flip with extra steps. A missing gateway key, an exception
  and an unexpected action string all skip the day as `judge-unavailable`.

### 6.3 Exits — and the answer on mid-trade stops

**No SL adjustment mid-trade, ever, for this strategy.** The stop stays at its 300-pip level. The
trade ends in exactly three ways, whichever fires first: **TP at 872**, **stop at 300**, or the
**09:15 time exit**.

A winner pays +872, a loser costs −300. That needs **29.7%** full-target rate to break even after
cost; the rule baseline reaches **17.0%** (§4.3). Partial profits at 09:15 do not count toward that
— they are what lets a "33% win rate" coexist with −39 pips.

Two live-config facts, checked 2026-10-27:

- `trailingStopEnabled = **False**`, so nothing moves the stop today.
- If it is ever set to `true`, `main.py:233` wires it into `LifecycleConfig.trailing_enabled` and
  `_trail_one` runs for **every** open position with **no method gate** — ST legs included, at
  2.0 x ATR with a 10-point break-even buffer. Any future trailing work must gate on
  `method == "session_transition"` first.

### 6.4 Sizing and stopping rules (fixed before trade 1)

- Sizing is shared with the core strategy: `riskPerTradePct = 0.5` against a 300-pip ($3.00/oz)
  stop. At a $10,000 demo balance that is ≈0.166 lots. **Check before trade 1:** on a small
  balance the 0.01 minimum lot binds and effective risk exceeds 0.5% — note it, don't discover it.
- One ST trade per day, no re-entry after a stop, a TP, or a manual close.
- **The metric is the full-target rate**, not the win rate: `exit_price >= entry + 872` (any close
  reason). Break-even 29.7%; at 80 pips of real cost it is 32.4%.
- Review checkpoints, pre-registered:
  - **30 trades** — is the judge trading, and is the log complete (side, confidence, hash, outcome,
    which exit fired)? A judge that only ever says `NO_TRADE`, or only `LONG`, is broken, not
    cautious.
  - **60 trades** — kill if the full-target rate is **< 22%**. With 10–13 successes in 60 the
    interval is wide, so this is spend control, not a verdict: stop paying for a hypothesis that
    cannot reach 29.7%.
  - **120 trades** — continue only at **≥ 30%**; below that, stop and keep the log.
  - **381 trades** — the real decision: the rate plus its confidence interval has to sit above
    break-even, net of the *measured* spread.
- Hard floor: cumulative **−5% of balance** at any point → stop and review, regardless of count.
- Nothing scales up on a hot streak; the sample arithmetic does not care about streaks.

### 6.5 What we will not do

- No SL-lock, trailing, or break-even move on this strategy (§4.6, §6.3).
- No second entry window, extra symbol, or sizing change until 381 trades.
- No lowering `minBodyAtr` to make a particular day trade — the 0.0 here is because the judge
  decides, not because a filter looked inconvenient.
- No "hold until the chart looks done". The exit is a number chosen before the entry.
- No simultaneous multi-parameter changes. The 2026-10-26 edit changed anchor and exit at once, and
  the outcome is now unattributable to either.
- No conclusions from one day's chart, in either direction. The 2026-10-27 skip is the proof: it
  looked like a missed profit and was a saved loss.

---

## 7. Manual intervention from MT5 (you watch the trade yourself)

Verified against the running code:

| Your action in MT5 | What the code does | Log |
|---|---|---|
| **Close the trade yourself** | Runner's 09:15 pass gets `closed=False`, logs "already closed by broker/manual", marks the ticket done so it never re-sends. Reconcile sees the ticket gone → `_resolve_missing` → matches the deal → `record_close(close_reason="broker-close")` with real fill price, real P&L, MFE/MAE and R, linked to the decision row | `broker-close`: matched deal … — the trade counts, honestly |
| **Move SL/TP yourself** | `position.sl` is broker truth and becomes the working stop; `initialSl` stays frozen at open so `rMultiple` stays honest. Trailing is off, so nothing reverts your edit | `modify` (yours) or none |
| **Close half the position** | **Not reconciled.** The ticket survives, so `_resolve_missing` never runs and the leg keeps the original `lots`. R, P&L attribution and open risk are then overstated for the remainder | nothing — silent |
| **Open your own gold trade** | Adopted as `externally-opened` and managed; the ST runner filters `method == session_transition`, so it will **never** close your manual trade at 09:15 | `adopt` |
| **Close, then want back in the same day** | Blocked by design: `_handled_date` allows one decision per broker day | — |
| **Close during a broker hiccup** | Deal history unreadable → leg retries. If never resolved, recorded as `unknown-exit` with `pnl=0.0`, `rMultiple=0.0` | `unknown-exit` |

Two fixes required, both small (§9.3): **volume reconciliation** for partial closes, and
**excluding `unknown-exit` rows** from the full-target rate.

**Operating rule:** every manual close is a recorded data point, so close whatever you like — but
do not manually enter a second trade and then count it. The forward test only measures what the
judge decided.

---

## 8. Forward test protocol

- **Pre-register** §6.1 before the first live entry; record the date in this file when done.
  **Pre-registered and applied 2026-10-27 18:35 UTC**, before any live ST entry (the two existing
  `setup_decisions` rows are skips from the retired 05:30 config; `trades` holds no ST row).
- **Sample:** 30 trades minimum before any judgement (≈14 weeks at ~2.2/week). A week or ten trades
  says nothing — that is what the 60/120/381 checkpoints are for.
- **Continue if:** full-target rate ≥ 30% at 120 trades, mean net pips > 0, and no trade exceeds
  configured risk (execution sanity).
- **Stop if:** < 22% at 60 trades, two consecutive 20-trade windows negative, or the strategy cannot
  place a trade for > 10 consecutive weekdays while enabled (broken, not "quiet"), or the −5%
  floor is hit.
- **Do not** change anything mid-sample because of one day. New ideas go to a note, not the config.
- Track per-trade pips and R, not currency; sizing is shared with the core strategy.

---

## 9. Implementation checklist

### 9.1 The strategy and the judge — **done 2026-10-27**

| File | What it needs |
|---|---|
| `backend/app/db/models.py` (~124) | `SessionTransitionConfig`: add `entryJudgeMode` (`off`/`live`), `takeProfitPips: int \| None`, `slPips: int \| None`, judge model id. `takeProfitPips` takes precedence over `takeProfitR`; defaults keep existing configs valid |
| `backend/app/session_transition/strategy.py` | `decide_signal` owns the direction today; the judge must replace the direction, with `NO_TRADE` → `Skip("judge-no-trade")`. Stop/target distances become pip-based; stop wins a same-bar tie. Keep the deterministic path intact for study parity |
| `backend/app/session_transition/runner.py` | build the judge input from bars closed at 08:30; one call per day; timeout/unparseable → `NO_TRADE`; a TP fill is terminal for the day |
| `backend/app/live/exit_judge.py` (~301) | reuse `apply_decision` parsing/bounds and the timeout discipline for the entry call — same strict JSON contract |

**As built:** the judge lives in `backend/app/session_transition/judge.py` (`JevEntryJudge`,
`build_entry_state`, `entry_prompt_hash`); `exit_judge.py` only gave up its HTTP call as
`post_systemone` so both judges share the transport/timeout discipline. `NO_TRADE` → skip gate
`judge-no-trade`; missing key / exception / unparseable / unexpected action → `judge-unavailable`.
The judge's answer is persisted on `setup_decisions` (`entryJudge*` fields) via `DecisionLog`.
ST legs are now excluded from the live **exit** judge (`method != ST_METHOD`), so §6.3's three
exits are true. Judge model id: the entry judge reuses `exit_judge_model` /
`exit_judge_base_url` / `exit_judge_timeout_s`; the model actually used is recorded per row, so a
setting change is visible retroactively (prompt hash covers the model id too).

### 9.2 Clock hardening — **done 2026-10-27**

| File | What it needs |
|---|---|
| broker connect path | **Boot check:** compare `symbol_info_tick(symbol).time` to `now_utc`; if it differs from `MT5_SERVER_UTC_OFFSET_HOURS` by > ~20 min, log an error and send one Telegram line. One function, one test, no runtime cost |
| `frontend/src/components/settings/RiskEditor.tsx` (~543) | One sentence under the ST block: "Times are the broker server clock, fixed at UTC+3. `08:30` = `05:30 UTC` year-round; the UK changing clocks does not move this." |

**As built:** `app/broker/clock.py` holds the pure 20-minute-tolerance check; the worker reads the
raw stamp in `_op_clock_skew_s`, which trusts it only when the quote **advances between two reads
2 s apart** — a weekend/holiday/wedged feed leaves a stale stamp that would otherwise look like a
many-hour clock error, so it reports "unmeasurable" instead. `Mt5Client.connect()` runs it after
the symbols are ensured (with a 10 s cap, so a wedged IPC cannot hang boot), logs one error line,
and `main.py` sends one Telegram line when it is off. The Settings block now states the fixed
GMT+3 clock and the 08:30 = 05:30 UTC equivalence, the two stale captions were removed, and the
new `slPips` / `takeProfitPips` / `entryJudgeMode` controls plus an honest summary line were added.

### 9.3 Manual-intervention gaps — **done 2026-10-27**

| File | What it needs |
|---|---|
| `backend/app/live/lifecycle.py` (~1050 / ~1138) | Reconcile a shrinking `position.volume` against `leg.lots` and record it (partial close); otherwise R and open risk go stale |
| analysis query | Exclude `close_reason="unknown-exit"` rows from the full-target rate instead of counting them as losses |

**As built:** `run_cycle` reconciles a manual partial close before anything reads `lots` — one atomic
`record_partial_close` (`$set lots` to the broker remainder, one `note`/`broker` event whose reason
starts `partial-close: `), the in-memory leg follows, a `False` return is a warning, never a
phantom reconcile, and the cycle emits a `position_update`. `lots` on a `trades` row therefore
means *remaining open volume*; its `pnl`/`rMultiple` cover the remainder only (the closed half's
deal is not booked). `app/session_transition/report.py` + `scripts/st_forward_check.py` now compute
the full-target rate (price-based, `pips >= tp`), exclude `unknown-exit` before every count, report
gross **and** net pips (48-pip cost model), flag partial-close rows, and print the §6.4 verdict at
the reader's own break-even.
Note: the exit-judge exclusion that would otherwise give ST legs a fourth exit was shipped in
§9.1, not here.

### 9.4 Keep the study honest — **done 2026-10-27**

| File | What it needs |
|---|---|
| `backend/scripts/session_transition_study.py` | add `--entry 08:30 --exit 09:15` to the documented examples, and a **pip-based TP mode** (today it only supports `--rr`) so §4.3 reproduces from a clean checkout instead of a throwaway script |

**As built:** `--sl-pips` / `--tp-pips` (mutually exclusive with `--sl` / `--rr`, 1 pip = $0.01),
the simulation now carries price distances and reports the full-target and any-profit rates, and a
`[0]` block summarises the shipped structure against its own 29.7% break-even. Reproduced
2026-10-27:

```
--entry 08:30 --exit 09:15 --sl-pips 300 --tp-pips 872 --min-body 0 --to 2026-10-27
[0] TP 872 / SL 300 / exit 09:15 | min_body=0
    n=388  full-TP=17.0% (break-even 29.7% at 48 pips cost)  any-profit=32.7%  mean=-39 pips (-0.129R)
```

which is §4.3's `300 fixed` row exactly, year split included (−74 / −9 pips). The `--min-body 0.4`
variant of the same command measures 19.8% / −20 pips on n=222 — the filter, not a code path; the
shipped config is `minBodyAtr = 0.0`.

### 9.5 Live config write (one Mongo update) and restart — **done 2026-10-27 18:35 UTC**

```js
// config/_id = "risk"
sessionTransition = {
  enabled: true,
  entryTimeBroker: "08:30",
  exitTimeBroker:  "09:15",
  minBodyAtr:      0.0,
  takeProfitPips:  872,
  slPips:          300,
  takeProfitR:     null,
  entryJudgeMode:  "live",
  notifySkips:     true
}
```

**Restart the backend after the write** — scheduler cutoffs and lifecycle trailing resolve once at
wiring, so a hot config edit does not move the 09:15 exit.

**As built:** applied with `backend/scripts/apply_st_0830_config.py` (dry-run by default, writes
through the audited `ConfigService`, refuses while `trailingStopEnabled` is true, idempotent). The
write is in `config_versions` with the reason recorded above; the backend was reloaded afterwards
and `/api/risk-config` serves exactly this block with the loop `running` and no open legs. The
remaining `slAtrMultiple: 0.75` is inert while `slPips` is set — it is left at the operator's value.

---

## 10. Open items

- **Live spread at 08:30** is unmeasured; everything here uses the repo model (48 pips round trip).
  Because the target is wide and the stop tight, cost moves the bar directly: break-even `p =
  (300 + cost) / 1172` — 29.7% at 48 pips, 32.4% at 80. Measure the pre-London market entry first.
- **Calendar gate:** 08:30–09:15 may fall inside the red-news blackout on CPI/NFP/FOMC days. If it
  does, the judge never fires on exactly the days that matter most. Recommendation: block (current
  behaviour, evidence-supported) and log the blocked day so the sample says what it excludes.
- **Slot conflict:** ST and the core strategy can both want a position at 08:30.
  `maxPositionsPerSymbol` decides — **resolved 2026-10-27: it is `null`, no cap**, so no risk gate
  silently drops the judge's trade. If that ever changes, re-check: a dropped trade looks like
  `NO_TRADE` in the log.
- **Pip definition:** "1 pip = $0.01" is VT's quoting convention, not a market standard. All figures
  here are in that unit: 872 pips = $8.72/oz, i.e. $8.72 per 0.01 lot. Small in dollars however large
  it looks in pips.
- **Defaults are still the legacy block.** `SessionTransitionConfig` and the UI
  `DEFAULT_RISK_CONFIG` keep `06:30 / 07:45 / 0.4 / 0.75 / 2R / judge off`, so "Reset to defaults" in
  Settings restores the retired anchor, not §6.1. The live values are an operator override stored in
  Mongo. Do not press that button mid-sample unless you mean to retire this configuration.
- **Target drift:** 872 was measured over 39 days whose monthly mean ranged 238–2,228 pips (§4.1).
  Re-measure at trade 120 and decide then whether to re-fix it. Do not re-fit it mid-sample.

---

## 11. Appendix — reproduction

From `backend/`:

```powershell
# the structure this plan uses (08:30 anchor, 09:15 exit) — §4.3's 300-pip stop row
uv run python scripts/session_transition_study.py --entry 08:30 --exit 09:15 --sl-pips 300 --tp-pips 872 --min-body 0 --to 2026-10-27
# the shipped live config, including the body filter that is set to 0.0 live
uv run python scripts/session_transition_study.py --entry 08:30 --exit 09:15 --sl-pips 300 --tp-pips 872 --min-body 0.4 --to 2026-10-27
# the retired 05:30 / 07:45 variant, for the carried-over evidence with an ATR stop and 2R target
uv run python scripts/session_transition_study.py --entry 05:30 --exit 07:45 --min-body 0.4 --to 2026-10-27
# the original 06:30 anchor used by the 2026-10-25 design
uv run python scripts/session_transition_study.py --entry 06:30 --exit 07:45 --min-body 0.4 --to 2026-10-27
```

The 872-pip tables reproduce from the script (§9.4, done): the `[0]` block prints n, the
full-target rate against the break-even, the any-profit rate and the mean in both pips and R, and
the `[4]` table splits by year. The walk-forward direction model, the OCO bracket and the SL-lock
numbers came from read-only probes over the same M5/M15 store and are **still not in `scripts/`** —
treat only those three as re-derivable by re-deriving, not by trusting a file.

Live state on 2026-10-27 18:35 UTC, read back from Mongo `config/_id="risk"` after the write:
`sessionTransition = {08:30, 09:15, 0.0, TP 872, SL 300, takeProfitR null, entryJudgeMode live,
notifySkips true}`, `trailingStopEnabled=false`, `exitJudgeMode=live`,
`exitJudgeModel=typesafe-ai/jev-1.14.0`, `exitJudgeLossFloorR=-1.0`, `riskPerTradePct=0.5`,
`maxPositionsPerSymbol=null` (no cap). The 09.5 write is audited in `config_versions`.

### 11.1 Superseded decisions (do not re-apply)

| Was | Now | Why it died |
|---|---|---|
| `entryTimeBroker 05:30` | `08:30` | Owner decision. (The 10-26 change was justified by a DST premise that does not hold — §2.) |
| `exitTimeBroker 07:45`, no TP | `09:15` + TP 872 | Exit was measured on the 05:30 entry; the 08:30 trade has its own window and target |
| "Shadow candidates" / shadow phase | Live judge from trade 1 | Demo account; shadow cannot produce fills or the real scheduler path |
| Previous-M15 confirmation as a live filter | Not adopted | No edge alone (−0.002R), only as an in-sample AND-filter at n=88 (§4.7) |
