# OPERATIONS — System Runbook

**Document type:** Operations Runbook
**Status:** Pre-implementation
**Version:** 0.4
**Related:** All other docs (current: `STRATEGY.md` (v1.4), `PRD.md` (v0.5), `ARCHITECTURE.md` (v0.4), `DATA_PIPELINE.md` (v0.3), `BACKTEST.md` (v0.4), `UI_DESIGN.md` (v0.3), `PAPER_TRADING.md` (v0.4), `LIVE_TRADING.md` (v0.4), `docs/superpowers/specs/2026-08-09-phase-4-polish-design.md` (Phase 4 design))

This document is the runbook for keeping the system running. It covers deployment, monitoring, common errors, restart procedures, backups, updates, and disaster recovery. Read this when something is broken, when you need to deploy a change, or when you need to recover from a bad state.

---

## 1. Overview

The system has 3 long-running components:

| Component | Where | What it does |
|---|---|---|
| **Backend** (Python) | Railway service `mrg-backend` | Strategy engine, data ingestion, scheduler, API |
| **Frontend** (Next.js) | Railway service `mrg-frontend` | Dashboard |
| **SQLite DB** | Railway persistent volume `/data/mrg.db` | All data |

Plus external dependencies: OANDA v20 API, yfinance, FRED, FMP, Telegram (Phase 4).

The system is designed to **auto-recover** from most transient failures (network blips, API rate limits) without manual intervention. This runbook covers the cases that don't auto-recover.

---

## 2. Deployment

### 2.1 Initial deployment (one-time)

```bash
# 1. Create Railway project
# 2. Add two services: mrg-backend, mrg-frontend
# 3. Connect your GitHub repo to Railway
# 4. Set environment variables in Railway UI for both services (see ARCHITECTURE.md §9 for the full list)
# 5. Create a persistent volume for the backend, mount at /data
# 6. Push to main → Railway auto-deploys
```

### 2.2 Subsequent deploys

Push to `main` triggers auto-deploy of both services.

```bash
git add .
git commit -m "..."
git push origin main
# Railway detects the push, builds both Docker images, deploys
```

Deploy time: ~3-5 minutes per service. During deploy, the service is briefly unavailable (Railway's blue-green: new version starts, then traffic shifts).

### 2.3 Rollback

If a deploy breaks something:

```bash
# In Railway UI: Deployments tab → click the previous successful deploy → "Redeploy"
# Or via Railway CLI:
railway up --service mrg-backend --rollback
```

Rollback takes ~1 minute. The database schema is **not** rolled back automatically — if the deploy included schema changes, you may need to run migrations manually (see §8).

---

## 3. Local Development

### 3.1 First-time setup

```bash
git clone <repo>
cd mrg
cp .env.example .env
# Edit .env with your API keys

docker-compose up --build
# Backend: http://localhost:8000 (API docs at /docs)
# Frontend: http://localhost:3000
```

### 3.2 Daily workflow

```bash
# Make code changes
docker-compose up --build    # if dependencies changed
# or
docker-compose restart backend   # if just code

# Tail logs
docker-compose logs -f backend

# Run tests
docker-compose exec backend pytest
docker-compose exec frontend npm test
```

### 3.3 Reset local state

```bash
# Wipe the local DB
rm -rf data/

# Wipe node_modules and rebuild
docker-compose down -v
docker-compose up --build
```

---

## 4. Monitoring and Observability

### 4.1 Built-in

- **`/api/health` endpoint** — returns component status, last data fetch times, last eval time, version
  ```json
{
    "status": "ok",
    "components": {
      "database": "ok",
      "oanda_api": "ok",
      "last_candle_age_seconds": 234,
      "last_regime_eval_at": "2026-08-01T01:15:00+04:00",
      "last_signal_eval_at": "2026-08-01T04:10:00+04:00",
      "open_positions": 0
    },
    "version": "0.1.0",
    "mode": "paper"
  }
```
(`version` is sourced from `mrg.__version__`.)
- **Structured JSON logs** — every decision logged with full context
- **Audit log table** — queryable in the DB for any historical event

### 4.2 External (Phase 4 built; backups + remote /kill deferred)

- **Railway dashboard** — service metrics (CPU, memory, restart count)
- **Telegram alerts** — for these 5 critical events:
  1. Regime change (BULL/BEAR/MIXED transition)
  2. Signal fired (ENTRY/TRIM/STOP/TIME_EXIT)
  3. Order REJECTED on OANDA
  4. Reconciliation mismatch (status != OK)
  5. Kill switch state change
- Daily report: deferred (see §7.1 deferred items)

**Deferred items:** daily Telegram report, external DB backup, remote `/kill` via Telegram. Manual dashboard kill switch + manual `railway cp` snapshot remain the operational paths.

### 4.3 What to check daily

A 30-second health check from the Railway dashboard or `/api/health`:

- [ ] Both services are running (no crash loop)
- [ ] Last candle age < 5 min during market hours
- [ ] Last regime eval was today
- [ ] Open positions match expectation
- [ ] No critical errors in recent logs

---

## 5. Common Errors and Fixes

### 5.1 OANDA API: 401 Unauthorized

**Symptom:** logs show `OandaAuthError: 401`
**Cause:** API key is wrong, revoked, or expired
**Fix:**
1. Verify the `OANDA_API_KEY_<PRACTICE|LIVE>` and matching `OANDA_ACCOUNT_ID_*` in Railway env vars match the keys in OANDA (check `MODE` to know which pair is active).
2. Log into OANDA web → Manage API Access → check if the key is still active
3. If expired/revoked, generate a new key and update the env var
4. Restart the backend service

### 5.2 OANDA API: 429 Rate Limit

**Symptom:** logs show `OandaRateLimitError`
**Cause:** too many requests in a short period (we should be far under the limit, so this suggests a bug or runaway loop)
**Fix:**
1. Check the logs for the previous 5 minutes — is the same endpoint being called repeatedly?
2. If yes, there's a retry loop bug; check the `tenacity` config in the data client
3. If no, OANDA is throttling us for some other reason; wait 5 min and retry
4. Circuit breaker should kick in after 3 failures (per `DATA_PIPELINE.md` §8)

### 5.3 Database locked

**Symptom:** logs show `sqlite3.OperationalError: database is locked`
**Cause:** WAL mode not enabled, or two processes writing simultaneously
**Fix:**
1. Verify `db.py` has `PRAGMA journal_mode=WAL` at startup
2. Confirm only one backend process is running (Railway usually does this, but check the service config)
3. If recurring, the schema may need optimization (add indexes for hot queries)

### 5.4 Scheduler not firing

**Symptom:** `/api/health` shows `last_candle_age_seconds` growing past expected interval (e.g., > 30 min for 4H candles)
**Cause:** APScheduler crashed or is blocked
**Fix:**
1. Check logs for any unhandled exception in the scheduler
2. Restart the backend service
3. If the issue recurs, file a bug with the logs

### 5.5 Frontend can't reach backend

**Symptom:** dashboard shows "Failed to fetch" errors
**Cause:** backend is down, or `NEXT_PUBLIC_API_URL` is wrong
**Fix:**
1. Check `/api/health` directly (via curl or browser)
2. If healthy, check the env var on the frontend service
3. If unhealthy, restart the backend

### 5.6 Telegram alerts not arriving

**Symptom:** expected alert didn't arrive
**Cause:** bot token wrong, chat_id wrong, `ALERTS_ENABLED=false`, or chat hasn't been discovered yet
**Fix:**
1. Open `/settings` → "Telegram alerts" card → verify status is ✅ Configured
2. If "Not configured", click "Discover chat ID" → send any message to the bot → click Discover
3. Click "Send test alert" → verify receipt on phone
4. If still failing, check `/api/health` for `last_alert_status` (FAIL means the dispatcher tried and got an error)
5. Check `/api/audit?component=ALERTS&level=ERROR` for the underlying error
6. Verify `TELEGRAM_BOT_TOKEN` in Railway env vars; regenerate via `@BotFather` if needed
7. For headless setup, run `python -m mrg.cli.telegram_discover` (writes to `.env`)

### 5.7 Out of disk on Railway volume

**Symptom:** logs show `No space left on device`
**Cause:** SQLite DB has grown, or log files are filling the volume
**Fix:**
1. Open a Railway shell: `railway shell --service mrg-backend` or use `railway run --service mrg-backend du -sh /data/*` for one-shot commands.
2. Check disk usage: `du -sh /data/*`
3. If logs: rotate manually or `rm /data/logs/*.log.*`
4. If DB: check if there's bloat (e.g., audit_log table not being pruned); add a monthly `VACUUM` if needed

### 5.8 Strategy behaving oddly

**Symptom:** signals firing that don't make sense, or P&L diverging from expectation
**Cause:** could be a code bug, data bug, or genuine market change
**Fix:**
1. Check `/signals` for recent signal context — is the regime/ATR/price what you'd expect?
2. Check `/regime` — is the regime state sensible?
3. Check the data sources in `/settings` — any stale or out-of-range values?
4. If data is fine, check the logs for any exceptions during signal evaluation
5. If still unexplained, pull the kill switch and investigate before resuming

---

## 6. Restart Procedures

### 6.1 Soft restart (no state loss)

Via Railway UI or CLI:
```bash
railway restart --service mrg-backend
railway restart --service mrg-frontend
```

Use this for: applying new env vars, recovering from a transient issue, after a code deploy.

### 6.2 Hard restart (state check)

If the soft restart doesn't help:
1. SSH into the container (if Railway supports) or use the exec feature
2. Check the logs: `tail -100 /data/logs/mrg.log`
3. Check the DB: `sqlite3 /data/mrg.db "SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT 50;"`
4. If you see a crash loop, identify the offending job in the logs
5. Disable the job temporarily by setting `enabled = false` in the `settings` table:
   ```sql
   INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES
     ('job.ingest_4h_candles.enabled', 'false', datetime('now'));
   ```
6. Restart and verify the rest of the system is functional
7. Fix the job and re-enable

### 6.3 Database reset (last resort)

If the DB is corrupted or you want a clean slate:

Set replicas to 0 via Railway UI/API, perform the file operation, scale back to 1. The backend also checks a `MAINTENANCE_MODE=true` env var and exits cleanly for destructive ops.

```bash
# Set MAINTENANCE_MODE=true in Railway env (optional — backend exits cleanly)
# Set replicas to 0 via Railway UI/API to stop the backend

# Open a Railway shell on the backend service and remove the DB:
railway shell --service mrg-backend -- rm /data/mrg.db

# Scale back to 1 replica; remove MAINTENANCE_MODE
```

**Warning:** this loses all historical data, including trades and signals. The system will need to backfill the candles, indicators, and events from external sources.

---

## 7. Backup and Restore

### 7.1 Daily backup (deferred)

External automated backup to S3/B2 is **deferred** (see `INDEX.md` Phase 4 out-of-scope). For disaster recovery, use the manual snapshot path in §7.2. Restore procedure unchanged (§7.3).

### 7.2 Manual backup

```bash
# Via Railway CLI:
railway run --service mrg-backend sqlite3 /data/mrg.db ".backup '/tmp/backup.db'"
railway cp mrg-backend:/tmp/backup.db ./mrg-backup-$(date +%Y%m%d).db
```

### 7.3 Restore from backup

Set replicas to 0 via Railway UI/API, perform the file operation, scale back to 1. The backend also checks a `MAINTENANCE_MODE=true` env var and exits cleanly for destructive ops.

```bash
# Set MAINTENANCE_MODE=true in Railway env (optional — backend exits cleanly)
# Set replicas to 0 via Railway UI/API to stop the backend

# Copy the backup file to the volume (via railway cp)
railway cp ./mrg-backup-20260801.db mrg-backend:/data/mrg.db

# Scale back to 1 replica; remove MAINTENANCE_MODE
```

After restore, the system continues from the backup's state. Recent data (between backup time and now) is lost.

### 7.4 Disaster recovery scenario

If the Railway volume is completely lost:
1. Restore from the most recent daily backup
2. Re-enter any env vars that were in Railway only
3. Re-deploy if necessary
4. Re-create OANDA API keys and update env vars
5. System comes back online with up to 24h of data loss

---

## 8. Schema Migrations

When the schema changes (new tables, new columns), migrations are needed. Migrations are managed via **Alembic** (the SQLAlchemy-standard tool, per PRD §8.2). Models live in `db/models.py` (SQLAlchemy 2.0 ORM).

### 8.1 Generating a migration

After editing `db/models.py`:

```bash
alembic revision --autogenerate -m "describe the change"
```

This generates a migration script under `alembic/versions/`. Review the generated file (autogenerate is not perfect — check data migrations and FK changes), commit it to the repo.

### 8.2 Running migrations

`alembic upgrade head` runs on backend startup, applying any pending migrations in order. The current revision is tracked in the `alembic_version` table.

### 8.3 Rollback

If a migration breaks something:
1. `alembic downgrade -1` — roll back one revision
2. Or restore the DB from the most recent backup (per §7.3) and re-run migrations forward

We don't auto-rollback migrations. Manual downgrade is the safe path.

---

## 9. Updates and Maintenance

### 9.1 Dependency updates

> Note: `pip install --upgrade` and `npm update` only affect the running container and are lost on rebuild. To persist, update requirements.txt/package.json and rebuild.

**Backend (Python):**
```bash
# Update a package
docker-compose exec backend pip install --upgrade <package>
# Or update requirements.txt and rebuild
```

**Frontend (Node):**
```bash
docker-compose exec frontend npm update <package>
# Or update package.json and rebuild
```

**Best practice:** test updates locally before deploying. Dependencies can introduce subtle bugs.

### 9.2 Strategy spec changes

If you want to change the strategy (e.g., adjust Donchian period):
1. Update `STRATEGY.md` (this is the source of truth)
2. Update `strategy/engine.py` to match
3. **Re-run the backtest** to verify the change doesn't break the metrics
4. If the change is material, restart the paper period (start counting fresh)
5. Document the change in `STRATEGY.md` changelog (currently §17; section number may shift in future versions)

**Never change the strategy without re-validating.** The whole point of the paper period is to validate a frozen spec.

### 9.3 OANDA API changes

OANDA occasionally updates their v20 API. When they do:
1. Check the release notes
2. Update `oanda_client.py` if needed
3. Test in paper mode
4. Deploy

### 9.4 FRED / FMP / yfinance API changes

Same as OANDA — these are external dependencies that may change. We have fallbacks documented in `DATA_PIPELINE.md`.

---

## 10. Disaster Recovery

### 10.1 Scenarios

| Scenario | Likelihood | Recovery |
|---|---|---|
| Railway volume corrupted | Low | Restore from daily backup |
| OANDA account suspended | Low | Contact OANDA; switch to backup broker (out of v1 scope) |
| API keys compromised | Low | Revoke, regenerate, update env vars |
| Bad strategy spec deployed | Medium | Revert code, re-validate via backtest |
| Catastrophic market event (gold -30% in a day) | Very low | STRATEGY.md §8 crisis mode is the auto-response (tightened trail + 50% trim at +1× ATR); the kill switch in §10.2 is the manual override |
| System bug causing runaway orders | Low | Kill switch; revert; re-test |

### 10.2 The "break glass" procedure

If something is going very wrong and you can't access the dashboard:
1. **Dashboard kill switch** — log in → `/live` → "Pull kill switch" → type `KILL` to confirm
2. **OANDA web** — log into fxTrade, manually close all positions
3. **OANDA support** — call if you can't access your account

Always have OANDA web login credentials accessible (phone, password manager) independent of this system.

---

## 11. On-Call Procedures (Single User)

Since you're the only operator, "on-call" means **you**. But the system should be designed so that you don't have to babysit it.

### 11.1 Daily

- 30 seconds: check `/overview`
- 0 minutes: nothing else needed (the system runs itself)

### 11.2 Weekly

- 5 minutes: review trades, check equity curve
- 0 minutes: nothing else

### 11.3 Monthly

- 30 minutes: update event calendar, review metrics, check Railway usage
- 10 minutes: rotate API keys if scheduled

### 11.4 Quarterly

- 1 hour: review strategy spec, consider whether parameters need adjustment
- Re-validate via backtest

### 11.5 Annually

- Review and update all docs
- Review broker choice and leverage
- If/when tax prep is needed, request a CSV export feature (currently out of scope per PRD §13).

UAE does not observe DST; `Asia/Dubai` is fixed UTC+4 year-round. No scheduler drift.

### 11.6 Unattended 7-day gate verification (Phase 4 exit checklist)

Phase 4 is "complete" when the system runs unattended for 7 consecutive days with no manual intervention beyond the daily 30-second `/overview` check. Before declaring done, walk this list:

**Day 0 (deploy):**
- [ ] `TELEGRAM_BOT_TOKEN` set in Railway env vars
- [ ] `/settings` → Telegram card → "Discover chat ID" → "Send test alert" → phone receives message
- [ ] Force a regime change (re-run `eval_regime` from `/api/settings/run-now`) → phone receives `regime_change` alert
- [ ] `/api/health` shows `last_alert_status: OK`
- [ ] `/api/audit?component=ALERTS` shows the test rows

**Day 1–7 (passive observation):**
- [ ] `/api/health` shows `last_alert_status: OK` every day
- [ ] `/overview` shows "Last 4H close" updated within 5 min of candle close
- [ ] `last_candle_age_seconds` < 300 during market hours
- [ ] No unhandled exceptions in Railway logs (`docker-compose logs backend | grep -i error` or Railway UI)
- [ ] `/api/live/reconcile` returns `OK` (or `WARN`/`CRITICAL` with explanation) every 5 min during live mode
- [ ] No CRITICAL rows in `/api/audit?level=CRITICAL` other than expected ones

**Day 7 (sign-off):**
- [ ] Manual kill switch from `/live` still works (no regression from Phase 3; if running `MODE=paper`, verify via the paper equivalent path per `PAPER_TRADING.md` §4)
- [ ] `/api/overview` "Alerts health" card shows green for the full week
- [ ] `audit_log` row count grew linearly (~5/day expected)
- [ ] No backup-related incidents (backup is deferred, so this is "no manual snapshots were needed")
- [ ] Manual `sqlite3 /data/mrg.db ".backup '/tmp/snapshot.db'"` works on Railway shell

---

## 12. Open Questions

1. **Multi-region deployment** — for redundancy. Out of v1 scope.
2. **Hot standby** — second instance running, ready to take over. Out of v1 scope.
3. **Status page** — public-facing page showing system health. Nice to have, defer.
4. **Mobile app for monitoring** — defer to v2.
5. **Audit log retention** — how long to keep? 1 year default, configurable.

---

**End of OPERATIONS v0.4.** With this runbook, you should be able to handle 95% of issues without external help. The remaining 5% are genuine unknowns (market events, broker issues) that require human judgment.

## Changelog

### v0.3 → v0.4
| Change | Reason |
|---|---|
| §4.2: enumerated the 5 Telegram alert events (regime change, signal fired, order REJECTED, reconciliation mismatch, kill switch); deferred items list (daily report, external DB backup, remote /kill) | Phase 4 polish — alerts live, deferred items explicitly out of scope |
| §5.6: replaced `python -m mrg.alerts.telegram --test` with the dashboard "Telegram alerts" card flow + CLI fallback `python -m mrg.cli.telegram_discover` | Operators use the dashboard; CLI is the headless fallback |
| §7.1: marked daily backup as deferred; manual snapshot path in §7.2 stays the operational path | Phase 4 out-of-scope per design spec |
| §10.2: dropped Telegram `/kill` mention; dashboard kill switch + OANDA web are the break-glass paths | Remote /kill deferred; dashboard is the operational path |
| §11.6: new unattended 7-day gate verification checklist (Day 0 / Day 1–7 / Day 7 sign-off) | Phase 4 exit criteria — declares Phase 4 "done" only after 7 clean days |

### v0.2 → v0.3
| Change | Reason |
|---|---|
| Bumped references: `STRATEGY.md` (v1.4), `PRD.md` (v0.5), `ARCHITECTURE.md` (v0.4), `DATA_PIPELINE.md` (v0.3), `BACKTEST.md` (v0.4); added `UI_DESIGN.md` (v0.3), `PAPER_TRADING.md` (v0.4), `LIVE_TRADING.md` (v0.4) to related-docs list | Cross-doc coordination |
| §8: rewrote Schema Migrations around Alembic (SQLAlchemy 2.0 ORM is locked per PRD §8.2); autogenerate with `alembic revision --autogenerate`, apply with `alembic upgrade head` on backend startup, rollback via `alembic downgrade -1` + DB restore | Replace raw SQL files with the SQLAlchemy-standard tool |
| §6.3 / §7.3: replaced `railway restart` with replicas-to-0 workflow + `MAINTENANCE_MODE=true` env var that exits the backend cleanly | Avoid hard restart on destructive ops |
| §5.7: out-of-disk — use `railway shell --service mrg-backend` instead of SSH (no `stop` command needed) | Railway has no SSH; `railway shell` is the supported entry point |
| §5.1: OANDA 401 — verify the `OANDA_API_KEY_<PRACTICE|LIVE>` + `OANDA_ACCOUNT_ID_*` pair (active pair decided by `MODE`) | Dual-key env var scheme |
| §9.1: noted that `pip install --upgrade` / `npm update` only affect the running container; persist via `requirements.txt` / `package.json` + rebuild | Prevent lost dependency updates on rebuild |
| §9.2: `STRATEGY.md` changelog reference is now section-number-agnostic (currently §17) | Avoid breakage when section shifts |
| §4.1: noted `version` field is sourced from `mrg.__version__` | Traceability |
| §10.1: catastrophic market event row now points to `STRATEGY.md` §8 crisis mode (auto) + kill switch in §10.2 (manual override) | Avoid implying stops are infinite |
| §2.1 step 4: env-var reference now points to `ARCHITECTURE.md` §9 | Single source of truth |
| §11.5: dropped tax-prep CSV export (out of scope per PRD §13); noted as a future request item | Scope alignment |
| §4.2: clarified the 01:00 UAE daily report fires after `eval_regime` (which runs at 01:15) | Timing accuracy |

### v0.1 → v0.2
| Change | Reason |
|---|---|
| Added UAE no-DST note (Asia/Dubai fixed UTC+4) | Prevent scheduler drift assumptions |
