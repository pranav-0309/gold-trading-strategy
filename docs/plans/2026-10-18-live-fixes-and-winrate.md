# Plan — Live defect fixes, conditional time stop, Jev live exit judge, and win-rate lab

**Date:** 2026-10-18  
**Status:** Draft — awaiting 4 decisions (see §9)  
**Owner:** Trading system maintainer  
**Scope:** demo/live-demo only. No production capital.

---

## 1. Executive summary

The 2026-10-13..14 live sample (7 trades, 3W/4L) is **not evidence that the detector is broken**.
It is a normal draw from a thin-edge strategy, with three real defects layered on top:

1. **Sizing is stale** — persisted `maxPositionPct=10` means the 1% risk setting never binds;
   every trade is 0.02 lots (~$12–26 risk, ~0.02% of equity). The test is running at ~1/50th
   of the validated size.
2. **Weekend flatten is after the broker close** — `21:45` vs a 21:00 UTC Friday close. On
   2026-09-25 the system retried 176 times, held the position over the weekend, and closed
   Sunday by luck (+$59.94).
3. **Live time stop counts clock bars, not traded bars** — a 4-bar daily gap (21:00–22:00 UTC)
   makes live fire ~4 bars early. Live is not running the validated `time_stop_bars=16`.

The visible R drag in the 7 trades came from the time stop cutting 3 slow winners
(0.66–1.01R instead of 2R). At scale the time stop is still net-positive. The fix is a
**conditional** time stop (hold only trades already in profit at bar 16), not removing it.

The 75% win-rate target is **not achievable profitably on this strategy archetype**. A 6-month
payoff sweep shows 70.4% win at `rr=0.5` loses $3.5k, while 46.9% win at `rr=2.0` makes $73.7k.
The target must be expectancy/profit factor, not win rate alone. See §6.

Jev is real and cheap, but it is a **semantic decision model, not a market model**. You asked
for it live from day one with full exit authority. The plan grants that inside hard bounds:
close/hold/extend, no SL/TP/lot changes, losing/flat holds capped at 24 bars and −0.5R, every
call logged with the deterministic counterfactual so we can turn it off if it underperforms.

---

## 2. Evidence snapshot

### 2.1 The 7 live trades (post time-stop change)

| Opened UTC | Dir | Entry | Exit | R | Reason | Note |
|---|---:|---:|---:|---:|---|---|
| 10-13 19:45 | short | 4163.89 | 4155.66 | +1.01 | time-stop | without ts: 2R TP at 01:30 (19 bars) |
| 10-14 00:00 | short | 4155.25 | 4161.21 | −1.00 | SL | stopped in 7 min |
| 10-14 01:15 | short | 4152.17 | 4158.92 | −1.13 | SL | re-short of the same bounce; stopped in 8 min |
| 10-14 02:30 | short | 4160.52 | 4152.54 | +0.66 | time-stop | without ts: 2R TP at 11:00 (34 bars) |
| 10-14 06:45 | short | 4152.26 | 4143.65 | +0.69 | time-stop | without ts: 2R TP at 12:30 (23 bars) |
| 10-14 11:30 | short | 4138.93 | 4147.62 | −0.99 | SL | stopped in 36 min |
| 10-14 19:30 | short | 4102.09 | 4102.58 | −0.02 | time-stop | crossed 21:00–22:00 gap; without ts: SL at 00:00 |

**Net:** −0.78R, +$3.05, equity +$2.45 for the week.  
**Win rate:** 3/7 = 43% vs validated 42.9% full history / 46.9% last 6 months.  
**No-time-stop counterfactual:** +1.88R (the 3 winners would have hit 2R; the 4 losers still lose).

### 2.2 Payoff / win-rate sweep — 2026-04-01..2026-10-08, `ts=16`

| Variant | Trades | Win rate | Net PnL | Max DD | Profit factor | Avg win | Avg loss | Expectancy |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| rr=0.5 | 477 | **70.4%** | **−$3,493** | 6.96% | 0.89 | 0.46R | −0.97R | +0.040R |
| rr=0.75 | 433 | 61.7% | −$3,460 | 7.76% | 0.81 | 0.69R | −0.97R | +0.061R |
| rr=1.0 | 400 | 55.5% | +$21,228 | 7.45% | 1.24 | 0.92R | −0.95R | +0.093R |
| rr=1.5 | 354 | 50.3% | +$53,485 | 11.24% | 1.42 | 1.23R | −0.91R | +0.170R |
| rr=2.0 | 337 | **46.9%** | **+$73,725** | 8.71% | 1.39 | 1.41R | −0.91R | +0.182R |

**Conclusion:** 70%+ win is mechanically reachable but loses money. The current 2R profile is
near the profit optimum. A 75% win-rate target requires a different archetype, not a tweak.

### 2.3 Other validated facts

- **Stop width is not the problem.** TP winners' median adverse excursion: 0.53R; p90 0.88R;
  only 2.4% ever reach 1R adverse. Widening the stop mostly increases losses.
- **The distance filter stays off.** It blocks the 3 worst live losses, but over 6 months it cuts
  net from $73.7k to $34.8k and expectancy from 0.182R to 0.139R.
- **Time stop is net-positive at scale.** Full history: +$61.0k / 13.44% DD vs +$23.0k / 16.64%
  without. Last 6 months: +$73.7k / 8.71% vs +$54.4k / 12.31%.
- **Time stop is not a plateau.** 6-month: ts8 $54k, ts12 $18k, ts16 $74k, ts20 $105k,
  ts24 $61k, ts32 $63k. Do not tune 16→20 on one window.
- **Post-loss re-entry is NOT a consistent edge — 30m is rejected.** Same-direction re-entry
  after a loss:
  - full history ts16: ≤30m +0.026R (n=90), ≤120m −0.078R (n=271); baseline +0.046R.
  - full history no-ts: ≤30m −0.141R (n=66), ≤120m −0.201R (n=224); baseline +0.056R.
  - last 6 months ts16: ≤30m **+0.255R** (n=31), ≤120m +0.153R (n=65); baseline +0.182R.
  - last 6 months no-ts: ≤30m **+0.271R** (n=23), ≤120m +0.057R (n=55); baseline +0.192R.
  A 30-minute block would **remove +7.9R** of recent profit; the full-history edge is neutral
  (ts16) or negative (no-ts). **Do not implement a blanket cooldown** (see §7).

---

## 3. Decisions made

- **Sizing:** `maxPositionPct=150`, `riskPerTradePct=0.5` (Option A). MC P95 DD ~31%.
- Keep `time_stop_bars=16` as the base; do **not** remove the time stop.
- Keep the “too close to the extreme” filter **off** (it is already the default).
- Do **not** widen the stop; do **not** lower TP to raise win rate without validation.
- **Post-loss cooldown: 20 minutes**, same direction, after a losing trade. User-requested;
  the 6-month proxy data says this class of re-entry is profitable in 2026, so this is an
  explicit experiment. Measure it in the backtest and live; the Settings knob can set it to 0.
- **Conditional time stop: choose C — run the threshold sweep first** (0.25/0.5/0.75R ×
  24/32/48 bars), then set the default from the best net/DD/expectancy result. No blind 0.5/32.
- **Jev runs live from day one with full exit authority, within hard bounds** (§8.4):
  it may close early, hold, or extend; it may **not** change lot size, SL, or TP; it may hold a
  losing/flat trade only inside the loss-grace cap. Thresholds 0.65/0.65.
- **Jev cadence:** every closed M15 bar (15 min), from bar 1 to the hard cap; early close is
  allowed from the end of bar 2 (30 min).
- **Jev inputs:** price + indicators + calendar/session first; no news text in v1.
- **Jev model:** pin `typesafe-ai/jev-1.14.0`; the Settings toggle is immediate (no restart).
- **Weekend flatten:** 20:30 flatten / 20:00 Friday entry cutoff (Option A).
- **Slippage:** reject only adverse moves >20 points; allow favorable (Option A).
- **Decision log:** every M15 scan/decision; 180-day TTL.
- **Release shape:** one release, all items, committed and pushed to **`main`** after the full suite.
- **Win-rate track: do it now as a research lab**, not as an unvalidated live TP change.
- **Still off:** distance/exhaustion/regime filters, stop widening, break-even, trailing,
  meta-filter, bandit, LLM direction.

---

## 4. P0 — risk and parity fixes (implement first)

### P0-1. Weekend flatten before the broker close

**Problem**
- `RiskConfig.weekendFlatTimeGMT = "21:45 Friday"`; broker's last Friday M15 bar is **20:45 UTC**
  (market closed by 21:00). `fridayEntryCutoffGMT = "21:30"` is also after the close.
- Evidence: trade `750358315` (2026-09-25 16:16 → 2026-09-27 23:01), 176 lifecycle notes
  “Market closed”, held over the weekend, closed Sunday at +$59.94 by luck.

**Changes**
- `backend/app/db/models.py`: default `weekendFlatTimeGMT` → `"20:30 Friday"`;
  `fridayEntryCutoffGMT` → `"20:00"`.
- One-off migration script `backend/scripts/migrate_weekend_config.py`:
  read the stored `config` singleton, set the two fields, save through `ConfigService.save`
  with reason `"flatten before broker 21:00 UTC Friday close"`.
- `backend/app/live/lifecycle.py`: on `Market closed` / `retcode=10018` during weekend flatten,
  record **one** note per ticket per flatten window and stop retrying until the next cycle
  window (e.g., a 15-minute per-ticket backoff). Do not append a note every poll.
- Optional: alert/log `WARNING` once when the flatten is deferred, and again when it succeeds.

**Tests**
- `tests/test_lifecycle.py`: market-closed close failure produces one note, not N; retry is
  suppressed for the backoff; a successful close clears the latch.
- `tests/test_settings.py` / config defaults: new defaults are 20:30 / 20:00.
- Migration script test: legacy 21:45/21:30 → 20:30/20:00, audit row written.

**Verification**
- Restart backend (config is read at wiring).
- `GET /api/config` shows the new times.
- Simulated/recorded Friday cycle: flatten attempted at 20:30, before the 21:00 close.

---

### P0-2. Time-stop counter uses actual closed bars

**Problem**
- `LifecycleManager._time_stop_due` uses `(now_ms // M15_MS) - (opened_ms // M15_MS) >= 16`.
- The broker has a daily 4-bar gap 21:00–22:00 UTC. A trade opened 19:30 on 10-14 was closed
  at 23:30 after **12 actual bars**; the backtest `ts=16` would have held to 00:30 and been
  stopped at −1R. Live ≠ validated exit.
- The module docstring assumes “positions never span a weekend” but ignores the daily gap.

**Changes**
- `backend/app/live/lifecycle.py`: make `_time_stop_due` async and count actual closed M15 bars
  from `self._bars_fn(symbol, opened_ms, now_ms)`:
  - count bars with `bar.time * 1000 >= opened_at_ms` and
    `bar.time * 1000 + M15_MS <= now_ms`;
  - `due = count >= time_stop_bars`;
  - if `bars_fn` is `None` or raises, log a warning and fall back to the current wall-clock
    count (never leave a position unmanaged).
- Update the docstring; remove the “no market-closure correction needed” assumption.
- Pass `prices`/symbol context into the check (the leg has `symbol`, `openedAt`).

**Tests**
- `tests/test_lifecycle.py`:
  - 16 clock boundaries with a 4-bar gap → **not** due at the clock boundary; due at the 16th
    actual bar.
  - no gap → same behavior as today.
  - `bars_fn` raises → fallback to wall-clock, one warning.
- `tests/test_live_wiring.py`: `bars_fn` is wired in `main.py`.

**Verification**
- Replay the 10-14 19:30 trade: the time-stop should be evaluated at the 16th actual bar
  (00:30), not 23:30.

---

### P0-3. Sizing/config migration

**Problem**
- Stored `config` singleton still has `maxPositionPct: 10.0`; the Oct-10 code default is **150**.
  `ConfigService.get()` returns the stored doc verbatim, so live sizes at 10% notional.
- All 7 trades are 0.02 lots; risk $12–26 (~0.012–0.026% of equity). `riskPerTradePct=1.0`
  never binds. The week's +$2.45 is a min-size test, not a strategy verdict.
- `atrPeriod: 3` is also stale in Mongo but is ignored by `RiskConfig` (ATR period comes from
  `StrategyParams.atr_period=14`). Clean it up to avoid confusion.

**Changes**
- One-off script `backend/scripts/migrate_risk_config.py`:
  - set `maxPositionPct` to **150** (or the chosen value);
  - set `riskPerTradePct` to **0.5** (recommended) or **1.0** (decision §9);
  - leave `atrSlMultiplier=1.5`, `riskReward=2.0`, `trailingStopEnabled=false`;
  - remove/deprecate the stale `atrPeriod` key;
  - save through `ConfigService.save` with a clear reason and audit row.
- Add a startup warning in `main.py`/`ConfigService.get()` when the persisted
  `maxPositionPct` is ≤ 10 and `riskPerTradePct > 0`: “risk sizing is capped by notional;
  effective risk is far below target.”
- Test `engine.evaluate` sizing:
  - equity 100k, gold 4160, SL 8.46, `maxPositionPct=10` → 0.02 lots;
  - `maxPositionPct=150` → ~0.35 lots; effective risk ~0.3%;
  - `riskPerTradePct=0.5` vs 1.0 cap behavior.

**Verification**
- Restart, `GET /api/config`, compute expected lots in a dry run.
- Run `scripts/live_dry_run.py` and confirm the sized lots (not 0.02) for a current setup.

**Risk**
- 150% notional is ~15–18× current exposure. At 1% risk the MC P95 max DD is ~54%; at 0.5%
  it is ~31%. Recommend **0.5%** risk. Do not flip to 1% without accepting that drawdown.

---

## 5. P1 — execution and measurement

### P1-1. Directional entry-slippage gate

**Problem**
- `DEFAULT_MAX_ENTRY_SLIPPAGE_POINTS = 50.0`; the check is absolute
  (`|current − entry| > 50 points`). It rejects favorable moves and allows 5× the modeled
  slippage (0.10/side). The 01:15 trade filled $0.50 worse (exactly at the cap) and lost 1.13R.
- Caveat: `orders.py` records an **estimated** entry (mid/last price), not the broker fill;
  MT5 does not expose entry-side slippage. Treat R as approximate and log `fill_estimated`.

**Changes**
- `backend/app/live/orders.py`: replace `entry_drift_points` absolute drift with a directional
  adverse drift:
  - long: `adverse = current_price - entry`;
  - short: `adverse = entry - current_price`;
  - reject only if `adverse > max_entry_slippage_points` (allow favorable moves).
- Lower the default from **50 → 20 points** ($0.20); keep it a constant unless a config knob is
  explicitly wanted.
- Update the module docstring and log `drift_points`/`direction` in the skip record.
- Tests: long/short, adverse/favorable, exactly-at-threshold, estimated-fill flag.

**Verification**
- `tests/test_orders.py`; replay the 01:15 entry (0.50 adverse) → `entry-stale` skip.

---

### P1-3. 20-minute same-direction post-loss cooldown

**Decision:** user-requested. Implement in **live and backtest** for parity; default **20
minutes**; Settings knob `sameDirectionLossCooldownMinutes` (0–120, 0 disables). The proxy data
says this class of re-entry is profitable in 2026, so expect the cooldown may reduce net PnL;
measure it and report.

**Changes**
- `backend/app/db/models.py` (`RiskConfig`): `sameDirectionLossCooldownMinutes: int = 20`
  (Field ge=0, le=120).
- `backend/app/live/scheduler.py`: after a losing trade closes, record
  `(direction, closedAt)`; refuse a new entry in the same direction while
  `now - closedAt < cooldown`. Add a skip reason `post-loss-cooldown`.
- `backend/app/backtest/bt_strategy.py`: same rule after a losing close; blocks the next
  same-direction entry for N minutes. This keeps live/backtest parity.
- Frontend Settings: number input 0–120, shown only when `strategyMethod=detector_only`?
  (Cooldown is direction logic; show it always, but it only matters for detector entries.)
- Tests: same direction blocked inside 20m; opposite direction allowed; after 20m allowed;
  0 disables; losing vs winning prior trade; live/backtest parity.

**Verification**
- Run the 6-month and full-history backtest with 20m vs 0. Report net, DD, PF, expectancy,
  win rate, trade count. If 20m reduces net, recommend 0 and show the numbers.

---

### P1-2. Persist detector-only decision log

**Problem**
- `DecisionRecord` lives only in memory (`MAX_RECORDS` ring). `detector_only` writes no
  `agent_logs`, so there is no per-setup audit trail or ML feature feed. The 2026-10-13..14
  diagnosis had to be reconstructed from bars.

**Changes**
- New `DecisionDoc` in `backend/app/db/models.py`:
  `setupId`, `triggeredAt`, `symbol`, `timeframe`, `cycle`, `reason`, `gate`, `detail`,
  `bias`, `direction`, `triggerPrice`, `atr`, `session`,
  `regime`, `distanceFromExtremeAtr`, `rsi`, `traded`, `tradeId`, `outcome`, `rMultiple`,
  `mfe`, `mae`, `timeStopBars`, `timeStopR`, `jevHoldProbability` (nullable).
- New `DecisionRepository` in `backend/app/db/repositories.py` (insert + indexes on
  `triggeredAt`, `setupId`, `tradeId`; optional 180-day TTL).
- New collection `setup_decisions`.
- Wire into `LiveScheduler._record` (or a post-scan hook): persist every scan outcome
  (setup-ok, skip reason, gate veto, fill). Fail-open: a Mongo write failure logs a warning and
  never crashes the loop.
- Link the trade outcome on close (`setupId`/`tradeId` update) so the row carries `rMultiple`,
  `mfe`, `mae`, `closeReason`.
- Add a `scripts/analyze_decisions.py` that prints rolling 50-trade expectancy, win rate, PF,
  and buckets by session/regime/reason.

**Tests**
- `tests/test_live_repository.py` / new `test_decision_log.py`: insert/query, dedup by setup id,
  outcome link, fail-open on repository error.

**Verification**
- Run one live-demo day; confirm ~96 rows/day and that a closed trade's row carries the outcome.

---

## 6. P2-1. Conditional time stop

**Goal:** stop cutting slow winners, while keeping the stall-cut.

**Rule (recommended, simple and causal):**
- At the base time-stop bar (`time_stop_bars=16`), compute current R from the live mark/close:
  - short: `(entry − price) / sl_distance`;
  - long: `(price − entry) / sl_distance`.
- If `current_r >= hold_min_r` (default **0.5R**), extend the deadline to
  `time_stop_extended_bars` (default **32**); otherwise close as today.
- SL/TP always take precedence. At the extended deadline, close regardless.
- This is causal (uses only the current price at the decision bar) and avoids tracking MFE.

**Changes**
- `backend/app/strategy/params.py`:
  `time_stop_hold_min_r: float | None = 0.5`,
  `time_stop_extended_bars: int | None = 32`,
  with validation (`extended > base`, `hold_min_r >= 0`).
- `backend/app/backtest/bt_strategy.py`: apply the same rule in `roll_sim_position`; carry a
  per-position `extended` flag or compute from `bars_held` and current R. Ensure SL/TP > time
  order is unchanged.
- `backend/app/live/lifecycle.py`: pass the current price/R into `_time_stop_due`; extend the
  per-ticket deadline. Add `time_stop_extended` to the lifecycle note/reason for audit.
- `backend/app/main.py`: `lifecycle_config_from_risk` passes the two new fields.
- Frontend contract (if config is exposed): add fields or keep server-side only; do not break
  the contract.

**Validation**
- Screen on 2026-04-01..2026-10-08 (fast, ~2 min/run): thresholds 0.25/0.5/0.75R ×
  extended 24/32/48, plus the current ts16 and no-ts controls. Report n, win, net, DD, PF,
  expectancy, avg win/loss, TP count.
- Confirm the winner on full history (2024-02-20..2026-10-08, ~25 min/run). Require:
  net ≥ ts16 control, max DD ≤ ts16 control + 1pp, expectancy ≥ ts16 control, and a stable
  threshold neighborhood (not a single lucky value).
- Reject if the improvement is driven by one month or one direction.

**Tests**
- `tests/test_exit_variants.py` / `test_lifecycle.py`:
  - at 16 bars, +0.6R → hold; +0.4R → close;
  - at 32 bars → close regardless;
  - SL/TP before the time stop still win;
  - long and short mirror;
  - live/backtest parity for the same bar sequence and a 4-bar gap.

**Expected outcome (Option C — sweep first)**
- Implement the knobs with a temporary default; run the 6-month threshold sweep
  (`hold_min_r` 0.25/0.5/0.75 × `extended` 24/32/48, plus ts16/no-ts controls).
- Pick the default by **net PnL, max DD, expectancy and a stable threshold neighborhood**, not
  by one lucky row. Confirm the winner on full history before shipping.
- If no variant beats ts16 on net and DD, keep ts16 and document the negative result.

**Validation result (2026-10-18, risk 0.5% / maxPositionPct 150):**
- 6-month (2026-04-01..2026-10-08): ts16 control 334 trades, 47.6% win, **+$23,111**, 4.42% DD,
  PF 1.46, $69/trade; no-ts +$17,913, 5.72% DD. The grid winner was **hold=0.5R / ext=32**
  (311 trades, 44.4% win, **+$29,982**, 4.85% DD, PF 1.47, $96/trade). `0.5/48` was next
  (+$25,261, 4.13% DD); every 24-bar and 0.25R variant was weaker.
- Full history (2024-02-20..2026-10-08): ts16 control 1,477 trades, 43.5% win, **+$19,205**,
  4.98% DD, PF 1.24, $13/trade; `0.5R/32` 1,408 trades, 41.1% win, **+$29,922**, 6.04% DD,
  PF 1.31, $21/trade. The winner clears net/PF/expectancy but misses the **DD ≤ ts16 + 1pp**
  gate by 0.06pp (6.04% vs 5.98%).
- `0.5R/48` full-history check: 1,392 trades, 40.7% win, **+$12,228**, 5.93% DD, PF 1.18,
  $9/trade — clears DD but fails net/expectancy versus ts16.
- **Decision:** no variant clears the full gate and the neighborhood is not stable (`0.5/32`
  wins, `0.5/24` and `0.5/48` do not), so **keep the validated unconditional ts16 live
  default**. The conditional knobs remain implemented and opt-in for a future sweep; the Jev
  judge remains a separate, bounded experiment. This is the Option C no-change result, not a
  silent removal of the time stop.

---

## 7. In scope as experiments (not blind defaults)

- **20-minute post-loss cooldown:** user-requested. Implement as `sameDirectionLossCooldownMinutes`
  in both live and backtest (default **20**), with a Settings knob (0 disables). The 6-month
  proxy data says this class of re-entry is profitable in 2026, so expect the cooldown may
  *reduce* net PnL; measure it in the 6-month/full-history backtest and report. If it loses
  money, recommend setting it to 0; the user decides.
- **Win-rate lab (run now, research only):** rr=1.5, partial TP (50% at 1R + remainder 2R),
  high-conviction filter combos (H4/H1 alignment, session, distance, calendar), all on the
  6-month window and a holdout. Report win rate, avg win/loss, PF, expectancy, net, DD.
  **No live TP/RR change until a variant beats the current ts16/rr=2.0 on expectancy and DD.**
- **Partial TP test:** include the 50%-at-1R variant in the win-rate lab; it may improve
  win rate and DD, but the full-history DSR was weaker (0.438), so it is not a default.
- **20m cooldown + conditional time stop interaction:** measure both together, since the
  cooldown changes which trades are available at bar 16.

### 7.1 Deferred / out of scope

- **Distance / exhaustion / regime filters:** stay off; validated negative at scale.
- **Stop widening:** no.
- **TP reduction to raise win rate without validation:** no.
- **LLM direction model:** stay `detector_only`; do not re-enable multi-agent for direction.
- **Bandit:** stays off until at least two primaries actually trade and labeled outcomes exist.
- **Break-even / trailing:** stay off; validated negative at scale.
- **75% win-rate target as a live default:** not until the win-rate lab produces a variant that
  is profitable after costs and survives a holdout. A 70%+ win rate is a different archetype,
  not a parameter tweak.

---

## 8. Jev live exit judge (research + live experiment)

### 8.1 What Jev is

TypeSafe AI's Jev (released 2026-09-15) is a **non-generative decision model**:
you send a `state` (text/JSON) plus typed questions, and it returns structured answers with
calibrated probabilities — `choice`, `score`, or `noul` (yes/no probability). No prose, no
rationale. 70–500 ms, $0.042/M input tokens, output free, 64k context. It is a **semantic
judge**, not a market/time-series model; it only knows what is in the state you send.

“Cannot hallucinate” means the output shape is always valid, **not** that the judgment is
correct. A wrong answer can be well-typed and confident.

### 8.2 Is it a good fit?

**Maybe — as a bounded exit judge, not an oracle.**
- For numeric trade state alone, a small GBM/logistic regression is likely as good, cheaper,
  and easier to calibrate. The existing meta-filter (AUC 0.509) is the cautionary tale.
- Jev's genuine advantage is unstructured context: news headlines, calendar events, macro
  narrative, session context — things a GBM cannot read.
- It must beat two baselines on your own labeled trades:
  1. the simple rule (`current_r >= 0.5` at bar 16);
  2. a GBM on the same numeric features.
- “Trust it” must be earned with calibration: AUC, Brier score, reliability curve, and the
  P&L of a threshold rule. A plausible-looking demo is not evidence.

### 8.3 Access — your existing Vercel AI Gateway key works

Vercel AI Gateway supports Jev through the **TypeSafe-compatible API**:

- Base URL: `https://ai-gateway.vercel.sh/typesafe`
- Endpoint: `POST /v1/systemone`
- Model: `typesafe-ai/jev-1.14.0` (pin this exact snapshot)
- Auth: the existing `AI_GATEWAY_API_KEY` in `backend/.env` (no new key needed)
- Cost: $0.042/M input tokens; output free. A real probe cost **$0.000022**.

**Probe result (2026-10-18):** HTTP 200, `hold.noul=0.46`,
`action=hold_to_tp` (0.64), `close_now=0.28`, `extend=0.08`. The plumbing works; the
judgment is not yet validated. Note the low confidence — that is exactly why we log it.

No new provider account is required. The backend runs locally (MT5 is Windows-only), so the
key must be in `backend/.env`, not only in Vercel; it already is.

### 8.4 Live authority with hard bounds

Jev runs **live from day one** with full exit authority, except for the things that create
unbounded risk:

1. **Allowed actions:** `close_now` (close early), `hold_to_tp` (keep the current SL/TP), and
   `extend` (keep the trade open within the caps). Jev may close a trade at a profit or a loss.
2. **Forbidden:** change lot size, widen/tighten the SL, move the TP, reverse direction, or
   open a new trade. SL/TP and the broker always take precedence.
3. **Early close:** allowed from `exitJudgeMinBars` (default **2 bars = 30 min**) onward, only
   when `close_now` probability **≥ 0.65** and choice `confidence` **≥ 0.65**. Before that, Jev
   may only hold/extend; this prevents the first two bars of noise from closing a trade.
4. **Hold/extend on a profitable trade:** `r_now ≥ exitJudgeProfitFloorR` (default 0.25R),
   `hold.noul ≥ 0.65`, choice `confidence ≥ 0.65`; max `exitJudgeMaxBars` (32 bars = 8h).
5. **Hold a flat/losing trade:** only when `r_now ≥ exitJudgeLossFloorR` (default **−0.5R**),
   `hold.noul ≥ 0.65`, `confidence ≥ 0.65`. Hard loss grace:
   `exitJudgeLossGraceBars` (default **8 bars**) after the base time stop → a losing/flat trade
   can never exceed **24 bars** total. At the grace cap, close regardless. If
   `r_now < −0.5R`, close immediately — do not hold a trade that is already close to the stop.
6. **Base time stop:** at bar 16, if Jev is off/unavailable, use the deterministic conditional
   rule (the P2-1 sweep winner; initially `r_now ≥ 0.5` → extend, else close).
7. **Cap:** no trade may exceed 32 bars (profitable) or 24 bars (flat/losing), whichever
   applies. SL/TP can close earlier.
8. **Fail-safe:** timeout (2s), HTTP error, malformed response, missing key, or low confidence →
   fall back to the deterministic rule and log `judge_error`. Never block the lifecycle loop.
9. **Kill switch:** `exitJudgeMode=off` takes effect immediately (read per cycle, no restart).
10. **Audit:** every call logs `setupId`, `ticket`, `bars_held`, `r_now`, `state` hash,
    `hold_probability`, `action`, `confidence`, `latency_ms`, `cost_usd`, `model`, the action
    taken, and the deterministic rule's counterfactual action.

This is intentionally more permissive than the earlier shadow-first design: you asked for full
authority on demo. The bounds above are the minimum needed to prevent an unbounded hold and to
keep the SL/TP/size invariant. If the live results show Jev holding losers too long, the first
knobs to tighten are `exitJudgeLossGraceBars` (8 → 4) and `exitJudgeLossFloorR` (−0.5 → −0.25).

### 8.5 Implementation

- New `backend/app/live/exit_judge.py`:
  - `ExitJudge` protocol + `JevExitJudge` (httpx, async, 2s timeout);
  - `build_state(...)` compact JSON:
    `symbol`, `direction`, `entry`, `current_price`, `r_now`, `mfe_r`, `mae_r`, `bars_held`,
    `time_stop_bars`, `tp_r`, `sl_r`, `atr`, `atr_percentile`, `rsi14`, `h4_bias`, `h1_trend`,
    `regime`, `session`, `minutes_to_session_close`, `calendar_window`, `spread`, `recent_bars`
    (last 4 OHLC summaries). No news text in v1.
  - questions:
    - `hold`: Noul — “Will this position reach its TP before its SL over the next 16 M15 bars?”
    - `action`: Choice — `close_now` / `hold_to_tp` / `extend`;
  - `decide(...) -> ExitDecision | None` (None = fallback).
- `backend/app/live/lifecycle.py`:
  - call the judge **once per closed M15 bar** from bar 1 to the cap, only when a new bar
    boundary is crossed (`last_judged_bar` per ticket). This matches “every 15 minutes” without
    calling every 5s poll;
  - `live`: apply the decision + bounds; `shadow`: log only, apply the deterministic rule;
    `off`: deterministic rule only;
  - the judge settings are read through a callable/provider so `off` is immediate;
  - the 20m post-loss cooldown is enforced at entry (scheduler), not in the lifecycle.
- `backend/app/db/models.py` (`RiskConfig`):
  - `exitJudgeMode: Literal["off","shadow","live"] = "off"`;
  - `exitJudgeModel: str = "typesafe-ai/jev-1.14.0"`;
  - `exitJudgeMinBars: int = 2`;
  - `exitJudgeMaxBars: int = 32`;
  - `exitJudgeLossGraceBars: int = 8`;
  - `exitJudgeProfitFloorR: float = 0.25`;
  - `exitJudgeLossFloorR: float = -0.5`;
  - `exitJudgeHoldThreshold: float = 0.65`;
  - `exitJudgeCloseThreshold: float = 0.65`;
  - `exitJudgeTimeoutS: float = 2.0`.
- `backend/app/main.py`: wire the judge into `LifecycleConfig`/`LifecycleManager`; reuse
  `AI_GATEWAY_API_KEY` and derive `https://ai-gateway.vercel.sh/typesafe`; add an
  `exit_judge_settings_fn` that reads the current risk config.
- Frontend: add `exitJudgeMode` to `src/api/contract.ts` and the Settings view. Show the toggle
  only when `strategyMethod === "detector_only"`; options `off` / `shadow` / `live`. Keep the
  numeric bounds server-side (not exposed) unless you want an “advanced” panel.
- `.env.example`: `EXIT_JUDGE_MODEL=typesafe-ai/jev-1.14.0`,
  `EXIT_JUDGE_BASE_URL=https://ai-gateway.vercel.sh/typesafe` (optional; defaults in code).
  Reuse `AI_GATEWAY_API_KEY`; no new secret.
- Tests: fake judge returns close/hold/timeout; early close before min bars is ignored; +0.6R
  holds; −0.3R holds within grace; −0.6R closes; losing trade closes at 24 bars; profitable at
  32; thresholds 0.65; `off` restores ts16; `shadow` never changes the exit; immediate toggle.
- Cost: up to 32 calls/trade; ~$0.00003/call; 100 trades ≈ $0.10. Negligible.

### 8.6 How we will judge it (without withholding Jev)

Because Jev runs live from day one, we log **both** the Jev decision and the deterministic
rule's decision for every decision point. That gives a free counterfactual: for each trade, we
know what ts16/the +0.5R rule would have done vs what Jev did. After 50–100 trades, compare:

- average R and total R of Jev-extended trades vs the rule;
- how often Jev extended a trade that later hit TP vs later hit SL;
- calibration: when Jev says 0.7, did the trade reach TP ~70% of the time?
- drawdown/MAE of Jev-extended trades (the cost of holding longer).

If Jev does not beat the rule, set `exitJudgeMode=off` and keep the deterministic conditional
time stop. A negative result is a valid outcome.

### 8.7 Risks

- External dependency / rate limits / model version drift (pin `typesafe-ai/jev-1.14.0`).
- Overconfidence; no rationale; can be wrong with high confidence.
- The state may be insufficient; a GBM may beat it.
- Holding longer increases MAE and give-back risk; the 32-bar cap and profitable-only rule bound
  it, but do not remove it.
- Do not let Jev choose entries or size; exit judge only.

---

## 9. Decisions resolved

- Sizing: Option A — `maxPositionPct=150`, `riskPerTradePct=0.5`.
- Jev authority: full exit authority within §8.4 — close early, hold, or extend; no SL/TP/lot
  changes; losing/flat holds capped by grace; thresholds 0.65/0.65; every M15 bar; price +
  indicators + calendar inputs; model pinned `typesafe-ai/jev-1.14.0`; immediate `off` toggle.
- Jev early close: allowed from the **end of bar 2** (30 min).
- Jev loss grace: **8 bars after bar 16 → 24 bars total**, only while `r_now ≥ −0.5R`; below
  −0.5R, close immediately.
- Conditional time stop: Option C — run the threshold sweep first, then set the default.
- Weekend: Option A — 20:30 flatten / 20:00 Friday cutoff.
- Slippage: Option A — 20 points adverse-only.
- Decision log: every scan/decision, 180-day TTL.
- Release: **`main` only**, one release, all items, full suite before push.
- Post-loss cooldown: **20 minutes on by default**, same direction, after a loss; Settings knob
  0–120 (0 disables). The data says it may reduce 2026 PnL; measure and keep the knob.
- Win-rate lab: **run and ship only if a variant clears the gates** (beats ts16/rr=2.0 on
  expectancy, PF and DD, survives the holdout); otherwise keep the current configuration. No
  separate report is required — the numbers go in the commit/plan.
- Plan file: commit and push now, before implementation.

---

## 10. Win-rate lab (run now — ship only if it clears the gates)

**Status:** in scope for this release as a **ship-if-passes** workstream. Run the variants on the
6-month window and a holdout; ship a variant only if it beats the current ts16/rr=2.0 on
expectancy, profit factor and max DD and survives the holdout. Otherwise keep the current
configuration. No separate report is required; log the numbers in the commit/plan.

**Reality check:** 75% win rate is not a realistic target for a 2R trend-following detector.
The 6-month sweep (§2.2) shows the trade-off directly: 70.4% win at rr=0.5 loses $3.5k; 46.9%
win at rr=2.0 makes $73.7k. A 75% win rate would require a TP below ~0.33R, which is
break-even before costs.

**What we can test without breaking the current strategy:**
1. **rr=1.5** — 50.3% win, +$53.5k, PF 1.42. The least-costly way to a ~50% win rate.
2. **Partial TP (50% at 1R, remainder to 2R)** — smoother equity, lower DD; not necessarily a
   higher trade win rate because the remainder can lose.
3. **High-conviction filter on top of rr=1.5** — H4+H1 alignment, session, distance-from-extreme,
   news window. Target 55–60% win with positive net, not 75%.
4. **Meta-label filter** — train a P(win)/P(TP-before-SL) model on the decision log + historical
   trades; require OOS AUC > 0.55 and calibration; shadow first.
5. **Separate high-win-rate scalper** — only if 75% is a hard product requirement; a different
   archetype with a sub-0.5R TP, strict costs, and tail-risk controls. Prototype separately; do
   not force it onto this detector.

**Success metric:** expectancy, profit factor, net PnL, max DD — not win rate alone. A 45–50%
win rate with PF > 1.3 is a good trend-following result.

**Result (2026-10-18) — no variant cleared the gate, keep rr=2.0:**
- 6-month payoff sweep (ts16): rr=0.5 70.4% win / −$3,493; rr=0.75 61.7% / −$3,460;
  rr=1.0 55.5% / +$21,228; rr=1.5 50.3% / +$53,485; **rr=2.0 46.9% / +$73,725**.
- Partial TP (50% at 1R): full-history DSR 0.438 vs the baseline; smoother equity but not a
  higher-expectancy default, so it stays a lab variant.
- High-conviction filters (failed-low/high, structure, distance-from-extreme, tested levels,
  regime): validated negative at scale — the 1.0 ATR distance filter cuts 6-month net from
  $73.7k to $34.8k, and the others collapse the sample. H4/H1 alignment is already the
  detector's bias/level gate.
- **Decision:** keep `riskReward=2.0`, no partial TP, no new entry filter. The 70–75% win-rate
  target requires a different archetype; do not ship a lower-expectancy variant to hit it.

---

## 11. Self-improving system — why it is off, how to activate

**Why it is off**
- The Phase-4 meta-filter was trained (3,115 rows, 22 features) and got OOS AUC **0.509** vs
  ~0.508 shuffled — no usable edge. It ships inert (`metaFilterMode="off"`).
- The Phase-7 bandit is built but off (`primaryWeightMode="off"`); it needs at least two
  primaries actually trading and labeled outcomes. Only one primary trades today.
- The regime/exhaustion gates were validated negative at scale and stay off.
- `detector_only` bypasses the LLM pipeline, so no agent logs/features are produced. The
  meta-filter's live feature feed is empty, and the bandit has no `primary_weights` document.
- This was deliberate: “default to today's behavior; opt in only when validated.” The system is
  not self-improving because it has no live labeled data and no validated model.

**How to activate (incremental, honest)**
1. **Now:** decision log (P1-2) — every setup, features, outcome. This is the prerequisite.
2. **After 100–200 trades:** train a meta-label model with purged walk-forward; require OOS
   AUC > 0.55 + calibration. Run in **shadow** (score but do not trade) for 50 trades.
3. **Then:** enable as a filter/size multiplier only if the shadow confirms; start with a small
   weight; keep the deterministic baseline as control.
4. **Bandit:** define at least two primaries that actually trade (`trend`, `range_fade`), feed
   labeled outcomes, refresh monthly. Until then, keep it off.
5. **Monthly review script:** rolling 50-trade expectancy/PF by feature bucket; flag
   degradation. This is “self-awareness” before “self-modification.”
6. **Do not** re-enable the LLM for direction; the detector baseline is the validated path.
   Jev is an exit judge, not a direction model.

**What is safe to toggle right now (your “if there’s anything, go ahead”)**
- `maxPositionPct` 10 → 150 and `riskPerTradePct` → 0.5 (P0-3). This is the biggest measurement
  fix; without it the test is at 1/50th size.
- Conditional time stop (P2-1) — but choose the default from the sweep (Option C), not blindly.
- `exitJudgeMode=live` (Jev, §8.4) after the settings toggle exists.
- Directional entry slippage 50 → 20 points (P1-1).
- Decision log (P1-2).
- 20-minute post-loss cooldown (P1-3) — user-requested; measure it, and expose a Settings knob.
- **Do not toggle:** `metaFilterMode`, `primaryWeightMode`, `regime_gate_enabled`,
  `trailingStopEnabled`, `break_even_at_r`, `allow_longs`, distance/exhaustion filters. All are
  either unvalidated or validated negative at scale. `partial_tp_*` is a lab variant, not a
  default.

---

## 12. Implementation order and verification gates

| Order | Item | Files | Gate |
|---:|---|---|---|
| 1 | P0-1 weekend flatten | `db/models.py`, `live/lifecycle.py`, migration script | tests + config check |
| 2 | P0-2 actual-bar time stop | `live/lifecycle.py`, tests | gap replay test |
| 3 | P0-3 sizing migration | `scripts/migrate_risk_config.py`, `main.py`, tests | dry-run lots ≠ 0.02 |
| 4 | P1-1 directional slippage | `live/orders.py`, tests | 0.50 adverse → skip |
| 5 | P1-2 decision log | `db/models.py`, `db/repositories.py`, `live/scheduler.py`, tests | 96 rows/day |
| 6 | P1-3 20m post-loss cooldown | `live/scheduler.py`, `backtest/bt_strategy.py`, `db/models.py`, Settings, tests | 6m/full-history impact report |
| 7 | P2-1 conditional time stop (Option C) | `strategy/params.py`, `backtest/bt_strategy.py`, `live/lifecycle.py`, `main.py`, tests | sweep + full-history winner |
| 8 | P2-2 Jev live (full authority, bounded) | new `live/exit_judge.py`, lifecycle, `db/models.py`, frontend, tests | live + counterfactual log; `off` restores ts16 |
| 9 | P3 win-rate lab (ship-if-passes) | sweep scripts, decision log | beats ts16/rr=2.0 on expectancy/PF/DD + holdout; else keep current |

**Release:** one release, all items, committed and pushed to **`main`** after the full suite.
The plan file is committed first (this commit), then implementation follows.

**Global verification (backend):**
`uv run pytest -q` · `uv run ruff check app tests` · `uv run ruff format --check app` ·
`uv run mypy app`.

**Rollback**
- Each fix is independently revertible. Config migrations write an audit row; keep the old
  values in the reason text. The conditional time stop is config-gated (its hold knob `None`
  restores ts16 exactly). Jev is a Settings toggle (`off` restores ts16 immediately). The 20m
  cooldown is a Settings knob (0 disables).

---

## 13. Success criteria

- P0: no weekend-held positions; live time-stop bar count matches the backtest; live lots are
  risk-sized (not 0.02) at the chosen risk budget.
- P1: adverse entries > 20 points are skipped; every detector-only setup has a persisted row
  with an outcome.
- P2: conditional time stop improves or matches ts16 on net, DD, and expectancy on 6 months and
  full history; otherwise keep ts16.
- Jev: live runs with the §8.4 bounds; every call is logged with the deterministic
  counterfactual. After 50–100 trades, Jev must beat the rule on R/PF without worsening DD;
  otherwise set `exitJudgeMode=off`.
- 20m cooldown: measure the 6-month/full-history impact; if it reduces net PnL, recommend 0.
- Win-rate: ship only if a variant beats ts16/rr=2.0 on expectancy, PF and DD and survives the
  holdout; otherwise keep the current configuration. Do not ship a lower-expectancy variant just
  to raise win rate.
- Self-improvement: decision log live; meta/bandit remain off until the gates above are met.
