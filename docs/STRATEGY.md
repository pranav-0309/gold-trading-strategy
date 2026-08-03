# STRATEGY v1.4 — TIPS-DXY Regime Gold Breakout

**Status:** Draft, pre-implementation
**Asset:** XAUUSD (spot gold, USD)
**Broker:** OANDA UK (FCA), v20 REST API — paper on `fxTrade Practice`, live on `fxTrade`
**Time zone:** UAE (UTC+4) for all session/event definitions; OANDA timestamps in UTC
**Timeframe:** 4H execution, daily regime
**Account:** $100,000 paper (scales linearly to live)
**Author:** Refined from Perplexity proposal after critical review; v1.2 incorporates execution semantics and cross-document resolved decisions; v1.3 added Small Account Mode; v1.4 applies documentation fixes

---

## 1. Thesis

Gold is a **macro instrument**, not a generic asset. Its direction is driven primarily by:

1. **Real yields** (TIPS) — strongest inverse driver
2. **US dollar (DXY)** — inverse under normal conditions, breaks during crises
3. **Risk-off flows** (VIX) — gold as safe haven in stress
4. **Central bank accumulation** (structural bid, not a real-time signal)

A breakout momentum strategy **only works when the macro winds align**. The regime filter keeps the system out of gold's worst chop, and the breakout catches the legs where the trend is real.

---

## 2. Naming

- **Working name:** TIPS-DXY Regime Gold Breakout
- **Short name:** Macro Regime Gold Swing
- **Internal codename:** `MRG`

---

## 3. Data requirements

| Variable | Source | Symbol / endpoint | Frequency | Notes |
|---|---|---|---|---|
| XAU/USD price (candles) | **OANDA v20 REST** | `XAU_USD` (candles endpoint, granularity `H4`) | 4H OHLC | Primary for both backtest and live; v20 history goes back to ~2003 for XAU/USD. Request `alignmentTimezone=UTC`, `dailyAlignment=0`, `smooth=false` to get UTC-aligned, non-smoothed 4H candles. OANDA's default 4H candle boundaries are NY-local, which would shift with DST. |
| XAU/USD price (fallback) | yfinance `GC=F` | — | 4H | Use only if OANDA candle history is missing a date range |
| DXY | yfinance `DX-Y.NYB` | — | Daily close | Single source; data is stable |
| 10Y TIPS real yield | FRED `DFII10` | — | Daily | 1-day publication lag in live/paper. In backtest, use the value as it would have been available at decision time (i.e., lagged). The optional 10Y-nominal-minus-5Y5Y-breakeven proxy is NOT a true 10Y real yield (different tenor mismatch); use only as a fallback if DFII10 stops publishing. |
| VIX | yfinance `^VIX` | — | Daily close | |
| Event calendar | FMP `/stable/economic-calendar` API (free tier) + local `events.json` fallback | — | 1×/day at 01:30 UAE | SQLite `events` |

**v1 does NOT use:** COT positioning (3-day lag), GLD share count (Western ETF only), CFTC data.

**OANDA v20 API endpoints used:**
- Candles: `GET /v3/instruments/XAU_USD/candles`
- Pricing (live): `GET /v3/accounts/{id}/pricing`
- Orders: `POST /v3/accounts/{id}/orders`
- Positions: `GET /v3/accounts/{id}/positions`
- Streaming: `GET /v3/accounts/{id}/pricing/stream` (SSE)

---

## 4. Time zone and sessions

All internal logic uses **UAE time (UTC+4)** for scheduling. OANDA's v20 API returns UTC timestamps (RFC3339) — convert at the boundary.

### Daily regime evaluation
- **Time:** 01:15 UAE (= 21:15 UTC, just after NYSE close at 16:00 ET)
- **Why:** TIPS, DXY, VIX all settled; `ingest_daily` runs at 01:00 UAE; `eval_regime` runs at 01:15 UAE (15 min buffer). Gives 2-hour buffer before Asian session opens at 03:00 UAE.

### 4H candle schedule (OANDA, in UAE time)
- Candles close at 04:00, 08:00, 12:00, 16:00, 20:00, 00:00 UAE.
- **Signal evaluation window:** first 15 minutes after each 4H close.

### Event times in UAE
| Event | Local time (ET/CET) | UAE time (UTC+4) |
|---|---|---|
| FOMC announcement | 14:00 ET | 22:00 UAE |
| FOMC press conference | 14:30 ET | 22:30 UAE |
| CPI release | 08:30 ET | 16:30 UAE |
| NFP (first Friday) | 08:30 ET | 16:30 UAE |
| PCE inflation | 08:30 ET | 16:30 UAE |
| ECB rate decision | 14:15 CET | 17:15 UAE |

---

## 5. Regime filter (daily, evaluated at 01:15 UAE)

### State machine

- `BULL` — at least 2 of 3 conditions bullish
- `BEAR` — at least 2 of 3 conditions bearish
- `MIXED` — contradictory signals (1 vs 2 or ambiguous)

### Conditions

| # | Condition | Bullish | Bearish |
|---|---|---|---|
| 1 | TIPS real yield 20-day change | Negative (falling) | Positive (rising) |
| 2 | DXY vs 50-day SMA | Below | Above |
| 3 | VIX | >25 OR rising 5-day change | <15 AND falling 5-day change |

### Hysteresis

- State must persist for **2 consecutive daily evaluations** before switching.
- Prevents whipsaw when conditions flicker across the threshold.

### Behavior by state

| State | Behavior |
|---|---|
| `BULL` | New entries: LONG allowed at FULL size. Existing positions: hold, normal trail. |
| `MIXED` | New entries: LONG allowed at 50% SIZE (not 100%). Existing positions: hold with TIGHTENED trail (1× ATR, not 2×). NOTE: this is a sizing rule, not a flat rule — the strategy still enters longs in MIXED but smaller. |
| `BEAR` | New entries: NONE (long-only v1.2; shorts are a later candidate). Existing positions: CLOSE any open longs on the first daily evaluation that regime becomes BEAR. |

**v1.2 simplification:** No short side. `BEAR` state → close longs, sit flat. (Shorts are a later v1.2+ candidate.)

---

## 6. Execution layer (4H chart, OANDA `XAU_USD`)

### Entry — long

All must be true:
1. Regime = `BULL` or `MIXED` (50% size in `MIXED` per §5)
2. Current 4H candle closes **above** the highest high of the **previous 50** four-hour candles (Donchian breakout, period 50; excludes the current candle to avoid look-ahead)
3. Entry is **not** within 24 hours before an FOMC, CPI, NFP, PCE, or ECB release
4. OANDA `XAU_USD` spread ≤ $0.30 at the 4H close (skip if wider)
5. No new entry if daily loss limit hit (see §9)
6. No open XAU/USD position

**Entry in small account mode:** all standard entry rules apply, with the stop, take-profit, and sizing per the small account mode parameters in §7.

Only one XAU/USD position is open at a time. New entry signals are rejected if a position is currently open, regardless of state (entry, trimmed, or trailing). This prevents pyramiding.

### Entry — short (deferred)

Mirror of long entry, only when regime = `BEAR`.

### Why period 50 (not 20)

20 four-hour candles = ~3.3 trading days. Too tight for gold; gets chopped out by intraday noise and re-entered late. 50 ≈ 8 trading days, captures the swing-timeframe breakout that pairs with the macro regime.

### Why no volume filter

OANDA's XAU/USD tick volume is real but not standardized across brokers; v1 skips the volume filter. A later v1.2 revision may add a tick-volume proxy.

### Execution semantics

- **Entry:** signal generated at 4H candle close; fill at the NEXT 4H candle's open. No intra-candle fills. Slippage: 0.5 × spread unfavorably. If the gap at next-open exceeds the stop distance, the trade is filled at the open anyway (gap risk is accepted).
- **Stop:** evaluated at each 4H candle close. If the candle's low (for longs) traded through the stop level intra-candle but closed above, the stop is NOT triggered — we use the close, not the intra-candle low. This is the canonical "no look-ahead" treatment.
- **Trim:** evaluated at each 4H candle close. If the candle's high (for longs) reached the +1× ATR / +2× ATR level intra-candle, the trim is triggered.
- **Time stop:** checked at each 4H close; position age measured in 4H candles since entry.
- **No pyramiding:** only one XAU/USD position is open at a time. A new entry signal is rejected if a position is currently open (regardless of state).

---

## 7. Position sizing (OANDA units, not lots)

### Important: OANDA unit convention

OANDA v20 trades XAU/USD in **units, where 1 unit = 1 troy ounce** (no 100-oz "standard lot" multiplier like MT5). This changes the sizing math:

### Formula

```
risk_dollars      = account_equity * risk_pct
stop_distance     = atr_4h * 1.5          # in dollars
units             = risk_dollars / stop_distance
units             = max(units, 1)          # OANDA minimum: 1 unit
units             = min(units, max_units_cap)  # safety cap
```

### Parameters

| Parameter | Paper ($100K) | Live ($1,000) | Live ($6,000) |
|---|---|---|---|
| `risk_pct` | 0.01 (1%) | 0.01 (1%) | 0.01 (1%) |
| `max_units_cap` | 500 | 5 | 30 |
| `atr_mult_stop` | 1.5 | 1.5 | 1.5 |
| `max_open_risk_pct` | 1.5% | 1.5% | 1.5% |

### Honest constraint: minimum account for proper risk

With OANDA's 1-unit minimum, the practical minimum account for 1% risk on a typical 4H stop ($40–$60) is:

| Account | 1% risk | Units at $50 stop | Effective risk per trade |
|---|---|---|---|
| $200 | $2 | 1 (minimum) | 25% — **violates 1% rule** |
| $1,000 | $10 | 1 (minimum) | 5% — violates 1% rule |
| $3,000 | $30 | 1 (minimum) | 1.7% — close |
| $6,000 | $60 | 1.2 → 1 | 0.8% — within 1% |
| $100,000 | $1,000 | 20 units | 1% — clean |

**Hard floor on minimum risk:** if the computed position size (rounded to OANDA's 1-unit minimum) would risk more than 1.5% of account equity, the entry is REJECTED. This is a hard circuit-breaker, not configurable. At $200 and $1,000 accounts, the 1-unit minimum risks 25% and 5% respectively, both above the 1.5% floor — so entries are rejected at these account sizes until equity reaches ~$4,000 (where 1 unit × $60 stop = 1.5% risk). This overrides the 1% risk target and the 1.5% max-open-risk cap; the strategy will not trade at accounts that can't honor the cap.

**Implication:** The system remains flat until the account can honor the 1.5% hard floor. Around $4,000 is the minimum at a $60 stop; ~$6,000 allows the 1% target across typical $40–$60 stops.

### Small account mode (equity < $4,000)

When account equity is below $4,000, the strategy operates in a **simplified mode** designed to keep per-trade risk bounded at small account sizes. This mode is user-elected and acknowledged to have a smaller edge than the full spec — tight stops get stopped out more often, and the trim structure doesn't apply.

**Activation:** when current equity < $4,000. When equity rises back above $4,000 (e.g., profitable run), the strategy reverts to the full spec automatically.

**Mode differences from the full spec:**

| Parameter | Full spec | Small account mode |
|---|---|---|
| Stop ATR multiplier | 1.5× ATR | **0.1× ATR** |
| Trim structure (entry → trim 1 → trim 2 → trailing) | Active (1×/2× ATR trims, 2× ATR trail) | **Disabled** |
| Take-profit | None (trail only) | **Single TP at +1× ATR, close 100%** |
| Per-trade risk cap | 1.5% of equity | **2% of equity** (relaxed) |
| Position sizing formula | `risk_dollars / stop_distance` | Same formula, with the cap above |
| Position size minimum | 1 unit (OANDA) | 1 unit (OANDA) |
| Position size maximum | 500 units (for $100K) | 50 units (for $4K) |
| Time stop | 80 4H candles | 80 4H candles (same) |
| Regime requirements | BULL or MIXED (50% size) | BULL or MIXED (50% size) — same |
| Event-day rules | Pre-event block | Pre-event block — same |

**Per-trade risk at typical 4H ATR values (small account mode):**

| Account | Stop (0.1× ATR) | Risk per 1 unit | % of equity |
|---|---|---|---|
| $200 | $4 (0.1× $40 ATR) | $4 | 2.0% |
| $500 | $4 | $4 | 0.8% |
| $1,000 | $4 | $4 (sized to 1 unit; could size up to 2.5 units for 1% target) | 0.4% |
| $2,000 | $4 | $4 (sized up to 5 units for 1% target) | 0.2% |
| $3,999 | $4 | $4 (sized up to ~10 units for 1% target) | 0.1% |

Note: at $200, the 1-unit OANDA minimum dominates and forces 2% risk per trade (not the 1% target). Above $1,000, the 0.1× ATR stop is so tight that the position size naturally grows to maintain the 1% target.

**Trade-off acknowledgment:** small account mode with 0.1× ATR is a different strategy than the full spec. The Donchian breakout signal is the same, but the stop-and-take-profit structure degenerates to a simple "tight stop, 1× ATR target, walk away" model. The strategy's win rate will likely be lower (more stopped out by noise) and the win/loss ratio will be ~1:1 instead of the 1.5:1 the full spec aims for. **The strategy's edge is reduced; this mode is for accessibility to small accounts, not for optimal performance.** A backtest of this mode (vs. the full spec) is required before relying on it in live trading.

**Backtest gate for small account mode:** the source of truth is `BACKTEST.md` §15.5 (metrics and targets) and §15.6 (decision gates) — those targets override the §12 full-spec targets. The same hard floors from §12 apply, but tested specifically with the 0.1× ATR stop and single take-profit. If the backtest fails (PF < 1.3, max DD > 12%, win rate < 40%), the small account mode is not approved for live trading — the user should run paper at $100K until equity reaches $4K.

For paper trading on $100K, the 1% rule is always honored.

`max_open_risk_pct` is the total across all open positions (initial + trims). Trims reduce this, not adds.

**ATR(14, 4H) definition:** True Range for each 4H candle = `max(high − low, |high − close_prev|, |low − close_prev|)`. ATR(14) is the 14-period Wilder smoothing of True Range (i.e., `ATR_t = (13 × ATR_{t-1} + TR_t) / 14`), seeded by the simple mean of the first 14 TRs. For the strategy, **ATR is frozen at entry** (used for initial stop, trim 1 trigger, trim 2 trigger, and trim 2 trailing stop). The 2× ATR chandelier trail uses the current ATR (recomputed each 4H), so the trail tightens as volatility falls.

---

## 8. Stop, trail, and exit

### Initial stop
- Long: entry − 1.5 × ATR(14, 4H)
- Short: entry + 1.5 × ATR(14, 4H) (deferred)

### Trimming (replaces Perplexity's "scale-in")

| Trigger | Action |
|---|---|
| Position +1× ATR in profit | Close ⅓, move stop to breakeven |
| Position +2× ATR in profit | Close ⅓, trail stop to entry + 1× ATR |
| Remaining ⅓ | Trail with 2× ATR chandelier until stopped or time exit |

**Trim quantity precision:** trims are `floor(units / 3)` for the first trim, `floor(remaining / 2)` for the second, with the residual staying in the final ⅓. If `units < 3` (which happens at small accounts), the first trim closes the full position — no second trim is possible. The strategy does not place trim orders that would result in fractional units OANDA can't fill.

Trims reduce exposure. We do **not** add to positions — adding doubles risk at the worst moment.

### Trailing stop math

```
trail = highest_high_since_entry - 2 * ATR(14, 4H)   # for longs
```

Trail only ratchets in the favorable direction. Never loosens.

### Time stop

- Close all remaining position at **80 four-hour candles** (~13 trading days, since 4H candles close 6 times per trading day for XAU/USD) if not stopped out.
- Earlier exit only if regime flips to `BEAR`. In `MIXED`, positions are held with tightened trail (1× ATR) per §5.

### Crisis mode (replaces Perplexity's 3-day override)

- If VIX > 35 **or** VIX spikes >20% in a day → tighten trail to **1× ATR**, take 50% off at +1× ATR instead of ⅓.
- Do **not** disable the DXY filter — the breakout itself is the signal; let stops do the work.

---

## 9. Risk circuit breakers

| Trigger | Action |
|---|---|
| Daily P&L ≤ −2% | No new entries for the rest of the day |
| Weekly P&L ≤ −5% | Pause 5 trading days, review |
| Monthly P&L ≤ −8% | Reduce `risk_pct` to 0.5% for next month |
| Trailing 30-day DD ≤ −10% | Full system pause, manual review before resuming |

P&L is computed as **realized + unrealized** of all open positions at each circuit-breaker check (end of day for daily, end of week for weekly, etc.). Unrealized P&L uses the most recent 4H candle close. All percentages are of starting equity for the period (e.g., Monday's open for weekly), not peak equity.

---

## 10. Event-day handling

Windows in **UAE time (UTC+4)**:

| Event | Pre-event block | Event window | Resume |
|---|---|---|---|
| FOMC (22:00 UAE) | T−24h = 22:00 UAE prior day | T−2h to T+1h (20:00–23:00 UAE) | 23:00 UAE, on next 4H close (00:00 UAE) |
| CPI / NFP / PCE (16:30 UAE) | T−24h = 16:30 UAE prior day | T−2h to T+1h (14:30–17:30 UAE) | 17:30 UAE, on next 4H close (20:00 UAE) |
| ECB (17:15 UAE) | T−24h = 17:15 UAE prior day | T−2h to T+1h (15:15–18:15 UAE) | 18:15 UAE, on next 4H close (20:00 UAE) |

During pre-event block: no new entries, existing positions trail at 1× ATR.
During event window: no entries, manual override allowed.

Event types: FOMC, CPI, NFP, PCE, ECB rate decision. Maintain a static calendar of next 12 months, refreshed monthly.

---

## 11. Seasonal overlay (optional, v1.1 disabled)

Historical bullish windows for gold: late December–January, August–September.

- **v1.2:** Disabled by default. Documented but not coded.
- **Rationale:** Avoid data-mining bias in the backtest. May enable in v1.2 with explicit out-of-sample validation.

---

## 12. Backtest plan

### Data
- XAU/USD 4H: 2010-01-01 to 2026-07-31 from OANDA v20 `/v3/instruments/XAU_USD/candles` (supplement with yfinance `GC=F` if any range is missing)
- DXY, TIPS, VIX: same window, daily

### Method
- **Rolling out-of-sample**, not single split:
  - Train: 6 months
  - Test: 1 month
  - Roll forward monthly
- Note: this is fixed-parameter expanding-window out-of-sample testing, not classical walk-forward (which would optimize parameters on each train window). True walk-forward is a v1.2 candidate.
- Segment reports:
  - Full 2010–2026
  - 2010–2021 (pre-central-bank-bid regime)
  - 2022–2026 (post-regime shift)

### Targets

| Metric | Target | Hard floor |
|---|---|---|
| Profit factor | >1.5 | >1.3 |
| Max drawdown | <8% | <12% |
| Win rate | >45% | >40% |
| Expectancy per trade | >0.3R | >0.1R |
| Sharpe (annualized) | >1.0 | >0.5 |
| Trades (full period) | >200 | >100 |

**Go/no-go gate:** If full-period or 2022–2026 segment fails the hard floor, do not paper trade. Iterate the spec.

### Reporting

Equity curve, monthly returns heatmap, regime-state coverage analysis (how often is each state active), and breakdown of wins/losses by regime.

---

## 13. Paper trading rules

- **Platform:** OANDA `fxTrade Practice` (paper), $100,000 (Manual execution is optional and for learning only; the system itself does not place orders in paper mode per `PAPER_TRADING.md` §5.)
- **API:** OANDA v20 REST (same code as live; only the base URL and account ID differ)
- **Duration:** Minimum 3 months, minimum 30 trades, whichever is later
- **Metrics tracked:** PF, win rate, max DD, Sharpe, expectancy, slippage observed, time-in-trade
- **Daily check:** Manually verify the regime state matched the system's evaluation (catch data bugs early)
- **No parameter changes** during the paper period — frozen spec

---

## 14. Go-live criteria

All must be true:
1. Paper profit factor >1.3 sustained across ≥30 trades
2. Paper max drawdown <10%
3. Paper Sharpe >0.8
4. OANDA `XAU_USD` spread confirmed ≤$0.30 at typical hours (test multiple sessions)
5. Manual kill-switch tested (can flatten all positions in <60 seconds via OANDA v20 per-instrument position close)
6. No data-source outages during paper period longer than 1 trading day

**Live sizing ramp:**
- Do not trade below the §7 hard-floor account size; start at ~$4,000 only when the actual stop distance keeps risk ≤1.5%
- After 3 profitable live months → scale to $5,000
- After 6 profitable live months → scale to $6,000
- After 12 profitable live months → revisit sizing while preserving the 1% target and 1.5% hard floor

---

## 15. Execution interface (automation plan, v1.1)

The strategy is rule-based and fully automatable via OANDA v20 REST. Phases:

**v1.2 (paper trading — observation only):** Python service running on a local machine or small VPS. Polls OANDA `/pricing` every 60s, evaluates signals on 4H candle close, logs to local DB. **No live order submission** — manual execution only during paper phase (per `PAPER_TRADING.md` §5).

**v1.2+ (live trading):** Same service, plus order submission via `POST /v3/accounts/{id}/orders`. Add:
- Order idempotency keys
- Pre-flight checks (account status, margin available, kill-switch state)
- Reconciliation loop (every 5 min, compare local position state vs OANDA state)
- Webhook health checks

The kill switch uses OANDA's position-close endpoint `PUT /v3/accounts/{id}/positions/{instrument}/close` (not a generic close-all — OANDA requires per-instrument close). Multiple units may need multiple close calls if the position has multiple trades.

**v2 candidates:**
- Move from polling to OANDA streaming (`/pricing/stream` SSE) for lower latency
- Add redundant execution path (e.g., TradingView alert as backup)

---

## 16. Known limitations and roadmap

### v1.2 limitations
- Long-only (no short side)
- Single instrument (XAU/USD)
- No portfolio-level allocation
- No ML signal selection
- Hysteresis and trim levels are sensible defaults, not optimized
- TIPS data has a 1-day point-in-time lag in paper/live and backtest
- Crisis mode is rule-of-thumb, not validated out-of-sample
- Small live accounts below the §7 hard floor cannot trade due to OANDA's 1-unit minimum
- Polling-based data (not streaming) introduces up to 60s of latency

### v1.2 candidates (post-validation)
- Short side with regime filter

### v2 candidates (post-validation)
- Cross-asset risk filter (DXY cross-rate, copper/gold)
- ML-based regime classifier (replace rule-based if it improves out-of-sample)
- Walk-forward optimized parameters (with strict holdout)
- Streaming pricing instead of polling
- Multi-region VPS deployment for lower latency

---

## 17. Changelog

### v1.3 → v1.4
| Change | Reason |
|---|---|
| Daily regime evaluation time corrected to 01:15 UAE (from 01:00); event ingestion stays at 01:30 UAE | Match `eval_regime` job in `ARCHITECTURE.md` §7 and PRD §6.2 — gives 15 min buffer after `ingest_daily` |
| Donchian entry clarified: "previous 50 four-hour candles" (excludes current candle) | Remove ambiguity and prevent look-ahead in backtest implementation |
| §7 small-account backtest gate cross-references `BACKTEST.md` §15.5/15.6 as source of truth | Align with backtest addendum and prevent divergence on gate thresholds |
| Added §17 numbered header for the changelog; §18 open questions retitled "for v1.3" | Fix free-floating header structure |
| Resolved open questions marked in §18: OANDA region/entity (OANDA UK), VPS region (moot — Railway abstracts region), event calendar JSON format (`DATA_PIPELINE.md` §5), OANDA API key rotation cadence (`LIVE_TRADING.md` §2.2) | Keep the open-questions list aligned with what's actually still open |

### v1.2 → v1.3
| Change | Reason |
|---|---|
| Added Small Account Mode (equity < $4,000) with 0.1× ATR stop, single TP at +1× ATR, 2% risk cap, disabled trim structure. User-acknowledged trade-off: smaller strategy edge, intended only for accessibility to small accounts. | Support the user's chosen $200 starting account with explicit risk and backtest safeguards |



### v1.1 → v1.2
| Change | Reason |
|---|---|
| Clarified MIXED entries, BEAR exits, execution timing, stop/trim semantics, no pyramiding, trim precision, ATR calculation, and circuit-breaker P&L | Remove implementation ambiguity and preserve point-in-time behavior |
| Added 1.5% minimum-risk hard floor | Prevent OANDA's 1-unit minimum from forcing excessive risk on small accounts |
| Corrected 4H UTC alignment, TIPS point-in-time handling, event source/set, time-stop duration, kill-switch endpoint, and rolling out-of-sample terminology | Align strategy with broker/data behavior and the supporting specs |
| Resolved decisions from PRD §14 propagated to STRATEGY.md: OANDA UK (FCA) entity; OANDA 20:1 leverage cap on gold; FMP event calendar; Railway hosting; SQLite; Docker; Telegram alerts. STRATEGY.md was updated for these in v1.1.x. | Keep the strategy spec aligned with locked product decisions |

### v1.0 → v1.1
| Change | Reason |
|---|---|
| Broker: MT5 → **OANDA v20 REST** | User preference for non-MT5 stack; OANDA supports XAU/USD spot natively, has well-documented REST API, paper trading on `fxTrade Practice` |
| Time zone: implicit → **UAE (UTC+4)** explicit | User confirmed UAE operation; added per-section UAE times for daily eval, 4H candles, events |
| Position sizing: "lots" (1 lot = 100 oz) → **OANDA units** (1 unit = 1 oz) | OANDA trades XAU/USD in oz, not 100-oz lots |
| Added honest constraint table for small accounts | OANDA's 1-unit minimum makes 1% risk impossible below ~$6K; document and plan for it |
| Event windows: generic → specific UAE times per event type | FOMC at 22:00 UAE, CPI/NFP at 16:30 UAE, etc. |

### v0 (Perplexity) → v1.0
| Perplexity v0 | v1 change | Reason |
|---|---|---|
| Donchian 20 on 4H | Donchian 50 on 4H | 20 too tight, gets chopped |
| Volume confirmation | Removed | Retail data unreliable |
| "Mixed = flat" | "Mixed = 50% size" | Too restrictive, misses breakouts |
| 3-day crisis override | 1× ATR trail on VIX spike | Fires too late in v0 |
| 5-day time stop | 80 candles (~20 days) | Too short for swing |
| 3× ATR trail | 2× ATR trail | Too wide, turns winners to losers |
| Scale-in on profit | Trim ⅓ on profit | Scale-in doubles risk |
| No event handling | Pre-event entry block | Biggest gold moves are event-driven |
| No VIX filter | VIX as 3rd regime input | Risk-off is a real driver |
| No circuit breakers | Daily/weekly/monthly limits | No spec without them |
| No walk-forward | 6m train / 1m test rolling | Single split is overfit (v1.x = rolling out-of-sample, not classical walk-forward) |

---

## 18. Open questions for v1.3

- ~~OANDA region~~ → ✅ Resolved: OANDA UK (FCA)
- ~~Time zone~~ → ✅ Resolved: UAE (UTC+4)
- ~~UI/dashboard~~ → ✅ Resolved: Next.js + React dashboard, separate `UI_DESIGN.md`
- ~~Broker preference~~ → ✅ Resolved: OANDA UK (FCA)
- ~~VPS hosting~~ → ✅ Resolved: Railway (deferred to v1.2 for self-host; not relevant since Railway chosen)
- ~~Event calendar source~~ → ✅ Resolved: FMP API + local JSON fallback
- ~~Backtest storage~~ → ✅ Resolved: same SQLite
- ~~OANDA region/entity~~ → ✅ Resolved: OANDA UK (FCA)
- ~~VPS region~~ → ✅ Resolved: moot (Railway abstracts region)
- ~~Event calendar JSON format~~ → ✅ Resolved: see `DATA_PIPELINE.md` §5
- ~~OANDA API key rotation cadence~~ → ✅ Resolved: see `LIVE_TRADING.md` §2.2
- OANDA account type — standard vs premium
- Backtest storage archival

---

**End of v1.4 spec.** Next step per user direction: Phase 0 implementation.
