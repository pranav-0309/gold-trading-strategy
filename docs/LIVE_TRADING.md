# LIVE_TRADING — Live Trading Operations

**Document type:** Operations Guide
**Status:** Pre-implementation
**Version:** 0.4
**Related:** [`STRATEGY.md`](./STRATEGY.md) (v1.4) §14, [`PRD.md`](./PRD.md) (v0.5) Phase 3, [`ARCHITECTURE.md`](./ARCHITECTURE.md) (v0.4) §5, §12, [`PAPER_TRADING.md`](./PAPER_TRADING.md) (v0.4)

This document is the operations guide for the live trading phase. It covers the OANDA Live account setup, the promotion from paper to live, the order execution flow, reconciliation, the kill switch, risk management in live mode, monitoring, and incident response.

---

## 1. Overview

**Live trading is the production phase.** Real money is on the line. The system places real orders against OANDA's `fxTrade` (live) account, with all safety rails from `PRD.md` §11 active.

**Key principle:** the same code path as paper. The only thing that changes is the `MODE` env var (`live` instead of `paper`) and the OANDA API credentials. The strategy engine, position sizing, circuit breakers, kill switch — all identical.

**Hard rule:** never go live without completing the paper trading phase and the 30-day shadow period.

---

## 2. OANDA Live Account Setup

### 2.1 Account opening (UK entity, FCA-regulated)

1. Go to `https://www.oanda.com/uk-en/`
2. Sign up for a **Live** account (not Practice)
3. Complete KYC:
   - Government ID (passport or driver's license)
   - Proof of address (utility bill or bank statement, < 3 months old)
   - Tax identification (for FCA reporting)
   - Source of funds declaration
4. Fund the account:
   - Bank transfer (typical 1-2 business days)
   - Credit/debit card (instant, but higher fees)
   - Start with the minimum you planned ($200 or $1,000)
5. Note the **Account ID** (numeric, different from Practice)
6. Generate an **API key**:
   - In fxTrade: Manage Funds → My Services → Manage API Access
   - **Scope:** `read + trade` only. **Do NOT** enable withdrawal scope.
7. Store the API key in your password manager

**OANDA UK specifics:** 20:1 retail leverage cap on gold (FCA rules), negative balance protection (FCA-mandated for retail CFDs), XAU/USD is a CFD (not spot) with spreads as the execution cost, and overnight financing fees apply for held positions. FSCS protects deposits up to £85k in event of firm insolvency, not trading P&L.

### 2.2 API key security

- Store in Railway env vars (encrypted at rest) or a secrets manager
- Never in code, never in the database, never in the dashboard frontend
- Rotate annually or on any suspected compromise
- If compromised: revoke immediately via OANDA web, generate new key, redeploy

### 2.3 Verify access

```bash
curl -H "Authorization: Bearer <LIVE_API_KEY>" \
  https://api-fxtrade.oanda.com/v3/accounts/<LIVE_ACCOUNT_ID>
```

Should return JSON with account balance, margin, etc.

---

## 3. Configuration

### 3.1 Environment variables (live mode)

In Railway env vars (do NOT put in `.env` for live — Railway is the source of truth):
```bash
MODE=live
OANDA_API_KEY_LIVE=<live_api_key>
OANDA_ACCOUNT_ID_LIVE=<live_account_id>
OANDA_API_KEY_PRACTICE=<practice_api_key>     # for paper fallback / tests
OANDA_ACCOUNT_ID_PRACTICE=<practice_account_id>
DASHBOARD_USERNAME=<unchanged>
DASHBOARD_PASSWORD=<unchanged>
FMP_API_KEY=<unchanged>
DATABASE_URL=sqlite:////data/mrg.db
LOG_LEVEL=INFO
TELEGRAM_BOT_TOKEN=<phase 4>
TELEGRAM_CHAT_ID=<phase 4>
```

### 3.2 What `MODE=live` controls

| Component | Behavior |
|---|---|
| OandaAdapter URL | `https://api-fxtrade.oanda.com` |
| Order placement | **Active** |
| Reconciliation | **Active** (every 5 min) |
| Kill switch | **Active** |
| Daily loss circuit breaker | **Active** |
| All paper-only features | Disabled |
| Telegram alerts | **Active** in Phase 4 *(Phase 4 dependency; the alert hook is present in the code, but the wiring is deferred to Phase 4.)* |

### 3.3 Separate practice credentials

Even in live mode, keep practice credentials in env vars as `OANDA_API_KEY_PRACTICE` and `OANDA_ACCOUNT_ID_PRACTICE` so you can switch back to paper for testing without losing live config.

---

## 4. The Promotion: Paper → Shadow → Live

### 4.1 Three-step promotion

**Step 1: Paper → Shadow mode (Phase 3, 30 days)**
- The system is in `MODE=live` (would place real orders)
- But a hard daily-loss cap of **$5** is set
- Any loss > $5 in a day → auto-flatten all positions, halt trading
- This catches broker integration bugs without risking real money
- After 30 days of clean operation, proceed to Step 2

**Step 2: Live with size cap (60 days)**
- Normal `MODE=live`, but `max_units_cap` is set to a conservative value (e.g., 5 units for $1K account)
- All other parameters per `STRATEGY.md`
- This is the first time real money is at risk per the strategy's full size logic
- After 60 days, if metrics are healthy, proceed to Step 3

The 60-day size-cap duration is a phased introduction, not a strict hard rule. Adjustable based on observed performance.

**Step 3: Full live (steady state)**
- All caps per spec
- This is the long-term state

### 4.2 Setting the shadow mode cap

In `settings` table:
```json
{
  "shadow_mode": true,
  "shadow_daily_loss_cap_usd": 5.0
}
```

The system reads this on every signal evaluation. If today's P&L hits the cap, it flattens and halts.

The `shadow_mode` and `shadow_daily_loss_cap_usd` keys are stored in the generic `settings` table (key-value); see `ARCHITECTURE.md` §3 for the schema.

---

## 5. Order Execution Flow

When the strategy engine emits an ENTRY signal in live mode:

```
1. compute_position_size(account, atr, regime)  → units
2. Pre-flight checks:
   a. Account is active and not in margin call
   b. Sufficient margin available (units × price × margin_req < margin_available)
   c. Kill switch state is OFF
   d. New position wouldn't exceed max_units_cap
   e. Daily loss circuit breaker not hit
   f. No pending order for the same instrument in the last 60s (prevents duplicates)
3. Generate idempotency key: UUID stored in clientExtensions
4. POST /v3/accounts/{id}/orders with:
   - type: MARKET
   - instrument: XAU_USD
   - units: positive for long
   - timeInForce: FOK (fill or kill)
   - stopLossOnFill: at the mode-appropriate ATR multiplier below entry (1.5× ATR in full spec mode, 0.1× ATR in small account mode)
   - clientExtensions: { id: <UUID>, tag: "MRG-ENTRY" }
5. Wait for fill (poll order status, max 30s)
6. On fill: update local positions table, log to audit_log
7. On no fill: log WARNING, retry once, then alert
8. On rejection (insufficient margin, etc.): log CRITICAL, alert via Telegram
```

For TRIM and STOP signals:
- Same flow but with `units: -<position_units/3>` for trim, `-<remaining_units>` for stop
- Stop is replaced (not closed) on trim — we update the stop loss to breakeven/entry+1×ATR

---

## 6. Pre-Flight Checks (per order)

These run before every order placement. If any fail, the order is rejected and a `WARNING` is logged.

| Check | Rule | On failure |
|---|---|---|
| Account active | `account.tradeable == true` | Reject, alert |
| Margin available | `margin_available > units × price × 0.05` (5% safety buffer) | Reject, alert |
| Kill switch state | `kill_switch_state == "OFF"` | Reject (no order) |
| Position size cap | `new_total_units <= max_units_cap` | Reject, alert |
| Daily loss cap | `today_pnl > -2% of starting_equity` | Reject, alert |
| Circuit breaker | Not in pause state from weekly/monthly loss | Reject |
| Duplicate order | No pending order for same instrument in last 60s | Reject (silently) |
| Idempotency | UUID not seen before | OANDA rejects duplicate (we trust this) |

---

## 7. Reconciliation (every 5 min)

`jobs/reconcile.py` runs every 5 minutes in live mode:

```
1. positions_local = SELECT * FROM positions WHERE closed_at IS NULL
2. positions_oanda = oanda.get_positions()
3. For each local position:
   a. If not in OANDA: local position was closed externally → mark closed_at, log WARNING, alert
   b. If in OANDA but units differ: update local to match OANDA, log WARNING, alert
   c. If in OANDA but stop loss differs: update local SL to match OANDA, log WARNING
4. For each OANDA position:
   a. If not in local: insert local row, log CRITICAL, alert
5. Log reconciliation result to audit_log
6. If any mismatch: send Telegram alert with details
```

This catches:
- Manual closes on OANDA web (e.g., user clicked "close all" on fxTrade)
- Network blips that caused local update to fail
- OANDA server-side position adjustments (rare but possible)

---

## 8. Kill Switch

### 8.1 The 2-step confirmation

From the dashboard top bar (always visible) or the `/live` page:

**Step 1: Click KILL button**
- Modal 1: "Flatten ALL positions. This is irreversible. Are you sure?"
- [Cancel] [Continue]

**Step 2: Type to confirm**
- Modal 2: "Type KILL in all caps to confirm"
- Text input + [Cancel] [Confirm]
- Confirm button disabled until text is exactly "KILL"

### 8.2 What happens after confirm

1. `OandaAdapter.close_all()` is called; the underlying OANDA call is `PUT /v3/accounts/{id}/positions/{instrument}/close` (per-instrument, not a generic close-all). **OANDA's position-close endpoint semantics:** the PUT `/v3/accounts/{id}/positions/{instrument}/close` endpoint with body `{"longUnits": "ALL"}` closes the entire position (all trades within it) in a single call per OANDA v20 docs. The kill switch uses this single call.
2. All open positions are closed via market orders with `timeInForce: FOK`
3. All pending orders are cancelled
4. Local `positions` table is updated to mark all closed
5. `kill_switch_state` is set to `ON` in the settings table
6. Audit log entry: `CRITICAL` "Kill switch pulled by user at HH:MM:SS UAE"
7. Telegram alert (Phase 4): "🚨 KILL SWITCH pulled by user at HH:MM:SS UAE. All positions flattened. System halted."
8. Dashboard shows toast: "All positions closed. System halted. Manual restart required."

### 8.3 After kill switch

The system is in a **halted state**. It will:
- Continue fetching data (so you can see the market)
- Continue evaluating regime and signals (so you can see what would have happened)
- **Not place any orders**

To resume:
1. Review what happened: check `/trades`, `/signals`, `/audit_log`
2. Fix the issue (if any)
3. Go to `/settings` → set kill switch to OFF
4. Restart the backend service (or it auto-resumes on next 4H candle close, depending on config)

The kill switch being a manual restart prevents auto-resume from a bug.

### 8.4 Remote kill switch (Phase 4)

Telegram bot accepts a `/kill` command that triggers the same flow. Useful if you're away from the dashboard.

---

## 9. Risk Management in Live Mode

All circuit breakers from `STRATEGY.md` §9 are active:

| Trigger | Action |
|---|---|
| Daily P&L ≤ −2% | No new entries for the rest of the day |
| Weekly P&L ≤ −5% | Pause 5 trading days, review |
| Monthly P&L ≤ −8% | Reduce `risk_pct` to 0.5% for next month |
| Trailing 30-day DD ≤ −10% | Full system pause, manual review before resuming |

Additional live-specific controls:

| Control | Active in live? | Notes |
|---|---|---|
| Idempotency keys | Yes | Every order has a UUID |
| Position reconciliation | Yes | Every 5 min |
| Telegram alerts | Yes (Phase 4) | All circuit breaker hits, kill switch, reconciliation mismatches |
| Daily-loss shadow cap | First 30 days | $5 cap during shadow period |
| Conservative size cap | First 60 days | Smaller `max_units_cap` |

---

## 10. What to Monitor (Live)

A 30-second daily check on `/overview`:

- [ ] **Mode: Live** (confirm it's not silently in paper)
- [ ] **Regime** — sensible?
- [ ] **Open positions** — all expected?
- [ ] **P&L today/week/month** — within reason?
- [ ] **System health** — green?
- [ ] **Last data refresh** — < 5 min for 4H candles
- [ ] **Reconciliation status** — last 5-min check, no mismatches

A 5-minute weekly review:
- [ ] Equity curve trend — up over time?
- [ ] Trade log — every trade's logic makes sense
- [ ] Slippage observed — is it consistent with expectations?
- [ ] Circuit breaker hits — how many, what triggered them?
- [ ] Reconciliation log — any mismatches? (Should be rare)

A 1-hour monthly review:
- [ ] Update FMP event calendar (if FOMC announced new dates)
- [ ] Verify all env vars still correct
- [ ] Check Railway volume disk usage (should be < 100 MB even after months)
- [ ] Review and rotate API keys if scheduled

---

## 11. Incident Response

### 11.1 OANDA API outage during a signal

**Symptom:** signal fires, order placement fails with `OandaServerError`
**Response:**
- The system retries 3 times with exponential backoff (2s, 4s, 8s). The retry is for the HTTP call itself (transient errors). Non-transient rejections (insufficient margin, etc.) are logged CRITICAL and the signal is dropped — the order was not placed.
- If all fail: log CRITICAL, alert via Telegram
- Signal is **dropped** (we don't queue signals — better to miss a trade than place a stale one)
- Position is not opened; check at next 4H candle

### 11.2 Position opened but local state not updated

**Symptom:** OANDA shows an open position; local DB shows flat
**Response:**
- Reconciliation job (every 5 min) catches this
- Local state is updated to match OANDA
- Telegram alert: "Reconciliation mismatch: OANDA has position X, local was flat. Corrected."
- No action needed; system is self-healing

### 11.3 Daily loss limit hit

**Symptom:** P&L drops to -2% during the day
**Response:**
- System stops placing new entries
- Existing positions continue with their normal stops/trims
- Alert: "Daily loss limit reached (-2%). No new entries for the rest of the day."
- Normal trading resumes at next day

### 11.4 Trailing DD -10% hit

**Symptom:** equity drops 10% from 30-day peak
**Response:**
- System pauses entirely
- All positions: continue to their stops, but no new entries
- Alert: "Trailing 30-day DD limit reached (-10%). System paused. Manual review required."
- To resume: review what happened, decide if the strategy needs adjustment, manually reset in `/settings`

### 11.5 Suspected compromise

**Symptom:** unusual orders, positions you didn't authorize, or suspicious login on OANDA
**Response:**
1. **Pull the kill switch** — flatten everything
2. Log into OANDA web and revoke the API key
3. Generate a new API key
4. Update env var in Railway
5. Restart the backend
6. Review audit log for the unauthorized activity
7. Contact OANDA support

### 11.6 Order rejected by broker

**Order rejected by broker** (insufficient margin, instrument halted, etc.): the order flow §5 step 8 handles this (log CRITICAL, alert via Telegram). Re-evaluate the next 4H candle.

---

## 12. Open Questions

1. **Multi-account support** — v1 is single-account. Some users want to run multiple strategies in parallel. Defer to v2.
2. **Order types beyond MARKET** — v1.2 uses only market orders with attached stop. Limit orders could improve fills but add complexity. Defer to a later release.
3. **Trailing stop on OANDA's side** — currently we trail locally. OANDA's `trailingStopLossOrder` could be more precise. Defer to v1.2.
4. **Auto-resume after circuit breaker** — currently manual. Some users want auto-resume after N days. Defer (manual is safer).

## 14. Live sizing ramp

**Live sizing ramp with small account mode:**

The system operates in one of two modes based on equity:

**Small account mode (equity < $4,000):**
- 0.1× ATR stop, single TP at +1× ATR, 2% per-trade risk cap
- Trim structure disabled
- Suitable for $200 starting accounts
- Backtest of this mode (per STRATEGY.md §7) is required before going live
- If the backtest fails, run paper at $100K and don't go live at $200

**Full spec mode (equity >= $4,000):**
- 1.5× ATR stop, trim structure (1×/2× ATR), 2× ATR trail, 1% risk target
- Automatically activated when equity crosses $4,000 from below

**Account scaling ladder:**

| Starting equity | Mode | Notes |
|---|---|---|
| $200 | Small | Live $200, 0.1× ATR stop, $4/trade, single TP |
| $500 | Small | Same mode, larger position sizes possible |
| $1,000 | Small | Same mode; 0.1× ATR = $4 stop allows 1% target naturally |
| $4,000 | Full | Switches to full spec; 1.5× ATR stop, trim structure |
| $10,000 | Full | Comfortable size for 1% risk on standard XAU/USD setups |
| $100,000 | Full (paper reference) | Spec's reference account size |

The $10K tier is a UI guideline only; `STRATEGY.md` §14 documents the official sizing milestones.

---

**End of LIVE_TRADING v0.4.** This guide covers the full live trading lifecycle: setup, promotion, execution, monitoring, and incident response. The kill switch and reconciliation are the two most important safety nets — understand both before going live.

## Changelog

### v0.3 → v0.4
| Change | Reason |
|---|---|
| Bumped references to `STRATEGY.md` (v1.4), `PRD.md` (v0.5), `ARCHITECTURE.md` (v0.4); added `PAPER_TRADING.md` (v0.4) to related-docs list | Cross-doc coordination |
| §8.2: corrected OANDA kill-switch semantics — `PUT /v3/accounts/{id}/positions/{instrument}/close` with body `{"longUnits": "ALL"}` closes the entire position in a single call | Align with OANDA v20 docs |
| §2.1: added OANDA UK specifics (20:1 leverage, NBP, CFD vs spot, FSCS coverage) | FCA rules for retail CFDs |
| §3.2: noted Telegram alerts as a Phase 4 dependency | Prevent premature wiring |
| §5 step 4: stop-loss description now reflects small-account-mode multiplier (0.1× ATR) vs full-spec (1.5× ATR) | Account-mode-aware execution |
| §4.1: noted 60-day size-cap is phased, not strict | Operational flexibility |
| §4.2: noted `shadow_mode` / `shadow_daily_loss_cap_usd` are in the generic `settings` table | Schema clarity |
| §14: noted $10K tier is UI guideline; `STRATEGY.md` §14 is the official sizing milestones | Avoid duplicate source-of-truth |
| §11.6: added "order rejected by broker" incident playbook entry | Cover non-transient rejections |
| §11.1: clarified the 3× retry targets transient HTTP errors only; non-transient rejections drop the signal | Distinguish retry vs drop semantics |

### v0.2 → v0.3
| Change | Reason |
|---|---|
| Confirmed dual-key env var scheme (`OANDA_API_KEY_LIVE` / `OANDA_ACCOUNT_ID_LIVE` + `OANDA_API_KEY_PRACTICE` / `OANDA_ACCOUNT_ID_PRACTICE`). Mode is selected by `MODE` env var. | Keep live and practice credentials available for safe mode switching |



### v0.1 → v0.2
| Change | Reason |
|---|---|
| Kill-switch section notes the underlying OANDA call is `PUT /v3/accounts/{id}/positions/{instrument}/close` (per-instrument, not generic close-all) | Align with `STRATEGY.md` §15 and avoid the impression of a single bulk close call |
