# Plan — Session-transition strategy (06:30 broker), own slot, Telegram

**Date:** 2026-10-25  
**Status:** Implemented — Phases 1–4 complete; demo rollout (Phase 5) pending\
**Owner:** Trading system maintainer  
**Scope:** `VTMarkets-Demo` only for the first two weeks. No production capital.  
**Related:** [`docs/agent/architecture.md`](../agent/architecture.md),
[`docs/agent/strategy.md`](../agent/strategy.md),
[`docs/operations/broker-facts.md`](../operations/broker-facts.md)

---

## 1. Executive summary

Build a **second, opt-in live strategy** that trades the first 10 minutes after a configurable
broker-clock time (default **06:30 broker**, i.e. 03:30 UTC on this server):

1. At **06:40 broker**, read the two closed M5 bars covering 06:30–06:40.
2. Direction = the sign of that 10-minute candle's body: **body > 0 → BUY (long), body < 0 → SELL
   (short)**. Skip if the body is smaller than `0.4 × ATR(14, M15)`.
3. Enter at market with stop = `0.75 × ATR` and take profit = `2R`. The stop and target are
   mirrored for a sell (SL above entry, TP below).
4. **Whatever happens, close at market at 07:45 broker.** The `2R` TP is an *early* exit only; if
   it has not been hit, the time exit closes the trade. The exit time is configurable anywhere in
   the 07:15–07:45 window, default 07:45.
5. One trade per day, one position for this strategy, its **own slot** alongside the existing
   strategy.

The existing detector, risk engine, backtest path and method selector **are not modified**. The
new strategy is a separate module + a separate asyncio task that reuses the existing
`place_order`/gate/sizing/telegram plumbing. It is tagged `session_transition` in Mongo, so it
appears in open positions and the trade log like any other trade.

**Evidence up front:** the effect is real in sign but **thin**. The original one-off study reported
+0.242R/trade (PF 1.61, t≈2.1, 2025 +0.291R / 2026 +0.199R), but the committed reproduction (§12)
measures **+0.098R, PF 1.20, t 0.69** (2025 +0.095R / 2026 +0.102R) and **-0.033R with the default
2R TP**; the unfiltered version is **-0.075R**, not +0.08R. Treat the first live fortnight as a
forward test, not a payday.

**Clock warning (must read):** 06:30 broker is **03:30 UTC = 04:30 London in October**, not the
London open (10:00 broker / 07:00 UTC). The strategy is named for the clock time, not the session.
If you actually meant the London handover, change the entry time in the UI and re-run the study —
do not assume the same edge.

---

## 2. What you asked for, and the decisions taken

| Requirement | Decision in this plan |
|---|---|
| Look at candles around 06:30 broker | Signal window **06:30–06:40 broker**, built from **two M5 bars** (no look-ahead; the 06:30 M15 bar is still forming at 06:40) |
| Buy or sell? | **Body > 0 → BUY; body < 0 → SELL.** The same rule flips the SL/TP sides. Both directions are explicitly tested end-to-end |
| Enter after evaluating the candle | Enter at **06:40:05 broker** (± a few seconds) at market |
| Run ~90 min, close 07:00, extend to 08:15 | Measured the 07:15–07:45 window you settled on. **07:45 is best**; 07:15 is flat/negative. Hard close 07:45. No extension by default |
| Prioritise securing profit | **2R take profit *and* a hard time exit**: the TP may close early, but if it has not fired the trade is closed at 07:45 anyway. No break-even (it measured worse) |
| Separate from existing strategy | New package, new task, own position slot, own config block, own method tag. Existing strategy sees no change in behaviour |
| UI enable/disable + configurable time | Switch + `HH:MM` entry/exit in the Settings page. Times are **broker server time**, never hard-coded |
| Telegram | Entry and exit via the existing notifier (tagged); **skip reasons** via a new text notification |
| Appear in positions and trade logs | `trades.method = "session_transition"`; `Position.method` added to the DTO; badges in both tables |

The 06:30 time is the **default only**. `06:30` and `07:45` are stored strings; nothing in the
strategy code branches on those literals.

---

## 3. Phase 0 — premise check (done, 2026-10-25)

> **Superseded evidence:** the tables in this section are the original one-off study; the committed script does not reproduce them. See §12.

### 3.1 Method

- Data: Mongo `ticks_ohlc`, `XAUUSD-VIP`, **M5 2025-04-23 → 2026-10-23** (105,822 bars) and M15 for
  ATR. All stored bars are already normalised to UTC by the broker worker.
- Broker clock = **UTC+3**, so 06:30 broker = 03:30 UTC.
- Signal: `body = close(03:40) − open(03:30)`; enter at the 03:40 close; direction = `sign(body)`.
- Stop: `k × ATR(14, M15)` from the last closed M15 bar before 03:30. Slippage/spread: repo cost
  model (0.275 spread + 0.10/side). SL assumed first when SL and TP fall in the same M5 bar.
- Exit: market at a fixed UTC time. No swap.
- 384 trading days with a valid 03:30 bar.

### 3.2 Exit timing inside your 07:15–07:45 window

Anchor 03:30 UTC, no body filter, n=384:

| Exit (broker) | SL 0.75 ATR, no TP | SL 1.0 ATR, no TP | SL 1.0 ATR, TP 2R |
|---|---:|---:|---:|
| **07:15** | −0.005R | −0.019R | −0.024R |
| **07:30** | +0.034R | +0.032R | +0.019R |
| **07:45** | **+0.086R** | **+0.080R** | **+0.064R** |

Later is better. 07:15 gives back everything the entry earned; **07:45 is the only exit in the
requested window with a positive expectancy in every variant.** Re-running with the recommended
0.4 body filter preserves the ordering:

| Exit (broker) | SL 0.75, no TP (n=147) | SL 0.75, TP 2R (n=147) |
|---|---:|---:|
| 07:15 | +0.061R | +0.024R |
| 07:30 | +0.147R | +0.085R |
| **07:45** | **+0.242R** | **+0.169R** |

**Default exit = 07:45 broker.**

### 3.3 Body filter and the recommended variant

Exit 07:45, SL 0.75 ATR, no TP:

| `min_body` (× ATR) | Trades / 384 days | Mean | 2025 | 2026 | t-stat |
|---|---:|---:|---:|---:|---:|
| 0.0 | 384 (100%) | +0.086R | — | — | 1.35 |
| 0.2 | 249 (65%) | +0.121R | — | — | 1.48 |
| 0.3 | 181 (47%) | +0.172R | +0.249R | +0.109R | 1.74 |
| **0.4** | **147 (38%)** | **+0.242R** | **+0.291R** | **+0.199R** | **2.12** |

The 0.4 filter is the only variant that stayed clearly positive in **both** calendar years and
kept a t-stat above 2. It trades ~2 days a week, so **no trade is the normal outcome**.

A `2R` take profit costs ~0.03–0.05R in this sample (2026 becomes roughly flat with the filter),
but it is a genuine risk control. Default `takeProfitR = 2.0`; the UI accepts **blank = time exit
only** for the measured-optimal variant.

Break-even at +0.5R **reduced** expectancy (+0.054R vs +0.080R) and destroyed the win rate; do not
ship it for this strategy.

### 3.4 Is the time special?

Same rule at 26 half-hour anchors, 03:30 UTC ranks **2/26** (+0.080R), behind 05:00 UTC
(08:00 broker, +0.117R). So 06:30 is *a* good slot in this sample, not a unique one. The reverse
(fade) signal is clearly negative (−0.16R), so **continuation is the right sign**.

### 3.5 Honest caveats

- 18 months, one symbol, one regime family. 2026 is weaker than 2025.
- `min_body=0.4` was selected on this data; the forward sample is the real test.
- M5 history starts 2025-04; M1 only 2026-09. A 2024 backtest cannot use the 10-minute signal.
- Costs are modelled; news slippage and stop gaps are not.
- A 40-day chart impression is not a sample; the 18-month test is the reason to proceed, and the
  reason to size small.

**Phase 0 verdict:** build it, default it **off**, enable on demo, and judge it on forward
expectancy after two weeks.

---

## 4. Architecture

### 4.1 Two strategies, one order path

```
                        ┌──────────────────────────────┐
 MT5 worker ── bars ──▶ │ LiveScheduler (UNCHANGED)    │  core strategy
                        │ detector → precheck → trade  │
                        └──────────────┬───────────────┘
                                       │
                        ┌──────────────▼───────────────┐
                        │ _trade_fn (UNCHANGED)        │
                        │ fresh gates + sizing +       │
                        │ place_order + record_open    │
                        └──────────────▲───────────────┘
                                       │
                        ┌──────────────┴───────────────┐
                        │ SessionTransitionRunner (NEW)│  this strategy
                        │ 06:30 → 06:40 → 07:45        │
                        └──────────────────────────────┘
                                       │
                        trades / setup_decisions / Telegram
```

- **One order path.** Both strategies call the same `_trade_fn` (`backend/app/main.py:835`), so
  both get the same paused/daily-loss/drawdown/sizing/open-risk/session/news/notional gates.
  There is no second sizing implementation.
- **One bookkeeping path.** `place_order(trades=store)` writes the open leg; `LifecycleManager`
  resolves the close and writes the outcome. The runner never writes a trade row itself.
- **One lifecycle.** Kill switch, Friday flatten and the 16-bar time stop apply to both. That is
  deliberate: the new strategy must not be able to survive a kill switch.

### 4.2 Isolation rules (this is what "don't affect the existing strategy" means)

| Concern | Existing behaviour | Change |
|---|---|---|
| Position cap | `max_open_positions=1` over **all** open legs (`main.py:1189-1190`) | The ticket list passed to `LiveScheduler` **excludes** `method == "session_transition"` legs. The core strategy still sees exactly its own legs + adopted/untagged legs |
| Same-direction refusal | Core refuses a second same-direction leg | Same, over the filtered list only |
| Post-loss cooldown | Every close arms a 20-min same-direction cooldown | ST closes **do not** arm the core cooldown (`lifecycle.py:1201`, `:1356`) |
| Duplicate setup marker | Single `lastTradedSetupId` | ST uses its own `setupId` namespace (`ST@<date>`) and never writes that marker |
| Detector params | `StrategyParams` + `RiskConfig.atrSlMultiplier/riskReward` | ST has **its own** SL/TP block; editing the core geometry does not move ST |
| Daily loss / drawdown / open risk / notional | Global | **Apply to both** — this is the safety net, not an isolation leak |
| Kill switch / Friday flatten | Global | **Apply to both** |
| Calendar/news windows | Global | **Apply to both** |

The account is a **hedging** account (`margin_mode=2`, verified 2026-10-25), so a long core
position and a short ST position can coexist at the broker without netting.

### 4.3 New package

```
backend/app/session_transition/
    __init__.py          # exports SessionTransitionRunner, decide_signal
    strategy.py          # PURE: signal decision, SL/TP geometry, clock helpers
    runner.py            # async task: clock, M5/M15 reads, place_order, close, notify
```

`strategy.py` imports only stdlib + `app.broker.base.Bar` + `app.strategy.indicators.atr`
(or computes ATR locally) — no MT5, Mongo, FastAPI or Backtrader. That keeps it unit-testable and
inside the repo's purity rule.

### 4.4 Runtime state machine

```
idle ──(broker 06:29:55)──▶ armed
armed ──(06:40:05, data ok, filter pass)──▶ entered
armed ──(06:40, flat/skip)──▶ skipped_today
entered ──(07:45:00)──▶ exit_requested ──(ticket closed)──▶ idle
entered ──(SL/TP at broker)──▶ idle (lifecycle resolves the close)
```

- The runner wakes every 5 s. Outside 06:39–07:46 broker it does one clock check and sleeps.
- **Never catch up.** If the process starts after 06:41 broker, no trade that day. The
  `entry + 90 s` age guard prevents a stale 06:30 bar from firing late.
- **One decision per day.** `self._handled_date` is set even on a skip, so a data hiccup cannot
  retry every 5 s for 10 minutes and spam Telegram.
- Restart-safe by construction: before entering it checks (a) the date has not been handled,
  (b) no open ST leg exists, (c) the age guard. After a close, the clock is past the entry window.

---

## 5. Configuration

### 5.1 Shape — nested block on `RiskConfig`

`backend/app/db/models.py`:

```python
class SessionTransitionConfig(ContractModel):
    """Opt-in 06:30-broker momentum strategy. Off by default; additive."""

    enabled: bool = False
    entryTimeBroker: str = "06:30"      # HH:MM, broker server clock
    exitTimeBroker: str = "07:45"       # HH:MM, broker server clock
    minBodyAtr: float = Field(default=0.4, ge=0.0, le=3.0)
    slAtrMultiple: float = Field(default=0.75, gt=0.1, le=5.0)
    takeProfitR: float | None = Field(default=2.0, gt=0.0, le=10.0)  # early exit only; time exit still fires
    notifySkips: bool = True
```

`RiskConfig` gains:

```python
sessionTransition: SessionTransitionConfig = Field(default_factory=SessionTransitionConfig)
```

Why nested rather than 7 flat `sessionTransition*` fields:

- It keeps the opt-in strategy visibly separate from the core risk fields.
- `ContractModel` already has `extra="ignore"` and camelCase aliases, so old stored documents
  load with the block defaulted **off**; no migration, no index, no seeding.
- Trade-off: `ConfigService.compute_diffs` stringifies the whole block as one audit row. Acceptable
  for a 7-field block; if per-field audit becomes important, flatten later.

**Never put this in `StrategyParams`.** `ConfigService` is constructed without a
`StrategyParamsRepository` (`backend/app/main.py:1305`), so persisted `StrategyParams` is dead in
production. `RiskConfig` is the wired config.

### 5.2 Validation

- `entryTimeBroker` / `exitTimeBroker`: regex `^([01]\d|2[0-3]):[0-5]\d$`.
- `exitTimeBroker` must be later than `entryTimeBroker` on the same day; reject equal/earlier.
- The measured plan is **entry + 75 min → 07:45**. If you change the entry for DST (e.g. 05:30),
  shift the exit by the same amount (06:45) to keep the same hold; the UI shows the implied hold.
- `takeProfitR` may be `null` (time exit only).
- `minBodyAtr` 0–3, `slAtrMultiple` 0.1–5, `takeProfitR` 0.1–10.
- Reject an entry time inside the broker's daily break window (00:00–01:00 broker) with a clear
  error, because there are no bars to read.

### 5.3 Resolution timing

The runner reads the same `risk_config_cell` that feeds the core strategy, refreshed by the
existing 30 s gate probe (`backend/app/main.py:1025-1048`). Therefore:

- Enable/disable, times and SL/TP apply **within 30 s**, no restart.
- The **broker UTC offset** (`MT5_SERVER_UTC_OFFSET_HOURS`) is read once at wiring and needs a
  restart, exactly like every other broker-clock consumer in the repo.
- If the operator enables the strategy at 06:39:50, the trade may be missed that day. The UI copy
  says "enable before 06:25".

---

## 6. Backend modules

### 6.1 `app/session_transition/strategy.py` (pure)

```python
SIGNAL_MINUTES = 10
ENTRY_TOLERANCE_S = 90

@dataclass(frozen=True, slots=True)
class Signal:
    direction: Literal["long", "short"]
    entry: float
    sl: float
    tp: float            # 0.0 = no broker-side TP
    atr: float
    body: float
    sl_distance: float

@dataclass(frozen=True, slots=True)
class Skip:
    reason: str          # "no-data" | "flat-open" | "bad-atr" | "bad-quote"
    detail: str

def broker_hhmm_to_utc(day_broker: date, hhmm: str, offset_hours: float) -> datetime
def minutes_of_day(hhmm: str) -> int
def decide_signal(
    *, bars_m5: Sequence[Bar], atr: float, mid: float,
    entry_ts_utc: datetime, cfg: SessionTransitionConfig,
) -> Signal | Skip
```

`decide_signal` rules:

1. Find the M5 bar whose UTC open == `entry_ts_utc − 10 min` and the one at `entry_ts_utc − 5 min`.
   Missing either → `Skip("no-data")`.
2. `body = second.close − first.open`; `threshold = cfg.minBodyAtr × atr`.
   `abs(body) < threshold` → `Skip("flat-open")`.
3. `direction = "long" if body > 0 else "short"`.
4. `sl_dist = cfg.slAtrMultiple × atr`; `sl = mid ∓ sl_dist`;
   `tp = mid ± cfg.takeProfitR × sl_dist` or `0.0`.
   `tp = 0.0` is valid: MT5 treats 0 as "no TP" and `place_order`/`revalidate` never require a
   positive TP (only the detector/pipeline builders do).
5. Reject non-finite/non-positive `mid`, `atr`, `sl` → `Skip("bad-quote")`.
6. Never uses future bars; the caller passes only closed M5 bars.

Clock helpers use `datetime` + `timedelta` only, so DST is an explicit `offset_hours` input, not
an implicit local-time call.

**Direction and geometry — the buy/sell check:**

| 10-minute body | Order | Stop loss | Take profit |
|---|---|---|---|
| `body > +threshold` | **BUY / long** | `entry − sl_dist` | `entry + 2R` |
| `body < −threshold` | **SELL / short** | `entry + sl_dist` | `entry − 2R` |
| `abs(body) ≤ threshold` | no trade | — | — |

The signal carries `direction`, and the runner copies it into `OrderProposal.direction` with no
second sign flip anywhere. Direction comes **only** from the 10-minute body; the core detector's
bias, the previous day's trend and the H4 EMAs are not consulted. `place_order` sends
`ORDER_TYPE_BUY` for `"long"` and `ORDER_TYPE_SELL` for `"short"`
(`backend/app/broker/mt5_worker.py:555`). Both directions must be tested end-to-end; a strategy
that only ever buys is a bug.

**Two exits, one position.** Exit precedence:

1. The broker-side SL or TP can close the position at any moment.
2. If the position is still open at `exitTimeBroker` (default **07:45**), the runner requests a
   market close. This is unconditional — a missed 2R does **not** mean "hold longer".
3. If the runner is dead, the lifecycle's 16-bar time stop (~10:40) is the backstop.

The 2R TP is an early exit; it never replaces the time exit.

### 6.2 `app/session_transition/runner.py`

```python
ST_METHOD = "session_transition"

class SessionTransitionRunner:
    def __init__(
        self, *, broker, symbol, trade_fn, tick_fn, store, config_fn, notifier,
        decision_log, paused_fn, loop_ok_fn, offset_hours, clock=now_utc,
        sleep=asyncio.sleep, poll_s=5.0,
    ) -> None: ...

    async def run_forever(self) -> None:
        while True:
            try:
                await self._step(self._clock())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Session-transition step failed; continuing")
            await self._sleep(self._poll_s)

    async def _step(self, now_utc: datetime) -> None:
        cfg = self._config()
        if cfg is None or not cfg.enabled: return
        if self._paused() or not self._loop_ok(): return
        broker_now = now_utc + timedelta(hours=self._offset_hours)
        entry = self._at_broker_day(broker_now.date(), cfg.entryTimeBroker)
        exit_ = self._at_broker_day(broker_now.date(), cfg.exitTimeBroker)
        if entry <= broker_now < entry + timedelta(minutes=1, seconds=30):
            await self._maybe_enter(broker_now, entry, cfg)
        elif exit_ <= broker_now < exit_ + timedelta(minutes=5):
            await self._maybe_exit(broker_now)
```

`entry` and `exit_` are **broker-clock** datetimes. The M5/M15 bars are UTC, so the runner passes
`entry_utc = entry − timedelta(hours=offset_hours)` to `decide_signal`. `session_for_timestamp`
takes epoch ms, so it gets `utc_to_epoch_ms(entry_utc)`.


`_maybe_enter`:
1. `date = broker_now.date()`; if `self._handled_date == date`, return.
2. `open_st = [leg for leg in await store.list_open() if leg.get("method") == ST_METHOD]`;
   any → mark handled, return (idempotent after a restart).
3. Poll `broker.rates_from_pos("M5", 20)` and `("M15", 50)`.
   Keep M5 bars whose **UTC** open + 5 min ≤ `now_utc` (`broker_now − offset`); require the two
   signal bars. Drop the forming M15 bar; `atr = atr(m15_closed, 14)[-1]` (need ≥15 bars).
4. `mid = sum(tick_fn()) / 2` (fresh in-memory quote from the ingestion aggregator); if `None`,
   retry next poll until `entry + 90 s`, then `Skip("no-quote")`.
5. `decide_signal(...)`.
6. Build `OrderProposal(symbol=gold, direction=..., entry=mid, sl=..., tp=...,
   lots=100.0, setup_id=f"ST@{date}", run_id=f"st-{date}", session=session_for_timestamp(...),
   method=ST_METHOD, atr=atr, sl_distance=sl_dist)`. The session label comes from the repo's
   UTC classifier, so a 03:30 UTC entry is stored as `asian` even though you watch it as the
   06:30 broker slot. The strategy badge, not the session field, is what identifies it.
7. `outcome = await trade_fn(proposal, mid)`; mark handled on **every** terminal outcome
   (`filled`, `gate-veto`, `failed`, `entry-stale`), so a veto is one audit row, not a loop.
8. `decision_log.record(cycle=0, timestamp_ms=..., setup_id=f"ST@{date}",
   reason="st-filled" | "st-skip", gate=outcome.gate, detail=..., context={...})`.
9. On skip/veto and `cfg.notifySkips`: `notifier.notify_text(...)`.

`_maybe_exit`:
1. Find open ST legs. None → return.
2. At `exitTimeBroker` (or the first poll after it), request a market close via
   `broker.close_position(int(ticket))` **regardless of whether the 2R TP was hit**.
   `False` = already gone (SL/TP or manual), treat as done.
   `BrokerError` → log and retry next 5 s, up to 2 min, then leave it to the global time stop and
   send one Telegram alert.
3. Do **not** write the close here. `LifecycleManager` sees the ticket missing on its next cycle,
   resolves the deal, writes the close, links the decision outcome and sends the close Telegram.
   That keeps one bookkeeping owner.

### 6.3 `backend/app/main.py` wiring

Inside `_wire_live_loop`, after `scheduler` is built:

```python
st_runner = SessionTransitionRunner(
    broker=broker,
    symbol=gold,
    trade_fn=_trade_fn,
    tick_fn=_tick_fn,
    store=store,
    config_fn=_risk_config_fn,
    notifier=notifier,
    decision_log=decision_log,
    paused_fn=lambda: runtime.system_state == "paused",
    loop_ok_fn=lambda: scheduler.status().state == "running",
    offset_hours=settings.mt5_server_utc_offset_hours,
)

async def _st_supervisor() -> None:
    while True:
        try:
            await st_runner.run_forever()
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Session-transition runner crashed; restarting in 30 s")
            await asyncio.sleep(30)

app.state.session_transition_task = asyncio.create_task(_st_supervisor(), name="session-transition")
```

Do not create the task when `settings.live_loop_enabled` is false (same condition as the loop
task). In the lifespan `finally`, cancel it **before** cancelling the loop task and before
`broker.shutdown()`, and await it with `suppress(asyncio.CancelledError)`.

Also in `_cycle_once`, replace the ticket builder with a helper:

```python
def _core_tickets(legs: list[dict[str, Any]]) -> list[str | tuple[str, str]]:
    tickets = []
    for leg in legs:
        if leg.get("method") == ST_METHOD:      # own slot
            continue
        ticket = str(leg.get("ticket", ""))
        if not ticket:
            continue
        direction = leg.get("direction")
        tickets.append((ticket, direction) if direction in ("long", "short") else ticket)
    return tickets
```

`adopted` / untagged legs (`method is None`) still count for the core strategy: that is the safe
default. Only the explicit ST tag gets its own slot.

### 6.4 `backend/app/live/lifecycle.py`

Two guards, both at the point where a close arms the cooldown:

```python
if self._cooldown is not None and (leg is None or leg.get("method") != ST_METHOD):
    self._cooldown.record_close(...)
```

At `lifecycle.py:1201` (broker-close resolution) and `:1356` (loop flatten); both branches already
have `leg` in scope. Do **not** stop the
lifecycle managing ST legs — kill switch, Friday flatten and the 16-bar time stop must still
apply. With shipped defaults (`trailingStopEnabled=false`, `exitJudgeMode=off`,
`timeStopBars=16`) the only normal-path rule that could touch an ST leg is the time stop, at
≈10:40 broker, i.e. a backstop two hours after the 07:45 exit.

If trailing/exit-judge are ever enabled, decide explicitly whether they apply to ST. The plan
does not add a per-leg exit engine.

### 6.5 `backend/app/notify/telegram.py`

Add one method, mirroring `notify_trade`:

```python
def notify_text(self, text: str) -> None:
    """Fire-and-forget a raw message (skip notices, system notes)."""
    task = asyncio.create_task(self.send(text))
    self._tasks.add(task)
    task.add_done_callback(self._tasks.discard)
```

In `format_trade`, append a strategy tag only for the new strategy (so existing messages are
byte-identical):

```python
tag = "  ·  06:30 ST" if doc.get("method") == "session_transition" else ""
```

Add `method` to the close-side document read in `TradeLifecycleRepository.record_close`
(`backend/app/live/repository.py:352-365`).

### 6.6 DTOs and routes

| File | Change |
|---|---|
| `backend/app/db/models.py` | `SessionTransitionConfig`; `RiskConfig.sessionTransition`; `Position.method: str | None = None` |
| `backend/app/live/events.py` | `leg_to_contract_position` adds `"method": leg.get("method")` |
| `backend/app/services/account.py` | `to_position(..., method: str | None = None)` and pass it through |
| `backend/app/api/routes_positions.py` | read `ctx.trades.list_open()` once, build `{ticket: method}`, pass `method=...` per position; a read failure degrades to no badges, never a 500 |
| `backend/app/api/deps.py` | add `trades: TradeLifecycleRepository` to `AppContext` (a read-only instance built in lifespan is fine) |
| `backend/app/main.py` | build that read-only repository and include it in `AppContext` |

No new endpoint is required: `GET/PUT /api/risk-config` already round-trips the nested block, and
`GET /api/positions` / `GET /api/trades` already return the fields the UI needs.

---

## 7. Frontend

### 7.1 Contract (`frontend/src/api/contract.ts`)

```ts
export interface SessionTransitionConfig {
  enabled: boolean;
  entryTimeBroker: string;   // "HH:MM", broker server clock
  exitTimeBroker: string;
  minBodyAtr: number;
  slAtrMultiple: number;
  takeProfitR?: number | null;
  notifySkips: boolean;
}

// RiskConfig
sessionTransition: SessionTransitionConfig;

// DEFAULT_RISK_CONFIG
sessionTransition: {
  enabled: false,
  entryTimeBroker: '06:30',
  exitTimeBroker: '07:45',
  minBodyAtr: 0.4,
  slAtrMultiple: 0.75,
  takeProfitR: 2,
  notifySkips: true,
},

// Position
method?: string | null;

// Trade — widen, do NOT add to the StrategyMethod union
method?: StrategyMethod | 'session_transition';
```

`StrategyMethod` stays the four backtest methods. Adding `session_transition` there would let the
UI send it to `POST /api/backtests`, which the runner rejects.

### 7.2 Settings UI

**One form, not two.** `PUT /api/risk-config` replaces the whole config, and `RiskEditor` already
holds a local draft. A second card with its own Save button would clobber unsaved edits in the
other. Therefore:

- Add a **Session transition** group inside `RiskEditor.tsx`, after the risk controls and before
  the reason/save row, with a divider and its own heading.
- Add `'sessionTransition'` to the explicit `FIELDS` dirty list (`RiskEditor.tsx:201-206`) and to
  the reset comparison.
- Fields:
  - `Switch` — Enable strategy (caption: "default off; own position slot").
  - `<input type="time" step="300">` — Entry time, default 06:30. Caption:
    "Broker server time. On this server 06:30 ≈ 03:30 UTC. Change to 05:30 when the UK clock
    shifts if that is what you want."
  - `<input type="time" step="300">` — Close time, default 07:45. Caption:
    "Measured best in the 07:15–07:45 window."
  - `NumberField` — Min body (× ATR), default 0.4.
  - `NumberField` — Stop (× ATR), default 0.75.
  - `NumberField` — Take profit (R), default 2.0, blank allowed = time exit only. Caption:
    "Early exit only. If 2R is not hit, the trade still closes at the close time."
  - `Switch` — Telegram skip notices.
- **Hard exit rule:** whatever the TP does, an open position is closed at the close time
  (default 07:45 broker, inside the 07:15–07:45 window).
- A muted summary line computed from the draft:
  `"06:30 → 06:40 signal · close 07:45 · 0.4×ATR filter · 1 trade/day"`.
- The existing Save button persists everything. No new store slice, no new REST call.

### 7.3 Positions and trade log

- `PositionsTable.tsx`: add a small badge under Direction, from `position.method`:
  `06:30 ST` for `session_transition`, `Core` for `detector_only`/other, `—` for absent. Keep the
  table at 7 columns by nesting the badge under the direction cell (no horizontal squeeze).
- `TradesTab.tsx`: add a **Strategy** column using the same label helper.
- `frontend/src/components/audit/format.ts`: add `strategyLabel(method?: string | null): string`.
- Empty state copy for positions changes from "The pipeline is flat" to "Flat — no strategy is
  holding a position" (the page is no longer pipeline-only).

---

## 8. Telegram

| Event | Source | Message |
|---|---|---|
| Entry | Existing `TradeLifecycleRepository.record_open` → `notify_trade("open", doc)` | existing open template + `· 06:30 ST` |
| Exit | Existing `record_close` → `notify_trade("close", doc)` | existing close template + `· 06:30 ST`; reason is `sl`/`tp` when the broker closed it, or `broker-close` when the 07:45 market close is resolved by the lifecycle |
| Skip | New `notify_text` from the runner | `06:30 ST skip — flat-open (body 0.8 < 1.6 ATR)` or `gate-veto: open-risk` |
| Runner failure | New `notify_text` after the close-retry window | `06:30 ST close failed for ticket N; global time stop will act` |

Setup:
1. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `backend/.env` (never commit).
2. Add both keys to `backend/.env.example` — they are currently missing there.
3. Restart the backend (the notifier is built once at wiring, `main.py:705`).
4. Verify without trading:
   `uv run python -c "import asyncio; from app.settings import get_settings; from app.notify.telegram import build_notifier; n=build_notifier(get_settings()); print(asyncio.run(n.send('gold bot OK')) if n else 'disabled')"`
5. Telegram is best-effort: one attempt, no retry, never raises into the loop. A missed message
   is not a missed trade.

---

## 9. Tests

### 9.1 New — pure strategy

`backend/tests/test_session_transition_strategy.py`

- body > 0 → **long/BUY**; body < 0 → **short/SELL**; body == 0 → skip.
- Long geometry: `sl < entry < tp`; short geometry: `tp < entry < sl`. Both sides mirror exactly.
- `abs(body) == minBodyAtr × atr` is inclusive (trade); just below is a skip.
- SL/TP geometry for long and short, with `takeProfitR` set and `None`.
- Missing 06:30 or 06:35 M5 bar → `no-data`, never a guess.
- Forming bar / future bar is not used.
- `broker_hhmm_to_utc("06:30", offset=3) == 03:30 UTC`; offset 2 → 04:30; date roll-over at
  broker 00:30 with offset 3.
- Invalid `HH:MM` and `exit <= entry` are rejected by the model.

### 9.2 New — runner

`backend/tests/test_session_transition_runner.py` (FakeBroker, injected clock/sleep)

- disabled → zero broker/trade calls.
- paused or `loop_ok=False` → zero calls.
- **body > 0** at 06:40:05 → exactly one `trade_fn` call with `direction="long"`,
  `method="session_transition"`, `setupId="ST@<date>"`, SL below entry, TP above entry.
- **body < 0** at 06:40:05 → exactly one `trade_fn` call with `direction="short"`,
  SL above entry, TP below entry. This is the explicit sell-side check.
- second poll in the same window → no second call.
- restart after a fill with the leg still open → no second call.
- restart after 06:41 → no call (age guard).
- flat body → zero trade calls, one skip decision, one Telegram text.
- an existing ST leg → no new entry (own cap).
- a core leg open → ST **does** enter (own slot).
- 07:45 with the position still open and **TP not hit** → `close_position` called once.
- TP/SL already closed the position → `close_position` returns `False`, no error, no duplicate.
- close raises twice then succeeds → retries, one close.
- close fails for the whole window → one alert, no crash.
- decision row has the outcome link target (`ST@date`) that the lifecycle can resolve.

### 9.3 New — isolation and config

- `_core_tickets` excludes `session_transition` but keeps untagged/adopted legs.
- A closed ST leg does not arm `LossCooldown`; a core loss still does.
- `RiskConfig` without `sessionTransition` loads with `enabled=False`.
- A full UI save round-trips the nested block; "Reset to defaults" keeps it off.
- `leg_to_contract_position` includes `method`.
- `/api/positions` returns the method when the leg is known and `null` when the DB read fails.
- `format_trade("open"/"close", {..., method: "session_transition"})` includes the tag;
  a detector message is unchanged.

### 9.4 Regression gates

From `backend/`:

```bash
uv run pytest -q
uv run ruff check app tests
uv run ruff format --check app
uv run mypy app
```

From `frontend/`:

```bash
npm run build
npm run lint
```

Specific existing suites that must stay green without edits unless a test's expected dict gains
`method`:

- `tests/test_live_scheduler.py` — phase order and `rates_calls == ["M15","H1","H4"]` (the runner
  is a separate task, so this must not change).
- `tests/test_live_parity.py`, `tests/test_pipeline_parity.py`, `tests/test_backtest_parity.py`,
  `tests/test_detector.py`, `tests/test_exit_variants.py`.
- `tests/test_live_emissions.py` (position DTO shape), `tests/test_orders.py`,
  `tests/test_lifecycle.py`, `tests/test_config_migrations.py`.

### 9.5 Manual QA (add to `docs/operations/testing-guide.md`)

1. Start backend with the strategy **disabled**; confirm no `session-transition` task log lines,
   no behaviour change in the core loop.
2. Enable in Settings; watch the next 30 s: the task logs "armed for <date> 06:40 broker".
3. Temporarily set the entry time to 2 minutes from now on a demo day (or use the dry-run
   harness) and confirm: M5 read, decision row, order attempt, Telegram.
4. Confirm the position appears with the `06:30 ST` badge and the trade appears with the
   Strategy column after close.
5. Press the kill switch with an ST position open; both positions flatten.

---

## 10. Implementation steps

Each step ends with a verifiable gate. Do not proceed on a red gate.

### Step 1 — Pure strategy + config (half day)

1. Add `SessionTransitionConfig` to `db/models.py`; add to `RiskConfig`.
2. Create `app/session_transition/{__init__,strategy}.py`.
3. Add `tests/test_session_transition_strategy.py` and the config round-trip tests.
4. Run `uv run pytest -q tests/test_session_transition_strategy.py tests/test_config_migrations.py`
   then the full backend gates.

**Verify:** pure tests pass; old stored config docs load with `enabled=False`.

### Step 2 — Runner + wiring (1 day)

1. Create `runner.py` with the state machine above.
2. Wire it in `_wire_live_loop` and lifespan shutdown.
3. Add `_core_tickets` and use it in `_cycle_once`.
4. Add the cooldown guard in `lifecycle.py`.
5. Add `notify_text`, the close-doc `method`, and the strategy tag.
6. Add `tests/test_session_transition_runner.py` and the isolation tests.

**Verify:** the runner tests pass; the full suite, ruff, format and mypy pass; a dry run with a
temporarily shifted clock places exactly one FakeBroker order and closes it.

### Step 3 — DTO + UI (half day)

1. Add `Position.method`, `AccountService.to_position(..., method)`, the `/api/positions` join,
   and the `AppContext.trades` field.
2. Update `contract.ts` (nested type, defaults, `Position.method`, widened `Trade.method`).
3. Add the Settings group and the dirty field.
4. Add the badges to `PositionsTable` and `TradesTab`.

**Verify:** `npm run build`, `npm run lint`; manual: toggle on, save, reload, value persists;
positions/trades show the badge.

### Step 4 — Docs + runbook (half day)

1. Add this plan to `docs/README.md` and the task map in `docs/agent/README.md`.
2. Update `docs/agent/architecture.md` (new task/process, new package, new config field).
3. Update `docs/agent/strategy.md` (second strategy, own slot, not a `method`).
4. Update `docs/agent/data-and-api.md` (config block, `Position.method`, trade method tag).
5. Update `docs/agent/glossary.md` (`st-*` reasons) and `testing-guide.md` (manual QA above).
6. Add `backend/scripts/session_transition_study.py` — the Phase 0 study made reproducible
   (Mongo only, no MT5, no Backtrader) and print the exit/filter table.

**Verify:** every doc link resolves; the study script runs, and the reproduction gap vs §3 is documented in §12.

### Step 5 — Demo rollout (Monday)

1. Sunday evening: implement, gates green, backend restarted, Telegram test message received.
2. Settings: enable, keep `06:30 → 07:45`, `0.4 / 0.75 / 2R`, risk stays at the global 0.5%.
3. Monday 06:25 broker: confirm the log shows "armed"; do not touch the config after 06:29.
4. Monday 06:40: entry or a skip message. **A skip is the normal outcome (~69% of days; ~31% trade).** See §12.
5. Monday 07:45: close, Telegram, trade log.
6. Review after 10 trading days: count, win rate, mean R, PF, max drawdown, and compare with the
   Phase 0 distribution. Disable if PF < 1.0 after 20 trades or if any gate/slot interaction
   misfires.

---

## 11. Risks and open items

| Risk | Mitigation |
|---|---|
| Thin, selected edge; 2025 and 2026 both thin (+0.095R / +0.102R) | Default off; demo only; 20-trade review; 0.5% risk |
| Clock ambiguity / DST | Config is broker time; offset comes from `MT5_SERVER_UTC_OFFSET_HOURS`; UI shows the UTC hint; changing 06:30→05:30 is a config edit |
| Two positions double nominal exposure | Open-risk cap 3%, daily-loss cap 4%, notional cap 150%, hedging account; both are visible in one blotter |
| ST loss arms the core cooldown | Explicit guard in `lifecycle.py` |
| ST leg consumes the core slot | Ticket filter excludes `method="session_transition"` |
| Core position blocks ST via `maxPositionsPerSymbol` | Default is `None`; if an operator sets it to 1, ST is vetoed by the engine. Document in the Settings caption |
| Backend restart between 06:40 and 06:41 after a fill | Open-leg check; after 06:41 the age guard prevents a duplicate |
| Runner crash | Dedicated supervisor + 30 s backoff; broker SL/TP + global 16-bar time stop remain |
| Telegram outage | Best-effort, never blocks; trade still recorded |
| `min_body=0.4` overfit | Forward test; the study script is committed for re-runs |
| M1/M5 history limits | M5 from 2025-04 is enough for this rule; no 2024 claim |
| Nested config shows as one audit diff | Accepted; flatten later if needed |

**Open item for you:** whether to allow the ST strategy to trade when the core strategy is
**halted by a parity mismatch**. This plan says **no** (`loop_ok = status == "running"`), because a
parity halt means the live feed and stored bars disagree — a data-integrity warning that should
stop all new entries. If you want ST to ignore parity halts, it is a one-line change in
`loop_ok_fn`, but I recommend against it.

---

## 12. Appendix — Phase 0 reproduction

The study uses only stored bars, so it is safe to re-run at any time:

```bash
cd backend
uv run python scripts/session_transition_study.py --from 2025-04-23 --to 2026-10-23
```

**Original one-off study (2026-10-25) - the script does NOT return these numbers; see the reproduction check below:**

```
exit 07:15  sl=0.75 rr=0  n=384  mean=-0.005R   (filtered n=147: +0.061R)
exit 07:30  sl=0.75 rr=0  n=384  mean=+0.034R   (filtered n=147: +0.147R)
exit 07:45  sl=0.75 rr=0  n=384  mean=+0.086R   (filtered n=147: +0.242R)
min_body=0.4 sl=0.75 rr=0 n=147 mean=+0.242R  PF=1.61  t=+2.12
  2025 +0.291R   2026 +0.199R
min_body=0.4 sl=0.75 rr=2 n=147 mean=+0.169R  PF=1.43  t=+1.90
placebo: 03:30 UTC ranks 2/26 (05:00 UTC is +0.117R)
reverse signal: -0.16R
```

> **Reproduction check - 2026-10-25 (Step 4).** The command above, on the same 105,822 M5 bars /
> 384 signal days, returns **n=118, +0.098R, PF 1.20, t +0.69** for `min_body=0.4` (2025 +0.095 /
> 2026 +0.102), and **-0.033R** with `rr=2` - not the n=147 / +0.242R column above. The plan's trade
> counts (384/249/181/147) reproduce only with a 15-minute body (`close(03:45) - open(03:30)`, five
> minutes after the documented 03:40 entry); the shipped two-bar body gives 383/233/158/118.
> Corrected filtered placebo (min_body=0.4): 03:30 ranks 4/26 (+0.098R), best 05:00 +0.251R;
> reverse -0.150R. The §3 tables and the expected-shape block above are the original one-off study,
> not reproducible evidence: judge the rule forward.

---

## 13. File map (summary)

| New | Purpose |
|---|---|
| `backend/app/session_transition/__init__.py` | Package exports |
| `backend/app/session_transition/strategy.py` | Pure signal/SL/TP/clock logic |
| `backend/app/session_transition/runner.py` | Async 06:30 task, entry/exit, skip notices |
| `backend/tests/test_session_transition_strategy.py` | Pure tests |
| `backend/tests/test_session_transition_runner.py` | Fake-clock/FakeBroker tests |
| `backend/scripts/session_transition_study.py` | Reproducible Phase 0 study |
| `docs/plans/2026-10-25-session-transition-0630.md` | This plan |

| Edited | Change |
|---|---|
| `backend/app/db/models.py` | `SessionTransitionConfig`, `RiskConfig.sessionTransition`, `Position.method` |
| `backend/app/main.py` | Runner wiring + supervisor, ticket filter, read-only trades repo on `AppContext`, shutdown |
| `backend/app/live/lifecycle.py` | ST closes do not arm the core cooldown |
| `backend/app/live/events.py` | Position DTO carries `method` |
| `backend/app/services/account.py` | `to_position(..., method)` |
| `backend/app/api/routes_positions.py` | Join the leg method onto broker positions |
| `backend/app/api/deps.py` | `AppContext.trades` |
| `backend/app/notify/telegram.py` | `notify_text`, strategy tag on ST messages |
| `backend/.env.example` | Telegram keys |
| `frontend/src/api/contract.ts` | Nested config type + defaults, `Position.method`, widened `Trade.method` |
| `frontend/src/components/settings/RiskEditor.tsx` | Session-transition group, dirty field |
| `frontend/src/components/live/PositionsTable.tsx` | Strategy badge |
| `frontend/src/components/audit/TradesTab.tsx` | Strategy column |
| `frontend/src/components/audit/format.ts` | `strategyLabel` |
| `docs/README.md`, `docs/agent/*`, `docs/operations/testing-guide.md` | Living docs |
