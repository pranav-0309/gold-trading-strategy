# Glossary — domain vocabulary for this repo

> Audience: an agent new to `gold-trading-strategy`. Every term below is defined **as this code
> uses it**, not as generic finance defines it. Citations are `path:line` (repo-relative) or the
> doc that establishes the meaning. Companion docs: `docs/agent/architecture.md` (map),
> `docs/agent/strategy.md` (method selectors, parity), `docs/agent/backtesting.md` (harness),
> `docs/operations/broker-facts.md` (broker ground truth).

---

## 1. Instruments & broker

| Term | Meaning in this repo |
|---|---|
| `XAUUSD-VIP` | The **only** gold symbol on this broker (`backend/app/settings.py:60`). Plain `XAUUSD` does not exist here; digits 2, point `0.01`, contract size 100.0 (1.0 lot = 100 oz) — `docs/operations/broker-facts.md:22`. |
| `USDX.` | The US Dollar Index CFD, **trailing dot is part of the name** (`settings.py:63`). Hidden by default: `symbol_select` before use (`broker-facts.md:23`). `USDX` (no dot) is an SGI ETF and `DX` is Dynex — different instruments (`broker-facts.md:24-25`). |
| VT Markets demo | Broker `VT Markets (Pty) Ltd`, server `VTMarkets-Demo`, account `1147396`, **hedging** mode, demo only (`broker-facts.md:9-11`). |
| M5 / M15 / H1 / H4 | Bar timeframes. The **detector uses only H4 (bias), H1 (levels), M15 (trigger)** (`backend/app/strategy/detector.py:1`); the live loop polls exactly `("M15","H1","H4")` — M5 is deliberately not polled (`backend/app/live/scheduler.py:120`). M5 exists in history/backfill only. **H4 is broker-owned**: the tick aggregator emits M1/M5/M15/H1 only (`backend/app/market/aggregator.py:42-44`) and MT5 is the single H4 writer — H4 bars sit on the server's 4h anchor (21/01/05/09/13/17 UTC on this GMT+3 server), **not** the UTC 00/04/08 grid; the live loop persists newly-closed polled H4 (`backend/app/main.py:779-783`), and `scripts/purge_aggregator_h4.py` is the one-off cleanup for the legacy UTC-grid rows. |
| point vs USD | `point = 0.01` USD of price on `XAUUSD-VIP`; 1 point = $1.00 per 1.0 lot (contract size 100). The measured spread of 0.275 USD = 27 points (`broker-facts.md:50,66`). Costs are always quoted in **USD** in code (`CostConfig.spread_usd`, `backend/app/backtest/costs.py:58-60`). |
| history depth | Broker bar depth measured 2026-09-14: M5 100 000 bars (from 2025-04-21), M15 60 574 (2024-02-20), H1 15 156, H4 3 968 (`broker-facts.md:28-35`). `MaxBars=100 000` caps a single `copy_rates_from_pos` — page in chunks < 100k, 60k is reliable (`broker-facts.md:15`). |
| spread | Measured **0.275 USD** median (27 points) — `DEFAULT_SPREAD_USD` (`backend/app/backtest/costs.py:31`; `broker-facts.md:66`). A *measured fact*, not an estimate. |
| slippage | `DEFAULT_SLIPPAGE_USD = 0.10` USD/side — a **conservative ESTIMATE**, not a measurement: close-side measured 0.00 (15/15 deal/order pairs), entry-side is unobtainable from MT5 history (market-order deals carry `price_open = 0.0`) (`backend/app/backtest/costs.py:8-13,32-37`; `broker-facts.md:51-52,58`). |
| commission | Measured **0.00 USD/deal** — the broker charges none (`backend/app/backtest/costs.py:14-16,41-43`; `broker-facts.md:53`). |
| swap | Charged only on legs held through rollover (2.24 USD per 1.0 lot measured) — informational, handled by the scheduler (`backend/app/backtest/costs.py:17-18`; `broker-facts.md:54`). |
| broker clock | MT5 server timestamps are **GMT+3**, not UTC; the worker shifts on ingress via `MT5_SERVER_UTC_OFFSET_HOURS` so bars/ticks/deals all share true UTC (`broker-facts.md:41`). |

## 2. Strategy terms

| Term | Meaning in this repo |
|---|---|
| setup | An accepted candidate: `Setup(direction, bias, trigger_price, atr_at_trigger, reasons, touched_level)` (`backend/app/strategy/detector.py:119`). A *setup* is a signal, not a position. |
| trigger bar | The **last closed M15 bar** the detector reads. A forming bar is vetoed with reason `forming-bar` (`detector.py:320`). Bars are Unix **seconds at open**; ticks/positions are **milliseconds** (`backend/app/db/models.py:16-17`). |
| bias | The H4 trend side: EMA-20 vs EMA-50 over the last two closed H4 bars → `long` / `short` / `neutral` (`detector.py:163-180`). Neutral reasons: `ema-cross`, `ema-separation`, `price-vs-ema-fail` (`detector.py:80-85`). |
| level touch | The M15 trigger close is within `level_touch_atr` (0.25) × M15 ATR of an H1 level — fractal-2 swings over 60 bars **plus** every 10 USD round number (`detector.py:183-202`; `backend/app/strategy/params.py:78-80`). With `reject_near_level_entries=True` only *tested* swings (≥2 touches) qualify, bare round numbers are dropped (`detector.py:20-22`). |
| wick rejection | Candle predicate: wick ≥ `wick_fraction` (0.40) of the bar range **and** close in the opposite half (`detector.py:348-353`; `params.py:81`). |
| RSI zones | Long `[45, 70]`, short `[30, 55]`, inclusive (`params.py:74-77`; `detector.py:342-347`). |
| EMA separation | `|EMA_fast − EMA_slow|` on H4; below `ema_min_separation_atr` (0.05) × H4 ATR ⇒ neutral `ema-separation` (`detector.py:173`; `params.py:72`). |
| ATR | Wilder ATR(14) on M15, computed at the trigger bar (`detector.py:327`; `params.py:82`). **One source of truth:** `StrategyParams.atr_period`; `RiskConfig.atrPeriod` is dropped on load (`backend/app/db/models.py:128-134`). |
| regime | Causal classifier → `trend` / `range` / `high_vol_event`, precedence HIGH_VOL_EVENT > TREND > RANGE (`backend/app/strategy/regime.py:12,27-32`). The gate is **off by default** (`params.py:180`); a `range` verdict whose detail is `insufficient-data` is inert (`detector.py:449-460`). |
| counter-trend structure break | Optional path: a counter-bias bar may fire instead of `wrong-bias` when the trend's own extreme stopped extending (§1.3 failed-low/high). Reason `counter-trend-structure`; knobs `counter_trend_enabled` (shipped off; overlaid per scan from `RiskConfig.counterTrendEnabled`) — its exhaustion window uses `require_new_low_bars`/`require_new_high_bars` and falls back to `atr_period` when unset, so the switch works on defaults (`detector.py:297-316,374-405`; `params.py:197`). |
| exhaustion filters | Three default-off gates, applied **bias-first** to a trend-aligned candidate: **X** = `min_distance_from_extreme_atr` → `too-close-to-extreme`; **M** = `require_new_low_bars`/`require_new_high_bars` → `no-new-extreme`; **K** = `max_consecutive_higher_lows`/`max_consecutive_lower_highs` → `structure-reversal` (`detector.py:44-61,396-407`; `params.py:111-130`). |
| session bands | `SessionRsiBand` — a per-`(session, side)` RSI zone that **replaces** the global zone for the trigger bar's session only (`params.py:33-62`; `detector.py:140-160`). |
| long/short book | Which directions the system may trade: `allow_longs` (default `True`; `False` ⇒ `long-disabled`, checked after the level/counter-trend stages and before the RSI/rejection failure reasons — a counter-trend short is not suppressed) (`params.py:158`; `detector.py:406-411`), overlaid **per scan** from `RiskConfig.allowLongs` — no restart (`scheduler.py:795-813`); `refuse_same_direction` (`live/scheduler.py:326`), `perDirectionOpenRiskCapPct` (`backend/app/db/models.py:227`). The strategy is **measurably short-biased** (longs 16% of trades, pooled net ≈ −$0.6k vs shorts ≈ +$32k) and the shipped policy is *accept and document the bias, do not change defaults* (`params.py:146-155`). |
| session transition (`st-*`) | The opt-in **second live strategy**: one trade per broker day, entered at `entryTimeBroker` + 10 min (broker clock; live plan 08:40) and closed at `exitTimeBroker` (live plan 09:15) (`backend/app/session_transition/`; `docs/plans/2026-10-27-0830-fixed-pip-tp-review.md`). Direction is the 10-minute body, or the **Jev entry judge** when `entryJudgeMode="live"` (answer `LONG`/`SHORT`/`NO_TRADE`; it replaces both the side and the body filter, and any failure skips the day). Stop/target are `slPips`/`takeProfitPips` (1 pip = $0.01) when set, else `slAtrMultiple × ATR` / `takeProfitR × stop`; the live plan uses TP 872 / SL 300 pips with the time exit, whichever first. Decision rows carry `setupId` = `ST@<YYYY-MM-DD>` with reason `st-filled` / `st-skip`; skip gates: `no-data`, `flat-open`, `bad-atr`, `bad-quote`, `judge-no-trade`, `judge-unavailable`, `loop-halted`, `error`, or the vetoing gate name (`open_risk`, `portfolio_heat`, `daily_loss`, ...). Judge days also write `entryJudgeMode/Direction/Confidence/Reason/Model/PromptHash`. Trades/legs are tagged `method="session_transition"` — deliberately **not** a `StrategyMethod` — and are excluded from the live Jev **exit** judge, so they end only at TP, stop or the time exit. The session field comes from the UTC classifier, so a 05:40 UTC entry is labelled `asian`; the `06:30 ST` badge, not the session label, identifies the strategy. |

## 3. Methods & decision layers

| Term | Meaning in this repo |
|---|---|
| `StrategyMethod` | The four-value `Literal` `"multi_agent" \| "forecaster_only" \| "detector_only" \| "fixed_fusion"` (`backend/app/db/models.py:101`, semantics at `:93-99`). It selects the **decision core** (who decides direction) — never the detector rules, risk gates, or SL/TP spine. |
| `detector_only` | **Shipped default** (`db/models.py:176`): the detector owns direction, entry, stop, target; no LLM runs at all. |
| `multi_agent` | Legacy LLM decider: technical ∥ forecast ∥ macro → trader → risk (`backend/app/agents/graph.py:1-8`). Selectable but **non-default**; its LLM-chosen direction still needs validating against the detector bias (`db/models.py:95-97`). |
| `fixed_fusion` | Deterministic rule of record: the bias direction must be agreed by **≥2 of {technical, macro}** (neutral abstains, never counts) and the forecast must not contradict it; the LLM trader's `pass` is a veto. Reason vocabulary `fusion-trade / -no-bias / -no-consensus / -forecast-contradiction / -trader-veto` (`backend/app/agents/fusion.py:28-37,69-112`). In backtest the seats are **proxies** (bias = technical, calendar = macro abstains) so the min-agreement collapses to 1 (`fusion.py:76-83`). |
| `forecaster_only` | Direction = TimesFM terminal point-path move vs the fixed threshold X = 0.075 % (`fusion.py:93`). Harness verdict: **"Method B NOT supported"** (12-bar hit-rate 0.478, Wilson-95 lower bound 0.292, expectancy on 7 trades) — it exists to be measured, not shipped (`fusion.py:44-56`). |
| analyst nodes | The four LLM seats: **technical** (`direction: long\|short\|neutral`), **forecast** (`up\|down\|flat`), **macro** (`sentiment: bullish\|bearish\|neutral`), **trader** (`decision: trade\|pass`, direction, confidence, rationale) — schemas in `backend/app/llm/prompts.py:63-88`. Every seat is **veto/filter-only**: no LLM may set direction, entry, SL, TP, or lots (`llm/prompts.py:48-60`; `fusion.py:1-17`). |
| fusion | `app/agents/fusion.py` — the deterministic decision core shared by graph + backtest. If the written rule and an LLM's prose disagree, **this file wins** (`fusion.py:3-7`). |
| Jev exit judge | Bounded LLM exit manager (TypeSafe System One, pinned `typesafe-ai/jev-1.14.0`) that may `close_now` / `hold_to_tp` / `extend` but never changes lots/SL/TP (`backend/app/live/exit_judge.py:1-7,27-33`). `exitJudgeMode` = `off` (deterministic time stop) / `shadow` (log only) / `live` (apply) (`db/models.py:230`). Bounds: `min_bars 2`, `max_bars 32`, loss floor −0.5 R, profit floor +0.25 R, thresholds 0.65 (`exit_judge.py:53-63`); the loss floor is **model-independent** — enforced before the judge fallback, so a gateway outage never disables it (see `loss-floor` in §4). |
| abstention | A seat returning neutral/none **does not count as a vote** (`fusion.py:28-30`); a trader's `pass` is a veto (`fusion.py:37`). The "no trade" outcome is `pass`, distinct from `veto` (a gate trip). |
| provenance flags | `EquityPointDoc.provenance` = `"live"` (tick-fold write) or `"reconciled"` (broker-truth write), `None` = pre-Phase-5 doc ⇒ treat as unknown (`db/models.py:438-451`). Trade-level: `TradeDoc.method` (which method produced it), `externallyOpened` (adopted, not ours) (`db/models.py:394-397`). Run-level: `provenance.method`, `config_hash`, `duplicate_of`, `holdout`, `oos`. |

## 4. Risk & exits

| Term | Meaning in this repo |
|---|---|
| R multiple | `pnl / (lots · |entry − initialSl| · contract_size)` — measured against the **entry-time** stop, which is frozen in `initialSl` so a trailing/break-even move never rewrites history (`db/models.py:374-380`; field `rMultiple` `:367`). |
| SL / TP | Stop distance = `ATR × atrSlMultiplier` (1.5); target distance = `SL × riskReward` (2.0) — `backend/app/risk/engine.py:62,67`. Long: stop below, target above; short mirrored. |
| ATR SL multiplier | `RiskConfig.atrSlMultiplier` (default 1.5) — how many ATRs the stop sits away (`db/models.py:161`). |
| risk_reward | `RiskConfig.riskReward` (default 2.0) — target expressed in stop multiples (`db/models.py:162`). |
| break-even | At `break_even_at_r` (default `None` = legacy 1.0 R) the stop moves to entry ± `breakEvenBufferPoints` (10 points) (`params.py:91`; `db/models.py:164`; `backend/app/risk/trailing.py:9-20,61-70`). |
| partial TP | `partial_tp_fraction` + `partial_tp_at_r` bank a fraction at an R level, the remainder runs to the original TP/SL (`params.py:92-93`). Both must be set together or validation fails (`params.py:240-255`). |
| time stop (`ts16`) | Close a still-open position after **16 closed M15 bars** at the bar close (`params.py:100`); live mirrors it via `LifecycleConfig.time_stop_bars` (`backend/app/main.py:235`). Shipped default: ts16 nearly tripled net PnL in the exit sweep (`params.py:94-100`). |
| conditional time stop | At the base deadline, **hold** only if current R ≥ `time_stop_hold_min_r`, else close; a held trade gets one extended deadline `time_stop_extended_bars` (`params.py:101-110`; `exit_judge.py:340-363`). Both `None` reproduces unconditional ts16 exactly. |
| trailing | ATR trail at `atr_trail_multiplier` (2.0) behind the favourable excursion; ratchets only in the favourable direction, never loosens (`trailing.py:11-13`; `db/models.py:163`). |
| give-back / near-target exit | `tpGivebackArmR` arms once price is within X R of TP; `tpGivebackR` then market-closes on a retracement from the best print. TP is **broker truth** (`position.tp`, frozen leg only as fallback); risk is the fill-based entry-to-initial-SL distance. Runs on **every 5s poll**, skipped for ST legs; both `None` = disabled; resolves at wiring (restart) (`db/models.py:226-231`; live `LifecycleConfig.tp_giveback_*`, `backend/app/live/lifecycle.py:1460-1506`; close reason `tp-giveback`). |
| loss-floor close | Hard exit floor at `exitJudgeLossFloorR` (−0.5 R): a position whose current R falls below it is market-closed and the leg records `closeReason="loss-floor"` — distinct from `exit-judge` since 2026-10-26 (`lifecycle.py:829-833`; computed at `:724`). It is enforced inside `apply_decision` **before** the judge fallback (`exit_judge.py:309-313`), so a gateway outage (or a judge returning nothing) never disables the floor. Evaluated per **closed M15 bar** — up to one bar late, longer through the 21:00–22:00 UTC rollover gap — and **NOT applied when `exitJudgeMode="off"`** (or when no judge client is wired): the floor lives in the judge block (`lifecycle.py:696-704`), so mode `off` keeps the pure deterministic time stop. One of the lifecycle close reasons (`time-stop`, `loss-floor`, `exit-judge`, `tp-giveback`, `weekend-flatten`, `kill-switch`, `broker-close`, `unknown-exit`). |
| Kelly fraction | `kellyFraction` (0.25) = fraction of full Kelly used; effective risk pct = `min(riskPerTradePct, kelly_pct)` (`db/models.py:264`; `risk/engine.py:325`). `kellyFromPwin` derives it from the meta-filter's P(win) (`db/models.py:217-221`). Kelly is **backtest-only in practice** (live's `GateSnapshot.kelly_pct` is never set). |
| notional cap | `maxPositionPct` (150) — a **catastrophe guard, not a sizing lever**; its bound is 200 because a risk-based size can exceed 100% notional on gold (`db/models.py:139-146,266-270`; gate 6 `risk/engine.py:456-466`). |
| max open positions | `maxPositionsPerSymbol` (risk layer, per symbol, `None` = unlimited) (`db/models.py:228-230`; `risk/engine.py:488-502`) and the scheduler's global `max_open_positions = 1` (`live/scheduler.py:321`). |
| cooldown | Two different things: **drawdown cooldown** — `coolingOffHours` (24) after a 5% drawdown trip, latched in `RuntimeStateDoc.drawdownCooldownUntil` (`db/models.py:262,483-489`; `risk/engine.py:72-94,262-275`); **same-direction post-loss cooldown** — `sameDirectionLossCooldownMinutes` (20), opposite direction always allowed (`db/models.py:149-153`; `backend/app/live/cooldown.py`). |
| weekend flat | Friday flatten at `weekendFlatTimeGMT` ("20:30 Friday" — before the 21:00 market close) (`db/models.py:155-158`; `risk/session.py:109-115`). |
| Friday cutoff | No new entries after `fridayEntryCutoffGMT` ("20:00") until `sundayReopenGMT` ("22:05") (`db/models.py:159-160`; `risk/session.py:73-87`). |
| rollover | 21:00–22:00 GMT is **hard-blocked, non-configurable in v1** (`risk/session.py:5,23-24,49-53`). It is also its own trading session label (`risk/session.py:26,64-65`). |
| news window | An explicit `BlockedWindow(start, end, reason)` list evaluated before entry; the calendar feed supplies it (`risk/session.py:29-36,90-106`). Empty by default. |
| six risk gates | Fixed order, first trip wins: 1 paused → 2 daily-loss 4 % (halt) → 3 drawdown 5 % (cooldown) → 4 open-risk 3 % → 5 session filter → 6 max notional (`risk/engine.py:8-11,238-466`). Optional post-gates: per-direction risk, portfolio heat, max symbol positions (`risk/engine.py:468-502`). |

## 5. Backtest & statistics

| Term | Meaning in this repo |
|---|---|
| run | One document in Mongo `backtest_runs`; lifecycle `queued → running → complete \| failed \| cancelled` (`backend/app/backtest/runner.py:1-7`; `backend/app/db/collections.py:23`). Error codes: `NO_BARS`, `INSUFFICIENT_HISTORY`, `VALIDATION`, `INTERNAL` (`runner.py:60-61`). |
| method | `BacktestParams.method` (`runner.py:185`) — stored twice: in `params` and in `provenance.method`. |
| params snapshot | The run's `strategyParams` sidecar — the exact `StrategyParams` instance used, so the run is replayable (`runner.py:1026`; hashed at `:259-281`). |
| dedup hash | `config_hash` = SHA-256 over canonical JSON of params + costs + **full** `StrategyParams` (`runner.py:259-281`). A prior completed run with the same hash ⇒ `provenance.duplicate_of = <prior id>` and the run is excluded from corpus counts (`runner.py:1012-1020,799-822`). |
| warmup | Extra bars fetched *before* the run window so indicators are defined: H4 `max(ema_slow+1, regime floor)`, H1 `level_lookback`, M15 `max(rsi_period, atr_period)+1`, minus 4 days for weekends (`backend/app/backtest/warmup.py:31-84`). Only M15 inside the window is evaluated. |
| holdout | One **fixed** calendar window, `2026-07-01 .. 2026-12-31` UTC — never a fraction of the requested range, so shrinking `dateTo` cannot hide it (`runner.py:248-256,327-340`). If the run never reaches it: `holdout.available=false`, `reason="run window excludes the fixed holdout"` — never silently relabelled. |
| CPCV | Combinatorial Purged Cross-Validation: one fold per size-`k_test` combination of contiguous groups ⇒ `C(n_groups, k_test)` folds (`backend/app/backtest/validation.py:127-166`). `cpcv_paths` = `C(n_groups-1, k_test-1)` full time-ordered OOS arrays (`:207-235`). Purge is by **label span overlap**, not bounding box (`:71-91`). |
| PBO | Probability of Backtest Overfitting via CSCV over an (n_configs × n_paths) matrix; returns a value in [0,1], higher = more overfit risk (`validation.py:371-419`). |
| DSR | Deflated Sharpe Ratio (Bailey & López de Prado): a **probability in [0,1]** that the observed Sharpe survives the null after accounting for `n_trials` and the null SR0 (`validation.py:293-334`). |
| OOS | Out-of-sample: the CPCV path equity curves; `oos_distribution` returns terminal percentiles (p5/p25/p50/p75/p95) and per-path max drawdown (`validation.py:492-532`). |
| P5 maxDD | The 5th-percentile outcome, not the mean: OOS P5 of per-path max drawdown (`validation.py:520`) and, in the Monte-Carlo risk gate, the **P95 max drawdown** (`backend/scripts/mc_risk.py:7,160-164`). Selection must use the tail, not peak PnL. |
| ruin probability | Fraction of bootstrap paths where equity ever ≤ 0 (`mc_risk.py:158`). Shipping gate: **P95 maxDD < 30 % and ruin < 1 %** (`mc_risk.py:7,196`). |
| expectancy | Mean net PnL per trade (net ÷ total) — reported in sweeps, not in the contract (`backend/scripts/sweep_sessions.py:130`). |
| profit factor | Gross profit ÷ gross loss from **closed-trade USD PnLs**; breakeven trades are excluded from both totals (`backend/app/backtest/stats.py:11-15,161-165`). |
| MAE / MFE | Maximum adverse / favourable excursion of a trade, in USD (`db/models.py:371-372`); the live engine persists the trailing high-water mark so a resumed leg does not understate MFE (`backend/app/live/lifecycle.py:29-36`). |
| breakeven | A trade whose |PnL| ≤ its own round-trip cost is **breakeven**, never forced into win/loss; win-rate divides by all trades, payoff and profit factor exclude breakevens (`backend/app/backtest/stats.py:108-112,151-165`). |
| parity | The invariant that the same closed bars produce the same direction, size and exit geometry in backtest and live (`docs/agent/strategy.md` §6). Enforced by `tests/test_live_parity.py`, `tests/test_backtest_parity.py`. |
| single-flight | **One active backtest and one active pipeline run at a time** — a second start raises `ConcurrencyBusy` → HTTP **409**. By design, not a bug (`runner.py:3-7`; `db/models.py:490-496`). |

## 6. Self-improving system

| Term | Meaning in this repo |
|---|---|
| meta-labeling | A second, binary model over setups the frozen primary already generates, maximising **precision** (take/skip). It may only scale size or reject — never direction, entry or exit (`backend/app/meta/model.py:1-8,25-26`). |
| triple-barrier | The label scan: profit target touched first → label 1 (pessimistic SL tie-break); vertical barrier 8 M15 bars (`meta/model.py:44`; builder `scripts/build_meta_dataset.py`, `docs/strategy/improvement/06-IMPLEMENTATION-REPORT.md:55`). |
| LightGBM artifact | `backend/data/meta/meta_model.pkl`, loaded lazily and cached (`backend/app/meta/service.py:34,49-71`). A missing/corrupt artifact ⇒ `p_win` is `None` ⇒ an **active** mode fails closed (size 0) — never a crash (`meta/service.py:102-114`). Wrapper falls back to `GradientBoostingClassifier` when lightgbm is absent (`meta/model.py:16-18,93-99`). |
| bandit / Thompson sampling | Non-stationary Thompson bandit over a fixed arm set: a per-arm Beta posterior, one draw per refresh, weights renormalised (`backend/app/bandit/thompson.py:1-17,108-111,146-150`). `decay=1.0` = hard sliding window; `<1` geometrically discounts older outcomes. |
| primary weights | The three fixed arms — `trend` / `range_fade` / `event_fade` — mapped from the regime (`backend/app/bandit/primary.py:19-38`). **Cold arms** (fewer than `min_observations`) are excluded from sampling and held neutral so an unproven primary is never sized up (`thompson.py:114-143`). Persisted in the `primary_weights` singleton (`db/models.py:498-516`). |
| shipped inert | The meta-filter and the bandit are **built and switched off**: `metaFilterMode="off"` (`db/models.py:203`), `primaryWeightMode="off"` (`db/models.py:239`), and no production caller supplies a `p_win` or `primary_multiplier`. Measured reason: meta OOS AUC **0.509 vs ~0.508 shuffled** — no edge with the (empty) live feature set (`06-IMPLEMENTATION-REPORT.md:57-59,99-101`). |

## 7. Data & observability

| Term | Meaning in this repo |
|---|---|
| `agent_logs` | One row per LLM agent call: run id, agent, input, output, latency, model (`db/models.py:454-464`; collection `db/collections.py:17`). `detector_only` writes **none** — its audit trail is `setup_decisions`. |
| `setup_decisions` | One row per **live M15 scan** — setup or no-setup — carrying bias, direction, trigger price, ATR, session, regime, RSI (now actually filled — the detector's trigger RSI, whenever it computed one), the matched H1 level `touchedLevel` (setup rows only), and later the trade outcome (R, MFE, MAE, close reason; see `loss-floor` in §4) (`db/models.py:456-494`); `decisions.py` maps the values, `scheduler.py:1153`/`:1173` feeds them. `setupId` = `M15@<trigger_ms>`, or `scan@<ts>` when no setup fired; TTL 180 days (`db/collections.py:121-128`). **No UI/API surface** (no contract type, no route) — query Mongo directly. |
| decisions | The in-memory per-cycle decision ring in the live scheduler (`MAX_RECORDS = 5000`), with cumulative `skip_counts` on `GET /api/loop/status` (`live/scheduler.py:125-133`). Skip reasons are a closed vocabulary (`live/scheduler.py:134-163`). |
| audit trail | Two layers: the per-trade `lifecycle` array (open/modify/close/adopt/reconcile/note with actor, price, sl, tp) (`db/models.py:337-352`) and the `setup_decisions` rows. The broker owns truth; the database is the audit mirror (`live/lifecycle.py:3-5`). |
| provenance | Where a row came from: `live` vs `reconciled` equity points, `provenance.method` on runs, `duplicate_of` on duplicate runs, `truncated`/`errors` on backfill reports. `None` = pre-feature document ⇒ read as unknown (`db/models.py:441-451`). |
| degraded mode | Broker unreachable at boot ⇒ the API serves DB data and `/health/ready` reports it; backfill becomes cache-only and truncated (`backend/app/main.py:1286-1301`). Missing **gold** at boot is fatal; other broker failures are degraded. |
| equity engine | Tick-driven: `equity = lastBrokerBalance + Σ floating + Σ swap`, longs marked at bid, shorts at ask; throttled persistence (5 s + every lifecycle event) and periodic broker reconciliation (`backend/app/live/equity.py:1-28`). |
| watchdog | The fail-safe halt matrix: stale heartbeat → restart; `BrokerUnavailable` × N → entry-halt; persistent parity mismatch → entry-halt (operator restart only); drawdown/daily-loss gate → halt, never auto-resumed; kill-switch → flatten. `manage_positions` is **always** true, so a halted loop never orphans positions (`backend/app/live/watchdog.py:1-24,57-68`). |
| recovery | Startup reconciliation **before** the scheduler starts: adopt broker tickets with no leg, resolve legs missing from the broker via deal history or `unknown-exit`, reclaim a stale pipeline marker, then start (`backend/app/live/recovery.py:1-33`). |
| reconciliation | (a) Broker-truth equity reconcile that corrects the baseline, writes a `provenance="reconciled"` point and tracks drift (`live/equity.py:19-24`); (b) lifecycle resolution of missing tickets (`live/lifecycle.py:9-12`). |
| drift | Divergence between the tick-folded equity and broker truth. At/above `equity_drift_warn_pct` it sets a **warning** (reconciled-only mode) — never an entry halt (`backend/app/settings.py:287`; `live/watchdog.py:11`). |
| bar parity | The live loop polls MT5 instead of consuming ingestion events, so polled vs stored bars can diverge. `compare_bars` compares O/H/L/C (volume excluded on purpose); `ParityTracker` trips an entry-halt after N consecutive mismatches (`backend/app/live/parity.py:1-24,97-119`). |
| `find_overlaps` | `app/market/history_gaps.py:56-76`: consecutive stored bars of one timeframe spaced **closer than one timeframe apart** — the signature of two producers writing different grid anchors (a single-writer grid returns `[]`). Complemented by the gap rule `find_missing_intervals` (`:18`). `history_backfill` logs a warning when overlaps are found (`history_backfill.py:123-132`); the H4 case (broker-anchor vs UTC-epoch aggregator rows). |

## 8. Gotchas — read before you change anything

1. Gold is `XAUUSD-VIP`; plain `XAUUSD` does not exist on this broker (`settings.py:60`; `broker-facts.md:22`).
2. DXY is `USDX.` — **the trailing dot is part of the symbol**; `USDX` and `DX` are unrelated instruments (`broker-facts.md:23-25`).
3. `USDX.` halts daily through the rollover while `XAUUSD-VIP` trades through — a DXY gap is not a data bug (`broker-facts.md:42`).
4. The MT5 Python package is **Windows-only**; the terminal is `C:\Program Files\MetaTrader 5\terminal64.exe` (`broker-facts.md:13`).
5. `(-10005, 'IPC timeout')` means the **terminal is mid-update**, not a code bug — wait for the updater, restart, retry with backoff (`broker-facts.md:39`).
6. Missing **gold** at boot is fatal; any other broker failure is degraded mode — the API still serves DB data (`main.py:1286-1301`).
7. HTTP **409 = single-flight** (one backtest, one pipeline run) — it is by design, not a transient error (`runner.py:3-7`; `db/models.py:490-496`).
8. A quiet loop is often correct: rollover 21:00–22:00 GMT, Friday cutoff, weekend and news windows block entries by design (`risk/session.py:5-12`).
9. Do **not** flip parity defaults: live and backtest both run `StrategyParams()` defaults, and `blocked_hours_utc` + `sessionWindows` are **backtest-only** — live never reads them (`params.py:138-141`; `docs/agent/strategy.md` §6).
10. Config granularity differs: **risk config resolves per trade** (next live trade), while scheduler cutoffs and lifecycle trailing/weekend-flat resolve **once at wiring** (restart required) — a change that "did not take effect" is usually this (`docs/agent/strategy.md` §6). The two switches `RiskConfig.allowLongs`/`counterTrendEnabled` apply per scan (next M15 close, no restart).
11. `frontend/src/api/contract.ts` is the **only** frontend type source; components must import types from there, never redefine them.
12. Docs are **frozen vs living**: `docs/strategy/improvement/*` are dated snapshots (e.g. `06-IMPLEMENTATION-REPORT.md:170-172` still says the time stop "ships default `None`" — it now defaults to 16). Trust the code, then the newest plan doc (`docs/agent/strategy.md` §4).
13. `atrPeriod` has **one** source of truth, `StrategyParams.atr_period` (14); a legacy `RiskConfig.atrPeriod` in Mongo is silently dropped, not honoured (`db/models.py:128-134`).
14. Costs: spread **0.275 USD measured**, commission **0.00 measured**, slippage **0.10 USD/side is an estimate** — do not restate it as measured (`backend/app/backtest/costs.py:1-43`).
