# Phase 4 Polish — Design Spec

**Project:** MRG — Macro Regime Gold Trading System
**Phase:** 4 (Polish: Telegram alerts, logging polish, runbook)
**Status:** Approved design, pre-implementation
**Date:** 2026-08-09
**Author:** Brainstorming session between user and assistant
**Related canonical docs:**
- [`docs/STRATEGY.md`](../../STRATEGY.md) v1.4 — trading rules (referenced for the 5 event triggers)
- [`docs/PRD.md`](../../PRD.md) v0.5 — §5 Phase 4 gate, §7 non-functional requirements
- [`docs/ARCHITECTURE.md`](../../ARCHITECTURE.md) v0.4 — §9 env vars (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `BACKUP_DESTINATION`), §13 error handling (CRITICAL log + Telegram alert), §15 logging (structlog + stdout + /data/logs/mrg.log), §16 local dev workflow
- [`docs/OPERATIONS.md`](../../OPERATIONS.md) v0.3 → v0.4 (this spec updates it) — the canonical runbook
- [`docs/PHASE_3_SPEC.md`](../../superpowers/specs/2026-08-07-phase-3-live-trading-design.md) — §0 lists Phase 4 as out-of-scope: "Telegram alerts, daily SQLite backups, structured-logging polish, remote `/kill` Telegram command"

---

## 0. Goal & Scope

**Goal (PRD §5 Phase 4):** Move the system from "runs while you watch" to "runs unattended." Concretely:

1. **Telegram alerts** for 5 critical events (outbound only — no remote /kill)
2. **Logging polish**: log rotation, `Component` enum expansion, audit-log mirroring
3. **Runbook polish**: update `OPERATIONS.md` to reflect what was/wasn't built, document the 7-day unattended gate

**Phase 4 gate (PRD §5):** "Operates unattended for 7 days" — verified by walking the concrete checklist in `OPERATIONS.md` §11.6 (added by this spec; see §5.6 below).

**Resolved decisions (this session):**

| # | Decision | Choice | Reason |
|---|---|---|---|
| 1 | Scope | Full polish (alerts + logging + runbook) | Matches `OPERATIONS.md` Phase 4 description; unblocks the 7-day gate |
| 2 | Remote /kill via Telegram | Deferred (out of scope) | Keeps surface area small; dashboard kill switch stays |
| 3 | Daily SQLite backup to external storage | Deferred (out of scope) | Manual snapshot per `OPERATIONS.md` §7.2 stays the disaster recovery path |
| 4 | Alert event set | 5 critical events: regime change, signal fired, order REJECTED, reconciliation mismatch, kill switch state change | Matches `OPERATIONS.md` §4.2 |
| 5 | Logging polish scope | All three: file rotation + Component enum expansion + audit-log mirroring | Smallest set that delivers "logging polish" honestly |
| 6 | Chat ID discovery | Dashboard "Discover chat ID" button on `/settings` → one-shot `getUpdates` poll | Best UX for the single-user setup; headless CLI fallback |
| 7 | Alert dispatch architecture | Approach A — single `alerts.send(event_type, context)` dispatcher | Mirrors existing `audit.write()` pattern; smallest code; clearest semantics |

**Out of scope (Phase 4):**
- Daily SQLite backup to off-platform storage (deferred per Decision #3; `BACKUP_DESTINATION` env var remains unused)
- Remote `/kill` Telegram command (deferred per Decision #2; no webhook, no polling loop, no public ingress)
- Daily Telegram report (deferred; not in OPERATIONS §4.2 event list, was marked "optional")
- Audit-log retention enforcement (per `OPERATIONS.md` §12 Q5 — "1 year default, configurable"; manual `DELETE FROM audit_log WHERE timestamp < ?` is v1 path)
- Status page, multi-region deployment, hot standby, mobile app (per `OPERATIONS.md` §12)
- TradingView LWC streaming chart, real-time price streaming on dashboard (deferred per Phase 3 spec §0)
- Multi-user auth, broker adapter Protocol, OANDA trailing stops, limit orders (deferred per `LIVE_TRADING.md` §12)

---

## 1. Module layout & changes

### 1.1 New files

| Path | Purpose |
|---|---|
| `backend/src/mrg/alerts/__init__.py` | Package marker; re-exports `send`, `test`, `discover_chat_id` |
| `backend/src/mrg/alerts/telegram.py` | `TelegramBot` class — async httpx wrapper around `sendMessage` and `getUpdates`. Has `send_message(chat_id, text)`, `get_updates(offset, timeout_seconds)`. |
| `backend/src/mrg/alerts/dispatcher.py` | `send(event_type, context)` async dispatcher. Reads `telegram_chat_id` from settings; no-op if `ALERTS_ENABLED=false`; calls `TelegramBot.send_message()`. Also writes matching `audit_log` row. |
| `backend/src/mrg/jobs/alert_poll.py` | APScheduler job — once-per-minute `getUpdates` poll to discover chat_id. Auto-no-ops once `telegram_chat_id` is set. |
| `backend/src/mrg/api/alerts.py` | `/api/alerts/status`, `/api/alerts/test`, `/api/alerts/discover`. All require session cookie. |
| `backend/src/mrg/cli/telegram_discover.py` | `python -m mrg.cli.telegram_discover` CLI — prints discovered chat_id. Kept for headless bootstrap when `/settings` isn't accessible. |
| `frontend/src/components/settings/TelegramCard.tsx` | "Telegram alerts" card with status badge, "Discover chat ID" button, "Send test" button. |
| `frontend/src/lib/api/alerts.ts` | Client wrapper for `/api/alerts/*`. |
| `backend/tests/unit/alerts/` | Unit tests for `TelegramBot` + dispatcher (see §6.1). |
| `backend/tests/integration/test_alerts_*.py` | Integration tests wiring the 5 events (see §6.2). |

### 1.2 Expanded files

| Path | Addition |
|---|---|
| `backend/src/mrg/config.py` | `telegram_bot_token: str = ""`, `telegram_chat_id: str = ""` (optional — discoverable), `alerts_enabled: bool = True`, `log_file_path: str = ""`, `log_file_max_bytes: int = 52428800`, `log_file_backup_count: int = 5` |
| `backend/src/mrg/audit.py` | Expand `Component` Literal to include `ALERTS`, `RECONCILE`, `KILLSWITCH` |
| `backend/src/mrg/settings.py` | `get_setting("telegram_chat_id", default="")` helper; existing `set_setting()` reused |
| `backend/src/mrg/utils/logging.py` | Add `RotatingFileHandler` to root logger; rotate at 50MB × 5 generations; output `/data/logs/mrg.log` (created if missing). Only attach when `LOG_FILE_PATH` is non-empty AND `LOG_JSON=false` (dev mode; prod stays stdout-only per §3.1). |
| `backend/src/mrg/jobs/scheduler.py` | Register `alert_poll` job (every 60s, auto-no-op once chat_id is set) |
| `backend/src/mrg/main.py` | Mount `alerts_router` under `/api/alerts` |
| `backend/src/mrg/jobs/eval_regime.py` | After persisting new regime state, call `alerts.send("regime_change", {...})` if state differs from previous day |
| `backend/src/mrg/jobs/eval_signal.py` | After writing a fired signal, call `alerts.send("signal_fired", {...})` |
| `backend/src/mrg/live/executor.py` | In the REJECTED branch of `place_pending_fill()`, call `alerts.send("order_rejected", {...})` |
| `backend/src/mrg/live/reconcile.py` | After computing status, call `alerts.send("reconciliation_mismatch", {...})` if status != "OK" |
| `backend/src/mrg/live/killswitch.py` | After state change, call `alerts.send("kill_switch_changed", {...})` |
| `backend/.env.example` | Document `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ALERTS_ENABLED`, `LOG_FILE_PATH`, `LOG_FILE_MAX_BYTES`, `LOG_FILE_BACKUP_COUNT` |
| `.env.example` (root) | Same as above |
| `backend/src/mrg/api/health.py` | Add `telegram_configured: bool`, `telegram_chat_id_configured: bool`, `alerts_enabled: bool`, `last_alert_at: ISO8601 \| null` |
| `backend/src/mrg/api/overview.py` | Add `alerts_health: {enabled, configured, last_alert_at, last_alert_event_type, last_alert_status}` card |
| `backend/src/mrg/api/settings.py` | Add `telegram_chat_id` (read-only) and `alerts_enabled` to GET response |
| `backend/src/mrg/events/bus.py` | Add `alerts` to `EventType` union (see §4.3) |
| `frontend/src/app/settings/page.tsx` | Mount `TelegramCard` |
| `frontend/src/lib/api/sse.ts` | Add `alerts` to `EventType` union |
| `frontend/src/app/overview/page.tsx` | Add alerts health card |
| `docs/OPERATIONS.md` | Bump v0.3 → v0.4; mark Phase 4 items as built; rewrite §5.6 (Telegram setup via dashboard); update §4.2 (5 events listed); update §7.1 (note deferred); update §10.2 (drop `/kill`); add §11.6 (unattended 7-day gate checklist) |

### 1.3 Settings keys (runtime-mutable, in `settings` table)

| Key | Type | Default | Mutability | Purpose |
|---|---|---|---|---|
| `telegram_chat_id` | string | `""` | Mutable via `POST /api/alerts/discover` (dashboard) OR startup-sync from `TELEGRAM_CHAT_ID` env var (CLI bootstrap). NOT writable via `/api/settings` (intentional — chat discovery is its own flow). | Target chat for alerts; empty = discovery needed |
| `telegram_chat_id_discovered_at` | ISO8601 | `null` | Written by discover path | Surfaced on `/api/alerts/status` for staleness check |
| `last_alert_at` | ISO8601 | `null` | Written by dispatcher | Surfaced on `/api/overview` and `/api/health` |
| `last_alert_event_type` | string | `null` | Written by dispatcher | Surfaced on `/api/overview` |
| `last_alert_status` | `OK` \| `FAIL` | `null` | Written by dispatcher | Surfaced on `/api/overview` |

### 1.4 Env vars (added in `backend/src/mrg/config.py`)

| Variable | Required | Default | Description |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes (if alerts enabled) | `""` | Bot token from `@BotFather`. If empty AND `ALERTS_ENABLED=true`, log WARNING at startup and disable alerts (degrade gracefully). |
| `TELEGRAM_CHAT_ID` | no | `""` | Optional seed; if empty, dashboard "Discover" button finds it via `getUpdates` |
| `ALERTS_ENABLED` | no | `true` | Master switch; if `false`, dispatcher is a no-op |
| `LOG_FILE_PATH` | no | `""` | File path for log rotation; empty = stdout-only (recommended for prod) |
| `LOG_FILE_MAX_BYTES` | no | `52428800` | Rotate threshold per file (50 MB default) |
| `LOG_FILE_BACKUP_COUNT` | no | `5` | Rotated generations to keep |

### 1.5 Schema additions

**None.** All new state lives in the existing `settings` table (reuses the runtime-mutable pattern from Phase 3 §2.6). Audit-log `Component` Literal expansion is type-level only.

### 1.6 Same-code-path invariant

Unchanged. The strategy engine, position sizing, and circuit breakers from Phase 3 are untouched. Phase 4 only adds side-effecting observers at 5 call sites (each is a `try/except`-wrapped `await alerts.send(...)`) and one new background job (`alert_poll`).

---

## 2. Alerts module

### 2.1 `TelegramBot` (`backend/src/mrg/alerts/telegram.py`)

Async httpx wrapper. Single class, two methods:

```python
class TelegramBot:
    """Thin async wrapper around Telegram Bot API. https://core.telegram.org/bots/api"""

    BASE_URL = "https://api.telegram.org"

    def __init__(self, bot_token: str) -> None:
        self.bot_token = bot_token
        self._client: httpx.AsyncClient | None = None

    async def _ensure_client(self) -> httpx.AsyncClient: ...

    async def send_message(self, *, chat_id: str, text: str) -> MessageSentResult:
        """POST /bot{token}/sendMessage. Returns MessageSentResult(message_id, chat_id)
        on success; raises TelegramBotError on non-retryable failure."""

    async def get_updates(
        self, *, offset: int | None = None, timeout_seconds: int = 0
    ) -> list[Update]:
        """GET /bot{token}/getUpdates. Used for chat_id discovery only.
        timeout=0 (long-poll disabled) keeps Railway happy."""

    async def aclose(self) -> None: ...
```

**Error mapping** (mirrors `oanda_client.py` patterns — see `backend/src/mrg/data/errors.py`):

| Condition | Exception class | Retry? |
|---|---|---|
| Network / 5xx / 429 | `TelegramRateLimitError` / `TelegramServerError` | yes — tenacity 3× exponential backoff (2s/4s/8s) |
| 401 / 403 | `TelegramAuthError` | no — CRITICAL; dispatcher writes audit row but does NOT raise |
| 4xx chat not found / blocked | `TelegramChatNotFoundError` | no — surfaces as a settings warning; user re-discovers |
| 200 with `ok=false` | `TelegramBotError` with API's `description` | no |

### 2.2 Dispatcher (`backend/src/mrg/alerts/dispatcher.py`)

```python
AlertEventType = Literal[
    "regime_change",
    "signal_fired",
    "order_rejected",
    "reconciliation_mismatch",
    "kill_switch_changed",
]


async def send(event_type: AlertEventType, context: dict[str, Any]) -> AlertSendResult:
    """Single entry point. All 5 event sources call this.

    Behavior:
    1. If ALERTS_ENABLED=false: return AlertSendResult(status="DISABLED")
    2. Load telegram_chat_id from settings; if empty:
       return AlertSendResult(status="NO_CHAT_ID", would_send=event_type)
    3. Format message via _format_message(event_type, context)
    4. Try bot.send_message(chat_id, text):
       - Success → write audit_log row (ALERTS, INFO, "alert_sent:<event>", {message_id, chat_id, event_type, ...context})
                  → set last_alert_at, last_alert_event_type, last_alert_status=OK
                  → return AlertSendResult(status="OK", message_id=...)
       - TelegramChatNotFoundError → set last_alert_status=FAIL, write audit_log (ALERTS, ERROR, "alert_failed:chat_not_found", ...)
                                          → return AlertSendResult(status="CHAT_NOT_FOUND")
       - TelegramAuthError → set last_alert_status=FAIL, write audit_log (ALERTS, CRITICAL, "alert_failed:auth_error", ...)
                          → return AlertSendResult(status="AUTH_ERROR")
       - Other retryable error → already retried by tenacity; set last_alert_status=FAIL; audit_log WARNING
    """
```

**Failure semantics:** the dispatcher **never raises**. A Telegram outage must never crash an `eval_signal` job. Every failure path writes an audit_log row so the dashboard surfaces it, and `last_alert_status` becomes `FAIL` — the user notices via `/api/health`.

### 2.3 Message formatting

Markdown, one alert = one message. Standard prefix `[MRG]` + emoji for instant triage:

| Event | Format |
|---|---|
| `regime_change` | `🟡/🔴/🟢 *Regime change: BEAR → BULL*\nTIPS: 1.92% · DXY: 104.3 · VIX: 18.4\n2026-08-09 01:15 UAE` |
| `signal_fired` | `🎯 *Signal fired: ENTRY LONG*\n17 units · XAU/USD 2390.50\nRegime: BULL · ATR: 42.5` |
| `order_rejected` | `❌ *Order REJECTED*\nTRIM_2 · 12 units\nError: INSUFFICIENT_MARGIN` |
| `reconciliation_mismatch` | `⚠️ *Reconciliation mismatch*\nstatus: CRITICAL · 1 mismatch\n[oanda_only: XAU_USD]` |
| `kill_switch_changed` | `🚨 *Kill switch ON*\nReason: USER (manual close-all)\nClosed 2 positions` |

Each message under 200 chars; if context is too long, truncate to top 3 keys with "…".

### 2.4 Chat ID discovery

Two paths, both call the same underlying `bot.get_updates()`:

**Dashboard path** (`/settings` → "Discover chat ID"):

1. UI shows: "1. Send any message to @YourBot from your phone. 2. Click Discover."
2. `POST /api/alerts/discover` → backend calls `getUpdates` (one shot, no long-poll)
3. Finds most recent `update.message.chat.id`, persists to `settings.telegram_chat_id` + `telegram_chat_id_discovered_at`
4. Backend then calls `send_message(chat_id, "✅ MRG connected. You'll receive alerts here.")`
5. UI shows: "✅ Test sent to chat 123456789. Check your phone."

**CLI path** (for headless bootstrap when `/settings` is unreachable):

```
python -m mrg.cli.telegram_discover
# 1. Send any message to @YourBot
# 2. Press Enter
# Discovers: chat_id=123456789
# Wrote to .env: TELEGRAM_CHAT_ID=123456789
```

CLI writes to `.env` (the file the user controls); dashboard path writes to `settings` table (the state the backend reads at runtime). **Startup sync** (`backend/src/mrg/main.py` lifespan): if `TELEGRAM_CHAT_ID` env var is non-empty AND `settings.telegram_chat_id` is empty, copy env → settings and set `telegram_chat_id_discovered_at`. This bridges the CLI path so the next process restart picks up where the dashboard discovery left off (and vice versa).

**Auto-disabling the polling job:** Once `settings.telegram_chat_id` is set, the `alert_poll` job becomes a no-op (one early `return`). No infinite loop, no leaked scheduler entries.

### 2.5 The 5 events — call sites & context shapes

| Event | Caller | Context keys |
|---|---|---|
| `regime_change` | `eval_regime.py` (after persisting new state) | `from_state`, `to_state`, `date`, `tips_value`, `dxy_value`, `vix_value`, `persistent_days` |
| `signal_fired` | `eval_signal.py` (after writing `signals` row with `fired=1`) | `signal_id`, `type`, `side`, `units`, `price`, `regime`, `atr` |
| `order_rejected` | `live/executor.py` `place_pending_fill()` REJECTED branch | `live_order_id`, `type`, `side`, `units`, `instrument`, `error_message`, `oanda_order_id` |
| `reconciliation_mismatch` | `live/reconcile.py` end of cycle | `status`, `mismatch_count`, `mismatches` (list of dicts) |
| `kill_switch_changed` | `live/killswitch.py` after `set_setting("kill_switch_state", ...)` | `state` (`ON` \| `OFF`), `reason` (`USER` \| `SHADOW_CAP_HIT`), `closed_positions` |

Each call site uses the same try/except envelope (failures in alert sending **must not** affect the calling job's commit):

```python
try:
    await alerts.send("signal_fired", {...})
except Exception:  # belt-and-suspenders; dispatcher already swallows
    log.warning("alert_dispatch_unexpected_error", event_type="signal_fired")
```

### 2.6 Deduplication

For `regime_change` and `kill_switch_changed`, the dispatcher compares the candidate `(event_type, now)` against `(settings.last_alert_event_type, settings.last_alert_at)`: if both match the dedup target *and* `now - last_alert_at < 60 seconds`, the call is a no-op (no Telegram API call, no audit row). This prevents a re-run of `eval_regime` (e.g., during backfill replay) from spamming the chat. Other events are one-shot per trigger and don't need dedup.

### 2.7 Data flow

```
External sources                              Internal triggers
─────────────────                             ─────────────────
OANDA v20 (XAU/USD, account, positions)       eval_regime ─┐
yfinance (DXY, VIX)                           eval_signal ─┤
FRED (10Y TIPS)                               live/executor ─┼─► alerts.send(event_type, ctx)
FMP (events)                                  live/reconcile ─┤
                                              live/killswitch ─┘
                                                                   │
                                                                   ▼
                                                    ┌──────────────────────────┐
                                                    │  alerts/dispatcher.py    │
                                                    │  - ALERTS_ENABLED?       │
                                                    │  - chat_id configured?   │
                                                    │  - dedup (60s window)    │
                                                    └──────────┬───────────────┘
                                                               │
                                                               ▼
                                                    �──────────────────────────┐
                                                    │  TelegramBot             │
                                                    │  (httpx async)           │
                                                    │  send_message /          │
                                                    │  get_updates             │
                                                    └──────────┬───────────────┘
                                                               │
                                                               ▼
                                                    Telegram Bot API ──► User's phone

Side effect on every send:
  - settings.last_alert_at, last_alert_event_type, last_alert_status ←─ written
  - audit_log row (component=ALERTS, level per outcome) ←─ written
  - EventBus.publish("alerts", {...}) ←─ published
```

---

## 3. Logging polish

### 3.1 File rotation (`backend/src/mrg/utils/logging.py`)

Extend the existing `configure_logging()` (currently ~40 lines, already wires `LOG_JSON`, `LOG_LEVEL`, stdout). Three additions:

```python
# After the existing basicConfig / structlog.configure block:
from logging.handlers import RotatingFileHandler

if settings.log_file_path and not settings.log_json:
    # In dev (LOG_JSON=false), file is plain text — same format as stdout.
    file_handler = RotatingFileHandler(
        settings.log_file_path,
        maxBytes=settings.log_file_max_bytes,
        backupCount=settings.log_file_backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(logging.Formatter("%(message)s"))
    file_handler.setLevel(level)
    root.addHandler(file_handler)
```

**Decision: rotate only when `LOG_JSON=false`** (dev mode). In production `LOG_JSON=true`, stdout is the canonical log destination — Railway captures it; we don't need a local file. `ARCHITECTURE.md` §15 says "Logs go to stdout (Railway captures to its log dashboard) and to `/data/logs/mrg.log`" — but the file path was never wired. We're wiring it for dev only; prod stays stdout-only.

### 3.2 `Component` enum expansion (`backend/src/mrg/audit.py`)

Currently: `Literal["STRATEGY", "BROKER", "INGEST", "JOB", "API"]`. Add three:

```python
Component = Literal[
    "STRATEGY", "BROKER", "INGEST", "JOB", "API",
    "ALERTS",     # every alerts.send() / alert dispatch path
    "RECONCILE",  # reconcile job outcomes (mismatch / OK)
    "KILLSWITCH", # kill switch state changes
]
```

The reconciliation job already calls `audit.write(component="JOB", ...)` (per Phase 3 spec). Promote it to `"RECONCILE"` for clarity. Same for kill switch. Other components unchanged — backward-compatible.

### 3.3 Audit-log mirroring

Every `alerts.send()` call writes a matching `audit_log` row (per §2.2). Four rules:

| Dispatcher outcome | audit_log level | message |
|---|---|---|
| `OK` (message sent) | `INFO` | `"alert_sent:<event_type>"` |
| `NO_CHAT_ID` (chat not configured yet) | `WARNING` | `"alert_skipped:no_chat_id"` |
| `CHAT_NOT_FOUND` / `AUTH_ERROR` / other 4xx | `ERROR` | `"alert_failed:<reason>"` |
| 5xx after tenacity retries | `ERROR` | `"alert_failed:server_error"` |

Context: `{chat_id, event_type, message_id | null, error_message | null}`. The `audit_log` table is the durable record even when Telegram is unreachable — `GET /api/audit?component=ALERTS&level=ERROR` (new endpoint, see §4.1) lets the user investigate without scrolling stdout.

**Net effect on storage:** ~5 audit_log rows per day in normal operation (one per critical event, sometimes zero — e.g., no signals on a quiet day). The existing `idx_audit_ts` index handles the writes; no schema change needed.

### 3.4 Out of scope for "logging polish"

- Audit-log retention enforcement (1-year default per OPERATIONS §12 Q5) — `audit_log` table grows ~150 rows/month; at this rate 1 year = ~1.8k rows, negligible. Manual `DELETE FROM audit_log WHERE timestamp < ?` is the v1 path.
- Per-component log routing (different files for STRATEGY vs ALERTS) — not needed; structlog already prefixes with component.
- Sampling / rate-limiting INFO logs — not needed; current volume is low.

---

## 4. API endpoints & UI

### 4.1 New REST endpoints

| Method | Path | Purpose | Auth | Body / Returns |
|---|---|---|---|---|
| `GET` | `/api/alerts/status` | Current Telegram config state | Cookie or Basic | `{enabled: bool, bot_token_configured: bool, chat_id: str \| "", chat_id_discovered_at: ISO8601 \| null, last_alert_at: ISO8601 \| null, last_alert_event_type: str \| null, last_alert_status: "OK" \| "FAIL" \| null}` |
| `POST` | `/api/alerts/test` | Send a test message to the configured chat | Cookie or Basic | Body: `{}`. Returns `{status: "OK" \| "CHAT_NOT_FOUND" \| "AUTH_ERROR" \| "NO_CHAT_ID", message_id?: int, error?: str}` |
| `POST` | `/api/alerts/discover` | Poll `getUpdates` once, find latest chat_id, persist, send confirmation | Cookie or Basic | Body: `{}`. Returns `{chat_id: str, sent_test: bool, error?: str}` |
| `GET` | `/api/audit` | Recent audit_log rows with filters | Cookie or Basic | Query: `?component=ALERTS&level=ERROR&limit=50&since=ISO8601`. Returns `{rows: [{ts, component, level, message, context}]}`. Default limit 50, max 500. |

### 4.2 Extended existing endpoints

| Endpoint | Change |
|---|---|
| `GET /api/health` | Add `telegram_configured`, `telegram_chat_id_configured`, `alerts_enabled`, `last_alert_at`, `last_alert_status` |
| `GET /api/overview` | Add `alerts_health: {enabled, configured, last_alert_at, last_alert_event_type, last_alert_status}` card |
| `GET /api/settings` | Add `telegram_chat_id` (read-only — must use `/api/alerts/discover` to change) and `alerts_enabled` |

The `telegram_chat_id` field is **read-only on `/api/settings`** because chat discovery is its own flow. Putting it in the settings response just lets the dashboard render the current state without a second round-trip.

### 4.3 SSE events — extended

Add one new event type to `EventBus` (`backend/src/mrg/events/bus.py`):

**`alerts`** — published by dispatcher after every `alerts.send()` outcome
```json
{
  "event_type": "regime_change",
  "status": "OK",
  "message_id": 12345,
  "ts": "2026-08-09T01:15:00+04:00",
  "context": {"from_state": "BEAR", "to_state": "BULL"}
}
```

The dashboard doesn't currently surface alerts as a live feed (Phase 4 doesn't add an "Alerts" page — too much UI for too little value). The event type exists so the SSE bus contract is consistent (every action publishes) and so a future "Alerts log" page is just a thin UI on top.

### 4.4 UI — `TelegramCard` (`frontend/src/components/settings/TelegramCard.tsx`)

Three sections stacked:

```
┌─ Telegram alerts ──────────────────────────────────────┐
│  Status: ✅ Configured                                │
│    Chat: 123456789 (discovered 2 days ago)             │
│  ─────────────────────────────────────────────────────  │
│  [ Discover chat ID ]   [ Send test alert ]             │
│  ─────────────────────────────────────────────────────  │
│  Last alert: regime_change · 2026-08-09 01:15 · OK     │
└────────────────────────────────────────────────────────┘
```

States (badge colors match the design system in `UI_DESIGN.md`):

- **Configured, last OK** → green ✅ "Configured"
- **Configured, last FAIL** → amber ⚠️ "Configured — last send failed"
- **No chat_id** → gray ⚪ "Not configured"
- **`ALERTS_ENABLED=false`** → blue 🔕 "Disabled"

The "Discover chat ID" button opens a small dialog:

```
┌─ Discover chat ID ──────────────────────────────────────┐
│  1. Open Telegram on your phone                         │
│  2. Send any message to @YourMRGBot                     │
│  3. Click [ Discover ]                                  │
│  ──────────────────────────────────────────────────────  │
│  [ Cancel ]                       [ Discover ]          │
└────────────────────────────────────────────────────────┘
```

Both buttons disable while in-flight (prevent double-clicks). Errors show inline under the button.

### 4.5 No new pages

- No new routes. Phase 4 adds a card to `/settings` and surfaces a status chip on `/overview`. No `/alerts` page in v1.
- No new SSE client wrappers beyond the existing `EventType` extension (`alerts`).

---

## 5. Runbook updates (`docs/OPERATIONS.md`)

### 5.1 Version bump

`v0.3 → v0.4`. Header link bumps: `STRATEGY.md` (v1.4), `PRD.md` (v0.5), `ARCHITECTURE.md` (v0.4 — unchanged) — same as current. New cross-reference to this Phase 4 design spec (`docs/superpowers/specs/2026-08-09-phase-4-polish-design.md`).

### 5.2 §4.2 — External monitoring (rewrite)

Replace the current "Phase 4" placeholder block with the 5 alert events enumerated:

> **External monitoring (Phase 4 built; backups + remote /kill deferred):**
> - **Railway dashboard** — service metrics (CPU, memory, restart count)
> - **Telegram alerts** — for these 5 critical events:
>   1. Regime change (BULL/BEAR/MIXED transition)
>   2. Signal fired (ENTRY/TRIM/STOP/TIME_EXIT)
>   3. Order REJECTED on OANDA
>   4. Reconciliation mismatch (status != OK)
>   5. Kill switch state change
> - Daily report: deferred (see §4.4 deferred items)
>
> **Deferred items:** daily Telegram report, external DB backup, remote `/kill` via Telegram. Manual dashboard kill switch + manual `railway cp` snapshot remain the operational paths.

### 5.3 §5.6 — Telegram bot not sending alerts (rewrite)

Replace the existing "Send a test message via `python -m mrg.alerts.telegram --test`" with the dashboard flow:

> ### 5.6 Telegram alerts not arriving
>
> **Symptom:** expected alert didn't arrive
> **Cause:** bot token wrong, chat_id wrong, `ALERTS_ENABLED=false`, or chat hasn't been discovered yet
> **Fix:**
> 1. Open `/settings` → "Telegram alerts" card → verify status is ✅ Configured
> 2. If "Not configured", click "Discover chat ID" → send any message to the bot → click Discover
> 3. Click "Send test alert" → verify receipt on phone
> 4. If still failing, check `/api/health` for `last_alert_status` (FAIL means the dispatcher tried and got an error)
> 5. Check `/api/audit?component=ALERTS&level=ERROR` for the underlying error
> 6. Verify `TELEGRAM_BOT_TOKEN` in Railway env vars; regenerate via `@BotFather` if needed
> 7. For headless setup, run `python -m mrg.cli.telegram_discover` (writes to `.env`)

### 5.4 §7.1 — Daily backup (rewrite)

Mark the external backup as deferred; keep the manual path:

> ### 7.1 Daily backup (deferred)
>
> External automated backup to S3/B2 is **deferred** (see `INDEX.md` Phase 4 out-of-scope). For disaster recovery, use the manual snapshot path in §7.2. Restore procedure unchanged (§7.3).

### 5.5 §10.2 — "Break glass" procedure (rewrite)

Drop the `/kill` mention; keep OANDA web + manual dashboard:

> ### 10.2 The "break glass" procedure
>
> If something is going very wrong and you can't access the dashboard:
> 1. **Dashboard kill switch** — log in → `/live` → "Pull kill switch" → type `KILL` to confirm
> 2. **OANDA web** — log into fxTrade, manually close all positions
> 3. **OANDA support** — call if you can't access your account
>
> Always have OANDA web login credentials accessible (phone, password manager) independent of this system.

### 5.6 §11.6 — New section: unattended 7-day gate verification (new)

Insert after §11.5 (Annually):

> ### 11.6 Unattended 7-day gate verification (Phase 4 exit checklist)
>
> Phase 4 is "complete" when the system runs unattended for 7 consecutive days with no manual intervention beyond the daily 30-second `/overview` check. Before declaring done, walk this list:
>
> **Day 0 (deploy):**
> - [ ] `TELEGRAM_BOT_TOKEN` set in Railway env vars
> - [ ] `/settings` → Telegram card → "Discover chat ID" → "Send test alert" → phone receives message
> - [ ] Force a regime change (re-run `eval_regime` from `/api/settings/run-now`) → phone receives `regime_change` alert
> - [ ] `/api/health` shows `last_alert_status: OK`
> - [ ] `/api/audit?component=ALERTS` shows the test rows
>
> **Day 1–7 (passive observation):**
> - [ ] `/api/health` shows `last_alert_status: OK` every day
> - [ ] `/overview` shows "Last 4H close" updated within 5 min of candle close
> - [ ] `last_candle_age_seconds` < 300 during market hours
> - [ ] No unhandled exceptions in Railway logs (`docker-compose logs backend | grep -i error` or Railway UI)
> - [ ] `/api/live/reconcile` returns `OK` (or `WARN`/`CRITICAL` with explanation) every 5 min during live mode
> - [ ] No CRITICAL rows in `/api/audit?level=CRITICAL` other than expected ones
>
> **Day 7 (sign-off):**
> - [ ] Manual kill switch from `/live` still works (no regression from Phase 3; if running `MODE=paper`, verify via the paper equivalent path per `PAPER_TRADING.md` §4)
> - [ ] `/api/overview` "Alerts health" card shows green for the full week
> - [ ] `audit_log` row count grew linearly (~5/day expected)
> - [ ] No backup-related incidents (backup is deferred, so this is "no manual snapshots were needed")
> - [ ] Manual `sqlite3 /data/mrg.db ".backup '/tmp/snapshot.db'"` works on Railway shell

### 5.7 §12 — Open questions: drop resolved items

- **Drop:** Telegram chat ID discovery (resolved — see §5.3 dashboard flow)
- **Keep:** Multi-region, hot standby, status page, mobile app, audit-log retention policy (deferred to v2)

---

## 6. Testing strategy

### 6.1 Unit tests (`backend/tests/unit/alerts/`)

| Test | What it verifies |
|---|---|
| `test_send_message_success` | `TelegramBot.send_message` returns `MessageSentResult` on 200; audit row written |
| `test_send_message_401_raises_auth_error` | Mocked 401 → `TelegramAuthError`, no retry |
| `test_send_message_429_retries_then_succeeds` | Mocked 429 → 429 → 200, tenacity config fires |
| `test_send_message_5xx_retries_then_raises` | Mocked 500 × 3 → `TelegramServerError`; dispatcher catches and writes ERROR audit row `alert_failed:server_error`; caller (`eval_signal` etc.) is unaffected |
| `test_get_updates_returns_latest_chat_id` | Mocked update payload; `discover_chat_id()` picks the highest-offset message |
| `test_dispatcher_no_chat_id_skips` | `settings.telegram_chat_id == ""` → returns `NO_CHAT_ID`, audit row at WARNING |
| `test_dispatcher_alerts_disabled_no_op` | `ALERTS_ENABLED=false` → returns `DISABLED`, no audit row |
| `test_dispatcher_chat_not_found_writes_audit` | Mocked `TelegramChatNotFoundError` → audit row at ERROR, `last_alert_status=FAIL` |
| `test_dispatcher_dedupes_repeat_regime_change_60s` | Two calls within 60s → second is no-op |
| `test_dispatcher_writes_audit_on_success` | OK path → INFO row `alert_sent:<event>`, context includes `message_id` |

### 6.2 Integration tests (`backend/tests/integration/`)

| Test | What it verifies |
|---|---|
| `test_eval_regime_triggers_alert_on_transition` | Force state BEAR → BULL via DB seed; run `eval_regime`; assert `alerts.send` called once with `from_state=BEAR, to_state=BULL` |
| `test_eval_signal_triggers_alert_on_fired` | Seed a candle that fires ENTRY; assert `alerts.send("signal_fired", ...)` called once with correct context |
| `test_eval_regime_no_alert_on_same_state` | Seed yesterday's state == today's; assert `alerts.send` NOT called |
| `test_live_executor_rejected_triggers_alert` | Mock OANDA 4xx; assert `alerts.send("order_rejected", ...)` called with `error_message` |
| `test_reconcile_mismatch_triggers_alert` | Seed local-only position + OANDA-only phantom; assert `alerts.send("reconciliation_mismatch", ...)` called |
| `test_reconcile_ok_does_not_alert` | Identical state; assert `alerts.send` NOT called |
| `test_kill_switch_on_triggers_alert` | Pull kill switch; assert `alerts.send("kill_switch_changed", {state: ON})` called once |
| `test_kill_switch_off_triggers_alert` | Reset kill switch; assert `alerts.send("kill_switch_changed", {state: OFF})` called once |
| `test_alert_failure_does_not_crash_caller` | Mock dispatcher raises (defensive test); assert eval_regime still commits its state row |
| `test_api_alerts_test_endpoint` | `POST /api/alerts/test` → `send_message` called with chat_id from settings |
| `test_api_alerts_discover_endpoint` | `POST /api/alerts/discover` → `get_updates` called; chat_id persisted; test message sent |

### 6.3 Logging / rotation tests

| Test | What it verifies |
|---|---|
| `test_audit_component_literal_accepts_new_values` | Type-level check that `Component` Literal includes `ALERTS`, `RECONCILE`, `KILLSWITCH` |
| `test_logging_rotation_creates_file_when_path_set` | `configure_logging(LOG_FILE_PATH=/tmp/mrg.log)`; emit 100 lines; assert file exists |
| `test_logging_no_file_when_path_empty` | `configure_logging(LOG_FILE_PATH="")`; assert no file handler attached |
| `test_alert_dispatcher_writes_audit_at_correct_level` | Per §3.3 table — OK→INFO, FAIL→ERROR, AUTH_ERROR→CRITICAL |

### 6.4 Frontend tests (`frontend/src/components/settings/`)

| Test | What it verifies |
|---|---|
| `TelegramCard.test.tsx` — renders configured state | Mock `/api/alerts/status` → green badge, "Send test" enabled |
| `TelegramCard.test.tsx` — renders unconfigured state | Mock → gray badge, "Discover" enabled |
| `TelegramCard.test.tsx` — click Discover opens dialog | Click handler → dialog visible |
| `TelegramCard.test.tsx` — last FAIL shows amber | Mock `last_alert_status: FAIL` → amber badge |

### 6.5 Manual verification (gate)

The §5.6 Day-0/Day-7 checklist is the manual gate. Unit/integration tests prove each piece works in isolation; the 7-day unattended run proves the system works in production.

### 6.6 Coverage targets

- `mrg/alerts/`: 90%+ (small module, all paths must be tested)
- `mrg/api/alerts.py`: 80%+
- `mrg/utils/logging.py` rotation path: 70% (the "happy path" branch is what's exercised; the rotation-after-50MB trigger is exercised via manual gate)

---

## 7. Risks & open questions

### 7.1 Risks

| # | Risk | Likelihood | Mitigation |
|---|---|---|---|
| R1 | **Telegram rate limit hit during a busy day** (e.g., many signals fire in one candle; alert sends all hit the same chat within seconds) | Low | Telegram's `sendMessage` limit is 30 msg/sec per chat — well above expected ~5/day. If breached, `TelegramRateLimitError` → tenacity 3× retry with backoff → audit row at ERROR. No data loss. |
| R2 | **Chat ID stale / user blocked the bot** | Medium (over time) | `discover_chat_id` flow can be re-run any time. `TelegramChatNotFoundError` surfaces on `/api/health` (`last_alert_status: FAIL`). The user notices and re-discovers. |
| R3 | **Chat ID discovery picks wrong chat** (multiple users have messaged the bot) | Low | `getUpdates` returns ALL recent updates; the discovery picks the most recent `update.message.chat.id`. If the bot is single-purpose (per the setup doc), this is unambiguous. If you ever add a second user, this becomes a real issue — but that's v2. |
| R4 | **`eval_regime` re-run during backfill replay floods alerts** | Medium | Per §2.6 dedup: `regime_change` events within 60s of the last `regime_change` alert are skipped. Backfill replay should also set `settings.telegram_chat_id=""` temporarily, but the dedup catches it anyway. |
| R5 | **Audit log grows unbounded** | Low | §3.4 noted: ~150 rows/month at normal volume; 1 year ≈ 1.8k rows. Manual prune documented. If it becomes a problem, add a scheduled `DELETE WHERE timestamp < now - 365 days` job in v1.1. |
| R6 | **Dispatcher hangs the calling job** if Telegram is slow | Low | httpx has its own 10s timeout per request; tenacity caps total attempts at ~14s. The calling job wraps in `try/except` (per §2.5). Worst case: 14s added to `eval_signal` once per signal — acceptable. |
| R7 | **Log rotation fills `/data/logs/` beyond Railway volume** | Very low | 50MB × 5 = 250MB cap. Railway volumes are 1GB+. Headroom is 4×. |
| R8 | **Settings table grows with chat_id / last_alert keys** | Negligible | 5 new keys; one row each. No index pressure. |
| R9 | **Discovery flow breaks if user runs it before bot is `@BotFather`-registered** | Low | `getUpdates` returns empty list → `/api/alerts/discover` returns `{chat_id: null, sent_test: false, error: "no_updates"}`. UI shows friendly error. |
| R10 | **Phase 4 alerts compete with daily Telegram report (deferred)** | N/A | Daily report is out of scope (per §0). No collision. |

### 7.2 Open questions deferred to v2 (unchanged from OPERATIONS §12)

- Multi-region deployment
- Hot standby
- Status page (public)
- Mobile app
- Audit-log retention enforcement (1-year default; manual prune for v1)

### 7.3 Open questions newly raised by Phase 4 design

| # | Question | Resolution path |
|---|---|---|
| Q1 | Should the `/api/audit` endpoint be paginated? | Yes — `?limit=50&offset=0`. Default 50, max 500. (Trivial; not a blocker.) |
| Q2 | Should `alerts_enabled` be a settings-key toggle or env-var only? | Env-var only (rebuild-required). Setting key for chat_id; env-var for the master switch. Avoids the trap of "alerts off via UI then forgetting they're off." |
| Q3 | Should the `/overview` page show a count of recent alerts? | No — too noisy. Just the "Last alert" line. If users want more, the `/api/audit?component=ALERTS` endpoint is one fetch away. |

---

## 8. Summary & handoff

### Phase 4 in scope (one-line summary)

Outbound-only Telegram alerts for 5 critical events + log rotation + audit-log Component enum expansion + audit-log mirroring + OPERATIONS.md v0.4 update with a 7-day unattended gate checklist. ~150 lines of new code in `mrg/alerts/`, ~50 lines of expanded code in `mrg/audit.py` / `mrg/utils/logging.py` / `mrg/config.py`, ~80 lines of new tests, ~120 lines of UI in `TelegramCard.tsx`.

### Out of scope recap

- Daily SQLite backup to off-platform storage (deferred; manual snapshot remains)
- Remote `/kill` via Telegram (deferred; dashboard kill switch remains)
- Daily Telegram report (deferred)
- Audit-log retention enforcement (manual prune only)
- Status page, multi-region, mobile app (per OPERATIONS §12)

### Implementation waves (for the plan)

The plan should split into 4 sequential waves, each with its own test gate:

1. **Wave A — Alert plumbing.** `mrg/alerts/` package, `TelegramBot`, dispatcher, env vars, `/api/alerts/*`, `TelegramCard`. Testable in isolation (no event sources wired yet).
2. **Wave B — Wire the 5 events.** Update `eval_regime`, `eval_signal`, `live/executor`, `live/reconcile`, `live/killswitch` to call `alerts.send(...)`. Each call site gets a unit/integration test.
3. **Wave C — Logging polish.** RotatingFileHandler in `mrg/utils/logging.py`, Component Literal expansion, audit-log mirroring test.
4. **Wave D — Runbook + verification.** Update OPERATIONS.md to v0.4, walk the §11.6 checklist, declare gate.

### Gate to declare Phase 4 done

7 consecutive days of unattended operation with all §11.6 Day-1–7 checks passing.

### Handoff

This spec is now ready to be reviewed by the user. After your approval of the written file, the next step is the `writing-plans` skill (per the brainstorming flow) — it will turn this design into a phased implementation plan with concrete code-level tasks.

---

**End of Phase 4 Polish Design Spec v0.1.**
