# Plan — Capture profit when price is near TP (exit-capture review)

**Date:** 2026-10-27
**Status:** code hardening shipped 2026-10-27 (cycle-start quote, fill-based R + broker TP, ST gate,
near-arm telemetry); live config set to arm `0.32` / give `0.20`. **TP 1.85R rejected by the replay in
§5.1** (kept at the per-trade target; one-line override available). Layer 3 remains optional.
**Trigger:** live paper trade 2026-10-27 (ticket `864466991`): short from 4005.04, TP 3986.42,
price reached 3989.33, then reversed and the strategy closed at 3998.69 — about $200 realized while
~$565 gross was available at the extreme (~$689 if TP had filled).
**Related:** [`2026-10-18-live-fixes-and-winrate.md`](2026-10-18-live-fixes-and-winrate.md),
[`2026-10-27-0830-fixed-pip-tp-review.md`](2026-10-27-0830-fixed-pip-tp-review.md),
[`docs/agent/strategy.md`](../agent/strategy.md), [`docs/agent/glossary.md`](../agent/glossary.md),
[`docs/research/19-23-Oct-analysis-and-research-findings.md`](../research/19-23-Oct-analysis-and-research-findings.md)

---

## 1. Short answer

1. **We did make a recent change, and it did not fire on this trade.** Commit `74ad54d` (2026-10-24)
   added the near-target give-back exit with `tpGivebackArmR=0.20`, `tpGivebackR=0.30`. It arms only
   when the best print is within **0.20R of TP**. This trade's best print left **0.304R** to TP, so
   it never armed — by 0.10R (~1 point of gold).
2. **The exit judge is not the right tool for this job, and making it run every few seconds would not
   have fixed it.** It is a bar-horizon classifier ("will TP hit before SL over the next 16 M15
   bars?"). At the peak it would most likely answer *hold* — which is what it did at every bar near
   the peak. Calling it more often adds latency and cost without a new decision rule.
3. **The fix is to widen the deterministic near-TP guard and tighten its give-back**, then rebuild the
   historical evidence on M5 before trusting the number. The guard already runs on every 5s loop and
   already tracks the true excursion high-water mark; only its thresholds are wrong for this case.
4. **$600+ was never available on this trade.** TP was 3986.42 and price stopped at 3989.33; no
   resting order could have filled at TP. The realistic ceiling at the extreme was ~$565 gross
   (~$553 net after ~$34 fees); the current logic took $200.54 net. The proposed give-back would have
   taken roughly **$482 net**, i.e. **+$282 on top of the $200 already made — not $282 total**. The
   remaining gap to the exact peak is ~$60–70, not $200. Section 5.1 prices the alternative
   ("close as soon as we are near TP") and shows why it is not free.

---

## 2. Forensics — what actually happened

### 2.1 Broker truth (Mongo `trades`, ticket 864466991)

| Item | Value |
|---|---|
| Direction / lots | short / 0.37 |
| Entry | 4005.04 at 2026-10-27 05:30:01 UTC (08:30 broker) |
| Initial SL | 4014.6033 → risk **9.5633** |
| TP | 3986.4235 → **1.947R** |
| Best print (excursion) | **3989.33** = **1.643R**, leaving **0.304R** to TP |
| Exit | 3998.69 at 09:45:02 UTC (12:45 broker) |
| Close reason | `exit-judge` (same cycle as the 16-bar time stop) |
| Realized | **$200.54** (0.533R), MFE recorded **$565.36** |
| TP-fill counterfactual | 18.62 points × 0.37 lots = **$688.80 gross** (~$655 net of ~$34 fees) |

The user's "entry 4004.44 / TP 3986 / exit 3999.17" is the ticket as displayed on their terminal; the
DB values above are the same trade. The 0.60–0.65 point offsets do not change any conclusion.

### 2.2 The judge saw the peak only after it was gone

Every judge call is logged (`llm_usage`, `agent=exit_judge`, `runId=ticket`). Sixteen calls, one per
closed M15 bar, always at `:00/:15/:30/:45` + 0–5s:

| UTC | Bars held | Price judge saw | MFE (R) | Answer | Close prob | Confidence |
|---|---|---|---|---|---|---|
| 08:30:04 | 12 | 3996.17 | 1.31 | hold | 0.24 | 0.25 |
| 08:45:02 | 13 | 3992.32 | 1.36 | hold | 0.25 | 0.14 |
| **09:00:00** | **14** | **3993.83** | **1.64** | **hold** | **0.28** | **0.06** |
| 09:15:00 | 15 | 3997.00 | 1.64 | close_now → fallback (conf < 0.65) | 0.43 | 0.14 |
| 09:45:02 | 16 | 3998.69 | 1.64 | **close_now** | 0.78 | 0.67 |

The 1.64R print happened **inside** the 08:45–09:00 bar. By the time the judge was called at 09:00:00
the price had already bounced 4.5 points. The judge is structurally blind to intrabar extremes, and
even with the peak in its `mfe_r` it answered *hold* because its question is about TP-vs-SL over 16
bars, not about protecting an open 1.6R gain. Its close threshold is `closeP ≥ 0.65 AND confidence ≥
0.65`; it only crossed both at the 4-hour deadline, when the deterministic time stop would have closed
anyway.

### 2.3 Why the give-back guard missed it

`LifecycleManager._tp_give_back` (`backend/app/live/lifecycle.py:1384-1430`):

```
remaining_r = (best - tp) / risk      # short
arm  when remaining_r <= tp_giveback_arm_r   # 0.20
fire when (best - current) / risk >= tp_giveback_r  # 0.30
```

With `best = 3989.33`, `tp = 3986.4235`, `risk = 9.5633` → `remaining_r = 0.304 > 0.20` → **never
armed**. This is not a bug in the code; it is a calibration choice made on 19–23 Oct data whose test
set did not include a 0.30R miss. The guard is otherwise healthy: it runs every 5s, tracks the
high-water mark even when trailing is disabled, and only ever closes (never widens risk).

### 2.4 Secondary issues found in the audit (none caused this trade)

| Sev | Issue | Location |
|---|---|---|
| High | Lifecycle gets a quote that is one full cycle old and identical on both sides (mid as bid=ask); a `tick_fn` returning `None` reuses the last price forever, and a 30–90s pipeline run freezes exit checks entirely | `scheduler.py:944-951, 1036-1043`; `lifecycle.py:1544-1552` |
| Medium | Give-back uses pre-fill `riskInputs.slDistance` and the frozen `leg.tp`, while the judge uses fill-based `|entry − initialSl|`; a manual TP edit on MT5 is ignored | `lifecycle.py:1409-1416` vs `:989-1002` |
| Medium | `_tp_give_back` is not gated on `method != ST_METHOD`; session-transition legs are documented to exit only at TP / stop / 09:15 | `lifecycle.py:830`; ST plan §6.3 |
| Low | The give-back is checked *after* the time-stop/judge close branch (`continue` at `:812-828`), so on that cycle it can never own the exit label. **This does not change the fill** — both branches market-close at the same price — so reordering is audit-only, not PnL. | `lifecycle.py:812-840` |
| Low | Judge state has `spread=0.0` always, `h4_bias/h1_trend/regime/calendar_window=None`, and the horizon is hardcoded "16 M15 bars" | `exit_judge.py:143-153, 242-326` |

---

## 3. Recent change history (answer to "did we change something?")

| Commit | Date | What it did | Effect on this trade |
|---|---|---|---|
| `74ad54d` | 2026-10-24 | Added near-target give-back (`arm 0.20`, `give 0.30`) after the 19–23 Oct forensics; measured +$323 vs a plain 2R target | **Armed 0.10R too late — did not fire** |
| `b5753cf` | 2026-10-27 | Session-transition legs excluded from the exit judge; shared `post_systemone` helper | No effect (this is a `detector_only` leg) |
| `eb26c52` | 2026-10-18 | Added the Jev exit judge + conditional time stop | Judge ran 16×, never had a profitable early-close rule |

The change was not broken; its arm window is simply narrower than the trade's actual best print.

---

## 4. Evidence for the new thresholds (M5 replay, 41 closed trades)

A replay over stored M5 bars (M1-aggregated 5-minute slots where M5 was missing) reproduced the
actual booked PnL to **+$0.1 total**, then re-ran every trade under candidate policies. Conservative
intrabar ordering (stop/retrace before new-best within a bar), identical time stop and actual close
times, level fills:

| Policy (arm, give) | Total Δ vs baseline | Trades changed | Worst trade Δ | This trade Δ | Verdict |
|---|---|---|---|---|---|
| baseline (SL/TP/16-bar) | $0 (total $1,292) | 0 | 0 | 0 | reference |
| **current 0.20 / 0.30** | +$371 | 4 | −$19 | **$0** | misses this case |
| **0.32 / 0.20** | **+$740** | 6 | −$15 | **+$282** | best robust cell |
| 0.32 / 0.25 | +$697 | 6 | −$17 | +$264 | safer give-back |
| 0.32 / 0.30 | +$674 | 6 | −$19 | +$247 | current give-back |
| 0.35 / 0.25 | +$491 | 7 | −$206 | +$264 | **breaks the sole TP-runner** |
| 0.30 / 0.15 | +$566 | 7 | −$216 | +$300 | clips the biggest winner |
| 0.50 / 0.30 | −$83 | 11 | −$365 | +$247 | arms too early |
| 0.90 / 0.45 | −$1,000+ | many | −$450 | ~$200 | catastrophic |

Notes:
- Live `mfe` is ask-side for shorts; the backtest is bid-side. The difference is ~0.02R, which is why
  the arm needs headroom above the theoretical 0.29R (0.32R gives it).
- The only true TP-runner (`848772301`) starts to degrade at **arm 0.34**: a mid-leg bounce ≥0.20R
  fires before TP. That is the hard ceiling on the arm, and it rests on **one** trade — treat it as a
  validation gate, not a fact.
- At `give 0.15` the biggest winner (`852637671`) loses $216 on a shallow pullback. Do not go below
  0.20 without new evidence.
- 5 of the 6 changed trades are recent; +$510 of the +$697 comes from the last 16 trades.

Judge-call economics: only 6 of 41 trades ever come within 0.5R of TP; an event-triggered call there
adds ~2 calls total (~$0.00007) and a few seconds of latency across a whole trade. Cost is not a
constraint; loop blocking is.

---

## 5. Proposed design

Two layers, in order. Layer 1 is the fix; Layer 2 makes it trustworthy and safe.

### Layer 1 — deterministic near-TP guard (primary, no new exit type)

**Change:** `tpGivebackArmR 0.20 → 0.32`, `tpGivebackR 0.30 → 0.20` (fallback 0.25 if the replay
shows clipping). No code change is required for the core fix; the knobs already exist and the guard
already runs every 5s.

- Wiring granularity: `LifecycleConfig` is built at boot (`main.py:222-243, 799-804`), so **restart the
  backend** after the DB config save.
- On the trigger trade: arm threshold becomes 3986.42 + 0.32×9.56 = **3989.49**; best 3989.33 arms it;
  a 0.20R retrace (1.91 points) exits at **3991.24** → 1.44R, **$511 gross (~$476 net)**. With 0.25R:
  3991.72 → **$493 gross (~$459 net)**.
- Keep the guard's current semantics: closes only, never moves SL/TP, never delays SL/TP, only arms
  when ≥~1.6R in profit (deep losers are untouched).

**Why not simply move the TP closer?** TP is a strategy-geometry decision with its own validation
(1.947R is the backtested target). The guard captures a *specific failure mode* — price approaches TP
and reverses — without changing the edge or the backtest contract.

### Layer 1b — "ignore the TP": close as soon as price is close (the owner's alternative)

This is a different policy from the give-back: when `remaining_r <= A`, **market-close immediately**
and do not wait for a retrace. The TP stays on the broker as a hard cap but is no longer the exit
trigger. Measured on the same 41 trades (M5 replay, conservative ordering, level fills):

| Policy | This trade (net) | Total Δ vs actual | TP-runner Δ | Big-winner Δ | Worst trade |
|---|---|---|---|---|---|
| Actual (judge + ts16) | **$200** | — | — | — | — |
| Give-back 0.32 / 0.20 | **~$482** | **+$740** | ~$0 | ~$0 | −$15 |
| Close at proximity 0.32R | **~$541** | +$607 | −$112 | −$155 | −$155 |
| Partial 50% at 0.32R + give-back | ~$512 | +$673 | −$56 | −$77 | −$77 |
| Sell the exact peak (unachievable ex ante) | ~$553 | — | — | — | — |

Read this as: proximity buys **~$59 more on this trade** and costs **~$133 across the sample** because
every trade that pauses within 0.32R of TP is sold at ~1.63R, including the two that went on to fill
at 1.95R. It is a preference for certainty, not an optimization. It also caps the best possible exit
at `1 − A` R (1.68R at A=0.32) — the TP can never be reached.

#### TP 1.85R + arm 0.32 is worse, not better (measured 2026-10-27)

Because the arm is **relative to TP**, lowering the target moves the arm earlier: TP 1.85R arms at
1.53R, and a 0.20R give-back exits near 1.33R. Replay of the same 41 trades:

| Configuration | Total Δ vs actual | This trade | TP runner | Big winner |
|---|---|---|---|---|
| TP kept (1.95–2.37R), arm 0.32 / give 0.20 | **+$740** | +$282 | ~$0 | ~$0 |
| TP 1.85R, arm 0.32 / give 0.20 | **+$35** | +$282 | −$189 | −$329 |
| TP 1.85R, no give-back | +$285 | $0 | −$60 | −$118 |

The 1.85R target loses ~$700 because it arms the guard early and clips the runners; it does not
improve the trigger trade. **Keep the per-trade TP (default `riskReward=2.0`) and use 0.32 / 0.20.**
If a fixed 1.85R target is still wanted, it must be validated without the give-back over full history
— it is a different strategy, not an exit tweak. The setting is a one-line config change if the owner
overrides this measurement.

If certainty is the objective, this is the cleanest implementation:

- Treat `tpGivebackR = 0` as "close on arm": relax the validator from `gt=0` to `ge=0`
  (`LifecycleConfig.__post_init__` and `RiskConfig.tpGivebackR`) and return `True` immediately after
  the arm check in `_tp_give_back` (before the retrace calculation). Two lines plus a test.
- **Do not** implement it as a partial close: measured worse than both alternatives and the broker
  adapter has no partial-close path.
- A mechanically better version of the same idea is to lower `riskReward` to ~1.65 (a resting limit
  at the same level fills more reliably than a 5s market-close poll), but that changes the strategy's
  target and every backtest statistic, so it needs the full-history validation in §6, not a 41-trade
  decision.

The only path that could keep the runners **and** cut the reversals is a model veto (Layer 3): at
proximity, close unless JEV is confident TP will fill before a 0.20R retrace. That must be calibrated
offline on the ~25 historical proximity events and shadowed; it is not a reason to delay Layer 1.

### Layer 2 — make the guard trustworthy (small hardening, each independently testable)

1. **Fresh quote for the lifecycle pass.** In `scheduler.run_cycle`, read `tick_fn()` **before** the
   lifecycle pass and use it for `prices`; keep the existing fold for equity. This removes the
   one-cycle (≈7s) lag and gives the pass a quote even when no equity engine is wired. The tick seam
   is currently mid-only (`forming M1 close` returned as both bid and ask), so true bid/ask and a
   quote-age bound remain follow-ups; the time-stop and broker SL/TP still work at the broker.
2. **One R/TP basis.** In `_tp_give_back`, resolve risk once as fill-based `|entry − initialSl|`
   (agreeing with `_r_now`), and read TP from the broker position when present (`leg.tp` fallback), so
   a manual TP edit cannot leave the guard arming against a dead level.
3. **ST gate.** Add `current_leg.get("method") != ST_METHOD` to the give-back call (and to trailing —
   same latent gap). ST legs must exit only at TP / stop / 09:15 per the ST plan.
4. **Do not reorder the close branch.** Moving give-back before the time-stop branch changes only the
   `closeReason` label, not the fill, and risks masking the deadline. If audit attribution matters,
   set the reason when both are true; do not change control flow.
5. **Near-arm telemetry.** One debug log per position when `remaining_r <= 0.5` with
   `remaining_r`, `retrace_r`, `bars_held`, `r_now`. No events, no DB writes. This is what makes the
   next calibration possible without another forensic dig.

### Layer 3 — optional: event-triggered judge near TP (only if Layer 1 proves insufficient)

Do **not** call the judge every 5s synchronously. If we want a model opinion at the decision point:

- Trigger: only when the guard arms (`remaining_r <= 0.5R`) and only once per ticket per price event;
  never on a timer. At most ~5 calls per leg.
- Run as `asyncio.create_task` with a per-ticket in-flight set; the loop keeps its 5s cadence and only
  the cycle applies the result. Reuse the `_last_judged_action` application path keyed by the current
  `bars_held` bucket, and keep the single-writer rule (only the cycle mutates state).
- Ask a **near-TP question**, not the current 16-bar TP-vs-SL question: "Given the open profit and the
  distance to TP, will price reach TP before retracing `tpGivebackR` from the best print?" Include
  fresh price, `remaining_r`, `mfe_r`, `retrace_r`, session time, and the closed M15 window. The old
  question is what produced `hold` at 1.64R; changing cadence alone would not change that.
- Apply only with the existing dual threshold (`closeP ≥ 0.65 AND confidence ≥ 0.65`), and never let
  it override SL/TP or the time stop.
- Ship in `shadow` first for at least 2 weeks; compare `close_now` precision against the deterministic
  guard before enabling `live`.

**Explicitly rejected:** judge every N seconds (blocking, 12× audit volume, no new decision rule);
partial closes (measured worse than both full policies: +$673 vs +$740, and the broker adapter has no
partial-close path); moving SL to lock profit (measured brittle: arm 1.0R / lock 1.25R = −$408 worst
trade); tightening TP (changes the edge, not the exit).

---

## 6. Validation plan (must pass before the config ships)

Build `backend/scripts/near_tp_study.py` (replay, no engine change), following the precedent of
`scripts/session_transition_study.py`:

1. **Inputs:** stored live legs from `trades`; plus the trades of the most recent `backtest_runs` row;
   plus a 12-month M15 detector run if more samples are needed. M5 history exists from 2025-03
   (`scripts/pull_full_history.py:65`); use M1-aggregated 5-minute slots where M5 is missing, and
   never evaluate a trigger inside a data hole.
2. **Exit model:** SL first on ties, TP on touch, time stop at the same `closedAt` as the real trade;
   favorable extreme = bar low (short) / high (long), exit side adjusted by the measured spread.
   Report both level-fill and bar-close-fill; the live guard fills at market on the next 5s poll, so
   level-fill is the primary number.
3. **Grid:** arm 0.10–0.50 step 0.02, give 0.10–0.40 step 0.05, over the current config and the
   proposed one.
4. **Acceptance criteria (all must hold):**
   - total PnL improvement ≥ 2× the current `0.20/0.30` baseline on both the live-leg set and the
     backtest-run set;
   - worst single-trade delta > −0.25R and no more than 1 degraded trade in 20;
   - the TP-runner (`848772301` class) keeps ≥95% of its TP capture;
   - the trigger trade (`864466991`) exits at ≥1.35R;
   - no trade that never reached 1.5R MFE is affected (guard cannot arm below that).
5. **Walk-forward:** calibrate on 2025-03→2026-06, test on 2026-07→now; report both. If the optimum
   is unstable across the split, keep `give 0.25` and the lower end of the arm range.
6. **Live shadow:** with the new config, log `remaining_r/retrace_r` for 2 weeks and compare the
   guard's would-be exits against actual. This is observability only; the guard is already live.

**Decision gate:** if the expanded set does not reproduce the +$625–740 result, ship only the
freshness/ST/R-basis fixes and leave the guard at 0.20/0.30; do not tune to 41 trades.

---

## 7. Tests and docs

**Tests (backend/tests/):**
- `test_tp_giveback.py`: add the 0.304R case (must arm at 0.32, not at 0.20); retrace 0.20 vs 0.25;
  TP-sourced-from-broker case; missing fresh quote → hold; ST `method` → hold.
- `test_lifecycle.py`: quote freshness (lifecycle sees the cycle-start quote, not the previous
  cycle's mid); a `tick_fn=None` cycle does not act on a quote older than the bound.
- `test_exit_judge.py`: pin that a cached `hold` still does not block the give-back (already true —
  add the assertion so a future refactor cannot silently couple them).
- `test_session_transition_isolation.py`: give-back and trailing skip ST legs.
- If Layer 1b is chosen: `tpGivebackR=0` is accepted by both config models and closes on the arm cycle
  with `closeReason="tp-giveback"`; a value >0 keeps today's retrace behaviour.

**Docs (same commit, per `docs/agent/updating-guide.md`):**
`docs/agent/strategy.md` §2 exit rows (cadence, thresholds, ST exclusion), `docs/agent/glossary.md:74-75`
(give-back semantics), `docs/agent/architecture.md` §3 (lifecycle order, quote freshness),
`docs/agent/backtesting.md` §2/§5 (give-back/judge have no M15-backtest counterpart; M5 replay is the
validation path), `docs/agent/workflows.md` §4/§6 (new test/script rows).

---

## 8. Task list (ordered, each with a verify step)

| # | Task | Verify |
|---|---|---|
| 0 | Record the current config + restart the backend | Mongo `config/_id=risk` shows `tpGivebackArmR=0.32`, `tpGivebackR=0.20/0.25`; boot log has no config error |
| 1 | Run `near_tp_study.py` on live legs + latest backtest run | Reproduces baseline +$0.1; prints the grid and the two-split walk-forward |
| 2 | Pick arm/give from the acceptance criteria | Trigger trade ≥1.35R; TP-runner ≥95%; worst delta > −0.25R |
| 3 | Apply the config; restart | `uv run pytest -q`; first live cycle logs the new arm math |
| 4 | Ship quote freshness + R/TP basis + ST gate | New tests green; 24h of logs show no stale-quote action and no ST give-back |
| 5 | Add near-arm telemetry | Debug log appears for a trade within 0.5R of TP with `remaining_r/retrace_r` |
| 6 | Two-week shadow review | Would-be guard exits vs actual; decide whether Layer 3 is needed |
| 7 | Only if needed: event-triggered near-TP judge in shadow | ≤5 calls/leg, no loop stall >1s, zero duplicate decisions |

Steps 0–3 are the fix and are independent of 4–7. Steps 4–5 should ship together (they touch the same
path). Step 7 is optional and should be dropped if the guard meets the acceptance criteria.

---

## 9. Risks and open questions

- **Single TP-runner:** the arm ceiling (0.34) rests on one trade. The walk-forward in §6.5 is the only
  thing that makes 0.32 safe. If it fails, use 0.30 and accept that a 0.30R miss like today's would
  still be missed — a smaller change is better than an unvalidated one.
- **Ask vs bid:** live excursion is ask-side for shorts, backtest is bid-side. Keep ~0.02R headroom in
  the arm; do not "correct" the recorded MFE to bid — it is the price the exit would actually pay.
- **Fill quality:** the guard market-closes on the next 5s poll; measured slippage/spread on this
  broker is small but not modelled in the replay. The acceptance criteria already use net-of-fee PnL.
- **Weekend/stale quote:** the 60s age bound is a safety behaviour, not a strategy change. Confirm on a
  Sunday-reopen dry run that an old Friday quote cannot close a position.
- **Open:** should the guard be allowed to act on the forming M1 bar's high/low (true intrabar best)
  instead of the 5s mid sample? This would capture spikes shorter than ~7s, but it needs a new reader
  and a new freshness contract. Defer until the telemetry in step 5 shows missed extremes.
- **Open:** is 0.32/0.20 the right *live* pair, or should the arm be expressed in ATR/points rather
  than R? R is already the repo's language and keeps parity with the judge; do not introduce a second
  unit without evidence.

---

## 10. What not to change

- SL/TP geometry, `riskReward`, the 16-bar time stop and its backtest parity.
- The judge's loss floor (`−1.0` live), its close/hold thresholds, or the `max_bars` bound.
- The give-back's close-only semantics; it must never modify a stop or delay SL/TP.
- The M15-primary backtest clock (`runner.py:924-930`); validate with the M5 replay, do not add an M5
  feed to Cerebro.
- `backend/tests/conftest.py` (foundation-owned) and the `app/risk`, `app/strategy`, `app/agents`,
  `app/llm` hard-rule modules.
