# Plan — Session transition: the 2026-10-27 skip, and where the problem actually is

**Date:** 2026-10-27
**Status:** Partly superseded the same day — see the box below; none of §6 is implemented
**Scope:** `session_transition` only; demo account (no real capital)
**Related:** [`2026-10-27-0830-fixed-pip-tp-review.md`](2026-10-27-0830-fixed-pip-tp-review.md),
[`2026-10-25-session-transition-0630.md`](2026-10-25-session-transition-0630.md),
[`docs/agent/strategy.md`](../agent/strategy.md),
[`docs/operations/broker-facts.md`](../operations/broker-facts.md)

> **Superseded in part (same day).** The anchor and exit structure were replaced by
> [`2026-10-27-0830-fixed-pip-tp-review.md`](2026-10-27-0830-fixed-pip-tp-review.md): entry
> **08:30** broker (not 05:30), TP **872 pips** with stop **300 pips** and a 09:15 time exit,
> and a **live** Jev entry judge with **no shadow phase**. So **§5 and §6.4 below are obsolete** —
> do not apply them. Still current here: the §1–§3 evidence, §6.1 (keep the exit judge off ST
> legs), §6.2 (broker-offset boot check), §6.3 (Settings copy, with the numbers corrected to
> "08:30 = 05:30 UTC").

---

## 1. TL;DR

1. **Nothing failed.** The 05:30 skip was the `flat-open` body filter:
   `|body| = 2.49` vs `0.4 x ATR = 2.60` (0.383 vs 0.400 ATR) — 4% below the line.
2. **That skipped trade would have lost ~1R.** Short at ~4012.8, stop at ~4017.7; the 06:35
   broker bar printed 4019.08 and took the stop out. The 06:45 time exit never got a chance.
   The "easy profit" on the chart was only available if you exited at the 06:00 low — a rule
   the system does not have and should not pretend it had after the fact.
3. **UK DST did not move anything.** This broker's server clock is **fixed GMT+3** — verified
   live today (04:55:51 UTC → tick time 07:55:50) and confirmed by 18 months of stored bars
   with no 1-hour discontinuity at either the EU or US DST boundaries. `05:30 broker = 02:30 UTC`
   all year. The config change was made for a reason that does not apply, and if the intent was
   "the same London wall-clock moment", the correct winter value is **07:30 broker**, not 05:30
   (broker − London goes from +2 to +3 when the UK leaves BST).
4. **The real lever is the exit, not the entry.** On the same anchor, the measured expectancy goes
   `+0.079R` at the current 06:45 exit to `+0.310R` at 07:45, and the live 2R take-profit costs
   ~0.17R per trade. Both findings are **in-sample on 18 months** — promising, not proven.
5. **No LLM on the entry path.** An LLM cannot create an edge here, cannot be backtested, and
   cannot be validated with a handful of trades. Jev is already integrated — as the **exit**
   judge, which is the one place an LLM is bounded and measurable. It is currently **live on ST
   legs too**, which silently contaminates any forward test of a deterministic rule.
6. **"Right all the time" is not a target.** This is a trend-following profile: ~42% win rate,
   32% of trades end at ≥1R, 10% at ≥3R, worst losing streak 6 in-sample. The edge is the tail;
   cutting winners early is the single fastest way to make it negative.

**Recommended now (config only, 2 minutes):** keep `entryTimeBroker 05:30`, set
`exitTimeBroker 07:45`, set `takeProfitR` to blank, keep `minBodyAtr 0.4`, then freeze the config
for 30–40 forward trades. Then three small code items in §6.

---

## 2. What actually happened on 2026-10-27

### 2.1 The decision

| Item | Value |
|---|---|
| Config | `entryTimeBroker=05:30`, `exitTimeBroker=06:45`, `minBodyAtr=0.4`, `slAtrMultiple=0.75`, `takeProfitR=2.0` |
| Signal window | 05:30–05:40 broker = 02:30–02:40 UTC, two closed M5 bars |
| `body = close(2nd) - open(1st)` | **−2.49** |
| ATR(14, M15) at the cutoff | **6.5047** (`threshold = 2.6018`) |
| Filter | `abs(body) < 0.4 x ATR` → `Skip("flat-open")` |
| Direction it *would* have taken | short (body < 0) |
| Entry (mid) | ~4012.8 |
| Stop (0.75 x ATR = 4.88) | ~**4017.7** |
| What price did next | high **4019.08** in the 06:35 broker bar → **stop hit, −1R** |
| 06:45 broker close (for reference) | 4015.52 → −0.55R *if* the stop had not fired first |

Message: `05:30 ST skip — flat-open (body=-2.4899999999997817 threshold=2.601861940663108)`.
That is the filter working exactly as designed. There is no bug in the runner, the clock, the
bar lookup, or the broker data for this event.

### 2.2 The chart read

The drop the user saw (05:15 → 06:00 broker) is real: **4017.10 → 4006.98**, −10.1. But:

- The strategy's signal window only saw the middle of it (−2.49 over 05:30–05:40).
- The bottom was at ~06:00; the configured exit was 06:45, by which time price was back at 4015.5.
- Everything after 06:00 was a **reversal up** (+8 by 06:30), which is why the hypothetical short
  was stopped at 06:35.

So the honest counterfactual is: **taking this trade would have cost 1R.** The skip was correct.

### 2.3 The DST premise is wrong (and the direction is inverted)

- Verified live on 2026-10-27 04:55 UTC: MT5 tick epoch = 07:55 UTC → server clock **GMT+3**.
  `.env` has `MT5_SERVER_UTC_OFFSET_HOURS=3`, and the worker subtracts it on ingress.
- Stored M5 history is continuous across 2025-11-02, 2026-03-08, 2025-10-26 and 2026-03-29
  (only the normal 22:00 UTC daily rollover gap). If the server moved with EU or US DST, there
  would be a 60-minute gap/overlap on one of those dates. There isn't one.
- Therefore `05:30 broker` has always been, and still is, `02:30 UTC`. The runner's clock did not
  shift when the UK left BST on 2026-10-25.
- If the intent is a **fixed London wall-clock moment**, a fixed +3 broker clock moves *later*
  in winter, not earlier: the winter broker time is **+1 hour** vs summer, so `06:30` (summer)
  becomes `07:30` (winter). Moving to `05:30` moved the anchor one hour the other way.
- If the intent is a **fixed UTC moment**, no change was needed at all.

**Action:** decide the anchor by intent, not by which number looks like it moved. The plan below
keeps 05:30 broker *as a UTC anchor* (02:30 UTC), because there is no evidence it is worse than
06:30, and it removes the DST question permanently once the Settings copy says so.

> Residual risk worth a cheap guard: a broker can change its server offset (there is already a
> one-off repair script, `scripts/fix_broker_time_offset.py`, from the last time timestamps
> drifted). A boot-time check is in §6.

---

## 3. What the data says (in-sample: 2025-04-23 → 2026-10-26, XAUUSD-VIP, modelled costs)

Anchor 02:30 UTC (05:30 broker), 10-min body, `minBodyAtr 0.4`, `sl 0.75 ATR`, unless stated.
Reproduce with `backend/scripts/session_transition_study.py` (see §9).

### 3.1 Exit time — the biggest lever, and it points the opposite way to "cash out early"

| Exit (broker) | Hold | Mean | PF | t | 2025 | 2026 |
|---|---:|---:|---:|---:|---:|---:|
| 06:15 | 35 min | +0.060R | 1.13 | 0.62 | +0.157 | +0.003 |
| **06:45 (current)** | 65 min | **+0.079R** | 1.14 | 0.74 | +0.204 | +0.005 |
| 07:15 | 95 min | +0.142R | — | — | — | — |
| **07:45 (proposed)** | 125 min | **+0.310R** | 1.52 | 2.21 | +0.385 | +0.266 |
| 09:45 | 245 min | +0.455R | 1.66 | 2.33 | — | — |

Notes:
- Same anchor, same entries, same filter — only the exit moves. The current 06:45 exit gives
  back most of the measured edge.
- 09:45 is **not executable live**: the global time stop is 16 M15 bars (4 h after entry ≈ 09:40
  broker), so it would clip the trade just before that exit anyway. Do not chase the +0.455R.
- Longer holds do **not** help at the old 06:30 anchor (07:45 +0.098, 08:45 −0.052, 09:45 −0.003,
  10:45 −0.089). So this is anchor-specific, not a general "hold longer" law. Treat accordingly.

### 3.2 Take profit — the 2R TP is costly here

Same anchor, exit 07:45:

| TP | Mean | PF | t |
|---|---:|---:|---:|
| none | +0.310R | 1.52 | 2.21 |
| 1.0R | +0.040R | 1.09 | 0.53 |
| 1.5R | +0.067R | 1.12 | 0.71 |
| **2.0R (current)** | **+0.144R** | 1.25 | 1.34 |
| 3.0R | +0.347R | 1.59 | 2.62 |

The distribution explains why: 42% win rate, 32% of trades end ≥1R, 10% end ≥3R, and the top 10
winners are 29% of all gross profit. Capping winners at 0.25R (Jev's default profit floor) turns
the mean to about −0.50R; at 1R it is still negative. **A system that "takes a decent profit
early" is exactly the failure mode here**, even though it feels safer.

### 3.3 Body filter — do not lower it to catch today's trade

Same anchor, exit 07:45:

| `minBodyAtr` | Trades | Mean | 2025 | 2026 |
|---:|---:|---:|---:|---:|
| 0.0 | 384 | +0.076R | +0.125 | +0.033 |
| 0.2 | 266 | +0.163R | +0.195 | +0.137 |
| 0.3 | 202 | +0.260R | +0.333 | +0.205 |
| **0.4 (current)** | **168** | **+0.310R** | +0.385 | +0.266 |
| 0.5 | 129 | +0.255R | +0.326 | +0.208 |
| 0.6 | 103 | +0.135R | +0.156 | +0.120 |

0.4 is the peak of the grid **and** today's trade was a loser. Loosening the filter to 0.35 would
have caught a −1R day and lowered expectancy. No.

### 3.4 The user's "previous M15 candle" rule

Measured (anchor 02:30 UTC, entry at the close of the 10-min window, exit 07:45):

| Rule | Trades | Mean | t | 2025 | 2026 |
|---|---:|---:|---:|---:|---:|
| A. Current: 10-min body ≥ 0.4 ATR | 168 | +0.310R | 2.21 | +0.385 | +0.266 |
| B. Previous M15 direction only | 381 | −0.002R | −0.02 | −0.125 | +0.105 |
| C. Previous M15 **and** 10-min body same sign | 186 | +0.152R | 1.23 | +0.148 | +0.155 |
| D. Previous M15 **and** first M5 same sign | 199 | +0.028R | 0.24 | −0.020 | +0.069 |
| E. A **and** previous M15 agrees | 88 | +0.548R | 2.73 | +0.643 | +0.491 |

Interpretation:

- **The previous M15 candle on its own has no edge** (B). It is not a signal.
- The user's exact "wait 7.5 minutes" version (D) is the weakest. It cannot be backtested as
  stated: M1 history only starts 2026-09-16, so 7.5-minute resolution does not exist before
  then. D is the 5-minute approximation.
- Combining it with the existing body filter (E) is the best in-sample result on the board, but
  n=88, it is a second selection on the same 18 months, and it halves the trade count.
- **Applied to today, B/C/D all short and all lose 1R** (previous M15 05:15–05:30 was bearish,
  window bearish → short → stopped at 06:35). The idea does not "catch" today; it loses today.
- Verdict: worth a **shadow test**, not a live change. It is a filter, not a fix.

### 3.5 Is the anchor real? Probably not — and that matters

Anchor sweep with a **fixed 125-minute hold** (removes the hold-length confound), same filter:

| Anchor UTC | Broker | Mean | t | | Anchor UTC | Broker | Mean | t |
|---|---|---:|---:|---|---|---|---:|---:|
| 00:30 | 03:30 | −0.076 | −0.53 | | 04:30 | 07:30 | −0.187 | −1.33 |
| 01:00 | 04:00 | +0.114 | 0.83 | | 05:00 | 08:00 | +0.400 | 2.16 |
| 01:30 | 04:30 | +0.104 | 0.71 | | 05:30 | 08:30 | +0.004 | 0.03 |
| 02:00 | 05:00 | −0.132 | −1.11 | | 06:00 | 09:00 | +0.059 | 0.40 |
| **02:30** | **05:30** | **+0.310** | **2.21** | | 06:30 | 09:30 | −0.064 | −0.37 |
| 03:00 | 06:00 | −0.076 | −0.55 | | 07:00 | 10:00 | −0.041 | −0.26 |
| 03:30 | 06:30 | −0.052 | −0.32 | | 07:30 | 10:30 | −0.139 | −0.99 |
| 04:00 | 07:00 | +0.019 | 0.11 | | 08:00 | 11:00 | −0.180 | −1.55 |

Adjacent half-hours swing from −0.19R to +0.40R. Out of 16 anchors, 2 clear t>2 — that is what
noise looks like. **The anchor should be chosen by intent, not by this table.** Anyone (human or
LLM) who picks the best cell is fitting the sample.

### 3.6 Realistic expectations

At the proposed variant, in-sample: 42% win rate, worst losing streak 6, mean +0.31R. Forward,
expect something between 0 and +0.2R, i.e. plenty of negative months and multi-loss streaks.
A stretch where the strategy skips 5 days in a row is normal (it trades ~44% of days at this
filter, ~2.2/week). Any plan that promises "right all the time" is wrong; the only honest target
is positive expectancy over ≥30–40 trades with small size.

---

## 4. Options weighed

| # | Option | What it is | Pros | Cons | Verdict |
|---|---|---|---|---|---|
| A | Lower `minBodyAtr` to catch today | 0.35 instead of 0.40 | More trades | Today = −1R; every grid point below 0.4 is worse in-sample | **No** |
| B | Previous-M15 direction rule | Trade with the last M15 body | Matches the human read; cheap; already 90% measurable | Zero edge alone; would have lost today; needs a separate exit rule | **Shadow only** |
| C | LLM/Jev entry judge | Model reads bars + prompt, decides direction/veto | Can use context humans use (news, structure); "feels" smart | No backtest, no calibration, non-deterministic, 2–60 s latency, unbounded prompt surface, impossible to attribute; a thin edge cannot be created by narrative | **No on entries** |
| D | Fix the exit + drop the 2R TP | `exitTimeBroker 07:45`, `takeProfitR` blank | Best-supported change on the board; restores the momentum thesis; one config edit | In-sample, anchor-specific; longer exposure with no early lock-in | **Yes, now** |
| E | Pre-register + shadow harness | Freeze config, log candidate rules without trading | Turns opinion into data; costs nothing on demo | Needs 30–40 trades (~3–4 months) | **Yes** |
| F | Time-base hardening | UTC-explicit anchor, broker-offset boot check, Settings copy | Prevents the annual DST mistake and the catastrophic offset-drift bug | Small code + docs | **Yes, small** |
| G | ATR trailing stop | Trail 1–3 x ATR instead of a fixed exit | "Let winners run" mechanically | 2×ATR +0.338 vs +0.310 (noise); 1×ATR +0.218 (worse); adds live-exit surface | **No** |

### Why not the LLM (in detail)

- **The direction is not the hard part here.** The 10-minute body already tells you the direction;
  the model would be asked to re-derive it from the same 8–12 numbers. Today's chart "obviously"
  went down, and the model would say "down" — while the trade would have been stopped out. A
  confident narrative is not evidence.
- **You cannot validate it.** With 2 live decisions and 0 trades there is no dataset. Grading an
  LLM gate needs ≥40 graded decisions, which is the same 3–4 months as testing a rule — except
  the rule is explainable, deterministic, and free.
- **Latency and failure modes.** The entry window is 90 s, so a 2 s call fits, but a timeout or a
  malformed answer becomes either a missed day or a vetoed winner. Every failure mode needs a
  policy, and each policy is another unmeasured branch.
- **Cost is irrelevant; variance is not.** A few dollars a month is fine. The risk is that the
  model's decisions are uncalibrated and you cannot tell luck from skill.
- **Where an LLM already fits:** the **exit** judge. It is called at most once per new M15 bar,
  has a 2 s timeout, a deterministic fallback, hard bounds (`−1R` loss floor, max bars), and its
  output is logged with probabilities and cost. That is a bounded, gradeable decision. It is
  already live (`exitJudgeMode=live`, `typesafe-ai/jev-1.14.0`).
- **But it currently applies to ST legs too** (`lifecycle.py:696-727`; no `method` filter). A
  model `close_now` at ≥0.65 confidence can close an ST winner before the time exit. For a
  trend-following tail, that is the exact behaviour that destroys expectancy (§3.2). It also
  means the live ST path is **not** the rule that was measured. Fix this before any forward test.

If the user still wants to try a strong model (Gemini/GPT/Opus/Kimi — any model reachable through
the existing AI gateway), do it as **shadow**: same context, one call at entry, log
`{action, confidence, reasons}` to `setup_decisions` with `traded=false`, trade the deterministic
rule regardless. After 40 entries, compare hit rates. That answers the question with data, at
~$0.01/day, with zero execution risk. Do not put it in the order path before that.

---

## 5. Recommended configuration (SUPERSEDED — do not apply; see the box at the top)

```yaml
sessionTransition:
  enabled: true
  entryTimeBroker: "05:30"   # 02:30 UTC, fixed all year (server clock is fixed GMT+3)
  exitTimeBroker:  "07:45"   # 04:45 UTC, 125-min hold
  minBodyAtr: 0.4            # unchanged: 0.4 is the peak of the grid
  slAtrMultiple: 0.75        # unchanged
  takeProfitR: null          # blank = time exit only; 2R costs ~0.17R/trade in-sample
  notifySkips: true
```

Why each:

- **exit 07:45**: +0.310R vs +0.079R at 06:45 on the same anchor (both years positive), and it
  stays inside the 16-bar (4 h) global time stop. This is the one change with a real measured
  gap behind it.
- **no TP**: the edge is in the tail; a broker TP at 2R truncates it. The time exit still bounds
  the trade, so this is not "hold forever".
- **keep 05:30 / 0.4**: no evidence either is worse; today's trade was a loser; changing them
  would be fitting one day.
- Do **not** change `slAtrMultiple`. A tighter stop increases the loss rate; a wider one raises
  risk per trade. Nothing measured says to move it.

Expected effect if the in-sample number halves in forward testing: ~+0.10 to +0.15R per trade,
~2 trades/week, i.e. a few R per month. That is the realistic bar, not "every day green".

---

## 6. Code changes (small, after Phase 0)

### 6.1 Exclude ST legs from the live LLM exit judge

`backend/app/live/lifecycle.py`, the judge branch (~`:696`): add
`and current_leg.get("method") != ST_METHOD` to the condition. Everything deterministic stays:
broker SL/TP (the −1R stop is the same price level as the judge's loss floor), the global time
stop, Friday flatten, kill switch. Only the model call is skipped for ST.

- Why: so the live result equals the rule that was measured, and so a 0.25R profit-floor judge
  cannot cut the tail winners the expectancy depends on.
- Test: one ST leg never reaches `_exit_judge.decide`; one core leg still does.
- Reversible: one condition.

If the user wants Jev on ST later, run it in `shadow` first and compare counterfactual closes
against the fixed exit for ≥40 trades.

### 6.2 Broker-offset boot check (cheap insurance)

At startup (after the broker connects), compare `symbol_info_tick(symbol).time` to `now_utc`;
if it differs from `MT5_SERVER_UTC_OFFSET_HOURS` by more than ~20 minutes, log an error and send
one Telegram line. The server is +3 today and has been through both DST boundaries for 18 months,
but a silent offset change would shift every stored bar, every session window, and the strategy
anchor by an hour. One function, one test, no runtime cost.

### 6.3 Settings copy (no logic)

Under the ST block: "Times are the broker server clock, fixed at UTC+3. `05:30` = `02:30 UTC`
year-round; the UK changing clocks does not move this."

That single sentence prevents the next DST edit.

### 6.4 Shadow candidates (SUPERSEDED — no shadow phase; the judge goes live)

For each trading day, after the live decision, evaluate and log the candidates with
`reason="st-shadow"`, `traded=false`:

- C: previous M15 direction + window same sign (no magnitude filter).
- E: current rule + previous M15 agrees.
- LLM veto (optional): `{action, confidence, reasons}` from a strong model via the AI gateway.

Add `--confirm-prev-m15` to `session_transition_study.py` at the same time so the rule is
reproducible from the repo, not from a throwaway script. Reuse the existing `setup_decisions`
collection; no new table.

---

## 7. Forward test and kill rules

- **Pre-register** the §5 config before the next session. Record the date in this doc.
- **Sample:** minimum **30 trades** (≈14 weeks at ~2.2/week) before any judgement. Two weeks or
  ten trades says nothing. The demo account is the right place to pay this time cost.
- **Continue if:** mean net R > 0 after 30 trades **and** PF ≥ 1.1 **and** no single trade exceeds
  the configured risk (execution sanity).
- **Stop if:** mean net R < 0 after 30 trades, or two consecutive 20-trade windows are negative,
  or the strategy cannot place a trade for >10 consecutive weekdays while enabled (broken, not
  "quiet").
- **Do not** change anything during the sample because of one day. If a new idea appears, add it
  to the shadow log, not to the live config.
- Track per-trade R, not currency; the sizing path is shared with the core strategy.

---

## 8. What we will not do

- No LLM in the entry path, no LLM prompt that "knows the strategy" and picks a direction. The
  prompt cannot be validated and the model cannot add information the bars do not contain.
- No lowering of `minBodyAtr` to make a specific day trade.
- No "hold until the chart looks done" rule. The exit must be a number chosen before the entry.
- No simultaneous multi-parameter changes. The 2026-10-26 edit changed the anchor *and* the exit
  at once, and it is now impossible to attribute the outcome to either.
- No conclusions from a single day's chart, in either direction. Today's skip is the proof: it
  looked like a missed profit and was actually a saved loss.

---

## 9. Appendix — reproduction

From `backend/`:

```powershell
# current live variant (05:30 anchor, 06:45 exit)
uv run python scripts/session_transition_study.py --entry 05:30 --exit 06:45 --min-body 0.4 --to 2026-10-26
# proposed (same anchor, 125-min hold)
uv run python scripts/session_transition_study.py --entry 05:30 --exit 07:45 --min-body 0.4 --to 2026-10-26
# the original anchor for comparison
uv run python scripts/session_transition_study.py --entry 06:30 --exit 07:45 --min-body 0.4 --to 2026-10-26
```

The M15-confirmation, trailing-stop, anchor-sweep and distribution numbers in §3.4–§3.6 came
from a throwaway read-only script over the same `ticks_ohlc` data (no MT5, no network). If we
adopt §6.4, fold `--confirm-prev-m15` into `session_transition_study.py` so those rows are
reproducible from a clean checkout.

Live evidence today: `setup_decisions` holds exactly **2** ST rows (2026-10-26 and 2026-10-27),
both `st-skip flat-open`; `trades` holds **0** ST trades. This plan is therefore about forward
testing, not about defending a track record.

---

## 10. Open questions

1. **What is the anchor supposed to be?** A clock slot that tested well (then any choice is
   noise; keep 05:30 and stop moving it), or a specific market moment (London pre-open, Asian
   range break) — in which case name it in London/UTC and derive the broker time.
2. **Exit horizon:** accept the measured 125-minute hold, or keep a shorter one because it feels
   safer? Data says longer; the user's instinct says shorter. The plan picks data, for one
   pre-registered sample, on demo.
3. **Jev on ST:** exclude it (this plan) or evaluate it in shadow? Exclusion is cleaner for
   attribution; shadow is more informative if the goal is to improve exits with AI.
4. **Model choice for the shadow entry judge** (if enabled): any strong model via the gateway;
   the model is not the bottleneck, the grading harness is.
