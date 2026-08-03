# PAPER_TRADING — Paper Trading Operations

**Document type:** Operations Guide
**Status:** Pre-implementation
**Version:** 0.4
**Related:** [`STRATEGY.md`](./STRATEGY.md) (v1.3) §14, [`PRD.md`](./PRD.md) (v0.4) Phase 2, [`ARCHITECTURE.md`](./ARCHITECTURE.md) (v0.4) §6, §11

This document is the operations guide for the paper trading phase. It covers setup, configuration, what runs, what doesn't, metrics, manual execution, duration, common issues, and the transition to live.

---

## 1. Overview

**Paper trading is the validation phase.** The strategy runs against OANDA's `fxTrade Practice` (a simulator with real-time prices but no real money) for ≥3 months and ≥30 trades. Only after paper metrics meet the go-live criteria do we promote to a live account.

**Key principle:** paper mode is **observation only**. The system does **not** submit orders. Instead, it logs what it *would* do, and you (the user) manually execute on OANDA's Practice platform if you want to follow along. This is intentional — paper mode is for validating the strategy's decisions, not for testing the broker integration (that comes in Phase 3).

---

## 2. OANDA Practice Account Setup

### 2.1 Account creation

1. Go to `https://www.oanda.com/uk-en/`
2. Sign up for a **Practice** account (not Live)
3. After email verification, you'll be redirected to `fxTrade Practice`
4. Note the **Account ID** (numeric, e.g. `101-001-12345678-001`) — needed for the API
5. Generate an **API key**:
   - In fxTrade Practice: Manage Funds → My Services → Manage API Access
   - Or via the v20 API directly: `POST /v3/accounts/{id}/token` (with practice credentials)
6. Store the API key in your password manager (it's only shown once)

### 2.2 Funding the practice account

- Practice accounts start with **$100,000 simulated balance** by default
- This matches our spec's paper account size — no action needed
- If you want a different size, set `initial_capital` in the backtest config; for paper, the system tracks the live practice account balance (so just reset to default if you want)

### 2.3 Verify access

Quick test from your local machine:
```bash
curl -H "Authorization: Bearer <API_KEY>" \
  https://api-fxpractice.oanda.com/v3/accounts/<ACCOUNT_ID>
```

If you see JSON with account details, you're set.

---

## 3. Configuration

### 3.1 Environment variables

In `.env` (local) and Railway env vars (prod):
```bash
MODE=paper
OANDA_API_KEY_PRACTICE=<practice_api_key>
OANDA_ACCOUNT_ID_PRACTICE=<practice_account_id>
# OANDA_API_KEY_LIVE=<live_api_key>           # uncomment + fill when promoting to live
# OANDA_ACCOUNT_ID_LIVE=<live_account_id>    # uncomment + fill when promoting to live
DASHBOARD_USERNAME=<your_chosen_user>
DASHBOARD_PASSWORD=<your_chosen_password>
FMP_API_KEY=<fmp_key>
FRED_API_KEY=<fred_key>
DATABASE_URL=sqlite:////data/mrg.db
LOG_LEVEL=INFO
```

Keeping the `*_LIVE` keys commented out (but present as commented hints) gives a clean swap when promoting: uncomment, fill in the values, change `MODE=paper` → `MODE=live`. No new keys need to be added at promotion time.

### 3.2 What `MODE=paper` controls

When `MODE=paper`:
- OandaAdapter points to `https://api-fxpractice.oanda.com`
- The **kill switch** is disabled (no positions to flatten in paper mode)
- The **reconciliation** job is disabled (no point comparing local vs OANDA when we're not placing orders)
- The **4H candle fetch** is active (we need real prices)
- The **strategy engine** is active (computes signals)
- The **dashboard** shows the "Mode: Paper" badge

### 3.3 What the system does in paper mode

| Component | Active in paper? | Notes |
|---|---|---|
| 4H candle fetch | ✅ Yes | Real prices from OANDA Practice |
| Daily indicator fetch | ✅ Yes | DXY, TIPS, VIX |
| Event calendar fetch | ✅ Yes | FMP or fallback |
| Regime evaluation | ✅ Yes | Daily at 01:15 UAE |
| Signal evaluation | ✅ Yes | Every 4H candle close |
| Position state tracking | ✅ Yes | Local only |
| Trade logging | ✅ Yes | To `trades` table |
| Audit log | ✅ Yes | Every decision |
| Dashboard | ✅ Yes | Phase 2 pages read-only (Overview, Equity, Trades, Signals, Regime) |
| Order placement | ❌ **No** | Disabled in paper mode |
| Reconciliation | ❌ No | No orders to reconcile |
| Kill switch | ❌ No | No orders to kill |
| `close_stale` job | ❌ No (disabled) | No open positions in paper; the time-stop / stale-position cleanup job is a no-op when there are no open positions, so it's marked disabled here for clarity |

---

## 4. The Paper Trading Day

A typical day in paper mode:

```
01:00 UAE   ingest_daily (DXY, TIPS, VIX)        → SQLite
01:15 UAE   eval_regime                           → regime_state
01:30 UAE   ingest_events                         → events

04:05 UAE   ingest_4h_candles                     → candles
04:10 UAE   eval_signal                           → signals (or "no signal")

08:05 UAE   ingest_4h_candles
08:10 UAE   eval_signal
... (every 4H)

Throughout the day:
  - Dashboard live: /overview, /equity, /trades, /signals, /regime all read-only
  - User checks the dashboard, optionally logs into OANDA Practice and manually follows
```

---

## 5. Manual Execution (Optional)

The paper trading phase does **not** auto-execute. If you want to manually follow the strategy on OANDA Practice (recommended for learning), here's the workflow:

### 5.1 When a signal fires

1. Check the dashboard: `/signals` page will show the new signal with `fired: true`
2. Open OANDA fxTrade Practice in another tab/window
3. Place the order manually:
   - **ENTRY signal:** market order, units matching the system's `compute_position_size` output
   - **TRIM signal:** close ⅓ (or ½ in crisis mode) of the position
   - **STOP/TIME_EXIT signal:** close the full position
4. Note: OANDA's UI shows the same prices the system sees, so this is straightforward

> **Fill basis note.** Your manual fill on the OANDA Practice platform may differ from the system's hypothetical `next-candle-open` fill — spreads, latency, and Practice's simulated execution all introduce small gaps. Paper metrics (§6) track the **system's** decisions (using `next-candle-open`), not your manual fills. This keeps the paper numbers directly comparable to backtest numbers. If you want to track your manual fill P&L separately, do it in a spreadsheet — it is not used in the go/no-go gates.

### 5.2 Why manual

- Validates that the system's signal logic is correct
- Validates that the size calculations match what a human would do
- Catches any data bugs early (e.g., the system thinks a signal fired but the price isn't where it should be)
- Builds intuition for what live trading will feel like

### 5.3 What if you don't manually execute

That's fine. The system still tracks the "would-have-been" trades in the local `trades` table. Your paper metrics are based on the system's decisions, not on whether you actually placed orders. Manual execution is for your learning only.

---

## 6. Metrics Tracked

The system computes these for the paper period and shows them on `/equity`:

| Metric | Source | Notes |
|---|---|---|
| Paper profit factor | `trades` table | |
| Paper win rate | `trades` table | |
| Paper max drawdown | Equity curve (computed locally) | |
| Paper Sharpe | Daily returns from equity curve | |
| Expectancy per trade | `trades` table | |
| Avg win / avg loss | `trades` table | Average $ P&L of winners vs. average $ P&L of losers (matches `BACKTEST.md` §7) |
| Avg holding period | `trades.opened_at` → `trades.closed_at` | Mean and median, in 4H candles and in trading days (matches `BACKTEST.md` §7) |
| Slippage observed | Not applicable in paper (we use candle open, no real fill) | Tracked for future comparison |
| Time in trade | `trades.opened_at` to `trades.closed_at` | |
| % time in market | `positions` table | |

These are computed **identically** to the backtest metrics (`BACKTEST.md` §7), so direct comparison is meaningful.

---

## 7. What to Monitor Daily

A 30-second daily check on `/overview`:

- [ ] **Regime** — does it match your intuition? (e.g., gold is up, TIPS falling, regime = BULL?)
- [ ] **Open positions** — any that shouldn't be there?
- [ ] **P&L today** — sanity check
- [ ] **Last data refresh** — should be < 5 min for 4H candles, < 1 hour for daily
- [ ] **System health** — green dot, no warnings
- [ ] **Recent signals** — did any fire overnight that you missed?

A 5-minute weekly check:
- [ ] Equity curve trend — going up over time?
- [ ] Trade log — does each trade's logic make sense?
- [ ] Regime state — has it been switching appropriately?
- [ ] Data sources — any `stale_since` warnings on indicators?

---

## 8. Duration and Exit Criteria

**Minimum duration:** 3 months AND 30 trades, whichever is later.

| Gate | Required value | If not met |
|---|---|---|
| Paper profit factor | > 1.3 | Do not promote to live. Iterate spec. |
| Paper max drawdown | < 10% | Do not promote. Reduce size or fix strategy. |
| Paper Sharpe | > 0.8 | Do not promote. Investigate. |
| Spread confirmed | ≤ $0.30 on XAU/USD at typical hours | If wider, broker choice may be wrong. |
| Manual kill switch tested | Can flatten all OANDA Practice positions in < 60s | Practice the procedure before going live. |
| No data outages | No source down > 1 trading day | If yes, investigate reliability. |

If all gates pass, proceed to Phase 3 (Live Trading) per `PRD.md` §5.

If gates fail, **iterate the spec, not the project**. Common fixes:
- Donchian period too tight? → try 60 or 80
- Trim levels too aggressive? → try +1.5×ATR, +3×ATR
- Stop too wide? → try 1.2× ATR
- Regime filter too strict? → check the MIXED sizing rule
- Or: accept that the strategy doesn't work, and the paper period saved you from losing real money.

---

## 9. Common Issues

### 9.1 Data staleness

**Symptom:** dashboard shows "Data may be stale (last fetch: 30 min ago)"
**Cause:** OANDA API rate limit hit, or the scheduler is not running.
**Fix:**
- Check Railway logs: `railway logs --service mrg-backend`
- Look for `OandaRateLimitError` in `audit_log`
- If the scheduler is silently failing, restart the service

### 9.2 Regime state stuck

**Symptom:** regime has been `MIXED` for weeks even though conditions seem BULL
**Cause:** the 2-day hysteresis is preventing the switch
**Fix:**
- Check `/regime` page to see the 3 indicator values
- The system needs 2 consecutive daily evaluations with the same state to switch
- This is by design (prevents whipsaw); if it's a real concern, document for v1.2 spec revision

### 9.3 No signals firing

**Symptom:** `/signals` is empty
**Cause:** most likely the regime is not BULL, so entries are blocked
**Fix:**
- Check `/overview` → current regime
- If BULL, the strategy is just waiting for a Donchian breakout (50-period = ~8 days of new highs)
- If MIXED, the strategy is sizing down but should still consider entries at 50%
- If BEAR, the strategy is flat (no long entries in v1.2)

### 9.4 Stale price

**Symptom:** system shows a 4H candle close that doesn't match OANDA's UI
**Cause:** the candle fetch happened before the 4H period actually closed
**Fix:** the 5-minute offset (per `ARCHITECTURE.md` §7) should prevent this. If it recurs, increase the offset to 10 minutes.

### 9.5 Database locked

**Symptom:** dashboard shows errors reading data
**Cause:** WAL mode is off, or two processes trying to write at once
**Fix:** ensure `db.py` enables WAL mode at startup. Confirm only one backend process is running.

---

## 10. The Paper → Live Handoff

When all gates pass, you have a **clean, validated strategy**. Promotion to live:

1. **Read `LIVE_TRADING.md`** in full
2. **Open the OANDA Live account** (different from Practice)
3. **Generate live API keys** (with `read + trade` scope, no withdrawal)
4. **Add live keys to env vars** (`OANDA_API_KEY_LIVE`, `OANDA_ACCOUNT_ID_LIVE` — separate from practice)
5. **Test the live account** with the smallest possible size ($200)
6. **Run in shadow mode for 30 days** (per `PRD.md` Phase 3)
7. **After shadow period**: full live mode

Do not skip steps. The 30-day shadow period exists to catch broker integration issues, reconciliation bugs, and any surprises from the live account environment.

---

## 11. Open Questions

1. **Should paper trades reflect actual fills on OANDA Practice?** Currently they're based on `next candle open` (matching the backtest). For more realism, we could pull OANDA Practice's fill data and use that. Defer to v1.2.
2. **Should we compare "system signals" vs "what you would do manually"?** Could log your manual trades separately and compare. Useful for learning, not critical. Defer.
3. **Multi-account support?** Some traders run paper and live side-by-side. v1 is single-account; defer to v2.

---

**End of PAPER_TRADING v0.3.** With this guide, you can run the paper trading phase end-to-end and know exactly when you're ready to go live.

## Changelog

### v0.2 → v0.3
| Change | Reason |
|---|---|
| Switched to dual-key env var scheme (`OANDA_API_KEY_PRACTICE` / `OANDA_ACCOUNT_ID_PRACTICE`). Aligned with `ARCHITECTURE.md` §9. | Keep paper credentials and mode selection consistent |
