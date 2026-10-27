# The strategy: one core, four method selectors, many sweep variants

> Audience: an agent new to this repo. Read this before touching `backend/app/strategy/`,
> `backend/app/backtest/`, or any "change the strategy" request.

---

## 1. The short answer

There is **one** trading strategy. It is a deterministic three-leg detector — H4 EMA bias →
H1 level touch → M15 RSI + rejection candle — plus a risk/exit geometry
(`ATR × atr_sl_multiplier` stop, `SL × risk_reward` target, ATR trailing, break-even, partial TP,
time stop). The authoritative implementation is:

| Concern | Authoritative file |
|---|---|
| Setup detection (the "strategy") | `backend/app/strategy/detector.py:303` (`evaluate`) |
| Knobs / defaults for that detector | `backend/app/strategy/params.py:66` (`StrategyParams`) |
| Indicator math | `backend/app/strategy/indicators.py` |
| Level detection | `backend/app/strategy/levels.py` |
| Rejection-candle predicates | `backend/app/strategy/candles.py` |
| Regime classifier (optional gate) | `backend/app/strategy/regime.py:237` |
| Sizing + the six risk gates | `backend/app/risk/engine.py:174` |
| Trailing stop / break-even | `backend/app/risk/trailing.py:32` |
| Fractional Kelly | `backend/app/risk/kelly.py:31` |
| Session / rollover / weekend / news gate | `backend/app/risk/session.py` |
| Backtest harness (delegates to the above) | `backend/app/backtest/bt_strategy.py:416` |
| Live loop (delegates to the same) | `backend/app/live/scheduler.py:648` |

**Why it looks like "many versions":** the *strategy* is one file. What multiplies is
(a) the **method selector** — four decision cores, not four strategies
(`backend/app/db/models.py:101`), (b) **default-off experimental knobs** on `StrategyParams`, and
(c) **sweep runs** — `backend/scripts/sweep_*.py` each launch N `BacktestRunner` runs with
different `StrategyParams`/`BacktestParams`, producing N *result rows in Mongo*, not N source files.
If you find yourself reading a "variant", you are reading a **run document** in `backtest_runs`.

> Since 2026-10-25 there is also a second, opt-in live strategy — the session transition (entry
> time is configurable; live plan 08:30 broker). Everything in this file still describes the core;
> see the block at the end of §2 for the second strategy.

---

## 2. Strategy layers

| Layer | Code file | What it decides | Default state |
|---|---|---|---|
| Direction / trigger | `app/strategy/detector.py:303` | bias → level → confirmation; emits `Setup` or a reason code | **ON** (this is the strategy) |
| Indicators / levels / candles | `app/strategy/indicators.py`, `levels.py`, `candles.py` | EMA/ATR/RSI/ADX; swing + round-number levels; wick rejection | **ON**, pure helpers |
| Regime gate | `app/strategy/regime.py:237`, called at `detector.py:412` | `trend` / `range` / `high_vol_event` | **OFF** — `regime_gate_enabled=False` (`params.py:178`) |
| Risk sizing + gates | `app/risk/engine.py:174`; SL/TP geometry `:62`, `:67` | lots, daily-loss/DD/open-risk/session/notional vetoes | **ON** — `riskPerTradePct=0.5` (`db/models.py:259`) |
| Exits | `app/backtest/bt_strategy.py:288` (`roll_sim_position`); live `app/live/lifecycle.py` | SL / TP / ATR trail / partial / time stop / near-TP give-back | time stop **ON** (`time_stop_bars=16`, `params.py:100`); trailing **OFF** (`db/models.py:265`); break-even & partial **OFF** (`params.py:91-93`); live give-back **ON** (`0.32` arm / `0.20` give, 5s poll) |
| AI overlay (LLM seats) | `app/agents/graph.py`, `app/services/pipeline.py:573` | only under `multi_agent` / `fixed_fusion` | **OFF in practice** — shipped method is `detector_only`, which skips the pipeline entirely (`live/scheduler.py:1186`) |
| Meta filter (LightGBM) | `app/meta/service.py`, `app/meta/model.py`; engine seam `p_win` (`engine.py:189`) | `P(win)` → shrink size or reject | **OFF** — `metaFilterMode="off"` (`db/models.py:203`); OOS AUC 0.509 vs 0.508 shuffled (no edge) |
| Bandit over primaries | `app/bandit/primary.py`, `app/bandit/service.py`; engine seam `primary_multiplier` (`engine.py:191`) | per-primary size multiplier | **OFF** — `primaryWeightMode="off"` (`db/models.py:239`); no production caller passes a multiplier |
| AI exit judge (Jev) | `app/live/exit_judge.py` | close / hold / extend an open trade, called **once per closed M15 bar** (not per 5s poll). The hard **loss floor** (`exitJudgeLossFloorR` −0.5 R) is enforced *before* the judge fallback, so a gateway outage never disables it; a floor close records `closeReason="loss-floor"`. Not applied when `exitJudgeMode="off"` | **OFF** — `exitJudgeMode="off"` (`db/models.py:180`); live DB currently `live` |

**Invariant:** every optional layer defaults to *today's behaviour*, so a default-path run is
byte-identical to the pre-feature behaviour. This is stated per-knob in `db/models.py:194-239`
and `params.py:111-115`.

**There are now TWO live strategies.** Everything in this file refers to the **core** detector and
its four method selectors. Alongside it lives the opt-in **session-transition rule**
(`backend/app/session_transition/`; plan
[`../plans/2026-10-27-0830-fixed-pip-tp-review.md`](../plans/2026-10-27-0830-fixed-pip-tp-review.md),
which supersedes `2026-10-25-session-transition-0630.md`):

- **Rule:** at `entryTimeBroker` (signal-window start, broker clock) a 10-minute window opens; once
  both M5 bars of it are closed (`entryTimeBroker` + 10 min) the runner reads them. Direction is
  either the sign of the 10-minute body (deterministic path: body > 0 → long; skip when
  `|body| < minBodyAtr × ATR(14, M15)`) **or**, with `entryJudgeMode="live"`, the Jev entry
  judge's `LONG | SHORT | NO_TRADE` answer — the judge replaces the side *and* the body filter,
  and `NO_TRADE`, a timeout, an unparseable answer or a missing gateway key all skip the day
  (never a default side). Stop = `slPips × $0.01` when set, else `slAtrMultiple × ATR`; target =
  `takeProfitPips × $0.01` when set (it wins over `takeProfitR`), else `takeProfitR × <stop
  distance>`, else none. A **hard time exit** at `exitTimeBroker` closes the position whatever
  the TP did. One trade per broker day, weekdays only, never catches up.
- **Live plan (2026-10-27):** 08:30 broker / 09:15 exit / TP 872 pips / SL 300 pips /
  `minBodyAtr=0.0` / judge `live` — an owner decision, not a measured edge; the plan records its
  measured cost.
- **Config:** the nested `RiskConfig.sessionTransition` block (`backend/app/db/models.py:124`),
  default **off** — `enabled=False`, `entryTimeBroker="06:30"`, `exitTimeBroker="07:45"`,
  `minBodyAtr=0.4`, `slAtrMultiple=0.75`, `slPips=None`, `takeProfitR=2.0`,
  `takeProfitPips=None`, `entryJudgeMode="off"`, `notifySkips=True` — edited in
  Settings, resolved through the per-trade risk cell (no restart).
- **Own slot:** `_core_tickets` (`backend/app/main.py:656`) excludes its legs from the core
  position cap, and its closes never arm the post-loss cooldown (`backend/app/live/lifecycle.py:1201`,
  `:1356`); the global gates, kill switch, Friday flatten and the 16-bar time stop still apply —
  it enters through the shared `_trade_fn` order path.
- **Tag:** its trades/legs carry `method="session_transition"` — a trade tag, **not** a
  `StrategyMethod`; the four-value union is unchanged and backtests reject the tag.
- **Exits:** the live Jev **exit** judge is skipped for these legs (the `method != ST_METHOD` gate
  in `backend/app/live/lifecycle.py`), so an ST trade ends only at its TP, its stop, or the
  strategy's own time exit. The entry judge's answer — mode, side, confidence, reason, model and
  prompt hash — is written to `setup_decisions` (`entryJudge*` fields) for every judged day,
  including skips; `judge-no-trade` / `judge-unavailable` are the skip gates.
- **Status:** demo only, judged forward. The 2026-10-25 evidence (n=118, +0.098R/trade, PF 1.20,
  t 0.69; −0.033R with the 2R TP) belongs to the retired 06:30 anchor and is kept in
  `2026-10-25-session-transition-0630.md`. The current structure measures **−39 pips/trade** with
  the deterministic direction and needs a **29.7%** full-target rate against a **17.0%** baseline
  (plan §4.3); walk-forward direction accuracy is 50.0%. Judge on forward expectancy, not the
  study.
- The `06:30 ST` badge / Telegram tag is the strategy's fixed display name; changing
  `entryTimeBroker` changes the schedule, not the label.

---

## 3. The four methods

`method` selects the **decision core** — who decides direction. It never changes the detector's
rules, the risk gates, or the SL/TP spine.

| `method` | What decides direction | Forecast stream required? | Default | Branch location |
|---|---|---|---|---|
| `detector_only` | The detector. No LLM, no forecast. | no | **shipped default** (`db/models.py:176`, `runner.py:185`, `live/scheduler.py:220`) | live `scheduler.py:1186`; backtest `bt_strategy.py:531` |
| `multi_agent` | The LLM trader node (legacy). | no | legacy default in the *low-level* dataclasses (`graph.py:95`, `pipeline.py:115`, `bt_strategy.py:433`) but **not** the API/live default | graph `app/agents/graph.py:265` |
| `forecaster_only` | TimesFM terminal path vs a fixed threshold (`0.075`, `agents/fusion.py:93`); must agree with the detector setup | **yes** — backtest refuses without one (`runner.py:954`); live builds the window from stored bars (`main.py:930`) | off | live `scheduler.py:1195`; backtest `bt_strategy.py:534` |
| `fixed_fusion` | Deterministic `fuse_votes` with **proxy seats**: detector bias = technical vote, calendar gate = macro (abstains), forecast = TimesFM or `flat` | optional (absent ⇒ every bar proxies `flat`) | off | live = graph path (`graph.py:65`); backtest `bt_strategy.py:536` |

**How `method` is persisted and why defaults differ:**

- **Backtest**: `BacktestParams.method` defaults to `"detector_only"` (`runner.py:185`) and is
  validated against the four values (`runner.py:936-945`). It is stored twice: inside
  `params` (`runner.py:1024`) and in `provenance.method` (`runner.py:1118`).
- **Live**: `RiskConfig.strategyMethod` defaults to `"detector_only"` (`db/models.py:176`) and
  `DEFAULT_RISK_CONFIG` pins it (`db/models.py:271`). It is resolved **per setup** through
  `method_fn` (`main.py:921-925`, refreshed with the throttled config read at `main.py:1046`),
  stamped onto the pipeline provenance (`pipeline.py:1073`) and onto the trade row
  (`db/models.py:397`).
- **The "defaults differ" trap**: the *low-level* dataclasses still default to `"multi_agent"`
  (`graph.py:95`, `pipeline.py:115`, `bt_strategy.py:433`). A direct `run_pipeline_for_setup(...)`
  call with no `method=` therefore runs the **LLM** path, while the HTTP API and the live loop
  both default to `detector_only`. Always pass `method=` explicitly in scripts and tests.

---

## 4. The version inventory (de-confusing "many versions")

| Thing that looks like a version | Where it lives | Shipped or experimental | Check before changing |
|---|---|---|---|
| `StrategyParams.version` | `params.py:69` (default `"1"`) | **schema marker only** — it does *not* select behaviour | It is persisted in the run sidecar (`runner.py:1026`). Bump it only when the *meaning* of a field changes, not for a default flip. |
| Exhaustion gates F6/F8 | `require_new_low_bars`, `require_new_high_bars`, `max_consecutive_higher_lows`, `max_consecutive_lower_highs`, `min_distance_from_extreme_atr`, `reject_near_level_entries` — `params.py:126-131`, all `None`/`False` | **experimental, default-off** | Sweep results say every variant *reduces* net PnL and OOS mean (`docs/handoffs/strategy-improvement-handoff.md`, "Phase 2 — detector-filter sweep"). Keep off. |
| Long-book / session knobs | `allow_longs=True` (`params.py:158`), `blocked_hours_utc=()` (`:159`), `session_rsi_bands=()` (`:160`) — `allow_longs` is overlaid **per scan** from `RiskConfig.allowLongs` (default **true**, toggle in Settings `RiskEditor.tsx`) | **experimental, behaviour-preserving defaults** | P3-3 policy: *accept and document the short bias, do not change defaults* (`params.py:146-155`). |
| Regime gate | `regime_gate_enabled=False` (`params.py:180`) | **experimental, default-off** | Validated negative at scale (`docs/plans/2026-10-18-live-fixes-and-winrate.md` §7.1). |
| Counter-trend path | `counter_trend_enabled=False` (`params.py:197`) — overlaid **per scan** from `RiskConfig.counterTrendEnabled` (default **false**, toggle in Settings `RiskEditor.tsx`) | **experimental, default-off** | Works without `require_new_*`: the exhaustion window falls back to `atr_period` when unset, so flipping the switch is never a silent no-op (`detector.py:297-316`). |
| Exit-shape levers | `break_even_at_r=None` (`:91`), `partial_tp_fraction=None` (`:92`), `partial_tp_at_r=None` (`:93`) | **experimental, default-off** | Break-even was the *worst* variant in every sweep; partial TP had the best raw net but weaker DSR (handoff, "Phase 3 — exit redesign"). |
| Time stop | `time_stop_bars=16` (`params.py:100`) — **ON**; `time_stop_hold_min_r=None` (`:109`), `time_stop_extended_bars=None` (`:110`) | base rule **shipped**; conditional extension **experimental, off** | Option C result: `0.5R/32` missed the full-history DD gate by 0.06pp and the neighbourhood is unstable ⇒ keep unconditional ts16 (`docs/plans/2026-10-18-live-fixes-and-winrate.md` §6). |
| `BacktestParams` | `runner.py:166-185` — `riskPct`, `kellyFraction`, `sessionWindows`, `biasTimeframe` (must be `H4`), `entryTimeframe` (must be `M15`), `trailingStop`, `dateFrom/dateTo`, `atrPeriod`, `autoBackfill`, `method` | **per-run input, not a strategy version** | The sweeps hold these fixed and vary only `StrategyParams`: e.g. `sweep_detector_filters.py:310-321` (`riskPct=1.0`, `atrPeriod=14`, all 4 sessions). `atrPeriod` overrides `StrategyParams.atr_period` for that run only (`runner.py:969-972`). |
| Method selector | `db/models.py:101` (`StrategyMethod` Literal) | **shipped, 4 values, persisted per run/setup** | See §3. `multi_agent` must not be silently re-enabled as a decider (`db/models.py:93-98`). |
| Meta-label model artifact | `backend/data/meta/meta_model.pkl` (path: `app/meta/service.py:34`) | **trained but inert** | Missing/corrupt artifact ⇒ `p_win` is `None` ⇒ an active mode fails closed (size 0). Re-evaluate only after live features exist. |
| Bandit primary weights | Mongo `primary_weights` singleton (`db/collections.py:26`, `PrimaryWeightsDoc` at `db/models.py:498`) | **built, inert** | `mode="off"` never consults it; cold arms hold `1.0` (`bandit/service.py:182-192`). |
| Historical implementation docs | `docs/strategy/improvement/06-IMPLEMENTATION-REPORT.md`, `docs/handoffs/strategy-improvement-handoff.md` | **dated snapshots** | They state `time_stop_bars` "ships default `None` and is *not yet live-wired*" (`06:170-172`, handoff `:259-263`). **That is stale**: the default is now `16` (`params.py:100`) and live mirrors it through `LifecycleConfig.time_stop_bars` (`main.py:235`). Trust the code, then the newest plan doc. |

---

## 5. Detector rules in plain English

`evaluate()` (`detector.py:303-447`) — the last M15 bar is always a **closed** bar; a forming bar
returns `forming-bar` (`detector.py:320`).

1. **Enough data?** Needs `max(ema_slow+1, atr_period) = 51` H4 bars, ≥1 H1 bar and
   `max(rsi_period+1, atr_period) = 15` M15 bars, else `insufficient-data` (`detector.py:322-325`).
2. **H4 bias** (`_h4_bias`, `detector.py:163`): EMA-20 vs EMA-50 on the last two closed H4 bars.
   An EMA cross ⇒ neutral `ema-cross`. Separation `< 0.05 × H4 ATR(14)` ⇒ `ema-separation`.
   Price must sit beyond **both** EMAs in the fast EMA's direction ⇒ otherwise `price-vs-ema-fail`.
3. **Trigger ATR**: Wilder ATR(14) on M15 (`detector.py:327`).
4. **Level touch** (`_touched_level`, `detector.py:183`): H1 levels = fractal-2 swing highs/lows
   over the last **60** H1 bars **plus** every **10 USD** round number (`levels.py:30-32`).
   The M15 close must be within **0.25 × ATR** of a level (inclusive) ⇒ else `no-level-touch`.
   With `reject_near_level_entries=True` only *tested* swings count (≥2 spanning bars,
   `levels.py:35`, `levels.py:106-110`).
5. **Long-book gate**: `allow_longs=False` blocks a **long-bias setup** with `long-disabled`
   (`detector.py:406-411`) — placed after the level check (so `no-level-touch` stays the more
   specific reason) and after the counter-trend branch (a counter-trend short is not suppressed);
   it still precedes the RSI/rejection failure reasons. Live overlays it per scan from
   `RiskConfig.allowLongs`.
6. **RSI zone** (`detector.py:342-347`): long **45–70**, short **30–55**, inclusive
   (`params.py:74-77`). A `SessionRsiBand` for the trigger bar's session replaces one side
   (`detector.py:140-160`).
7. **Rejection candle** (`candles.py:13-32`): bullish = lower wick ≥ **0.40 × range** and close in
   the top half of the range; bearish mirrors it. Needs RSI **and** the candle.
8. **Counter-trend path** (only if `counter_trend_enabled`; evaluated *before* the `long-disabled`
   gate and the `wrong-bias` veto, `detector.py:374-405`): a counter-bias bar may fire instead
   of `wrong-bias` when the trend's extreme stopped extending ⇒ reason `counter-trend-structure`.
   Its exhaustion window uses `require_new_low_bars`/`require_new_high_bars` and falls back to
   `atr_period` when they are unset, so the switch works on the default knob set
   (`detector.py:297-316`).
9. **Exhaustion gates** (only for a trend-aligned candidate; each inert unless its knob is set,
   `detector.py:396-407`): `too-close-to-extreme` → `no-new-extreme` → `structure-reversal`.
10. **Regime gate** (last gate, only if `regime_gate_enabled`, `detector.py:412-431`):
    `range` ⇒ `regime-range`; `high_vol_event` ⇒ `regime-event`. A `range` verdict whose detail is
    `insufficient-data` is inert.
11. Otherwise `setup-ok`, or the specific failures `rsi-zone-fail` / `no-rejection`
    (`detector.py:441-447`). A counter-bias confirmation reports `wrong-bias` (`detector.py:390`).

**SL / TP construction** (identical in backtest and live):

- `sl_dist = ATR × atr_sl_multiplier` — `atr_sl_multiplier=1.5` (`params.py:83`),
  `app/risk/engine.py:62`.
- `tp_dist = sl_dist × risk_reward` — `risk_reward=2.0` (`params.py:84`), `app/risk/engine.py:67`.
- long: `stop = entry − sl_dist`, `target = entry + tp_dist`; short mirrored
  (`bt_strategy.py:801-805`; live `live/scheduler.py:573-586`).
- The live path prefers the **live `RiskConfig`**'s `atrSlMultiplier`/`riskReward` and falls back
  to `StrategyParams` (`scheduler.py:573-578`); the backtest uses the run's risk config
  (`runner.py:973-988`).

---

## 6. Live vs backtest parity

**Shared (one implementation, no fork):** the detector, `StrategyParams()` defaults, the risk
engine, the trailing calculator, the Kelly calculator, the session classifier.

| What | Live | Backtest | Pitfall |
|---|---|---|---|
| Risk config resolution | per **trade** / per **setup** (throttled read, `main.py:1025-1047`) | frozen at **run start** (`runner.py:973-990`) | An operator edit applies to the next live trade, never mid-run. |
| `StrategyParams` | resolved **once at wiring** (`resolve_strategy_params` `main.py:206`, wired `main.py:1019`) **+ two per-scan switches**: `allow_longs` / `counter_trend_enabled` are overlaid per scan from `RiskConfig` by `LiveScheduler._resolve_strategy_params` (`scheduler.py:795-813`, read off the throttled 30 s risk cell — lands on the next M15 close, ≤~35 s after a save) | per run, via the runner's `strategy_params` argument | Every *other* detector knob change needs a **backend restart**. Note `ConfigService` is built without a `StrategyParamsRepository` (`main.py:1320`), so `get_strategy_params()` returns `StrategyParams()` defaults — the persisted `config` doc `_id="strategy_params"` is **never written nor read in production**. |
| Scheduler/lifecycle cutoffs | once at wiring (`lifecycle_config_from_risk` `main.py:219`; `scheduler_cutoffs_from_risk` `main.py:243`) | per run | Trailing / weekend-flatten / Friday-cutoff edits need a **restart**. |
| Time stop | `LifecycleConfig.time_stop_bars` (`main.py:235`) counting **actual closed M15 bars** (`live/lifecycle.py:923`) | `roll_sim_position` counting closed bars (`bt_strategy.py:296`, `bt_strategy.py:711-713`) | A daily 21:00–22:00 bar gap makes a clock-bar count fire ~4 bars early; live counts real bars. |
| SL/TP geometry source | live `RiskConfig` (`scheduler.py:573-578`) | run risk config (`runner.py:973-988`) | If the stored config differs from the run config, the two **legitimately** differ. |
| Kelly shrink | **never applied** — `GateSnapshot.kelly_pct` defaults to `None` and `build_trade_gates` never sets it (`main.py:280-292`, `live/orders.py:142`) | applied from the run's simulated closed trades (`bt_strategy.py:615-620`) | Kelly is **backtest-only** in practice. |
| `blocked_hours_utc` | **not wired live** (`params.py:138-141`; no reader in `app/live/`) | backtest entry gate only (`bt_strategy.py:609`) | Setting it in a sweep does **not** change live behaviour. |
| `sessionWindows` allowlist | **not present live** — `RiskConfig` has no such field | `BacktestParams.sessionWindows` (`runner.py:171`) → `bt_strategy.py:600-610` | Live only has rollover / weekend / news windows (`app/risk/session.py:90`). |
| LLM seat behaviour | non-deterministic (`multi_agent`, `fixed_fusion`) | **no LLM is ever called in a backtest** (`bt_strategy.py:58`) | Only `detector_only` is genuinely comparable across the two. |

---

## 7. Where results live

| Store | What | Written by |
|---|---|---|
| Mongo `backtest_runs` (`db/collections.py:23`) | one doc per run: `params` (incl. `method`), the `strategyParams` sidecar (`runner.py:1025-1062`, incl. `allowLongs` and `counterTrendEnabled` so a flipped switch is reproducible from the run), `costs`, `provenance.method` (`runner.py:1118`), equity/drawdown curves, trades | `app/backtest/runner.py:1022-1074` |
| Mongo `setup_decisions` (`db/collections.py:27`) | one row per M15 **live scan** (setup or no-setup) + the trade outcome | `app/live/decisions.py`, `DecisionDoc` (`db/models.py:400`) |
| Mongo `primary_weights` (`db/collections.py:26`) | bandit singleton (weights, outcomes, params) | `app/bandit/service.py:239`; monthly driver `scripts/bandit_refresh.py` |
| Mongo `trades` (`db/models.py:395-397`) | live trades, with the `method` tag | live order path |
| `backend/data/meta/meta_model.pkl` | trained meta-label artifact | `scripts/train_meta.py` |

**Docs that record the empirical findings (read these before changing a default):**

| Doc | What it settles |
|---|---|
| `docs/strategy/improvement/06-IMPLEMENTATION-REPORT.md` | per-phase what shipped vs what stayed inert; detector-filter and exit-sweep tables; the deliberate `maxPositionPct` 10→150 change (§4) |
| `docs/handoffs/strategy-improvement-handoff.md` | the full-history sweep tables (detector filters, exit geometry, meta AUC, MC drawdown) and the validation gates every change must pass (§7) |
| `docs/plans/2026-10-18-live-fixes-and-winrate.md` | the **current** shipping decisions: keep ts16 unconditional, keep rr=2.0, the "do not toggle" list (§7.1, §11) |

---

## 8. Safe-change checklist

1. **Run the gates** (from `backend/`): `uv run pytest -q` · `uv run ruff check app tests` ·
   `uv run ruff format --check app` · `uv run mypy app`.
2. **Prove parity** if you touched the detector, exits, or risk: `tests/test_live_parity.py`,
   `tests/test_backtest_parity.py`, `tests/test_pipeline_parity.py`,
   `tests/test_atr_single_source.py`, `tests/test_detector.py`, `tests/test_exit_variants.py`.
   The invariant: the same closed bars through the backtest and the live loop must produce the
   same direction, size, and exit geometry.
3. **Never flip a default without a sweep.** Every knob in §4 that is "experimental" was
   measured on the full history (`2024-02-20..2026-10-08`) with CPCV/PBO/DSR. A default flip
   without that evidence breaks both the evidence base and live/backtest parity.
4. **Respect the config-resolution granularity** (§6): risk config = next trade; detector params
   and scheduler cutoffs = restart — except `RiskConfig.allowLongs` / `counterTrendEnabled`, which
   feed `StrategyParams` **per scan** (next M15 close). A live test that "did not take effect" is
   usually this, not a bug.
5. **Keep new logic in the pure modules** (`app/strategy/`, `app/risk/`) — no MT5 / Mongo /
   FastAPI / Backtrader imports. That purity is what makes backtest and live share one
   implementation, and it is enforced by the parity tests.
6. **Say "backtest-only" explicitly** for any knob you add. `blocked_hours_utc` and
   `sessionWindows` are the current examples of knobs that exist in `StrategyParams` /
   `BacktestParams` but are **not** wired live — shipping one of them live is a separate,
   explicit change, not a side effect.
