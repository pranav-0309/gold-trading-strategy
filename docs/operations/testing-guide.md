# Gold Trading Strategy — Full QA Testing Guide

> Scope: local end-to-end QA of the whole stack — FastAPI backend (`backend/`), React+Vite dashboard (`frontend/`), MongoDB, MT5 demo feed, WebSocket stream.
> Repo root in all commands: `C:\Users\ACER\Documents\opencode_projects\gold-trading-strategy`

---

## 1. Prerequisites

| Requirement | Version / notes | Check |
|---|---|---|
| Windows 10/11 | MT5 Python package is Windows-only | `systeminfo` |
| Python | >= 3.12 (`pyproject.toml` requires `>=3.12`) | `python --version` |
| uv (preferred) or pip | Repo ships `backend/uv.lock` + `backend/.venv/` | `uv --version` |
| Node + npm | Node 20+ recommended | `node -v && npm -v` |
| MongoDB | 6+ running locally on `27017` | `mongosh --eval "db.runCommand({ping:1})"` |
| MT5 terminal | Installed + logged into demo (see §3) | File exists at `MT5_TERMINAL_PATH` |
| Browsers | Chrome/Edge latest for QA | — |

Install checks in one go:

```powershell
python --version; uv --version; node -v; npm -v
mongosh --eval "db.runCommand({ping:1})"
Test-Path "C:\Program Files\MetaTrader 5\terminal64.exe"
```

Optional but recommended pre-flight script:

```powershell
cd backend
uv run python scripts/verify_env.py
# Checks: Python >= 3.11, node+npm on PATH, `import MetaTrader5`, terminal file exists
```

---

## 2. How to Run the Application

### 2.1 Start MongoDB

The backend defaults to `MONGODB_URI=mongodb://localhost:27017`, DB name `gold_trading`.

```powershell
# Option A — local service (if installed as service, it is already running)
net start MongoDB

# Option B — manual
mongod --dbpath C:\data\db

# Verify
mongosh --eval "db.runCommand({ping:1})"
```

> Backend auto-creates indexes on boot (`ensure_indexes`). No manual migration needed.

### 2.2 Start MT5 terminal (required for live data)

1. Launch `C:\Program Files\MetaTrader 5\terminal64.exe`.
2. Log into the demo account (File → Login to Trade Account):
   - Broker: `VT Markets (Pty) Ltd`, Server: `VTMarkets-Demo`, Login: `1147396` (see `docs/operations/broker-facts.md`).
   - Your own `MT5_LOGIN / MT5_PASSWORD / MT5_SERVER` from `.env` also works.
3. Leave the terminal running. Keep it fully updated/restarted — a mid-update terminal breaks the Python IPC (`(-10005, 'IPC timeout')`).
4. Confirm symbols are visible in Market Watch: `XAUUSD-VIP` (gold) and `USDX.` (note trailing dot = dollar index). `USDX` without dot and `DX` are wrong instruments.

### 2.3 Start the backend (FastAPI, port 8000)

```powershell
cd C:\Users\ACER\Documents\opencode_projects\gold-trading-strategy\backend

# First time (or after dependency change)
uv sync --group dev

# Run dev server
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Alternatives:

```powershell
# Without uv — use the shipped venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"   # only if deps missing
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Expected boot log: `Application startup complete (broker_connected=True/False)`.
Degraded mode (`broker_connected=False`) is normal without MT5 — the API still serves DB-backed data and `/health/ready` reports degradation.

Health checks:

```powershell
curl http://localhost:8000/health
curl http://localhost:8000/health/ready
# Interactive docs:
start http://localhost:8000/docs
```

### 2.4 Start the frontend (Vite, port 5173)

```powershell
cd C:\Users\ACER\Documents\opencode_projects\gold-trading-strategy\frontend
npm install   # first time only
npm run dev
# → http://localhost:5173
```

Other scripts:

```powershell
npm run build    # tsc -b && vite build
npm run preview  # serve the production build
npm run lint     # oxlint
```

### 2.5 Login

Open `http://localhost:5173`. You see the login screen (`LoginView`).

- Default credential: username `operator`, password `change_me` (from backend `.env`: `DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`).
- On success the backend (`POST /api/auth/login`) returns `{ token, expiresAt }` (TTL = `DASHBOARD_TOKEN_TTL_HOURS`, default 12h). The client attaches `Authorization: Bearer <token>` to REST and `?token=` to `/ws/stream`.
- Wrong credentials → `401` + inline error. Expired token → you are bounced back to login.

---

## 3. Environment Variables Reference

Copy examples first, then fill secrets:

```powershell
Copy-Item backend\.env.example backend\.env -Force   # already exists — edit in place
Copy-Item frontend\.env.example frontend\.env -Force
```

### 3.1 `backend/.env` (loaded by `app/settings.py` via pydantic-settings; empty string = unset)

| Name | Required? | Default | How to obtain |
|---|---|---|---|
| `MT5_LOGIN` | No (uses terminal session if blank) | — | MT5 demo account number (e.g. `1147396`). File → Login in terminal. Leave blank to reuse the already-logged-in terminal (recommended for QA). |
| `MT5_PASSWORD` | Only if `MT5_LOGIN` set | — | Broker account password (demo). Keep secret, never commit. |
| `MT5_SERVER` | Only if `MT5_LOGIN` set | — | Exact server string, e.g. `VTMarkets-Demo`. Case-sensitive. |
| `MONGODB_URI` | Yes | `mongodb://localhost:27017` | Local: keep default. Atlas: connection string from cloud.mongodb.com → Connect. |
| `AI_GATEWAY_API_KEY` | For any agent run | — | Vercel AI Gateway: vercel.com → dashboard → AI Gateway → API keys → Create. Value starts `sk-...`. Without it pipeline runs fail (expected). |
| `AI_GATEWAY_BASE_URL` | No | `https://ai-gateway.vercel.sh/v1` | Leave default. Only change to an explicitly allowlisted mirror. |
| `OPENROUTER_API_KEY` / `OPENROUTER_BASE_URL` | Deprecated fallback | — | Only needed if `AI_GATEWAY_*` unset. openrouter.ai → Keys. |
| `AGENT_DEFAULT_MODEL` | No | `zai/glm-5.3-flash` | Opaque `provider/model` string. Change = config edit, no code change. |
| `AGENT_MODEL_TECHNICAL/FORECAST/MACRO/TRADER` | No | fallback to default | Per-agent override. Blank = use default. |
| `AGENT_REASONING_TECHNICAL/FORECAST/MACRO/TRADER` | No | `high` | One of `none\|minimal\|low\|medium\|high\|xhigh\|max`. |
| `LLM_PRICE_PER_1K_PROMPT` / `LLM_PRICE_PER_1K_COMPLETION` | No | `0.003` / `0.015` | Cost estimates (USD/1k tokens) until measured against invoices. |
| `CURRENTS_API_KEY` | For news sentiment | — | currentsapi.services → Sign up → Docs → copy key. Blank = degraded news path (cached-or-empty, still boots). |
| `CURRENTS_CACHE_MINUTES` | No | `60` | Headline cache window. |
| `CALENDAR_FEED_URL` | No | `https://nfs.faireconomy.media/ff_calendar_thisweek.json` | Leave default. Allowlisted mirror only if changed (SSRF knob). |
| `CALENDAR_REFRESH_HOURS` / `CALENDAR_MAX_AGE_HOURS` | No | `6` / `48` | Feed refresh + staleness flag threshold. |
| `CALENDAR_BLOCK_MINUTES_BEFORE/AFTER` | No | `30` / `30` | No-trade window around high-impact releases (NFP/FOMC/CPI). |
| `TIMESFM_MODEL_ID` | For forecast agent | `google/timesfm-3.0-pytorch` | HuggingFace checkpoint id. Needs `timesfm[torch]` + GPU for full QA; CPU works but slow. |
| `TIMESFM_CONTEXT_BARS/HORIZON_BARS/QUANTILES` | No | `512` / `12` / `0.1,0.5,0.9` | Context window, forecast horizon (M15 bars), stored quantiles. |
| `PIPELINE_MAX_CONCURRENT` | No | `1` | Single-flight cap — overlaps return `409`. Leave at 1. |
| `DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD` | Yes | `operator` / `change_me` | Single-operator credential. **Change the password before any non-local exposure.** |
| `DASHBOARD_TOKEN_SECRET` | Prod only | derived from password | Random 32+ chars for anything non-local. Blank = derived + startup warning (fine for local QA). |
| `DASHBOARD_TOKEN_TTL_HOURS` | No | `12` | Token lifetime. |
| `CORS_ORIGINS` | Yes | `http://localhost:5173` | Comma-separated browser origins. Must include the Vite URL or login/CORS fails. |
| `MT5_TERMINAL_PATH` | Windows | `C:\Program Files\MetaTrader 5\terminal64.exe` | Override only for non-standard install. |
| `MT5_SYMBOL_GOLD` | Yes | `XAUUSD-VIP` | Exact broker symbol. Plain `XAUUSD` does NOT exist on VT Markets. |
| `MT5_SYMBOL_DXY` | Yes | `USDX.` | Trailing dot is significant. `USDX`/`DX` without dot are different instruments. |
| `TICK_POLL_MS` / `ACCOUNT_SNAPSHOT_MS` | No | `250` / `2000` | Tick poll + snapshot broadcast cadence. |
| `RAW_TICK_TTL_DAYS` | No | `90` | `ticks_raw` retention. |
| `LOG_LEVEL` | No | `INFO` | `DEBUG` for verbose QA. |
| `LOOP_POLL_INTERVAL_S` / `LOOP_ENABLED` | No | `5` / `true` | Live-loop cadence + master switch. `false` = API runs loop-free (good for UI-only QA). |
| `MAX_ENTRY_SLIPPAGE_POINTS` | No | `20` | Adverse-only entry-slippage budget in points; favorable moves are allowed. |
| `LOOP_STALL_MS` / `BROKER_UNAVAILABLE_HALT_CYCLES` / `PARITY_MISMATCH_HALT_COUNT` | No | `30000` / `3` / `3` | Watchdog halt thresholds. |
| `EQUITY_PERSIST_INTERVAL_S` / `EQUITY_RECONCILE_INTERVAL_S` / `EQUITY_DRIFT_WARN_PCT` | No | `5` / `60` / `1.0` | Equity engine persistence + broker reconcile + drift warning. |
| `EXA_API_KEY` | For macro search | — | exa.ai → API keys. Blank = degraded macro path (still boots). |
| `EXA_MCP_URL` | No | `https://mcp.exa.ai/mcp?...` | Operator-owned SSRF knob — default or allowlisted mirror only. |
| `EXA_CACHE_MINUTES` / `EXA_MAX_RESULTS` / `EXA_MAX_AGE_HOURS` / `EXA_MAX_FETCH_URLS` | No | `30` / `10` / `48` / `3` | Macro search tuning. |
| `MACRO_MAX_TOOL_ITERS` / `FORECAST_MAX_TOOL_ITERS` | No | `4` / `2` | Agent tool-loop caps. |

> Note: the shipped `backend/.env` is a minimal older copy (MT5 + Mongo + OpenRouter + Currents + dashboard + terminal path). For full QA, merge any missing keys from `.env.example` (Exa, calendar, TimesFM, loop, equity, CORS).

### 3.2 `frontend/.env` (Vite — must start with `VITE_`)

| Name | Required? | Default | How to obtain |
|---|---|---|---|
| `VITE_API_BASE_URL` | Yes | `http://localhost:8000` | Backend origin. No key needed — just the URL. |
| `VITE_WS_URL` | Yes | `http://localhost:8000` | Same backend origin; client appends `/ws/stream?token=`. |

Restart `npm run dev` after editing `frontend/.env` (Vite bakes env at start).

---

## 4. QA Map — What to Test Where

App shell: unauthenticated → `LoginView`. Authenticated → `Shell` with 4 views: **Live / Backtest / Audit / Settings**. Auth token is in `Authorization: Bearer`; WS uses `?token=` and rejects with close `4401` when invalid.

| # | Area | View / endpoint | Core assertions |
|---|---|---|---|
| 1 | Login / auth | Login screen, `POST /api/auth/login` | Valid login enters app; invalid → 401 message; expired token bounces to login; protected REST without token → 401 |
| 2 | Live — hero + session clock | Live view top card | Bid/ask/spread update on ticks; session label (asian/london/newyork/rollover) matches UTC hour; placeholder (not `0.00` flash) before first tick |
| 3 | Live — price chart | Live → XAU/USD chart, tabs M5/M15/H1/H4 | Each tab loads candles (`GET /api/history?timeframe=`); forming candle + setup markers (B/S) render; `Retry` appears on fetch failure |
| 4 | Live — account card | Live → Account summary | Balance/equity/open-risk/daily-PnL/drawdown vs caps match `GET /api/account/summary`; caps reflect risk config |
| 5 | Live — positions | Live → Open positions | Rows match `GET /api/positions`; live PnL ticks; empty state when flat; SL/TP-hit close emits `position_update.closed` |
| 6 | Live — agent feed | Live → Agent decisions | New setups stream via WS `agent_event`; outcome chips trade/pass/veto; click → run detail |
| 7 | Live — loop pill | Live → Loop status pill | Mirrors `GET /api/loop/status` (running/halted/stopped, heartbeat age, parity count, drift warning) |
| 8 | Backtest lab | Backtest view | Param validation; run → progress → equity/drawdown/trades/stats; 409 conflict when one already running; cancel works |
| 9 | Audit — trades | Audit → Trades tab | Newest-first closed trades; filters (direction/outcome/session/date); click → detail sheet with linked agent run |
| 10 | Audit — agent runs | Audit → Agent Runs tab | Every pipeline run incl. non-trades; outcome filter; detail shows 5-role trace + costs |
| 11 | Audit — AI costs | Audit → AI Costs tab | Per-call ledger + summary group-by; lazy-loads on first tab open; `—` when gateway cost missing |
| 12 | Settings — risk editor | Settings → Risk Controls | Edit + reason → `PUT /api/risk-config` → toast + new entry in Change History |
| 13 | Settings — kill switch | Settings → Kill Switch | Hold-to-confirm → flattens all + pauses (`POST /api/control/kill-switch`); `Resume` re-enables |
| 14 | Settings — agent config | Settings → Agent Configuration | Model routing read-only display matches env; no silent write |
| 15 | Settings — loop control | Settings → Live Loop | Start/stop (`POST /api/loop/start\|stop`); stop halts entries but keeps managing positions |
| 16 | Settings — version log | Settings → Change History | Every save appears with diffs + reason + timestamp |
| 17 | Health / readiness | `/health`, `/health/ready`, `/docs` | `200` healthy; `ready` names degraded deps (broker/DB/calendar) instead of 500 |
| 18 | WebSocket stream | `/ws/stream` | Connect with token → `tick`, `account_snapshot`, `position_update`, `agent_event`, `system_state`; no `ping` frames; slow client never blocks server |
| 19 | Backend unit suite | `pytest` | All green before signing off |

---

## 5. Step-by-Step Test Procedures

### T1 — Login / auth (5 min)

1. With backend + frontend running, open `http://localhost:5173` in a fresh private window.
2. Expect: login form (username + password).
3. Enter wrong password → expect inline `Invalid credentials (401)`, still on login.
4. Enter `operator` / `change_me` (or your `.env` values) → expect Shell with Live view, no console errors.
5. DevTools → Application → Local/session storage: confirm a token is stored with `expiresAt` ~12h out.
6. Call without token: `curl http://localhost:8000/api/account/summary` → expect `401/403`.
7. Optional: set `DASHBOARD_TOKEN_TTL_HOURS=1`, restart backend, login, wait 1h (or forge expiry) → next navigation bounces to login.

### T2 — Live view (15 min)

Precondition: MT5 terminal running + logged in; backend `broker_connected=True`.

1. Watch the hero card 30s: bid/ask move at least every ~2s (`ACCOUNT_SNAPSHOT_MS=2000`, ticks `250ms`). Spread = ask − bid, small positive.
2. Session clock: compare label vs current UTC hour (`sessionForHourUtc`): Asian ~00–07, London ~07–12, NewYork ~12–21, rollover 21–22 GMT (summer label; the block moves to 22–23 GMT in US winter). At 17:00–18:00 New York (21:00–22:00 GMT summer / 22:00–23:00 GMT winter) expect entries blocked.
3. Chart tabs: click M5 → M15 → H1 → H4. Each loads once (`GET /api/history?timeframe=M5…`). Expect candlesticks + forming candle + price line. Setup markers (B/S flags) appear only for `trade`-outcome runs.
4. Kill backend mid-session (`Ctrl+C`): expect chart banner `Couldn't refresh {TF} candles — showing last-known bars` + `Retry`. Restart backend → `Retry` recovers.
5. Account card: cross-check numbers against `curl -H "Authorization: Bearer <token>" http://localhost:8000/api/account/summary`. Caps (`dailyLossCapPct`, `drawdownGatePct`, `openRiskCapPct`) match Settings → Risk Controls.
6. Positions: open a demo position manually in MT5 → within ~2s it appears in the blotter with live PnL. Close it in MT5 → row disappears; if SL/TP hit, a `closed` toast/trade appears.
7. Loop pill: should read `Running · cycle N` (or `Halted: <reason>` after a watchdog trip). It is indicator-only — start/stop lives in Settings.

### T3 — Backtest lab (20 min)

1. Go to Backtest. Defaults: risk 1%, Kelly 0.25, all sessions, H4 bias / M15 entry, dates = last 75d → 3d ago, ATR 14.
2. Invalid dates (From ≥ To): expect inline `From date must be before to date`, Run disabled.
3. Click Run: expect progress bar (`queued` → `running`, 0→1). Poll `GET /api/backtests/{id}` mirrors it.
4. While running, click Run again: expect `A backtest is already running` card + `View in-progress run` (server enforces single-flight → `409`).
5. Cancel: expect `Run cancelled — Stopped at N%`.
6. Let a small range finish: expect Stats panel (Sharpe, Sortino, maxDD, winRate, payoff, totalTrades, netPnl, profitFactor) + Equity curve + Drawdown + Trade list. Numbers match `GET /api/backtests/{id}`.
7. Run history (left): select an old run → detail reloads. Failed run shows `Run failed — <message>`.
8. Edge: date range older than broker history (before 2024-02-20 for M15, see `docs/operations/broker-facts.md`) → expect empty/graceful failure, not a hang.

### T4 — Audit view (15 min)

1. Trades tab: expect newest-first. If empty, honest empty state `No closed trades yet` + `View agent runs` button (not a spinner forever).
2. Filters: direction (long/short), outcome (win/loss/breakeven), session, date range. Filters combine server-side; search/sort client-side over ≤50 rows.
3. Click a trade → Detail sheet: entry/exit/SL/TP/lots/PnL/R-multiple/MFE/MAE/closeReason + linked agent run (if `agentRunId`).
4. Runs tab: every pipeline run including `pass`/`veto` (not just trades). Click → 5 steps (technical → forecast → macro → trader → risk) with model, latency, tokens, cost.
5. Costs tab: first open triggers `GET /api/ai-costs` + `/summary` (lazy-load, not on mount). Check group-by (agent/model), totals add up, missing gateway cost renders `—`.
6. Cross-check: trade with `agentRunId` → open it → same run appears in Runs tab with identical id/timestamps.

### T5 — Settings (15 min)

1. Risk Controls: change e.g. `riskPerTradePct` 1 → 0.5 with reason `QA test`. Save → success toast + `GET /api/config-versions` gains an entry with `{ param, from, to }` + reason + timestamp. Reload page → value persists.
2. Validation: try `riskPerTradePct = 0` or `> 100`, `dailyLossCapPct < 0`: expect field-level rejection, no PUT sent.
3. Kill switch: read the warning, hold-to-confirm → `POST /api/control/kill-switch` → all positions flattened (verify in MT5 + Positions empty) + state `paused`. Live pill + WS `system_state` flip to paused. Click Resume (`POST /api/control/resume`) → state back to running. Resume requires manual click (no auto-resume).
4. Live Loop card: Stop with reason `QA halt` → `GET /api/loop/status` = `stopped/halted` + reason; open positions remain managed (lifecycle still runs). Start → `running` again.
5. Agent Configuration: verify displayed models match `backend/.env` (`AGENT_*_MODEL`, reasoning). No edit path in v1 — any edit control is a bug.
6. Change History: every save from step 1 appears newest-first with correct diffs.

### T6 — API + WebSocket direct checks (10 min)

```powershell
$tok = (Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/auth/login `
  -ContentType 'application/json' `
  -Body '{"username":"operator","password":"change_me"}').token
$h = @{ Authorization = "Bearer $tok" }

Invoke-RestMethod -Uri http://localhost:8000/health | ConvertTo-Json
Invoke-RestMethod -Uri http://localhost:8000/health/ready -Headers $h | ConvertTo-Json
Invoke-RestMethod -Uri http://localhost:8000/api/account/summary -Headers $h | ConvertTo-Json
Invoke-RestMethod -Uri 'http://localhost:8000/api/history?timeframe=M15&limit=5' -Headers $h | ConvertTo-Json
```

WS (browser console or `wscat`):

```powershell
npm i -g wscat
wscat -c "ws://localhost:8000/ws/stream?token=$tok"
# Expect JSON lines: {"type":"tick",...}, {"type":"account_snapshot",...},
# {"type":"position_update",...}, {"type":"agent_event",...}, {"type":"system_state",...}
```

Negative: `wscat -c ws://localhost:8000/ws/stream` (no token) → close `4401`. No `ping` frames should appear.

### T7 — Backend automated suite + scripts (10 min)

```powershell
cd backend
uv run pytest -q            # full suite — must be green
uv run ruff check app tests # lint
uv run ruff format --check app
uv run mypy app             # strict — must pass
```

Useful scripts (`uv run python scripts/<name>.py`):

| Script | Purpose |
|---|---|
| `verify_env.py` | Env pre-flight (Python/Node/MT5 pkg/terminal) |
| `broker_history_depth.py` | Prints max available M5/M15/H1/H4 bars + date range (ground truth for backtest ranges) |
| `seed_recent_history.py` / `pull_full_history.py` | Seed/pull MT5 history into Mongo |
| `run_pipeline_once.py` | Single agent-pipeline dry run (needs `AI_GATEWAY_API_KEY`) |
| `live_dry_run.py` / `live_spot_check.py` / `live_failure_drill.py` | Loop dry-run, spot check, failure injection |
| `check_dxy_symbol.py` | Verifies `USDX.` vs lookalikes |
| `mt5_session.py` | Raw MT5 session probe |

### T8 — Session-transition strategy (opt-in, ~15 min, demo only)

Applies to the default-off second live strategy (`docs/plans/2026-10-25-session-transition-0630.md`).
Backend changes to `.env` (e.g. Telegram keys) require a **backend restart**; the risk-config block
itself applies within ~30 s of saving.

1. Restart the backend with the strategy **disabled** (`sessionTransition.enabled=false` is the
   default): expect no `Session-transition` log lines and no behaviour change in the core loop.
2. Settings → enable Session transition, save. Enabling is safe at any time, but the armed log only
   prints in the minute before the entry (06:39 broker for a 06:30 default); expect no
   `Session-transition armed for <date>; entry 06:40 broker` line until then.
3. Temporarily set the entry time a few minutes ahead of the demo clock (keep the close time later),
   save, and confirm at entry time: M5 read, one `setup_decisions` row (`ST@<date>`), order attempt
   through the normal gates, Telegram message (or a `st-skip` notice if the filters reject).
4. With a fill: the open position shows the `06:30 ST` badge in Live → Positions; after it closes,
   the trade appears with the **Strategy** column in Audit → Trades.
5. Press the kill switch while an ST position is open → both the core and the ST positions flatten.

> A skip is the expected outcome: the 0.4×ATR body filter passed on only ~31% of historical days,
> so **~69% of days produce no trade** — a `st-skip` decision + Telegram notice is normal, not a bug.
> (The plan's older ~38%/~62% came from its non-reproducible 15-minute study.) Note on the shipped
> `takeProfitR=2.0`: the reproducible study with it is −0.033R (2026 negative), and leaving the field
> blank (time exit only) is the measured-optimal variant (+0.098R) — operator guidance, not a default change.

---

## 6. QA Sign-off Checklist

Copy into your test run notes (Pass/Fail + build hash):

- [ ] Backend boots (`broker_connected` noted) and `/health/ready` is 200
- [ ] Frontend `npm run dev` renders; login works; bad password rejected
- [ ] Live: ticks flow, all 4 TF tabs load, account matches REST, positions match MT5
- [ ] Live: kill backend → error banner + Retry recovers
- [ ] Backtest: full run → stats + curves + trades; 409 single-flight; cancel works; bad dates blocked
- [ ] Audit: trades/runs/costs render; empty states honest; detail sheet links trade ↔ run; costs lazy-load
- [ ] Settings: risk save persists + version-logged; kill switch flattens + pauses; resume manual; loop stop keeps managing positions
- [ ] WS: token gate (4401 without), all 5 event types seen, no ping frames
- [ ] `pytest`, `ruff`, `mypy` green
- [ ] No secrets (`.env`, tokens, passwords) pasted into tickets/screenshots

---

## 7. Troubleshooting (symptoms → fix)

| Symptom | Likely cause | Fix |
|---|---|---|
| `IPC timeout (-10005)` | MT5 mid-update | Wait for LiveUpdate to finish / restart terminal, retry with backoff |
| Login `401` with correct password | Wrong `backend/.env` or `CORS_ORIGINS` missing `http://localhost:5173` | Fix `.env`, restart backend (env is read at boot) |
| Empty chart, `Couldn't refresh` | Broker down or market closed (weekend) | Check `/health/ready`; check MT5 Market Watch; weekend = expected flat |
| Pipeline `409` / never trades | `AI_GATEWAY_API_KEY` missing, or no setup flagged (3–15/day normal), or news/rollover block | Set key; check agent runs `pass/veto` reasons; check calendar windows |
| Backtest hangs on huge range | Full-history Backtrader is single-threaded | Use ≤ 3-month range for QA; only one run at a time by design |
| `mongosh` ping fails | mongod not running | `net start MongoDB` or `mongod --dbpath …` |
| Frontend blank after `.env` edit | Vite bakes env at start | Restart `npm run dev` |
| `npm run build` fails on types | `tsc -b` strict | `npm run lint`, fix reported file:line, rebuild |
| Costs show `—` | Gateway didn't report cost | Expected when offline/mocked — not a bug |
| Token keeps expiring | `DASHBOARD_TOKEN_TTL_HOURS` small | Re-login; raise TTL for long QA sessions |

---

## 8. Safety Rules for QA

1. **Stay on demo.** Server `VTMarkets-Demo` only. Never point `MT5_*` at a real account during QA.
2. **Kill switch first.** Know where Settings → Kill Switch is before starting the loop with `LOOP_ENABLED=true`.
3. **Weekend/rollover.** Rollover (17:00–18:00 New York; 21:00–22:00 GMT in US summer, 22:00–23:00 GMT in winter) + Friday cutoff + news windows block entries by design — a quiet loop then is correct behavior, not a bug.
4. **No secrets in reports.** Redact `*_PASSWORD`, `*_API_KEY`, `*_SECRET`, tokens from logs/screenshots.
5. Backend `.env` (minimal shipped copy) ≠ `.env.example` (full): merge missing keys instead of overwriting your working `.env`.

*Generated for full manual QA — covers every view, every API group, and every env knob. File: `docs/operations/testing-guide.md`.*
