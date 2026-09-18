# Phase 5 — Code Review: Live Execution Loop

Review of the Phase 5 implementation against `docs/plans/phase-5-live-loop.md`
(§ references below are to that plan). Files reviewed: `backend/app/live/`
(`scheduler.py`, `bars.py`, `parity.py`, `lifecycle.py`, `orders.py`,
`equity.py`, `recovery.py`, `watchdog.py`, `repository.py`, `events.py`,
`__init__.py`), `backend/app/api/routes_loop.py`, `backend/app/main.py`
(live-loop wiring), `backend/app/settings.py`, `backend/.env.example`,
`backend/app/broker/` (`base.py`, `mt5_client.py`, `mt5_worker.py`,
`fake.py`), `backend/scripts/live_dry_run.py`, `live_spot_check.py`,
`live_failure_drill.py`, `frontend/src/api/contract.ts`, plus the 12 new
test modules.

Verification run for this review: 134/134 Phase 5 tests pass; full suite
687 passed (`--ignore=tests/test_timesfm_service.py`); `ruff check` clean;
`mypy --strict` on `app/live` + `app/api/routes_loop.py` clean.

## Summary verdict

The individual modules are well-written, well-tested in isolation, and
faithful to the plan's pure/logic-first discipline. The **composition** —
wiring those modules together in production (`app/main.py`) — is where the
phase falls short: large parts of the plan (§6 parity, §8 equity
persistence/reconcile, §9.2 watchdog matrix, calendar/gate feeds, live
status seams) exist as tested building blocks that **production never calls**.
As wired today, the loop can poll bars, run the detector → pipeline → order
chain, and manage positions — but it trades on engine/config defaults rather
than operator-configured risk, reports a mostly-empty status payload, and
has no parity or equity-truth safety nets. Details below, ordered by
severity.

---

## 1. High severity — production wiring gaps (correctness)

### 1.1 The loop ignores operator-configured risk (plan §2, §11)

Plan: the loop consumes `RiskConfig` (plus the backtest-persisted
`StrategyParams` singleton) through the existing config service; "any new
risk knob is a plan amendment" and the loop "does not re-declare" weekend
values.

Actual (`backend/app/main.py:244-262`):

- `_trade_fn` builds `GateSnapshot(..., config=None, ...)` — the Phase 3
  engine then falls back to hardcoded defaults (`riskPerTradePct=1.0`,
  `dailyLossCapPct=4.0`, `drawdownGatePct=5.0`, `openRiskCapPct=3.0`,
  `maxPositionPct=3.0`, `atrSlMultiplier=1.5`, `riskReward=2.0`).
- `LiveScheduler` is constructed with default `StrategyParams()`, default
  `SchedulerConfig` session cutoffs (`friday_cutoff="21:30"`,
  `sunday_reopen="22:05"`), and `LifecycleManager(store, broker)` with a
  default `LifecycleConfig` (`atr_trail_multiplier=2.0`,
  `break_even_buffer_points=10.0`, `weekend_flat_time="21:45"`).

Consequence: risk-config changes made via the API have **no effect on live
trading**, and the weekend/trailing/session constants are duplicated rather
than read from `RiskConfig` — the exact re-declaration §11 forbids. Live
sizing can silently disagree with what the operator configured and what the
backtest used. Fix: resolve `ConfigService` + persisted `StrategyParams` in
`_wire_live_loop` (or per-cycle / per-trade with caching) and thread them
through `SchedulerConfig`, `LifecycleConfig`, and `GateSnapshot`.

### 1.2 Bar parity (§6) is implemented but never runs in production

`live/parity.py` (`compare_bars`, `ParityTracker`) is pure, tested, and
correct — but nothing in `app/main.py` or `app/live/scheduler.py` calls it.
No `OhlcRepository` read, no mismatch flag on decision rows, no
`record_parity_mismatch`, no entry-halt on persistent mismatch. §6 calls
parity "mandatory" precisely because the independent-poll decision (§2) can
silently kill backtest-to-live parity. Today that silence is total: a
diverged terminal produces no log, no counter, no halt. Either wire the
check into the scheduler's detector-trigger path (with the
`PARITY_MISMATCH_HALT_COUNT` setting that currently only feeds a dormant
watchdog) or amend the plan to defer it explicitly with a tracked TODO.

### 1.3 The equity engine (§8) is never instantiated in production

`EquityEngine` (tick fold + throttled persistence + broker reconcile +
drift) is tested and correct, but `_wire_live_loop` never creates one,
never passes `tick_fn`/`equity` to the scheduler (so step 7, "equity tick
fold", is dead code in production), never schedules `maybe_persist`, and
never schedules `reconcile`. Consequences:

- No `equity_curve` `live`/`reconciled` writes happen on the live path;
  `EQUITY_PERSIST_INTERVAL_S`, `EQUITY_RECONCILE_INTERVAL_S`, and
  `EQUITY_DRIFT_WARN_PCT` are dead settings in production.
- `RuntimeStateService.observe_equity` is never fed from the loop, so peak
  equity / day-baseline gates go stale between ingestion snapshots.
- The drift safety net (§8.3, §9.2 reconciled-only mode) does not exist at
  runtime.

### 1.4 The watchdog matrix (§9.2) never observes anything in production

`Watchdog` is constructed in `_wire_live_loop`
(`backend/app/main.py:278-286`) but only its `resume()` is reachable (via
`LoopController.start`). `watchdog.observe()` is never called per cycle:
no heartbeat-stall supervision (the supervisor restarts on crash, but a
silent stall with a live task is undetected), no parity-halt, no
drift-warning, no gate-latch, no broker auto-resume with recovery-lite.
`LOOP_STALL_MS` is therefore a dead setting at runtime, and the scheduler's
own `broker-unavailable` halt logic duplicates a subset of the watchdog
without the rest. Wire `observe()` into the cycle (or into the supervisor)
and connect its verdict to `scheduler.stop()`/recovery-lite, or consolidate
on one halt owner — two halt mechanisms where only the weaker one runs is
worse than one.

### 1.5 Calendar and gate pre-check feeds are stubs in production

The scheduler accepts `calendar_fn` and `gate_probe_fn`, but production
passes neither, so both default to "never blocked / never tripped". The
`calendar-blocked` and `gates-tripped` pre-check branches (§5.1 step 5) are
unreachable on the live path: news-spike blocked windows cost full LLM
spend, and an already-tripped daily-loss/drawdown gate is only caught
post-LLM (by the pipeline's risk node) or at pre-trade revalidation.
Wire the Phase 4 news-cache blocked windows and a cheap gate probe (fresh
snapshot → engine evaluate) as the plan describes.

### 1.6 `GET /api/loop/status` reports mostly idle defaults (§10)

`LoopController` exposes `last_closed_bar`, `open_tickets`,
`parity_mismatch_count`, `equity_drift_*`, `pipeline_busy`,
`equity_snapshot_age_ms` — but the only production writer,
`_recover_once`, sets just `open_tickets`/`parity_mismatch_count`, and it
reads them from `marker.activeTickets`, which the scheduler always stamps
as `()` (see §3.3). Net effect in production: `lastClosedBar` all null,
`openTickets: 0` always, `parityMismatchCount: 0`, `pipelineBusy: false`,
`equitySnapshotAgeMs: null`, drift fields unset. The "observable via API
long before Phase 6" verify is hollow until per-cycle seam updates exist
(real ticket counts via `store.count_open()`, last-closed times from the
`BarTracker`, busy flag from the pipeline guard, snapshot age from the
equity engine). Note the store already has `count_open()` — it just has no
caller.

---

## 2. Medium severity — correctness deviations from the plan

### 2.1 Pre-check runs before the detector (plan §5.1 order)

Plan order: lifecycle → setup scan (detector) → gate pre-check →
pipeline. Implementation (`scheduler.py:664-672, 711-738`): pre-check runs
*before* the detector, so `session-blocked`/`calendar-blocked` cycles never
record detector output. Running the cheap pre-check first is arguably
better spend discipline, but it deviates from the specified cycle order and
changes what the audit rows contain. Either follow the plan order or amend
the plan — don't silently differ.

### 2.2 Only the latest M15 close is scanned per cycle

`run_cycle` collects `m15_newly` (potentially several bars after an outage
or a slow cycle) but `_scan_once` processes only `m15_newly[-1]`.
Intermediate closes are dropped without a record — §5.3 forbids silence.
Process each newly-closed bar (or log an explicit `setupSkipped
{reason: superseded}` for the non-latest ones).

### 2.3 Non-busy pipeline failures crash the loop task

`_scan_once` re-raises every pipeline exception that isn't
`PipelineBusyError` (`scheduler.py:772-774`), including LLM `TimeoutError`.
In production that crashes the supervised task → backoff → full recovery →
restart, rather than the plan's "loop alive, positions flat-or-managed"
expectation for the LLM-timeout drill. The failure-drill script *asserts*
propagation (so the drill passes by construction), masking that production
turns one LLM timeout into a full loop restart. Consider mapping
timeout/expected-transient pipeline faults to a recorded `pipeline-failed`
decision row and continuing to the next cycle.

### 2.4 M5 is polled but never consumed

`POLL_ORDER` includes M5 every 5s (worker-thread load + `rates_from_pos`
failures that feed the unavailable-streak), `BarTracker` tracks it, and the
window accumulates — but `_scan_once` reads only H4/H1/M15. The plan
justifies M5 as "timing refinement", which was never implemented, so M5
polling is pure cost with a failure surface. Either use it or stop polling
it.

### 2.5 H1/H4/H4-bar gaps are silent

`bars.py` correctly reports `status="gap"` per timeframe, but the scheduler
only surfaces M15 gaps in `poll_notes` (`scheduler.py:613-614`). H1/H4 gaps
leave stale windows feeding the detector with no note, no counter, and no
pause for that timeframe — the "detector paused until resync" row in the
§12 matrix is only half-implemented.

### 2.6 Decision rows are memory-only (§5.3 traceability gap)

`DecisionRecord`s live in `self._records` (unbounded list — see §4.2) and
are never persisted to Mongo. The §1 verify ("every step links by id in
Mongo") and the Phase 1 audit view's "live feed" therefore don't exist yet:
a restart wipes decision history, and there is no queryable
bar → detector → run → gate → ticket chain outside `trades` legs (which
only exist for fills). If full decision-row persistence is intentionally
deferred, say so in the plan; otherwise add the writer.

### 2.7 Fill price is an estimate, recorded as fact

`orders.place_order` persists fills with `entry=current_price` (the
pre-send quote), because `order_send_market` returns only a ticket. That is
the only available option with the current protocol, but the stored leg
presents an estimate as the fill price, and the P&L/excursion math inherits
the error. The dry-run path has the same shape. Acceptable for v1, but it
should be documented on the leg (e.g. `fillEstimated: true`) so later
spread/slippage analysis (§14 notes) doesn't treat estimates as broker
truth. (Test-only wart of the same family: `FakeBroker` fills carry
`price_open=0.0`, so the ambiguous-reconcile path records `entry=0.0` under
the fake — harmless in tests, confusing if ever copied into fixtures.)

### 2.8 Excursion (MFE/MAE basis) is in-memory only and resets on restart

`LifecycleManager._excursion` starts empty per process; resumed legs begin
at `previous=entry`, so post-restart trailing decisions use a truncated
excursion and understate MFE until price re-exceeds. Adopted fills seed
from the current price, matched legs don't. Persist excursion (or
high-water mark) on the leg, or document the post-restart trailing
blind spot.

### 2.9 `_resolve_missing` P&L ignores swap/commission

Deal-matched closes record `pnl=deal.profit` only, while flatten closes use
`profit + swap`. The two close paths disagree on P&L semantics; prefer
`profit + swap` consistently (commission is unavailable on both — note it).

---

## 3. Low severity — robustness nits

1. **Heartbeat carries no tickets** (`scheduler.py:567-571, 761-767`):
   `active_tickets=()` on every stamp makes `loop_state.activeTickets`
   dead storage and poisons the one consumer (`_recover_once` →
   `controller.open_tickets`, always 0). Pass the lifecycle pass's managed
   ticket list or drop the field.
2. **Unguarded seams in the cycle**: `_precheck`'s `gate_probe_fn`,
   `calendar_fn`, and the detector call itself can raise out of
   `run_cycle` and crash the task. Wrap seam calls so a broken probe degrades
   to a recorded skip/halt instead of a restart loop.
3. **Failure-outcome comments bypass truncation** (`main.py:216-243`):
   `_trade_fn`'s snapshot-failure outcomes use raw `proposal.setup_id` as
   `comment` instead of `build_order_comment` (31-char MT5 cap). These
   comments are never sent to the broker, so this is record hygiene only —
   align them anyway.
4. **`_IDLE_CONTROLLER` is shared mutable state** (`routes_loop.py:231`):
   the module-level fallback accumulates `last_closed_bar`/`stop_reason`
   mutations across requests and tests. Fine single-process, but prefer a
   factory or document the sharing.
5. **`recovery.py` couples to the concrete `Broadcaster`** while the rest
   of `app.live` uses the `EventPublisher` protocol. Harmless, but the
   protocol exists — use it.
6. **`open_exposure_usd` duplicates `EquityEngine._notional`**
   (`equity.py:423-456`). One should call the other.
7. **Scheduler `stop()` accepts empty/whitespace reasons**; only the route
   validates. Add the strip/reject at the scheduler boundary too, since the
   supervisor calls `stop("crash-loop")` and tests call it directly.

---

## 4. Security review

No blocking security issues. Auth, secrets, and broker guards are done
right:

- ✅ All three loop routes inherit the Phase 2 bearer dependency
  (`router(..., dependencies=[Depends(require_auth)])`); route tests cover
  401 without token.
- ✅ `StopRequest.reason` is length-capped (280), blank-rejected (422),
  and stripped before logging — no log-injection or unbounded audit field.
- ✅ Order idempotency comment is sanitised (`[^A-Za-z0-9._-]` → `-`) and
  capped at MT5's 31 chars, tail-kept; no broker-rejected overlong comment.
- ✅ `Settings` keeps `repr=False` on secrets, blank-means-unset for
  optional fields, and validated ranges on every new Phase 5 knob
  (`gt=0`/`ge=0`/`ge=1`); `reset_settings_cache` is test-only.
- ✅ Dry-run / spot-check / failure-drill scripts refuse non-demo servers
  (substring check for `real`/`live`/`prod` without `demo`) and run on
  `FakeBroker` only — MT5 writes structurally zero. (Nit: substring
  matching is heuristic — a server literally named e.g. `Demo-Real` would
  pass — but combined with the FakeBroker type-check it is defense in
  depth, not the sole guard.)
- ✅ No new CORS, auth, or token surface; no secrets in logs (all
  `log_extra` call sites pass ids/reasons, never keys); `pyproject.toml`
  gains no dependencies (§14 "dependency-free phase" holds — verified, the
  dependency list is unchanged in shape).
- ⚠️ One minor note: `_trade_fn`'s failure reasons embed raw exception
  strings (`f"gates snapshot failed: {exc}"`) into `OrderOutcome.reason`,
  which is persisted and served. Broker exceptions contain no secrets
  today, but this is an unfiltered channel — keep secrets out of broker
  error text as a standing rule.

---

## 5. Efficiency review

Per-tick and per-cycle costs are as designed — no hot-loop problems found:

- ✅ Equity fold is O(positions) pure CPU with cached prices/specs; missing
  specs degrade to 0 with a debug log instead of raising into the tick
  path. Reconcile (the only broker-calling equity path) is cadence-gated
  by design (though unwired — §1.3).
- ✅ Bar polls are small fixed-count `rates_from_pos` calls, staggered by
  `stagger_s`; taxonomy mapping keeps weekends idle-healthy instead of
  error-spinning.
- ✅ `account_snapshot` throttling sits at the WS fan-out with tick-time
  determinism; slow-client bounded-drop guarantee preserved (publish-only,
  never await).
- ✅ Order retry is bounded (`max_retries=2`, exponential backoff) with
  reconcile-before-resend; `OrderRejected` never retries.
- ⚠️ `DecisionRecord` growth is **unbounded** (`self._records` append-only,
  `skip_counts` likewise). At ~96 M15 closes/day plus lifecycle/skip rows
  this is kilobytes per day — irrelevant for the multi-day demo verify,
  but it is a genuine leak for 24/5 production. Bound it (ring buffer +
  persisted writer per §2.6) before the long soak.
- ⚠️ Lifecycle does 2–3 `list_open()` scans per cycle plus one per
  `_managed_positions` call — O(legs) each, trivial at demo scale, but the
  repeated full scans are easy to fuse later. Not worth changing now.
- ✅ No N+1 query patterns, no per-tick allocations of concern, no
  `time.sleep` in async paths (all `asyncio.sleep`, injectable for tests).

---

## 6. Dead code / unused surface

Confirmed unused in production (all have passing unit tests — the code
works, it just never runs live):

1. `ParityTracker` / `compare_bars` (§1.2), `LoopStateRepository.record_parity_mismatch`.
2. `EquityEngine` end-to-end: `maybe_persist`, `reconcile`, `build_doc`
   (§1.3); `EquityCurveRepository.record_point`/`get_latest` have no
   production caller either.
3. `Watchdog.observe` (§1.4); `WatchdogConfig.parity_halt_count` /
   `stall_ms` consequently dead settings at runtime.
4. `calendar_fn` / `gate_probe_fn` production feeds (§1.5).
5. `LoopController` seams `last_closed_bar`, `pipeline_busy`,
   `equity_snapshot_age_ms`, drift fields (§1.6).
6. `TradeLifecycleRepository.count_open` — exists for the status payload,
   never called.
7. `SchedulerConfig.window_bars` trims per-timeframe windows, but the M5
   window has no reader (§2.4).
8. `LifecycleKind "reconcile"` is never emitted (adopt/close paths use
   their own kinds); `CycleResult.held`/`widening_skipped`/`modify_failures`
   are computed but never surfaced to status/logs beyond debug.

No *orphaned* dead code from the implementation itself (no unused imports
— ruff confirms; `__all__` lists are accurate; `events.py` helpers are all
reached via `emit_pipeline_result`/lifecycle emission paths).

---

## 7. Plan-compliance checklist (build order §13)

| Step | Status |
|---|---|
| 1. `modify_position` + taxonomy | ✅ Done, tested (`test_broker_modify.py`), additive-only protocol |
| 2. `repository.py` writers + `loop_state` | ✅ Done, tested; `record_parity_mismatch` unwired (see §1.2) |
| 3. `lifecycle.py` matrix | ✅ Done, tested; excursion persistence + P&L-note nits (§2.8, §2.9) |
| 4. `equity.py` fold + throttle + reconcile + drift | ✅ Module done, tested; **never wired into production** (§1.3) |
| 5. `bars.py` + `parity.py` | ✅ Modules done, tested; **parity never runs live** (§1.2); H1/H4 gaps silent (§2.5) |
| 6. `orders.py` revalidation + idempotency | ✅ Done, tested; fill-price estimate undocumented (§2.7) |
| 7. `scheduler.py` cycle + skips | ⚠️ Mostly done, tested; order deviation (§2.1), single-scan (§2.2), crash-on-pipeline-error (§2.3), M5 waste (§2.4) |
| 8. `recovery.py` + `watchdog.py` | ⚠️ Modules done, tested; **watchdog never observes live** (§1.4) |
| 9. `routes_loop.py` + lifespan wiring | ⚠️ Routes done, tested, auth-gated; **lifespan omits calendar/gates/equity/parity/watchdog/tick feeds and all status seams** (§1.1, §1.3–§1.6) |
| 10. Broadcaster emissions | ✅ Done, tested; emission-never-raises discipline holds |
| 11. `live_dry_run.py` | ✅ Full chain links ids; fake-only guard; note it revalidates via a locally-built `GateSnapshot(config=DEFAULT_RISK_CONFIG)` rather than the production `_trade_fn` path, so it does not exercise the `config=None` production behaviour (§1.1) |
| 12. `live_spot_check.py` + `live_failure_drill.py` | ✅ Scripts run and pass; drill asserts propagation rather than loop-alive recovery (§2.3) |
| 13. Settings + `.env.example`, ruff/mypy, zero frontend diff | ⚠️ Settings present and validated; `.env.example` additive ✅; ruff + mypy clean ✅; **frontend diff is additive-only as required** (`LoopStatus`/`LoopApi`, existing shapes untouched) ✅ — but the plan's "docs updated with measured spread/slippage notes" is outstanding (expected: needs the live run first) |

---

## 8. Recommended fix order (before the multi-day demo soak)

1. **Risk-config + StrategyParams plumbing** (§1.1) — without this the
   demo trades the wrong risk. Highest value, moderate size.
2. **Wire parity (§1.2) and gate/calendar feeds (§1.5)** — the two
   load-bearing safety nets; both modules already exist.
3. **Instantiate the equity engine + reconcile cadence (§1.3)** and connect
   `observe_equity`; persist decision rows or explicitly defer (§2.6).
4. **Connect the watchdog (§1.4)** and populate the status seams (§1.6) —
   without these the soak is unobservable.
5. **Bound `_records` + fix single-scan + pre-check order** (§2.1, §2.2,
   §4-⚠️) — small, prevents silent setup loss and the slow leak.
6. **Map expected pipeline faults to decision rows** (§2.3) so one LLM
   timeout doesn't restart the world.
7. Remainder (§2.4–§2.9, §3) can ride along as fast-follow polish.

## 9. What's genuinely good (keep doing it)

- Forbidden-import discipline holds across `app/live` (verified by grep —
  only docstring mentions, no imports); frozen layers were called, never
  modified.
- Single-flight skip + idempotent-resend + reconcile-before-retry is
  exactly right; no-double-fill is tested, not just asserted.
- Taxonomy handling per cycle (`MarketClosed` → idle, retryable →
  backoff, N-unavailable → halt) is consistent in scheduler, lifecycle,
  and recovery.
- `modify_position` worker implementation checks ticket existence first
  (returns `False`, no phantom modify) and maps retcodes through the
  existing conventions.
- Additive-only contract and schema discipline verified: frontend diff is
  +33 lines of new shapes; `TradeDoc`/`EquityPointDoc` extensions are
  optional; new indexes are additive; `pyproject.toml` unchanged in shape.
- Error-path logging is actor/reason-rich everywhere; lifecycle arrays
  carry timestamp + actor + reason on every transition.
- Test isolation is exemplary: no test touches MT5, network, weights, or
  keys; the 12 new modules' suites are deterministic and fast (2.56s).
