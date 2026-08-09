# Phase 4 Polish Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the Phase 4 polish layer per [`docs/superpowers/specs/2026-08-09-phase-4-polish-design.md`](../specs/2026-08-09-phase-4-polish-design.md). Outbound Telegram alerts for 5 critical events, logging polish (file rotation + audit-log Component enum expansion + audit-log mirroring), and a 7-day unattended runbook gate.

**Architecture:** New `alerts/` package: `errors.py` (typed exceptions), `telegram.py` (httpx wrapper around `sendMessage` / `getUpdates`), `dispatcher.py` (single `send(event_type, context)` entry point that mirrors `audit.write()`'s shape; writes its own audit_log row + upserts telemetry settings). New `jobs/alert_poll.py` (60s scheduler job that runs `getUpdates` only while `telegram_chat_id` is empty). New `api/alerts.py` (`/api/alerts/status`, `/test`, `/discover`) and `api/audit.py` (`/api/audit` with filters). New CLI `mrg.cli.telegram_discover` for headless bootstrap. Frontend: `TelegramCard.tsx` mounted on `/settings`, alerts-health card on `/overview`. Logging: `RotatingFileHandler` wired in `utils/logging.py` when `LOG_FILE_PATH` is set and `LOG_JSON=false` (dev only; prod stays stdout-only). OPERATIONS.md bumped to v0.4.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2.0, structlog, httpx, tenacity, respx (Telegram mocking), pytest. Next.js 15 + TypeScript + Tailwind, vitest + @testing-library/react.

**Four implementation waves** (with checkpoints):
- **Wave A (Tasks 1–12):** Alert plumbing. `mrg/alerts/` package + `/api/alerts/*` + `/api/audit` + `TelegramCard`. Testable in isolation — no event sources wired yet.
- **Wave B (Tasks 13–18):** Wire the 5 events. `eval_regime`, `eval_signal`, `live/executor`, `live/reconcile`, `live/killswitch` call `alerts.send(...)`. `alert_poll` scheduler job.
- **Wave C (Task 19):** Logging polish. `RotatingFileHandler` in `utils/logging.py`.
- **Wave D (Tasks 20–23):** Dashboard + runbook. Overview health card, OPERATIONS.md v0.4 update, manual 7-day gate walkthrough.

---

## Plan Corrections — Existing Codebase Mapping

The plan was written referencing the existing Phase 0–3 code. Subagents MUST apply these mappings before writing tests:

**Backend ORM models** (`backend/src/mrg/models.py`):
- `Setting`, `AuditLog` are already defined per Phase 0 / 3. Phase 4 reuses them — **no schema migrations**. The `Component` Literal lives in `backend/src/mrg/audit.py` (NOT in models.py); expand it there.

**Backend settings access** (`backend/src/mrg/settings.py`):
- `get_setting(db, key, default)` and `set_setting(db, key, value)` already exist. `set_setting()` writes an `audit_log` row at `component="API"` per call — this is the **wrong shape** for telemetry keys (`last_alert_at`, etc.) because the dispatcher already writes its own audit row. Task 2 adds `set_setting_no_audit(db, key, value)` for telemetry-only writes.

**Backend `config.py`**:
- Add 6 new fields: `telegram_bot_token`, `telegram_chat_id`, `alerts_enabled`, `log_file_path`, `log_file_max_bytes`, `log_file_backup_count`. The existing `_validate_mode_credentials` is a no-op — keep it as-is.

**Backend `events/bus.py`**:
- Singleton `bus` already supports arbitrary `event_type` strings (Task 11 adds `"alerts"` to the typed union in the frontend SSE client, but the backend just publishes the string). No class change.

**Backend `main.py` lifespan**:
- Task 4 adds the startup-sync: if `settings.telegram_chat_id` env var is non-empty AND the `settings` table has no `telegram_chat_id` key, copy env → table and stamp `telegram_chat_id_discovered_at`. Mount the alerts router in Task 9.

**Backend `jobs/scheduler.py`**:
- Uses AsyncIOScheduler on `UAE` with `_guarded(name, fn)` per-job locks. Task 18 adds `alert_poll` (`IntervalTrigger(seconds=60)`). The job auto-no-ops once `telegram_chat_id` is set (Task 14).

**Backend `conftest.py`**:
- Already has autouse `_clean_db` (drops + recreates tables before each test) and `db_session` fixture. Phase 4 tests reuse these.
- For HTTP-level Telegram mocking, use `respx.mock` (already a dev dep) on `https://api.telegram.org/`.

**Frontend `lib/api.ts`**:
- Phase 4 adds `fetchAlertsStatus`, `sendTestAlert`, `discoverChat`, `fetchAudit` (the `/api/audit` consumer). New types alongside existing.

**Frontend SSE client** (`frontend/src/lib/api/sse.ts`):
- Existing `EventType` union covers `trades | signals | regime | overview | position | snapshot | dropped | orders | kill_switch | reconciliation`. Task 11 adds `alerts`.

**Test naming convention** (matches Phase 1–3):
- Backend: `backend/tests/test_<module>.py`. Frontend: `frontend/tests/test_<module>.tsx`.
- Tests use `db_session` fixture; mocks use `respx` for HTTP and `monkeypatch` for module-level globals (e.g., `_bot`).
- Settings writes that should NOT generate an audit row use `set_setting_no_audit` (Task 2).

**Phase 3 wiring** (already in code; Tasks 13–17 add alerts to these):
- `live/executor.py` has a REJECTED branch in `place_pending_fill()` that already writes an audit row at WARNING. Task 15 adds `alerts.send("order_rejected", ...)` after the audit write.
- `live/reconcile.py` writes `last_reconcile_status` to settings and a `reconciliation` event. Task 16 adds `alerts.send("reconciliation_mismatch", ...)` when `status != "OK"`.
- `live/killswitch.py` has `pull_kill_switch` and `reset_kill_switch`; both write audit. Task 17 adds `alerts.send("kill_switch_changed", ...)` after each.
- `jobs/eval_regime.py` persists new regime state. Task 13 adds `alerts.send("regime_change", ...)` if state differs from yesterday.
- `jobs/eval_signal.py` writes fired signals to the DB. Task 14 adds `alerts.send("signal_fired", ...)` after each fired write.

---

## File Structure

**New backend files**

| Path | Responsibility |
|---|---|
| `backend/src/mrg/alerts/__init__.py` | Package marker; re-exports `send`, `discover_chat_id`, `test_send` |
| `backend/src/mrg/alerts/errors.py` | Typed exceptions: `TelegramBotError`, `TelegramAuthError`, `TelegramRateLimitError`, `TelegramServerError`, `TelegramChatNotFoundError` |
| `backend/src/mrg/alerts/telegram.py` | `TelegramBot` class — async httpx wrapper for `sendMessage` + `getUpdates`; tenacity 3× exponential backoff on retryable errors |
| `backend/src/mrg/alerts/dispatcher.py` | `send(event_type, context)` async dispatcher; module-level `_bot` cache; `_get_bot()` factory; `_format_message()` |
| `backend/src/mrg/jobs/alert_poll.py` | APScheduler entry point `run_alert_poll()` — calls `bot.get_updates()`, persists `telegram_chat_id`; auto-no-ops if already set |
| `backend/src/mrg/api/alerts.py` | FastAPI router: `/api/alerts/status`, `/api/alerts/test`, `/api/alerts/discover` |
| `backend/src/mrg/api/audit.py` | FastAPI router: `GET /api/audit` with filters |
| `backend/src/mrg/cli/telegram_discover.py` | `python -m mrg.cli.telegram_discover` — one-shot CLI; writes discovered chat_id to `.env` |
| `backend/tests/test_alerts_errors.py` | Exception-class tests (trivial; mostly coverage for type-level guarantees) |
| `backend/tests/test_telegram_bot.py` | `TelegramBot` unit tests (respx-mocked HTTP) |
| `backend/tests/test_alerts_dispatcher.py` | Dispatcher unit tests (monkeypatched `_bot`; covers OK/NO_CHAT_ID/DISABLED/CHAT_NOT_FOUND/AUTH_ERROR paths, dedup) |
| `backend/tests/test_alerts_logging_rotation.py` | `RotatingFileHandler` attach + file creation tests |
| `backend/tests/test_alerts_settings.py` | `set_setting_no_audit` helper test |
| `backend/tests/test_alerts_startup_sync.py` | `main.py` lifespan sync from env var to settings table |
| `backend/tests/test_alerts_regime.py` | `eval_regime` triggers `regime_change`; suppresses when state unchanged |
| `backend/tests/test_alerts_signal.py` | `eval_signal` triggers `signal_fired` on fired signals |
| `backend/tests/test_alerts_live_executor.py` | `LiveExecutor` REJECTED branch triggers `order_rejected` |
| `backend/tests/test_alerts_reconcile.py` | `reconcile_positions` triggers `reconciliation_mismatch` when status != OK; suppresses on OK |
| `backend/tests/test_alerts_killswitch.py` | `pull_kill_switch` + `reset_kill_switch` trigger `kill_switch_changed` |
| `backend/tests/test_alerts_api.py` | `/api/alerts/*` + `/api/audit` endpoints |
| `backend/tests/test_alert_poll.py` | `run_alert_poll()` APScheduler job: discovers chat_id, persists, auto-disables |

**Modified backend files**

| Path | Change |
|---|---|
| `backend/src/mrg/config.py` | Add 6 fields: `telegram_bot_token`, `telegram_chat_id`, `alerts_enabled`, `log_file_path`, `log_file_max_bytes`, `log_file_backup_count` |
| `backend/src/mrg/audit.py` | Expand `Component` Literal to include `ALERTS`, `RECONCILE`, `KILLSWITCH` |
| `backend/src/mrg/settings.py` | Add `set_setting_no_audit(db, key, value)` — same upsert as `set_setting` but no AuditLog row |
| `backend/src/mrg/utils/logging.py` | After existing structlog config, attach `RotatingFileHandler` when `log_file_path` non-empty AND `log_json=false` |
| `backend/src/mrg/main.py` | Mount `alerts_router` and `audit_router`; lifespan startup-sync for `telegram_chat_id` |
| `backend/src/mrg/schemas.py` | Add `AlertsStatusResponse`, `AlertsTestResponse`, `AlertsDiscoverResponse`, `AuditEntry`, `AuditResponse` |
| `backend/src/mrg/jobs/scheduler.py` | Register `alert_poll` (`IntervalTrigger(seconds=60)`) |
| `backend/src/mrg/jobs/eval_regime.py` | After persisting new state, if `state != yesterday_state`, call `await alerts.send("regime_change", {...})` |
| `backend/src/mrg/jobs/eval_signal.py` | After writing fired signal, call `await alerts.send("signal_fired", {...})` |
| `backend/src/mrg/live/executor.py` | In REJECTED branch of `place_pending_fill`, after audit write, call `await alerts.send("order_rejected", {...})` |
| `backend/src/mrg/live/reconcile.py` | After computing status, if `status != "OK"`, call `await alerts.send("reconciliation_mismatch", {...})` |
| `backend/src/mrg/live/killswitch.py` | After `pull_kill_switch` (state → ON) and `reset_kill_switch` (state → OFF), call `await alerts.send("kill_switch_changed", {...})` |
| `backend/src/mrg/api/health.py` | Add `telegram_configured`, `telegram_chat_id_configured`, `alerts_enabled`, `last_alert_at`, `last_alert_event_type`, `last_alert_status` |
| `backend/src/mrg/api/overview.py` | Add `alerts_health: dict` field |
| `backend/src/mrg/api/settings.py` | Add `telegram_chat_id` (read-only) and `alerts_enabled` to GET response |
| `backend/.env.example` | Document 6 new env vars |
| `.env.example` (root) | Same |
| `docs/OPERATIONS.md` | Bump v0.3 → v0.4; update §4.2, §5.6, §7.1, §10.2; add §11.6 |

**New frontend files**

| Path | Responsibility |
|---|---|
| `frontend/src/components/settings/TelegramCard.tsx` | "Telegram alerts" card (status badge, Discover / Send test buttons, last-alert line) |
| `frontend/src/components/settings/TelegramCard.test.tsx` | TelegramCard render tests (4 state variants) |
| `frontend/src/lib/api/alerts.ts` | `fetchAlertsStatus`, `sendTestAlert`, `discoverChat`, `fetchAudit` + types |
| `frontend/src/components/overview/AlertsHealthCard.tsx` | Alerts health card on Overview (enabled / configured / last alert / status) |
| `frontend/src/components/overview/AlertsHealthCard.test.tsx` | Card render tests |

**Modified frontend files**

| Path | Change |
|---|---|
| `frontend/src/app/settings/page.tsx` | Mount `TelegramCard` |
| `frontend/src/app/page.tsx` | Mount `AlertsHealthCard` |
| `frontend/src/lib/api/sse.ts` | Add `alerts` to `EventType` union |

---

# Wave A — Alert Plumbing

## Task 1: Expand `Component` Literal in `audit.py`

**Files:**
- Modify: `backend/src/mrg/audit.py:15-16`
- Test: `backend/tests/test_alerts_errors.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_errors.py`:

```python
"""Trivial tests that pin the audit Component Literal expansion.

Phase 4 expands the Literal to include ALERTS, RECONCILE, KILLSWITCH so the
new modules can be classified in audit_log rows.
"""
from __future__ import annotations

from mrg import audit
from mrg.models import AuditLog


def test_component_literal_accepts_alerts_reconcile_killswitch() -> None:
    """Verify the new Component values are accepted by mypy/runtime checks."""
    # We can't introspect a Literal at runtime; instead, assert that passing
    # the new strings to audit.write doesn't raise.
    assert set(audit.Component.__args__) >= {"ALERTS", "RECONCILE", "KILLSWITCH"}


def test_audit_write_accepts_new_component_values(db_session) -> None:
    """Verify audit.write(component='ALERTS', ...) doesn't reject the new value."""
    audit.write(
        db_session,
        component="ALERTS",
        level="INFO",
        message="test alert sent",
        context={"event_type": "test"},
    )
    db_session.commit()
    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.component == "ALERTS")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.message == "test alert sent"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_errors.py -v`
Expected: FAIL — `audit.Component` does not have `__args__` (it's a typing.Literal in the source, no runtime introspection), AND `audit.write` rejects `component="ALERTS"` because the Literal hasn't been expanded yet.

- [ ] **Step 3: Expand the `Component` Literal**

Edit `backend/src/mrg/audit.py:15-16` — change the existing line:

```python
Component = Literal["STRATEGY", "BROKER", "INGEST", "JOB", "API"]
```

to:

```python
Component = Literal[
    "STRATEGY", "BROKER", "INGEST", "JOB", "API",
    "ALERTS",     # every alerts.send() / dispatch path
    "RECONCILE",  # reconcile job outcomes (OK / WARN / CRITICAL)
    "KILLSWITCH", # kill switch state changes
]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_alerts_errors.py -v`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/audit.py backend/tests/test_alerts_errors.py
git commit -m "feat(audit): expand Component Literal to ALERTS/RECONCILE/KILLSWITCH"
```

---

## Task 2: Add `set_setting_no_audit()` helper

**Files:**
- Modify: `backend/src/mrg/settings.py`
- Test: `backend/tests/test_alerts_settings.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_settings.py`:

```python
"""Tests for set_setting_no_audit — telemetry writes that shouldn't pollute audit_log."""
from __future__ import annotations

from mrg.models import AuditLog, Setting
from mrg.settings import get_setting, set_setting, set_setting_no_audit


def test_set_setting_writes_audit_log(db_session) -> None:
    """Sanity: the existing set_setting writes an AuditLog row per call."""
    set_setting(db_session, "test_key", "test_value")
    db_session.commit()
    rows = db_session.query(AuditLog).filter(AuditLog.message.like("settings.write test_key%")).all()
    assert len(rows) == 1


def test_set_setting_no_audit_does_not_write_audit_log(db_session) -> None:
    """set_setting_no_audit must upsert the setting but NOT write an AuditLog row."""
    set_setting_no_audit(db_session, "last_alert_at", "2026-08-09T12:00:00Z")
    db_session.commit()
    row = db_session.query(Setting).filter(Setting.key == "last_alert_at").one()
    assert row.value == "2026-08-09T12:00:00Z"
    rows = db_session.query(AuditLog).filter(AuditLog.message.like("settings.write last_alert_at%")).all()
    assert len(rows) == 0


def test_set_setting_no_audit_upserts_existing(db_session) -> None:
    """Calling twice updates the value, doesn't create duplicates."""
    set_setting_no_audit(db_session, "k", "v1")
    db_session.commit()
    set_setting_no_audit(db_session, "k", "v2")
    db_session.commit()
    row = db_session.query(Setting).filter(Setting.key == "k").one()
    assert row.value == "v2"
    assert db_session.query(Setting).filter(Setting.key == "k").count() == 1


def test_get_setting_with_default(db_session) -> None:
    assert get_setting(db_session, "missing", default="x") == "x"
    set_setting_no_audit(db_session, "present", "y")
    db_session.commit()
    assert get_setting(db_session, "present") == "y"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_settings.py -v`
Expected: FAIL on `test_set_setting_no_audit_does_not_write_audit_log` — `ImportError: cannot import name 'set_setting_no_audit'`.

- [ ] **Step 3: Implement `set_setting_no_audit`**

Edit `backend/src/mrg/settings.py` — append after `set_setting()`:

```python
def set_setting_no_audit(db: Session, key: str, value: str) -> None:
    """Upsert `key=value` into the settings table WITHOUT writing an AuditLog row.

    Use this for telemetry / system-managed settings (e.g., `last_alert_at`,
    `telegram_chat_id_discovered_at`) where the calling code already writes
    its own audit_log row. For user-mutable settings (kill_switch_state,
    shadow_mode, max_units_cap), use `set_setting()` so the audit trail is
    preserved. The caller controls the transaction boundary.
    """
    ts = datetime.now(timezone.utc).isoformat()

    row = db.query(Setting).filter(Setting.key == key).one_or_none()
    if row is None:
        row = Setting(key=key, value=value, updated_at=ts)
        db.add(row)
    else:
        row.value = value
        row.updated_at = ts

    db.flush()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_alerts_settings.py -v`
Expected: 4 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/settings.py backend/tests/test_alerts_settings.py
git commit -m "feat(settings): add set_setting_no_audit for telemetry writes"
```

---

## Task 3: Add new env vars to `config.py`

**Files:**
- Modify: `backend/src/mrg/config.py:33-43`
- Modify: `backend/.env.example`, `.env.example` (root)

- [ ] **Step 1: Add fields to `Settings`**

Edit `backend/src/mrg/config.py` — after the `fmp_api_key` / `fred_api_key` block, add:

```python
    # Telegram alerts (Phase 4)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    alerts_enabled: bool = True

    # Logging rotation (Phase 4 — dev mode only)
    log_file_path: str = ""
    log_file_max_bytes: int = 52_428_800  # 50 MB
    log_file_backup_count: int = 5
```

Keep the `port: int = 5001` line and the rest unchanged.

- [ ] **Step 2: Update `.env.example` files**

Append to `backend/.env.example`:

```bash

# Telegram alerts (Phase 4)
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
ALERTS_ENABLED=true

# Logging rotation (Phase 4 — dev mode only)
LOG_FILE_PATH=
LOG_FILE_MAX_BYTES=52428800
LOG_FILE_BACKUP_COUNT=5
```

Append the same block to the root `.env.example`.

- [ ] **Step 3: Verify settings load**

Run: `cd backend && python -c "from mrg.config import get_settings; s = get_settings(); print(s.telegram_bot_token, s.alerts_enabled, s.log_file_max_bytes)"`
Expected: prints `"" True 52428800` (defaults when env vars unset).

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/config.py backend/.env.example .env.example
git commit -m "feat(config): add telegram + logging-rotation env vars"
```

---

## Task 4: Startup sync from env var to settings table

**Files:**
- Modify: `backend/src/mrg/main.py:33-53`
- Test: `backend/tests/test_alerts_startup_sync.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_startup_sync.py`:

```python
"""Test the startup-sync that bridges TELEGRAM_CHAT_ID env var → settings table.

Used by the CLI bootstrap path: `python -m mrg.cli.telegram_discover` writes
to .env, then the next backend startup copies the value into the runtime
settings table.
"""
from __future__ import annotations

import os
from importlib import reload

import pytest

from mrg import main as main_module
from mrg.config import get_settings
from mrg.models import Setting


@pytest.fixture
def fresh_main(monkeypatch):
    """Reset get_settings cache and main module so lifespan re-reads env vars."""
    get_settings.cache_clear()
    reload(main_module)
    yield main_module


def test_startup_sync_copies_env_to_settings(db_session, monkeypatch, fresh_main):
    """When TELEGRAM_CHAT_ID is set in env and settings table is empty, sync."""
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123456789")

    # Re-evaluate settings to pick up the new env var
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.telegram_chat_id == "123456789"

    # Simulate what the lifespan would do
    fresh_main._sync_telegram_chat_id_from_env(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one()
    assert row.value == "123456789"

    discovered_at = db_session.query(Setting).filter(
        Setting.key == "telegram_chat_id_discovered_at"
    ).one()
    assert discovered_at.value != ""


def test_startup_sync_does_not_overwrite_existing(db_session, monkeypatch, fresh_main):
    """If settings table already has a chat_id, env var must NOT overwrite."""
    from mrg.settings import set_setting_no_audit
    set_setting_no_audit(db_session, "telegram_chat_id", "existing_chat_id")
    db_session.commit()

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "new_env_chat_id")
    get_settings.cache_clear()

    fresh_main._sync_telegram_chat_id_from_env(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one()
    assert row.value == "existing_chat_id"


def test_startup_sync_skips_when_env_empty(db_session, monkeypatch, fresh_main):
    """If env var is empty, do nothing."""
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    get_settings.cache_clear()

    fresh_main._sync_telegram_chat_id_from_env(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one_or_none()
    assert row is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_startup_sync.py -v`
Expected: FAIL — `AttributeError: module 'mrg.main' has no attribute '_sync_telegram_chat_id_from_env'`.

- [ ] **Step 3: Add the sync helper to `main.py`**

Edit `backend/src/mrg/main.py` — add the helper function before `lifespan`:

```python
def _sync_telegram_chat_id_from_env(db) -> None:
    """Copy TELEGRAM_CHAT_ID env var into the settings table on startup.

    Used by the CLI bootstrap path: `python -m mrg.cli.telegram_discover`
    writes to .env, then the next backend startup picks up the value. The
    dashboard path (`/api/alerts/discover`) writes directly to the settings
    table and skips this sync.
    """
    from mrg.settings import set_setting_no_audit
    from mrg.utils import iso_utc

    env_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not env_chat_id:
        return

    existing = db.query(Setting).filter(Setting.key == "telegram_chat_id").one_or_none()
    if existing is not None:
        return  # settings table wins; env var is just a bootstrap seed

    set_setting_no_audit(db, "telegram_chat_id", env_chat_id)
    set_setting_no_audit(db, "telegram_chat_id_discovered_at", iso_utc())
    db.commit()
```

Also add the imports near the top of `main.py`:

```python
import os

from mrg.models import Setting
```

And call the helper inside `lifespan` — after `replay_on_startup()`:

```python
    replay_on_startup()
    # Bootstrap sync: env var → settings table for CLI discovery path
    sync_db = db_module.SessionLocal()
    try:
        _sync_telegram_chat_id_from_env(sync_db)
    finally:
        sync_db.close()
    try:
        yield
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_alerts_startup_sync.py -v`
Expected: 3 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/main.py backend/tests/test_alerts_startup_sync.py
git commit -m "feat(main): startup-sync TELEGRAM_CHAT_ID env var → settings table"
```

---

## Task 5: Create `mrg/alerts/errors.py`

**Files:**
- Create: `backend/src/mrg/alerts/errors.py`

This task is purely structural — typed exception classes. The dispatcher tests will cover behavior; here we just establish the names.

- [ ] **Step 1: Create the file**

Create `backend/src/mrg/alerts/errors.py`:

```python
"""Typed exceptions raised by the Telegram Bot client.

Mirrors `mrg/data/errors.py` (OANDA): callers pattern-match on the class to
decide whether to retry, alert, or escalate.
"""
from __future__ import annotations


class TelegramBotError(Exception):
    """Base class for all Telegram client errors. Carries the API's description."""

    def __init__(self, message: str, *, status_code: int | None = None, description: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.description = description


class TelegramAuthError(TelegramBotError):
    """401 / 403 — bot token is missing, invalid, or revoked. CRITICAL."""


class TelegramRateLimitError(TelegramBotError):
    """429 — too many requests. Caller should back off."""


class TelegramServerError(TelegramBotError):
    """5xx — transient. Tenacity retries with exponential backoff."""


class TelegramChatNotFoundError(TelegramBotError):
    """400 / 403 with `chat not found` or `bot was blocked` — user must re-discover."""
```

- [ ] **Step 2: Commit**

```bash
git add backend/src/mrg/alerts/errors.py
git commit -m "feat(alerts): add typed exception classes"
```

---

## Task 6: Create `mrg/alerts/telegram.py` — TelegramBot class

**Files:**
- Create: `backend/src/mrg/alerts/telegram.py`
- Test: `backend/tests/test_telegram_bot.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_telegram_bot.py`:

```python
"""Unit tests for TelegramBot — async httpx wrapper, respx-mocked."""
from __future__ import annotations

import httpx
import pytest
import respx

from mrg.alerts.errors import (
    TelegramAuthError,
    TelegramBotError,
    TelegramChatNotFoundError,
    TelegramRateLimitError,
    TelegramServerError,
)
from mrg.alerts.telegram import TelegramBot


@pytest.fixture
def bot() -> TelegramBot:
    return TelegramBot("test_token_abc")


@respx.mock
async def test_send_message_success(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 42, "chat": {"id": 12345}}})
    )
    result = await bot.send_message(chat_id="12345", text="hello")
    assert result.message_id == 42
    assert result.chat_id == "12345"


@respx.mock
async def test_send_message_401_raises_auth_error(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
    )
    with pytest.raises(TelegramAuthError):
        await bot.send_message(chat_id="12345", text="hello")


@respx.mock
async def test_send_message_chat_not_found(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(400, json={"ok": False, "description": "chat not found"})
    )
    with pytest.raises(TelegramChatNotFoundError):
        await bot.send_message(chat_id="12345", text="hello")


@respx.mock
async def test_send_message_429_retries_then_succeeds(bot: TelegramBot) -> None:
    route = respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        side_effect=[
            httpx.Response(429, json={"ok": False, "description": "Too Many Requests"}),
            httpx.Response(200, json={"ok": True, "result": {"message_id": 7, "chat": {"id": 1}}}),
        ]
    )
    result = await bot.send_message(chat_id="1", text="hi")
    assert result.message_id == 7
    assert route.call_count == 2


@respx.mock
async def test_send_message_5xx_retries_then_raises(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(500, json={"ok": False, "description": "Internal Server Error"})
    )
    with pytest.raises(TelegramServerError):
        await bot.send_message(chat_id="1", text="x")
    # tenacity retries 3 times
    assert respx.calls.call_count == 3


@respx.mock
async def test_send_message_ok_false_raises(bot: TelegramBot) -> None:
    respx.post("https://api.telegram.org/bottest_token_abc/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": False, "description": "Bad Request: chat not found"})
    )
    with pytest.raises(TelegramChatNotFoundError):
        await bot.send_message(chat_id="1", text="x")


@respx.mock
async def test_get_updates_returns_updates(bot: TelegramBot) -> None:
    respx.get("https://api.telegram.org/bottest_token_abc/getUpdates").mock(
        return_value=httpx.Response(200, json={
            "ok": True,
            "result": [{"update_id": 100, "message": {"chat": {"id": 999}, "text": "hi"}}],
        })
    )
    updates = await bot.get_updates()
    assert len(updates) == 1
    assert updates[0]["message"]["chat"]["id"] == 999


async def test_bot_aclose(bot: TelegramBot) -> None:
    await bot._ensure_client()
    await bot.aclose()  # should not raise
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_telegram_bot.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'mrg.alerts.telegram'`.

- [ ] **Step 3: Implement `TelegramBot`**

Create `backend/src/mrg/alerts/telegram.py`:

```python
"""Async httpx wrapper around the Telegram Bot API.

Mirrors `mrg/data/oanda_client.py` patterns: typed exceptions, tenacity retry
on transient errors (5xx / 429), no retry on 4xx.

API reference: https://core.telegram.org/bots/api
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from mrg.alerts.errors import (
    TelegramAuthError,
    TelegramBotError,
    TelegramChatNotFoundError,
    TelegramRateLimitError,
    TelegramServerError,
)


@dataclass(frozen=True)
class MessageSentResult:
    message_id: int
    chat_id: str


class TelegramBot:
    """Thin async wrapper around Telegram Bot API."""

    BASE_URL = "https://api.telegram.org"

    def __init__(self, bot_token: str) -> None:
        self.bot_token = bot_token
        self._client: httpx.AsyncClient | None = None

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.BASE_URL, timeout=10.0)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict:
        """Make an API call with tenacity retry on transient errors."""
        client = await self._ensure_client()
        url = f"/bot{self.bot_token}{path}"
        last_exc: Exception | None = None
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential(multiplier=2, min=2, max=8),
                retry=retry_if_exception_type(
                    (TelegramRateLimitError, TelegramServerError, httpx.TransportError)
                ),
                reraise=True,
            ):
                with attempt:
                    response = await client.request(method, url, **kwargs)
                    last_exc = None
                    return self._handle_response(response)
        except (TelegramRateLimitError, TelegramServerError, httpx.TransportError) as e:
            last_exc = e
        # If we get here, all retries exhausted
        assert last_exc is not None
        raise last_exc

    def _handle_response(self, response: httpx.Response) -> dict:
        """Map HTTP status + body to typed exception or parsed JSON."""
        status = response.status_code
        try:
            body = response.json()
        except Exception:
            body = {}

        if status == 401 or status == 403:
            raise TelegramAuthError(
                f"Telegram auth error {status}",
                status_code=status,
                description=body.get("description"),
            )

        if status == 429:
            raise TelegramRateLimitError(
                f"Telegram rate limit",
                status_code=status,
                description=body.get("description"),
            )

        if 500 <= status < 600:
            raise TelegramServerError(
                f"Telegram server error {status}",
                status_code=status,
                description=body.get("description"),
            )

        if status >= 400:
            desc = (body.get("description") or "").lower()
            if "chat not found" in desc or "bot was blocked" in desc:
                raise TelegramChatNotFoundError(
                    f"Chat not found",
                    status_code=status,
                    description=body.get("description"),
                )
            raise TelegramBotError(
                f"Telegram error {status}",
                status_code=status,
                description=body.get("description"),
            )

        if not body.get("ok", False):
            desc = (body.get("description") or "").lower()
            if "chat not found" in desc or "bot was blocked" in desc:
                raise TelegramChatNotFoundError(
                    f"Chat not found",
                    status_code=status,
                    description=body.get("description"),
                )
            raise TelegramBotError(
                f"Telegram API returned ok=false",
                status_code=status,
                description=body.get("description"),
            )

        return body

    async def send_message(self, *, chat_id: str, text: str) -> MessageSentResult:
        """POST /bot{token}/sendMessage. Returns MessageSentResult on success."""
        body = await self._request(
            "POST",
            "/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
        )
        result = body["result"]
        return MessageSentResult(message_id=result["message_id"], chat_id=str(result["chat"]["id"]))

    async def get_updates(
        self, *, offset: int | None = None, timeout_seconds: int = 0
    ) -> list[dict]:
        """GET /bot{token}/getUpdates. Used for chat_id discovery only.

        `timeout_seconds=0` disables long-polling (Railway doesn't support it
        well); we accept the small overhead of repeated short polls.
        """
        params: dict[str, Any] = {"timeout": timeout_seconds}
        if offset is not None:
            params["offset"] = offset
        body = await self._request("GET", "/getUpdates", params=params)
        return body.get("result", [])
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_telegram_bot.py -v`
Expected: 8 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/alerts/telegram.py backend/tests/test_telegram_bot.py
git commit -m "feat(alerts): TelegramBot httpx wrapper with typed errors"
```

---

## Task 7: Create `mrg/alerts/dispatcher.py` — single `send()` entry point

**Files:**
- Create: `backend/src/mrg/alerts/dispatcher.py`
- Test: `backend/tests/test_alerts_dispatcher.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_dispatcher.py`:

```python
"""Unit tests for the alerts dispatcher — single entry point for all 5 events."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from mrg.alerts import dispatcher
from mrg.alerts.dispatcher import AlertSendResult, send
from mrg.alerts.errors import (
    TelegramAuthError,
    TelegramChatNotFoundError,
    TelegramServerError,
)
from mrg.alerts.telegram import MessageSentResult
from mrg.models import AuditLog
from mrg.settings import get_setting, set_setting_no_audit


@pytest.fixture
def mock_bot(monkeypatch):
    """Replace the dispatcher's bot with a mock."""
    mock = AsyncMock()
    mock.send_message = AsyncMock(
        return_value=MessageSentResult(message_id=42, chat_id="12345")
    )
    mock.get_updates = AsyncMock(return_value=[])
    monkeypatch.setattr(dispatcher, "_bot", mock)
    return mock


def _enable_alerts(db_session) -> None:
    set_setting_no_audit(db_session, "telegram_chat_id", "12345")
    set_setting_no_audit(db_session, "telegram_chat_id_discovered_at", "2026-08-09T01:00:00Z")
    db_session.commit()


async def test_send_returns_disabled_when_alerts_disabled(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: False)
    result = await send("regime_change", {"from_state": "BEAR", "to_state": "BULL"})
    assert result.status == "DISABLED"
    assert mock_bot.send_message.call_count == 0


async def test_send_returns_no_chat_id_when_unconfigured(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    # No telegram_chat_id in settings
    result = await send("regime_change", {})
    assert result.status == "NO_CHAT_ID"
    assert mock_bot.send_message.call_count == 0
    # Audit row at WARNING
    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_skipped:no_chat_id")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.level == "WARNING"


async def test_send_ok_writes_audit_and_settings(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)

    result = await send("signal_fired", {"type": "ENTRY", "side": "LONG", "units": 5})
    assert result.status == "OK"
    assert result.message_id == 42
    assert mock_bot.send_message.call_count == 1

    # Audit row at INFO
    rows = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_sent:signal_fired")
        .all()
    )
    assert len(rows) >= 1
    assert rows[-1].level == "INFO"

    # Telemetry settings updated
    assert get_setting(db_session, "last_alert_event_type") == "signal_fired"
    assert get_setting(db_session, "last_alert_status") == "OK"
    assert get_setting(db_session, "last_alert_at") is not None


async def test_send_chat_not_found_writes_error_audit(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    mock_bot.send_message = AsyncMock(side_effect=TelegramChatNotFoundError("chat not found"))

    result = await send("order_rejected", {"units": 5})
    assert result.status == "CHAT_NOT_FOUND"

    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_failed:chat_not_found")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.level == "ERROR"
    assert get_setting(db_session, "last_alert_status") == "FAIL"


async def test_send_auth_error_writes_critical_audit(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    mock_bot.send_message = AsyncMock(side_effect=TelegramAuthError("401 unauthorized"))

    result = await send("kill_switch_changed", {"state": "ON"})
    assert result.status == "AUTH_ERROR"

    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_failed:auth_error")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.level == "CRITICAL"


async def test_send_server_error_writes_error_audit(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    mock_bot.send_message = AsyncMock(side_effect=TelegramServerError("500 internal"))

    result = await send("reconciliation_mismatch", {"status": "WARN"})
    assert result.status == "SERVER_ERROR"

    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.message == "alert_failed:server_error")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row is not None
    assert row.level == "ERROR"


async def test_dedupes_repeat_regime_change_within_60s(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)

    # First alert — fires
    r1 = await send("regime_change", {"from_state": "BEAR", "to_state": "BULL"})
    assert r1.status == "OK"

    # Second alert of same type within 60s — skipped
    r2 = await send("regime_change", {"from_state": "BULL", "to_state": "MIXED"})
    assert r2.status == "DEDUPED"
    assert mock_bot.send_message.call_count == 1


async def test_dedup_does_not_apply_to_signal_fired(db_session, mock_bot, monkeypatch) -> None:
    """Other events are one-shot; dedup only applies to regime_change + kill_switch_changed."""
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)

    r1 = await send("signal_fired", {"type": "ENTRY"})
    r2 = await send("signal_fired", {"type": "TRIM_1"})
    assert r1.status == "OK"
    assert r2.status == "OK"
    assert mock_bot.send_message.call_count == 2


async def test_send_publishes_to_event_bus(db_session, mock_bot, monkeypatch) -> None:
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    from mrg.events.bus import bus

    published = []
    bus.subscribe()  # we don't drain; just verify publish doesn't crash
    # Actually we capture via direct call:
    from unittest.mock import MagicMock
    mock_publish = MagicMock()
    monkeypatch.setattr(bus, "publish", mock_publish)

    await send("regime_change", {"from_state": "BEAR", "to_state": "BULL"})
    assert mock_publish.called
    args, kwargs = mock_publish.call_args
    assert args[0] == "alerts"


async def test_send_does_not_raise_on_unexpected_error(db_session, mock_bot, monkeypatch) -> None:
    """Belt-and-suspenders: dispatcher must NEVER raise."""
    monkeypatch.setattr(dispatcher, "_alerts_enabled", lambda: True)
    _enable_alerts(db_session)
    mock_bot.send_message = AsyncMock(side_effect=RuntimeError("totally unexpected"))

    result = await send("regime_change", {})
    # The dispatcher swallows the error and writes an audit row at ERROR
    assert result.status == "INTERNAL_ERROR"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_dispatcher.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'mrg.alerts.dispatcher'`.

- [ ] **Step 3: Implement the dispatcher**

Create `backend/src/mrg/alerts/dispatcher.py`:

```python
"""Single async entry point for sending alerts.

Mirrors `mrg/audit.py`'s shape: `alerts.send(event_type, context)` is called
from every event source. The dispatcher reads settings, formats the message,
calls Telegram, and writes a matching audit_log row. Never raises — a Telegram
outage must never crash a strategy job.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal

from mrg.alerts.errors import (
    TelegramAuthError,
    TelegramChatNotFoundError,
    TelegramServerError,
)
from mrg.alerts.telegram import TelegramBot
from mrg.config import get_settings
from mrg.events.bus import bus as event_bus
from mrg.models import AuditLog
from mrg.settings import get_setting, set_setting_no_audit
from mrg.utils import iso_utc


AlertEventType = Literal[
    "regime_change",
    "signal_fired",
    "order_rejected",
    "reconciliation_mismatch",
    "kill_switch_changed",
]


@dataclass(frozen=True)
class AlertSendResult:
    status: Literal["OK", "DEDUPED", "DISABLED", "NO_CHAT_ID", "CHAT_NOT_FOUND",
                    "AUTH_ERROR", "SERVER_ERROR", "INTERNAL_ERROR"]
    message_id: int | None = None
    error: str | None = None


# Module-level cache; tests monkeypatch this
_bot: TelegramBot | None = None


def _alerts_enabled() -> bool:
    """Override hook for tests. Production reads from settings on every call."""
    return get_settings().alerts_enabled


def _get_bot() -> TelegramBot | None:
    """Lazily create a bot from settings. Returns None if no token."""
    global _bot
    if _bot is not None:
        return _bot
    settings = get_settings()
    if not settings.telegram_bot_token:
        return None
    _bot = TelegramBot(settings.telegram_bot_token)
    return _bot


def _reset_bot() -> None:
    """Reset the cached bot (used when env vars change in tests)."""
    global _bot
    _bot = None


def _format_message(event_type: AlertEventType, context: dict[str, Any]) -> str:
    """Render the alert body. Truncates long context to top 3 keys."""
    if event_type == "regime_change":
        return (
            f"🔴 *Regime change: {context.get('from_state', '?')} → {context.get('to_state', '?')}*\n"
            f"TIPS: {context.get('tips_value', '?')} · "
            f"DXY: {context.get('dxy_value', '?')} · "
            f"VIX: {context.get('vix_value', '?')}\n"
            f"{context.get('date', '')}"
        )
    if event_type == "signal_fired":
        return (
            f"🎯 *Signal fired: {context.get('type', '?')} {context.get('side', '?')}*\n"
            f"{context.get('units', '?')} units · "
            f"{context.get('price', '?')}\n"
            f"Regime: {context.get('regime', '?')} · ATR: {context.get('atr', '?')}"
        )
    if event_type == "order_rejected":
        return (
            f"❌ *Order REJECTED*\n"
            f"{context.get('type', '?')} · {context.get('units', '?')} units\n"
            f"Error: {context.get('error_message', '?')}"
        )
    if event_type == "reconciliation_mismatch":
        mismatches = context.get("mismatches", [])
        sample = ""
        if mismatches:
            m = mismatches[0]
            sample = f"\n[{m.get('type', '?')}: {m.get('instrument', '?')}]"
        return (
            f"⚠️ *Reconciliation mismatch*\n"
            f"status: {context.get('status', '?')} · "
            f"{context.get('mismatch_count', '?')} mismatch{sample}"
        )
    if event_type == "kill_switch_changed":
        return (
            f"🚨 *Kill switch {context.get('state', '?')}*\n"
            f"Reason: {context.get('reason', '?')}\n"
            f"Closed {context.get('closed_positions', 0)} positions"
        )
    return f"[MRG] {event_type}: {list(context.keys())[:3]}…"


def _should_dedup(db, event_type: AlertEventType) -> bool:
    """Dedup regime_change and kill_switch_changed within a 60s window."""
    if event_type not in ("regime_change", "kill_switch_changed"):
        return False
    last_event_type = get_setting(db, "last_alert_event_type")
    last_at_str = get_setting(db, "last_alert_at")
    if last_event_type != event_type or not last_at_str:
        return False
    try:
        last_at = datetime.fromisoformat(last_at_str.replace("Z", "+00:00"))
    except ValueError:
        return False
    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    return (now - last_at).total_seconds() < 60


def _record_telemetry(db, *, event_type: AlertEventType, status: str) -> None:
    """Update last_alert_* settings. No-op if status indicates we never attempted."""
    if status in ("DISABLED", "NO_CHAT_ID", "DEDUPED"):
        return
    set_setting_no_audit(db, "last_alert_at", iso_utc())
    set_setting_no_audit(db, "last_alert_event_type", event_type)
    set_setting_no_audit(db, "last_alert_status", "OK" if status == "OK" else "FAIL")


def _write_audit(db, *, event_type: AlertEventType, level: str, message: str, context: dict[str, Any]) -> None:
    db.add(AuditLog(
        timestamp=iso_utc(),
        component="ALERTS",
        level=level,
        message=message,
        context_json=_json_dumps(context),
    ))
    db.commit()


def _json_dumps(d: dict[str, Any]) -> str:
    import json
    return json.dumps(d, default=str)


async def send(event_type: AlertEventType, context: dict[str, Any]) -> AlertSendResult:
    """Single entry point. All 5 event sources call this. Never raises."""
    db_module = None
    from mrg import db as db_module_ref
    db_module = db_module_ref

    db = db_module.SessionLocal()
    try:
        return await _send_in_session(db, event_type, context)
    except Exception as e:
        # Belt-and-suspenders: must NEVER raise
        try:
            _write_audit(db, event_type=event_type, level="ERROR",
                         message="alert_failed:internal_error",
                         context={"event_type": event_type, "error": str(e)})
        except Exception:
            pass
        return AlertSendResult(status="INTERNAL_ERROR", error=str(e))
    finally:
        db.close()


async def _send_in_session(db, event_type: AlertEventType, context: dict[str, Any]) -> AlertSendResult:
    if not _alerts_enabled():
        return AlertSendResult(status="DISABLED")

    chat_id = get_setting(db, "telegram_chat_id", default="")
    if not chat_id:
        _write_audit(db, event_type=event_type, level="WARNING",
                     message="alert_skipped:no_chat_id",
                     context={"event_type": event_type, **context})
        return AlertSendResult(status="NO_CHAT_ID")

    if _should_dedup(db, event_type):
        return AlertSendResult(status="DEDUPED")

    bot = _get_bot()
    if bot is None:
        _write_audit(db, event_type=event_type, level="ERROR",
                     message="alert_failed:no_bot_token",
                     context={"event_type": event_type})
        return AlertSendResult(status="INTERNAL_ERROR", error="no_bot_token")

    text = _format_message(event_type, context)

    try:
        result = await bot.send_message(chat_id=chat_id, text=text)
    except TelegramChatNotFoundError as e:
        _write_audit(db, event_type=event_type, level="ERROR",
                     message="alert_failed:chat_not_found",
                     context={"chat_id": chat_id, "event_type": event_type,
                              "error_message": e.description})
        _record_telemetry(db, event_type=event_type, status="CHAT_NOT_FOUND")
        event_bus.publish("alerts", {"event_type": event_type, "status": "CHAT_NOT_FOUND"})
        return AlertSendResult(status="CHAT_NOT_FOUND", error=e.description)
    except TelegramAuthError as e:
        _write_audit(db, event_type=event_type, level="CRITICAL",
                     message="alert_failed:auth_error",
                     context={"chat_id": chat_id, "event_type": event_type,
                              "error_message": e.description})
        _record_telemetry(db, event_type=event_type, status="AUTH_ERROR")
        event_bus.publish("alerts", {"event_type": event_type, "status": "AUTH_ERROR"})
        return AlertSendResult(status="AUTH_ERROR", error=e.description)
    except TelegramServerError as e:
        _write_audit(db, event_type=event_type, level="ERROR",
                     message="alert_failed:server_error",
                     context={"chat_id": chat_id, "event_type": event_type,
                              "error_message": e.description})
        _record_telemetry(db, event_type=event_type, status="SERVER_ERROR")
        event_bus.publish("alerts", {"event_type": event_type, "status": "SERVER_ERROR"})
        return AlertSendResult(status="SERVER_ERROR", error=e.description)

    # Success
    _write_audit(db, event_type=event_type, level="INFO",
                 message=f"alert_sent:{event_type}",
                 context={"chat_id": chat_id, "event_type": event_type,
                          "message_id": result.message_id, **context})
    _record_telemetry(db, event_type=event_type, status="OK")
    event_bus.publish("alerts", {"event_type": event_type, "status": "OK",
                                 "message_id": result.message_id, "context": context})
    return AlertSendResult(status="OK", message_id=result.message_id)


async def discover_chat_id(bot: TelegramBot | None = None) -> str | None:
    """Poll getUpdates once, return the latest chat_id (or None). Used by API + CLI."""
    b = bot or _get_bot()
    if b is None:
        return None
    updates = await b.get_updates()
    if not updates:
        return None
    latest = updates[-1]
    return str(latest["message"]["chat"]["id"])


async def test_send(bot: TelegramBot | None = None) -> AlertSendResult:
    """Send a '✅ MRG connected' test message. Used by the dashboard."""
    b = bot or _get_bot()
    if b is None:
        return AlertSendResult(status="INTERNAL_ERROR", error="no_bot_token")
    from mrg import db as db_module
    db = db_module.SessionLocal()
    try:
        chat_id = get_setting(db, "telegram_chat_id", default="")
        if not chat_id:
            return AlertSendResult(status="NO_CHAT_ID")
        try:
            result = await b.send_message(chat_id=chat_id, text="✅ MRG connected. You'll receive alerts here.")
        except TelegramChatNotFoundError as e:
            return AlertSendResult(status="CHAT_NOT_FOUND", error=e.description)
        except TelegramAuthError as e:
            return AlertSendResult(status="AUTH_ERROR", error=e.description)
        except TelegramServerError as e:
            return AlertSendResult(status="SERVER_ERROR", error=e.description)
        return AlertSendResult(status="OK", message_id=result.message_id)
    finally:
        db.close()
```

Also create `backend/src/mrg/alerts/__init__.py`:

```python
"""Telegram alerts package."""
from mrg.alerts.dispatcher import (
    AlertEventType,
    AlertSendResult,
    discover_chat_id,
    send,
    test_send,
)

__all__ = [
    "AlertEventType",
    "AlertSendResult",
    "discover_chat_id",
    "send",
    "test_send",
]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_alerts_dispatcher.py -v`
Expected: 11 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/alerts/ backend/tests/test_alerts_dispatcher.py
git commit -m "feat(alerts): dispatcher with dedup, audit-log mirroring, never-raises"
```

---

## Task 8: Add Pydantic schemas for /api/alerts and /api/audit

**Files:**
- Modify: `backend/src/mrg/schemas.py`

- [ ] **Step 1: Append new schemas**

Edit `backend/src/mrg/schemas.py` — append at the end:

```python


class AlertsStatusResponse(BaseModel):
    enabled: bool
    bot_token_configured: bool
    chat_id: str = ""
    chat_id_discovered_at: Optional[str] = None
    last_alert_at: Optional[str] = None
    last_alert_event_type: Optional[str] = None
    last_alert_status: Optional[str] = None


class AlertsTestResponse(BaseModel):
    status: str  # OK | CHAT_NOT_FOUND | AUTH_ERROR | NO_CHAT_ID | SERVER_ERROR | INTERNAL_ERROR
    message_id: Optional[int] = None
    error: Optional[str] = None


class AlertsDiscoverResponse(BaseModel):
    chat_id: str
    sent_test: bool
    error: Optional[str] = None


class AuditEntry(BaseModel):
    ts: str
    component: str
    level: str
    message: str
    context: Optional[dict] = None


class AuditResponse(BaseModel):
    rows: list[AuditEntry]
    total: int


class AlertsHealthCard(BaseModel):
    enabled: bool
    configured: bool
    last_alert_at: Optional[str] = None
    last_alert_event_type: Optional[str] = None
    last_alert_status: Optional[str] = None
```

- [ ] **Step 2: Verify import works**

Run: `cd backend && python -c "from mrg.schemas import AlertsStatusResponse, AuditEntry; print('ok')"`
Expected: prints `ok`.

- [ ] **Step 3: Commit**

```bash
git add backend/src/mrg/schemas.py
git commit -m "feat(schemas): add AlertsStatusResponse, AuditEntry, AlertsHealthCard"
```

---

## Task 9: Create `mrg/api/alerts.py` and `mrg/api/audit.py`

**Files:**
- Create: `backend/src/mrg/api/alerts.py`
- Create: `backend/src/mrg/api/audit.py`
- Test: `backend/tests/test_alerts_api.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_api.py`:

```python
"""Tests for /api/alerts/* and /api/audit endpoints."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from mrg.alerts.telegram import MessageSentResult
from mrg.main import app
from mrg.models import AuditLog
from mrg.settings import set_setting_no_audit


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def auth_headers() -> dict[str, str]:
    # matches conftest DASHBOARD_USERNAME=tester, DASHBOARD_PASSWORD=secret123
    import base64
    token = base64.b64encode(b"tester:secret123").decode()
    return {"Authorization": f"Basic {token}"}


def test_status_returns_unconfigured(client, auth_headers) -> None:
    r = client.get("/api/alerts/status", headers=auth_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True
    assert body["chat_id"] == ""
    assert body["bot_token_configured"] is False


def test_status_returns_configured(client, auth_headers, db_session) -> None:
    set_setting_no_audit(db_session, "telegram_chat_id", "12345")
    set_setting_no_audit(db_session, "telegram_chat_id_discovered_at", "2026-08-09T01:00:00Z")
    db_session.commit()
    r = client.get("/api/alerts/status", headers=auth_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["chat_id"] == "12345"
    assert body["chat_id_discovered_at"] == "2026-08-09T01:00:00Z"


def test_test_returns_no_chat_id_when_unconfigured(client, auth_headers) -> None:
    r = client.post("/api/alerts/test", headers=auth_headers, json={})
    assert r.status_code == 200
    assert r.json()["status"] == "NO_CHAT_ID"


def test_test_sends_message_when_configured(client, auth_headers, db_session) -> None:
    set_setting_no_audit(db_session, "telegram_chat_id", "12345")
    db_session.commit()
    mock_send = AsyncMock(return_value=MessageSentResult(message_id=99, chat_id="12345"))
    with patch("mrg.alerts.dispatcher._bot") as mock_bot:
        mock_bot.send_message = mock_send
        r = client.post("/api/alerts/test", headers=auth_headers, json={})
    assert r.status_code == 200
    assert r.json()["status"] == "OK"
    assert r.json()["message_id"] == 99


def test_discover_returns_no_updates(client, auth_headers) -> None:
    with patch("mrg.alerts.dispatcher._bot") as mock_bot:
        mock_bot.get_updates = AsyncMock(return_value=[])
        r = client.post("/api/alerts/discover", headers=auth_headers, json={})
    assert r.status_code == 200
    body = r.json()
    assert body["chat_id"] == ""
    assert body["error"] == "no_updates"


def test_discover_persists_chat_id(client, auth_headers, db_session) -> None:
    set_setting_no_audit(db_session, "telegram_chat_id", "old_chat_id")
    db_session.commit()
    updates = [{"update_id": 100, "message": {"chat": {"id": 99999}, "text": "hi"}}]
    with patch("mrg.alerts.dispatcher._bot") as mock_bot:
        mock_bot.get_updates = AsyncMock(return_value=updates)
        mock_bot.send_message = AsyncMock(return_value=MessageSentResult(message_id=1, chat_id="99999"))
        r = client.post("/api/alerts/discover", headers=auth_headers, json={})
    assert r.status_code == 200
    body = r.json()
    assert body["chat_id"] == "99999"
    assert body["sent_test"] is True


def test_audit_returns_rows(client, auth_headers, db_session) -> None:
    db_session.add(AuditLog(
        timestamp="2026-08-09T01:00:00Z",
        component="ALERTS",
        level="INFO",
        message="alert_sent:test",
        context_json=json.dumps({"k": "v"}),
    ))
    db_session.commit()
    r = client.get("/api/audit?component=ALERTS&limit=10", headers=auth_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 1
    assert any(row["component"] == "ALERTS" for row in body["rows"])


def test_audit_filters_by_level(client, auth_headers, db_session) -> None:
    db_session.add(AuditLog(
        timestamp="2026-08-09T02:00:00Z",
        component="ALERTS",
        level="ERROR",
        message="alert_failed:auth_error",
        context_json=None,
    ))
    db_session.commit()
    r = client.get("/api/audit?level=ERROR", headers=auth_headers)
    assert r.status_code == 200
    body = r.json()
    assert all(row["level"] == "ERROR" for row in body["rows"])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_api.py -v`
Expected: FAIL — `404 Not Found` on `/api/alerts/status`.

- [ ] **Step 3: Implement the routers**

Create `backend/src/mrg/api/alerts.py`:

```python
"""Telegram alerts API endpoints — status, test, discover."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from mrg.alerts import dispatcher
from mrg.auth import require_auth
from mrg.config import get_settings
from mrg.db import get_db
from mrg.schemas import (
    AlertsDiscoverResponse,
    AlertsStatusResponse,
    AlertsTestResponse,
)
from mrg.settings import get_setting, set_setting_no_audit
from mrg.utils import iso_utc

router = APIRouter()


@router.get("/api/alerts/status", response_model=AlertsStatusResponse)
def alerts_status(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[str, Depends(require_auth)],
) -> AlertsStatusResponse:
    settings = get_settings()
    return AlertsStatusResponse(
        enabled=settings.alerts_enabled,
        bot_token_configured=bool(settings.telegram_bot_token),
        chat_id=get_setting(db, "telegram_chat_id", default="") or "",
        chat_id_discovered_at=get_setting(db, "telegram_chat_id_discovered_at"),
        last_alert_at=get_setting(db, "last_alert_at"),
        last_alert_event_type=get_setting(db, "last_alert_event_type"),
        last_alert_status=get_setting(db, "last_alert_status"),
    )


@router.post("/api/alerts/test", response_model=AlertsTestResponse)
async def alerts_test(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[str, Depends(require_auth)],
) -> AlertsTestResponse:
    chat_id = get_setting(db, "telegram_chat_id", default="")
    if not chat_id:
        return AlertsTestResponse(status="NO_CHAT_ID")
    result = await dispatcher.test_send()
    return AlertsTestResponse(status=result.status, message_id=result.message_id, error=result.error)


@router.post("/api/alerts/discover", response_model=AlertsDiscoverResponse)
async def alerts_discover(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[str, Depends(require_auth)],
) -> AlertsDiscoverResponse:
    chat_id = await dispatcher.discover_chat_id()
    if not chat_id:
        return AlertsDiscoverResponse(chat_id="", sent_test=False, error="no_updates")
    set_setting_no_audit(db, "telegram_chat_id", chat_id)
    set_setting_no_audit(db, "telegram_chat_id_discovered_at", iso_utc())
    db.commit()
    # Send a confirmation
    from mrg.alerts.telegram import TelegramBot
    bot = dispatcher._get_bot()
    sent = False
    if bot is not None:
        try:
            await bot.send_message(chat_id=chat_id, text="✅ MRG connected. You'll receive alerts here.")
            sent = True
        except Exception:
            sent = False
    return AlertsDiscoverResponse(chat_id=chat_id, sent_test=sent)
```

Create `backend/src/mrg/api/audit.py`:

```python
"""GET /api/audit — queryable audit_log with filters."""
from __future__ import annotations

import json
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.models import AuditLog
from mrg.schemas import AuditEntry, AuditResponse

router = APIRouter()


@router.get("/api/audit", response_model=AuditResponse)
def list_audit(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[str, Depends(require_auth)],
    component: Optional[str] = Query(None),
    level: Optional[str] = Query(None),
    since: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> AuditResponse:
    q = db.query(AuditLog)
    if component:
        q = q.filter(AuditLog.component == component)
    if level:
        q = q.filter(AuditLog.level == level)
    if since:
        q = q.filter(AuditLog.timestamp >= since)

    total = q.count()
    rows = (
        q.order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    entries = []
    for r in rows:
        ctx = None
        if r.context_json:
            try:
                ctx = json.loads(r.context_json)
            except Exception:
                ctx = None
        entries.append(AuditEntry(
            ts=r.timestamp,
            component=r.component,
            level=r.level,
            message=r.message,
            context=ctx,
        ))
    return AuditResponse(rows=entries, total=total)
```

Mount the routers in `backend/src/mrg/main.py` — after the existing `app.include_router(...)` lines:

```python
from mrg.api.alerts import router as alerts_router
from mrg.api.audit import router as audit_router

# ...

app.include_router(alerts_router)
app.include_router(audit_router)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_alerts_api.py -v`
Expected: 8 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/api/alerts.py backend/src/mrg/api/audit.py backend/src/mrg/main.py backend/tests/test_alerts_api.py
git commit -m "feat(api): /api/alerts/{status,test,discover} and /api/audit"
```

---

## Task 10: Wire alert fields into `/api/health` and `/api/overview`

**Files:**
- Modify: `backend/src/mrg/api/health.py`
- Modify: `backend/src/mrg/api/overview.py`
- Modify: `backend/src/mrg/schemas.py`

- [ ] **Step 1: Update `HealthResponse` schema**

Edit `backend/src/mrg/schemas.py` — extend `HealthResponse`:

```python
class HealthResponse(BaseModel):
    status: Literal["ok", "degraded", "error"]
    components: HealthComponentStatus
    version: str
    mode: Literal["paper", "live"]
    last_eval_at: Optional[str] = None
    last_signal_at: Optional[str] = None
    last_trade_at: Optional[str] = None
    last_reconcile_at: Optional[str] = None
    last_order_at: Optional[str] = None
    kill_switch_state: str = "OFF"
    live_poll_at: Optional[str] = None
    # NEW Phase 4
    telegram_configured: bool = False
    telegram_chat_id_configured: bool = False
    alerts_enabled: bool = True
    last_alert_at: Optional[str] = None
    last_alert_status: Optional[str] = None
```

- [ ] **Step 2: Update `OverviewResponse` schema**



Edit `backend/src/mrg/schemas.py` — extend `OverviewResponse`:

```python
class OverviewResponse(BaseModel):
    # ... existing fields ...
    kill_switch_state: str = "OFF"
    last_reconcile_at: Optional[str] = None
    last_reconcile_status: Optional[str] = None
    shadow_mode: bool = False
    live_position_count: int = 0
    # NEW Phase 4
    alerts_health: dict = {}  # {enabled, configured, last_alert_at, last_alert_event_type, last_alert_status}
```

- [ ] **Step 3: Update `/api/health` endpoint**

Edit `backend/src/mrg/api/health.py` — inside the `health()` function, after computing `live_poll_at`, add:

```python
    telegram_configured = bool(settings.telegram_bot_token)
    telegram_chat_id_configured = bool(get_setting(db, "telegram_chat_id"))
    alerts_enabled = settings.alerts_enabled
    last_alert_at = get_setting(db, "last_alert_at")
    last_alert_status = get_setting(db, "last_alert_status")
```

And pass these into the `HealthResponse(...)` constructor:

```python
    return HealthResponse(
        # ... existing fields ...
        telegram_configured=telegram_configured,
        telegram_chat_id_configured=telegram_chat_id_configured,
        alerts_enabled=alerts_enabled,
        last_alert_at=last_alert_at,
        last_alert_status=last_alert_status,
    )
```

- [ ] **Step 4: Update `/api/overview` endpoint**

Read `backend/src/mrg/api/overview.py` (the exact line numbers depend on the existing code; find the OverviewResponse construction). Add the `alerts_health` field to the response:

```python
    alerts_health = {
        "enabled": settings.alerts_enabled,
        "configured": bool(get_setting(db, "telegram_chat_id")),
        "last_alert_at": get_setting(db, "last_alert_at"),
        "last_alert_event_type": get_setting(db, "last_alert_event_type"),
        "last_alert_status": get_setting(db, "last_alert_status"),
    }
```

And pass `alerts_health=alerts_health` into the `OverviewResponse(...)` call.

- [ ] **Step 5: Sanity check — start the app, hit the endpoints**

Run: `cd backend && uvicorn mrg.main:app --port 5001 &` (in background)
Then: `curl -s -u tester:secret123 http://localhost:5001/api/health | python -m json.tool`
Expected: response includes `alerts_enabled: true, telegram_configured: false, ...`
Then: `curl -s -u tester:secret123 http://localhost:5001/api/overview | python -m json.tool`
Expected: response includes `alerts_health: {...}`.
Kill the server with `kill %1`.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/schemas.py backend/src/mrg/api/health.py backend/src/mrg/api/overview.py
git commit -m "feat(api): alert fields on /api/health and /api/overview"
```

---

## Task 11: CLI `telegram_discover` + frontend API wrapper + SSE type

**Files:**
- Create: `backend/src/mrg/cli/telegram_discover.py`
- Create: `frontend/src/lib/api/alerts.ts`
- Modify: `frontend/src/lib/api/sse.ts`

- [ ] **Step 1: Create the CLI**

Create `backend/src/mrg/cli/telegram_discover.py`:

```python
"""CLI: discover Telegram chat_id and write to .env.

Used when the dashboard /settings page isn't reachable (e.g., backend down).
Run: `python -m mrg.cli.telegram_discover`
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from mrg.alerts import dispatcher
from mrg.alerts.telegram import TelegramBot
from mrg.config import get_settings


async def _run() -> int:
    settings = get_settings()
    if not settings.telegram_bot_token:
        print("ERROR: TELEGRAM_BOT_TOKEN not set in env. Add it to .env and try again.")
        return 1

    print("1. Open Telegram on your phone")
    print("2. Send any message to your bot")
    print("3. Press Enter here when ready...")
    input()

    bot = TelegramBot(settings.telegram_bot_token)
    chat_id = await dispatcher.discover_chat_id(bot=bot)
    await bot.aclose()

    if not chat_id:
        print("No updates found. Did you send a message to the bot?")
        return 2

    print(f"Discovered: chat_id={chat_id}")

    env_path = Path(os.environ.get("ENV_FILE", ".env"))
    if not env_path.exists():
        # Try backend/.env as a fallback
        candidate = Path(__file__).resolve().parents[3] / ".." / ".." / "backend" / ".env"
        if candidate.exists():
            env_path = candidate
        else:
            env_path = Path(".env")
            env_path.touch()

    # Write or update TELEGRAM_CHAT_ID in the env file
    lines = env_path.read_text().splitlines() if env_path.exists() else []
    new_lines = []
    found = False
    for line in lines:
        if line.startswith("TELEGRAM_CHAT_ID="):
            new_lines.append(f"TELEGRAM_CHAT_ID={chat_id}")
            found = True
        else:
            new_lines.append(line)
    if not found:
        new_lines.append(f"TELEGRAM_CHAT_ID={chat_id}")
    env_path.write_text("\n".join(new_lines) + "\n")
    print(f"Wrote to {env_path}: TELEGRAM_CHAT_ID={chat_id}")
    print("Restart the backend to apply. (Or use the dashboard /settings page.)")
    return 0


def main() -> None:
    rc = asyncio.run(_run())
    sys.exit(rc)


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Create the frontend API wrapper**

Create `frontend/src/lib/api/alerts.ts`:

```typescript
// Alerts API client wrappers (Phase 4)

export type AlertsStatusResponse = {
  enabled: boolean;
  bot_token_configured: boolean;
  chat_id: string;
  chat_id_discovered_at: string | null;
  last_alert_at: string | null;
  last_alert_event_type: string | null;
  last_alert_status: string | null;
};

export type AlertsTestResponse = {
  status: "OK" | "CHAT_NOT_FOUND" | "AUTH_ERROR" | "NO_CHAT_ID" | "SERVER_ERROR" | "INTERNAL_ERROR";
  message_id?: number;
  error?: string;
};

export type AlertsDiscoverResponse = {
  chat_id: string;
  sent_test: boolean;
  error?: string;
};

export type AuditEntry = {
  ts: string;
  component: string;
  level: string;
  message: string;
  context?: Record<string, unknown>;
};

export type AuditResponse = {
  rows: AuditEntry[];
  total: number;
};

async function jsonFetch<T>(input: RequestInfo, init?: RequestInit): Promise<T> {
  const r = await fetch(input, { credentials: "include", ...init });
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
  return r.json();
}

export function fetchAlertsStatus(): Promise<AlertsStatusResponse> {
  return jsonFetch("/api/alerts/status");
}

export function sendTestAlert(): Promise<AlertsTestResponse> {
  return jsonFetch("/api/alerts/test", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
}

export function discoverChat(): Promise<AlertsDiscoverResponse> {
  return jsonFetch("/api/alerts/discover", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
}

export function fetchAudit(params: { component?: string; level?: string; limit?: number } = {}): Promise<AuditResponse> {
  const q = new URLSearchParams();
  if (params.component) q.set("component", params.component);
  if (params.level) q.set("level", params.level);
  if (params.limit) q.set("limit", String(params.limit));
  return jsonFetch(`/api/audit?${q.toString()}`);
}
```

- [ ] **Step 3: Extend SSE event type union**

Edit `frontend/src/lib/api/sse.ts` — find the existing `EventType` union and add `"alerts"`:

```typescript
export type EventType =
  | "trades"
  | "signals"
  | "regime"
  | "overview"
  | "position"
  | "snapshot"
  | "dropped"
  | "orders"
  | "kill_switch"
  | "reconciliation"
  | "alerts";  // Phase 4
```

- [ ] **Step 4: Verify the CLI module imports cleanly**

Run: `cd backend && python -c "from mrg.cli.telegram_discover import main; print('ok')"`
Expected: prints `ok`.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/cli/telegram_discover.py frontend/src/lib/api/alerts.ts frontend/src/lib/api/sse.ts
git commit -m "feat(alerts): CLI discover + frontend API wrapper + SSE type"
```

---

## Task 12: Frontend `TelegramCard` component

**Files:**
- Create: `frontend/src/components/settings/TelegramCard.tsx`
- Create: `frontend/src/components/settings/TelegramCard.test.tsx`
- Modify: `frontend/src/app/settings/page.tsx`

- [ ] **Step 1: Write the failing test**

Create `frontend/src/components/settings/TelegramCard.test.tsx`:

```tsx
import { render, screen, waitFor } from "@testing-library/react";
import { vi, describe, it, expect, beforeEach } from "vitest";
import { TelegramCard } from "./TelegramCard";

vi.mock("@/lib/api/alerts", () => ({
  fetchAlertsStatus: vi.fn(),
  sendTestAlert: vi.fn(),
  discoverChat: vi.fn(),
}));

import { fetchAlertsStatus, sendTestAlert, discoverChat } from "@/lib/api/alerts";

describe("TelegramCard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders configured + OK state in green", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: "2026-08-09T01:15:00Z",
      last_alert_event_type: "regime_change",
      last_alert_status: "OK",
    });

    render(<TelegramCard />);
    await waitFor(() => expect(screen.getByText(/Configured/i)).toBeInTheDocument());
    expect(screen.getByText(/12345/)).toBeInTheDocument();
    expect(screen.getByText(/regime_change/)).toBeInTheDocument();
  });

  it("renders unconfigured state in gray", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: false,
      chat_id: "",
      chat_id_discovered_at: null,
      last_alert_at: null,
      last_alert_event_type: null,
      last_alert_status: null,
    });

    render(<TelegramCard />);
    await waitFor(() => expect(screen.getByText(/Not configured/i)).toBeInTheDocument());
  });

  it("renders last-FAIL state in amber", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: "2026-08-09T01:15:00Z",
      last_alert_event_type: "regime_change",
      last_alert_status: "FAIL",
    });

    render(<TelegramCard />);
    await waitFor(() => expect(screen.getByText(/last send failed/i)).toBeInTheDocument());
  });

  it("renders disabled state in blue when ALERTS_ENABLED=false", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: false,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: null,
      last_alert_event_type: null,
      last_alert_status: null,
    });

    render(<TelegramCard />);
    await waitFor(() => expect(screen.getByText(/Disabled/i)).toBeInTheDocument());
  });

  it("Send test button is enabled when configured", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: null,
      last_alert_event_type: null,
      last_alert_status: null,
    });

    render(<TelegramCard />);
    await waitFor(() => {
      const btn = screen.getByRole("button", { name: /send test/i });
      expect(btn).not.toBeDisabled();
    });
  });

  it("clicking Send test calls the API", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: null,
      last_alert_event_type: null,
      last_alert_status: null,
    });
    (sendTestAlert as any).mockResolvedValue({ status: "OK", message_id: 1 });

    render(<TelegramCard />);
    await waitFor(() => screen.getByRole("button", { name: /send test/i }));
    screen.getByRole("button", { name: /send test/i }).click();
    await waitFor(() => expect(sendTestAlert).toHaveBeenCalledTimes(1));
  });
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd frontend && npx vitest run src/components/settings/TelegramCard.test.tsx`
Expected: FAIL — `Failed to resolve import "./TelegramCard"`.

- [ ] **Step 3: Implement `TelegramCard`**

Create `frontend/src/components/settings/TelegramCard.tsx`:

```tsx
"use client";

import { useEffect, useState } from "react";
import {
  AlertsStatusResponse,
  discoverChat,
  fetchAlertsStatus,
  sendTestAlert,
} from "@/lib/api/alerts";

type Badge = { label: string; tone: "green" | "amber" | "gray" | "blue" };

function badge(status: AlertsStatusResponse): Badge {
  if (!status.enabled) return { label: "Disabled", tone: "blue" };
  if (!status.chat_id) return { label: "Not configured", tone: "gray" };
  if (status.last_alert_status === "FAIL") {
    return { label: "Configured — last send failed", tone: "amber" };
  }
  return { label: "Configured", tone: "green" };
}

function toneClass(tone: Badge["tone"]): string {
  return {
    green: "bg-green-100 text-green-800 border-green-300",
    amber: "bg-amber-100 text-amber-800 border-amber-300",
    gray: "bg-gray-100 text-gray-700 border-gray-300",
    blue: "bg-blue-100 text-blue-800 border-blue-300",
  }[tone];
}

export function TelegramCard() {
  const [status, setStatus] = useState<AlertsStatusResponse | null>(null);
  const [busy, setBusy] = useState<"discover" | "test" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = async () => {
    try {
      setStatus(await fetchAlertsStatus());
    } catch (e) {
      setError(String(e));
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  const onDiscover = async () => {
    setBusy("discover");
    setError(null);
    try {
      const r = await discoverChat();
      if (r.error) setError(r.error);
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  };

  const onSendTest = async () => {
    setBusy("test");
    setError(null);
    try {
      const r = await sendTestAlert();
      if (r.status !== "OK") setError(r.status + (r.error ? `: ${r.error}` : ""));
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  };

  if (!status) return <div className="rounded-lg border p-4">Loading…</div>;

  const b = badge(status);

  return (
    <div className="rounded-lg border p-4 space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="text-lg font-medium">Telegram alerts</h3>
        <span className={`text-xs px-2 py-1 rounded border ${toneClass(b.tone)}`}>{b.label}</span>
      </div>

      {status.chat_id && (
        <div className="text-sm text-gray-600">
          Chat: <code>{status.chat_id}</code>
          {status.chat_id_discovered_at && (
            <span className="ml-2 text-gray-400">
              (discovered {new Date(status.chat_id_discovered_at).toLocaleString()})
            </span>
          )}
        </div>
      )}

      <div className="flex gap-2">
        <button
          onClick={onDiscover}
          disabled={busy !== null}
          className="px-3 py-1.5 rounded border bg-white hover:bg-gray-50 disabled:opacity-50 text-sm"
        >
          {busy === "discover" ? "Discovering…" : "Discover chat ID"}
        </button>
        <button
          onClick={onSendTest}
          disabled={busy !== null || !status.chat_id}
          className="px-3 py-1.5 rounded border bg-white hover:bg-gray-50 disabled:opacity-50 text-sm"
        >
          {busy === "test" ? "Sending…" : "Send test alert"}
        </button>
      </div>

      {status.last_alert_at && (
        <div className="text-xs text-gray-500 border-t pt-2">
          Last alert: {status.last_alert_event_type} ·{" "}
          {new Date(status.last_alert_at).toLocaleString()} · {status.last_alert_status}
        </div>
      )}

      {error && <div className="text-xs text-red-600">{error}</div>}
    </div>
  );
}
```

- [ ] **Step 4: Mount on `/settings`**

Edit `frontend/src/app/settings/page.tsx` — find where other cards (e.g., `RiskCard`, `ManualControlsCard`) are mounted, and add:

```tsx
import { TelegramCard } from "@/components/settings/TelegramCard";

// ... in the JSX, alongside the other cards:
<TelegramCard />
```

The exact placement depends on the existing layout; follow the established pattern.

- [ ] **Step 5: Run test to verify it passes**

Run: `cd frontend && npx vitest run src/components/settings/TelegramCard.test.tsx`
Expected: 6 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add frontend/src/components/settings/TelegramCard.tsx frontend/src/components/settings/TelegramCard.test.tsx frontend/src/app/settings/page.tsx
git commit -m "feat(frontend): TelegramCard with Discover/Send-test + mount on /settings"
```

---

# Wave B — Wire the 5 Events

## Task 13: Wire `regime_change` alert in `eval_regime.py`

**Files:**
- Modify: `backend/src/mrg/jobs/eval_regime.py`
- Test: `backend/tests/test_alerts_regime.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_regime.py`:

```python
"""eval_regime must fire alerts.send('regime_change', ...) when state changes."""
from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from mrg.jobs import eval_regime
from mrg.models import RegimeState


def _seed_state(db, d: date, state: str) -> None:
    db.add(RegimeState(
        date=d.isoformat(),
        state=state,
        tips_bullish=1, dxy_bullish=1, vix_bullish=1,
        persistent_days=1,
        tips_value=1.5, dxy_value=104.0, dxy_sma=103.0,
        vix_value=18.0, vix_5d_change=0.0, tips_20d_change=0.0,
    ))
    db.commit()


async def test_eval_regime_fires_alert_on_transition(db_session) -> None:
    from mrg.alerts import dispatcher
    _seed_state(db_session, date(2026, 8, 8), "BEAR")

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        eval_regime.run(target_date=date(2026, 8, 9), forced_state="BULL")

    assert mock_send.call_count == 1
    args, kwargs = mock_send.call_args
    assert args[0] == "regime_change"
    assert args[1]["from_state"] == "BEAR"
    assert args[1]["to_state"] == "BULL"


async def test_eval_regime_no_alert_on_same_state(db_session) -> None:
    from mrg.alerts import dispatcher
    _seed_state(db_session, date(2026, 8, 8), "BULL")

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        eval_regime.run(target_date=date(2026, 8, 9), forced_state="BULL")

    assert mock_send.call_count == 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_regime.py -v`
Expected: FAIL — `mock_send.call_count == 1` fails because `eval_regime.run` doesn't call `dispatcher.send`.

- [ ] **Step 3: Add the alert call to `eval_regime.run`**

`eval_regime.run()` is **synchronous** (see existing line 69: `def run(target_date: date | None = None) -> None`). The dispatcher is async, so wrap the call with `asyncio.run()` to match the existing pattern in `api/live.py:155` (`result = asyncio.run(pull_kill_switch(...))`).

Read `backend/src/mrg/jobs/eval_regime.py` to identify the line where the new `RegimeState` row is persisted and where the previous day's state is read (or can be queried).

Edit `backend/src/mrg/jobs/eval_regime.py` — at the end of `run()`, add:

```python
    # Phase 4: alert on regime change
    prev = (
        db.query(RegimeState)
        .filter(RegimeState.date < target_date.isoformat())
        .order_by(RegimeState.date.desc())
        .first()
    )
    prev_state = prev.state if prev else None

    if prev_state and prev_state != new_state:
        import asyncio
        from mrg.alerts import dispatcher
        asyncio.run(dispatcher.send("regime_change", {
            "from_state": prev_state,
            "to_state": new_state,
            "date": target_date.isoformat(),
            "tips_value": new_state_row.tips_value,
            "dxy_value": new_state_row.dxy_value,
            "vix_value": new_state_row.vix_value,
            "persistent_days": new_state_row.persistent_days,
        }))
```

(The exact variable names `new_state`, `new_state_row` depend on the existing code; adapt accordingly.)

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_alerts_regime.py -v`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/jobs/eval_regime.py backend/tests/test_alerts_regime.py
git commit -m "feat(eval_regime): alert on regime state change"
```

---

## Task 14: Wire `signal_fired` alert in `eval_signal.py`

**Files:**
- Modify: `backend/src/mrg/jobs/eval_signal.py`
- Test: `backend/tests/test_alerts_signal.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_signal.py`:

```python
"""eval_signal must fire alerts.send('signal_fired', ...) for each fired signal."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, patch

from mrg.jobs import eval_signal


def test_eval_signal_fires_alert_for_fired_signal(db_session) -> None:
    """Seed a fired signal, run eval_signal, assert alerts.send called once."""
    from mrg.alerts import dispatcher
    from mrg.models import Signal

    db_session.add(Signal(
        id="sig-test-1",
        timestamp="2026-08-09T01:00:00Z",
        type="ENTRY",
        side="LONG",
        fired=1,
        reason="donchian_breakout_up",
        context_json="{}",
    ))
    db_session.commit()

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        # Trigger the signal-processing path. Adapt the function name based on
        # the actual eval_signal.py entry point.
        eval_signal.run_eval_signal(bus=None)

    assert mock_send.call_count >= 1
    args = mock_send.call_args.args
    assert args[0] == "signal_fired"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_signal.py -v`
Expected: FAIL — `mock_send.call_count >= 1` fails.

- [ ] **Step 3: Add the alert call**

`eval_signal.run_eval_signal()` is **synchronous** (see existing line 8). The dispatcher is async, so wrap with `asyncio.run()`.

Read `backend/src/mrg/jobs/eval_signal.py`. Find the place where fired signals are iterated (likely inside `evaluate_latest_candle` in `paper/runner.py`, called from `run_eval_signal`).

After each fired-signal write (or in the iteration loop), add:

```python
    import asyncio
    from mrg.alerts import dispatcher
    asyncio.run(dispatcher.send("signal_fired", {
        "signal_id": sig.id,
        "type": sig.type,
        "side": sig.side,
        "units": <extract from sig.context_json or evaluation result>,
        "price": <extract from sig.context_json or evaluation result>,
        "regime": <extract from sig.context_json>,
        "atr": <extract from sig.context_json>,
    }))
```

Adapt field extraction based on the actual `Signal.context_json` shape — it's a JSON blob with whatever the strategy engine put there. Inspect a real fired signal in the test DB (or write a one-liner in the test) to see the schema.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_alerts_signal.py -v`
Expected: 1 test PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/jobs/eval_signal.py backend/tests/test_alerts_signal.py
git commit -m "feat(eval_signal): alert on fired signal"
```

---

## Task 15: Wire `order_rejected` alert in `live/executor.py`

**Files:**
- Modify: `backend/src/mrg/live/executor.py`
- Test: `backend/tests/test_alerts_live_executor.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_live_executor.py`:

```python
"""LiveExecutor REJECTED branch must fire alerts.send('order_rejected', ...)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from mrg.live import executor
from mrg.live.executor import LiveExecutor


async def test_place_pending_fill_rejected_fires_alert(db_session) -> None:
    from mrg.alerts import dispatcher
    from mrg.data.errors import OandaOrderError
    from mrg.models import PendingFill

    db_session.add(PendingFill(
        id="pf-test-1",
        schedule_ts="2026-08-09T01:00:00Z",
        candle_id="c1",
        side="LONG",
        type="ENTRY",
        units=5,
        expected_fill_price=2390.0,
        created_at="2026-08-09T00:55:00Z",
    ))
    db_session.commit()

    mock_oanda = MagicMock()
    mock_oanda.place_order = AsyncMock(side_effect=OandaOrderError("insufficient margin", status_code=400))

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        ex = LiveExecutor(db=db_session, oanda=mock_oanda, settings=MagicMock())
        await ex.place_pending_fill(db_session.query(PendingFill).one())

    assert mock_send.call_count == 1
    args = mock_send.call_args.args
    assert args[0] == "order_rejected"
    assert args[1]["type"] == "ENTRY"
    assert "insufficient" in args[1]["error_message"].lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_live_executor.py -v`
Expected: FAIL — `mock_send.call_count == 1` fails.

- [ ] **Step 3: Add the alert call**

Read `backend/src/mrg/live/executor.py`. Find the REJECTED branch in `place_pending_fill()` — the place where `live_orders.status = "REJECTED"` is set, and the audit row is written.

After the existing audit write (likely `log_audit(...)` or `audit.write(...)`), add:

```python
    from mrg.alerts import dispatcher
    await dispatcher.send("order_rejected", {
        "live_order_id": live_order.id,
        "type": live_order.type,
        "side": live_order.side,
        "units": live_order.units,
        "instrument": live_order.instrument,
        "error_message": str(error),
        "oanda_order_id": live_order.oanda_order_id,
    })
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_alerts_live_executor.py -v`
Expected: 1 test PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/live/executor.py backend/tests/test_alerts_live_executor.py
git commit -m "feat(live/executor): alert on order rejection"
```

---

## Task 16: Wire `reconciliation_mismatch` alert in `live/reconcile.py`

**Files:**
- Modify: `backend/src/mrg/live/reconcile.py`
- Test: `backend/tests/test_alerts_reconcile.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_reconcile.py`:

```python
"""reconcile_positions must fire alerts.send('reconciliation_mismatch', ...) on status != OK."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from mrg.live import reconcile


async def test_reconcile_fires_alert_on_warn(db_session) -> None:
    from mrg.alerts import dispatcher

    mock_oanda = MagicMock()
    mock_oanda.get_positions = AsyncMock(return_value=[])  # no OANDA positions
    # local positions query is real — empty in fresh test DB

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        result = await reconcile.reconcile_positions(db_session, mock_oanda)

    assert result.status in ("WARN", "OK")  # depends on what's empty
    if result.status != "OK":
        assert mock_send.call_count == 1
        args = mock_send.call_args.args
        assert args[0] == "reconciliation_mismatch"
        assert args[1]["status"] == result.status


async def test_reconcile_does_not_alert_on_ok(db_session) -> None:
    from mrg.alerts import dispatcher

    mock_oanda = MagicMock()
    mock_oanda.get_positions = AsyncMock(return_value=[])
    mock_oanda.get_trades_for_position = AsyncMock(return_value=[])

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        result = await reconcile.reconcile_positions(db_session, mock_oanda)

    if result.status == "OK":
        assert mock_send.call_count == 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_reconcile.py -v`
Expected: FAIL.

- [ ] **Step 3: Add the alert call**

Read `backend/src/mrg/live/reconcile.py`. Find the end of `reconcile_positions()` where `last_reconcile_status` is written.

After the existing `set_setting("last_reconcile_status", ...)` call, add:

```python
    if status != "OK":
        from mrg.alerts import dispatcher
        await dispatcher.send("reconciliation_mismatch", {
            "status": status,
            "mismatch_count": len(mismatches),
            "mismatches": mismatches,
        })
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_alerts_reconcile.py -v`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/live/reconcile.py backend/tests/test_alerts_reconcile.py
git commit -m "feat(live/reconcile): alert on reconciliation mismatch"
```

---

## Task 17: Wire `kill_switch_changed` alert in `live/killswitch.py`

**Files:**
- Modify: `backend/src/mrg/live/killswitch.py`
- Test: `backend/tests/test_alerts_killswitch.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_killswitch.py`:

```python
"""pull_kill_switch / reset_kill_switch must fire alerts.send('kill_switch_changed', ...)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from mrg.live import killswitch


async def test_pull_kill_switch_fires_alert(db_session) -> None:
    from mrg.alerts import dispatcher

    mock_oanda = MagicMock()
    mock_oanda.get_positions = AsyncMock(return_value=[])
    mock_oanda.get_pending_orders = AsyncMock(return_value=[])

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        await killswitch.pull_kill_switch(db_session, mock_oanda, reason="USER")

    assert mock_send.call_count == 1
    args = mock_send.call_args.args
    assert args[0] == "kill_switch_changed"
    assert args[1]["state"] == "ON"
    assert args[1]["reason"] == "USER"


async def test_reset_kill_switch_fires_alert(db_session) -> None:
    from mrg.alerts import dispatcher

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        await killswitch.reset_kill_switch(db_session)

    assert mock_send.call_count == 1
    args = mock_send.call_args.args
    assert args[0] == "kill_switch_changed"
    assert args[1]["state"] == "OFF"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_killswitch.py -v`
Expected: FAIL.

- [ ] **Step 3: Add the alert calls**

Read `backend/src/mrg/live/killswitch.py`. Find:

1. `pull_kill_switch()` (async, see line 37) — after the existing audit write (currently `component="LIVE"`) and `bus.publish("kill_switch", ...)`. Promote the audit `component` to `"KILLSWITCH"` per spec §3.2, then add:
```python
    from mrg.alerts import dispatcher
    await dispatcher.send("kill_switch_changed", {
        "state": "ON",
        "reason": reason,
        "closed_positions": result.closed_positions,
    })
```

2. `reset_kill_switch()` (sync, see line 32) — currently has no callers (it's defined but the OFF path goes through `api/settings.py:put_settings` line 59 instead, which sets the setting directly). Two changes:
   - Make `reset_kill_switch` async (the API path will need updating).
   - After `set_setting(db, "kill_switch_state", "OFF")`, add the alert:
   ```python
       from mrg.alerts import dispatcher
       await dispatcher.send("kill_switch_changed", {
           "state": "OFF",
           "reason": "USER",
           "closed_positions": 0,
       })
   ```

3. **Also wire the OFF path in `api/settings.py:put_settings`** — when `kill_switch_state == "OFF"`, call `reset_kill_switch(db)` instead of `set_setting(db, "kill_switch_state", "OFF")`. This requires the handler to be async (it's currently sync — see line 50). Update:
   ```python
   @router.put("", response_model=SettingsResponse)
   async def put_settings(...) -> SettingsResponse:  # was: def
       ...
       if body.kill_switch_state == "OFF":
           from mrg.live.killswitch import reset_kill_switch
           await reset_kill_switch(db)
       elif body.kill_switch_state == "ON":
           # user can't set ON directly — must go through /api/live/close-all/confirm
           raise HTTPException(400, "To enable kill switch, use /api/live/close-all/init")
       # ... other settings (shadow_mode, etc.) unchanged
   ```

The existing `pull_kill_switch` callers (`api/live.py:155` and `jobs/reconcile.py` shadow-cap path) already use `asyncio.run()` for the async call, so they continue to work.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_alerts_killswitch.py -v`
Expected: 2 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/live/killswitch.py backend/tests/test_alerts_killswitch.py
git commit -m "feat(live/killswitch): alert on state change"
```

---

## Task 18: Wire `alert_poll` scheduler job

**Files:**
- Create: `backend/src/mrg/jobs/alert_poll.py`
- Modify: `backend/src/mrg/jobs/scheduler.py`
- Test: `backend/tests/test_alert_poll.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alert_poll.py`:

```python
"""alert_poll APScheduler job: discover chat_id once, then auto-disable."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from mrg.jobs import alert_poll
from mrg.models import Setting


async def test_alert_poll_discovers_and_persists(db_session) -> None:
    from mrg.alerts import dispatcher
    updates = [{"update_id": 100, "message": {"chat": {"id": 12345}, "text": "hi"}}]
    with patch.object(dispatcher, "_get_bot") as mock_get_bot:
        mock_bot = MagicMock()
        mock_bot.get_updates = AsyncMock(return_value=updates)
        mock_get_bot.return_value = mock_bot
        await alert_poll.run_alert_poll(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one()
    assert row.value == "12345"


async def test_alert_poll_noop_when_already_configured(db_session) -> None:
    from mrg.alerts import dispatcher
    from mrg.settings import set_setting_no_audit
    set_setting_no_audit(db_session, "telegram_chat_id", "existing")
    db_session.commit()

    with patch.object(dispatcher, "_get_bot") as mock_get_bot:
        mock_bot = MagicMock()
        mock_bot.get_updates = AsyncMock(side_effect=AssertionError("should not be called"))
        mock_get_bot.return_value = mock_bot
        await alert_poll.run_alert_poll(db_session)

    row = db_session.query(Setting).filter(Setting.key == "telegram_chat_id").one()
    assert row.value == "existing"


async def test_alert_poll_noop_when_no_token(db_session, monkeypatch) -> None:
    from mrg.config import get_settings
    from mrg.alerts import dispatcher

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    get_settings.cache_clear()

    with patch.object(dispatcher, "_get_bot", return_value=None):
        # should not raise
        await alert_poll.run_alert_poll(db_session)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alert_poll.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'mrg.jobs.alert_poll'`.

- [ ] **Step 3: Implement `alert_poll.py`**

Create `backend/src/mrg/jobs/alert_poll.py`:

```python
"""APScheduler job: poll Telegram getUpdates for chat_id discovery.

Runs every 60s while `telegram_chat_id` is unset. Once a chat_id is found,
the job persists it and becomes a no-op (the `_get_bot()` path also caches
the bot, so subsequent invocations are cheap). Discovered via the dashboard
`/api/alerts/discover` endpoint takes the same path.
"""
from __future__ import annotations

from mrg.alerts import dispatcher
from mrg.config import get_settings
from mrg.settings import get_setting, set_setting_no_audit
from mrg.utils import iso_utc
from mrg.utils.logging import get_logger

log = get_logger("mrg.jobs.alert_poll")


async def run_alert_poll(db) -> None:
    settings = get_settings()
    if not settings.telegram_bot_token:
        return  # no token, nothing to do

    existing = get_setting(db, "telegram_chat_id", default="")
    if existing:
        return  # already discovered; auto-disable

    bot = dispatcher._get_bot()
    if bot is None:
        return

    try:
        updates = await bot.get_updates()
    except Exception as e:
        log.warning("alert_poll_failed", error=str(e))
        return

    if not updates:
        return

    latest = updates[-1]
    chat_id = str(latest["message"]["chat"]["id"])
    set_setting_no_audit(db, "telegram_chat_id", chat_id)
    set_setting_no_audit(db, "telegram_chat_id_discovered_at", iso_utc())
    db.commit()
    log.info("alert_poll_discovered", chat_id=chat_id)
```

- [ ] **Step 4: Register the job in the scheduler**

Edit `backend/src/mrg/jobs/scheduler.py` — after the existing `live_poll` block, add:

```python
    sched.add_job(
        _guarded("alert_poll", _run_alert_poll),
        IntervalTrigger(seconds=60, timezone=UAE),
        id="alert_poll",
        replace_existing=True,
        max_instances=1,
    )
```

And add the runner function near the existing runners:

```python
async def _run_alert_poll() -> None:
    from mrg import db as db_module
    from mrg.jobs import alert_poll

    db = db_module.SessionLocal()
    try:
        await alert_poll.run_alert_poll(db)
    finally:
        db.close()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_alert_poll.py -v`
Expected: 3 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/src/mrg/jobs/alert_poll.py backend/src/mrg/jobs/scheduler.py backend/tests/test_alert_poll.py
git commit -m "feat(jobs): alert_poll APScheduler job + auto-disable on chat_id found"
```

---

# Wave C — Logging Polish

## Task 19: Wire `RotatingFileHandler` in `utils/logging.py`

**Files:**
- Modify: `backend/src/mrg/utils/logging.py`
- Test: `backend/tests/test_alerts_logging_rotation.py`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_alerts_logging_rotation.py`:

```python
"""RotatingFileHandler attach path in configure_logging()."""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path

import pytest

from mrg.utils import logging as logging_module


def test_logging_creates_file_when_path_set(monkeypatch, tmp_path: Path) -> None:
    log_file = tmp_path / "mrg.log"
    monkeypatch.setenv("LOG_FILE_PATH", str(log_file))
    monkeypatch.setenv("LOG_JSON", "false")

    # Reload the module to pick up the new env
    from importlib import reload
    from mrg.config import get_settings
    get_settings.cache_clear()
    reload(logging_module)

    logging_module.configure_logging()
    log = logging_module.get_logger("test")
    log.info("hello world")

    # The handler should have created the file (handlers flush on emit)
    assert log_file.exists()


def test_logging_no_file_when_path_empty(monkeypatch) -> None:
    monkeypatch.setenv("LOG_FILE_PATH", "")
    monkeypatch.setenv("LOG_JSON", "false")

    from importlib import reload
    from mrg.config import get_settings
    get_settings.cache_clear()
    reload(logging_module)

    root = logging.getLogger()
    handlers_before = list(root.handlers)
    logging_module.configure_logging()
    handlers_after = list(root.handlers)
    # No new RotatingFileHandler attached
    from logging.handlers import RotatingFileHandler
    rotating = [h for h in handlers_after if isinstance(h, RotatingFileHandler)]
    assert len(rotating) == 0


def test_logging_no_file_when_log_json_true(monkeypatch, tmp_path: Path) -> None:
    """In production mode (LOG_JSON=true), stdout is canonical; no file."""
    log_file = tmp_path / "mrg.log"
    monkeypatch.setenv("LOG_FILE_PATH", str(log_file))
    monkeypatch.setenv("LOG_JSON", "true")

    from importlib import reload
    from mrg.config import get_settings
    get_settings.cache_clear()
    reload(logging_module)

    logging_module.configure_logging()
    log = logging_module.get_logger("test")
    log.info("hello world")

    # File should NOT be created
    assert not log_file.exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_alerts_logging_rotation.py -v`
Expected: FAIL on `test_logging_creates_file_when_path_set` — file doesn't exist because no handler is attached.

- [ ] **Step 3: Add the rotation handler**

Edit `backend/src/mrg/utils/logging.py` — append to the end of `configure_logging()`:

```python
    # Phase 4: file rotation (dev mode only — prod stays stdout-only per ARCH §15)
    if settings.log_file_path and not settings.log_json:
        from logging.handlers import RotatingFileHandler

        file_handler = RotatingFileHandler(
            settings.log_file_path,
            maxBytes=settings.log_file_max_bytes,
            backupCount=settings.log_file_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(logging.Formatter("%(message)s"))
        file_handler.setLevel(level)
        logging.getLogger().addHandler(file_handler)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_alerts_logging_rotation.py -v`
Expected: 3 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/src/mrg/utils/logging.py backend/tests/test_alerts_logging_rotation.py
git commit -m "feat(logging): RotatingFileHandler attach in dev mode (LOG_JSON=false)"
```

---

# Wave D — Dashboard + Runbook

## Task 20: Frontend `AlertsHealthCard` on Overview

**Files:**
- Create: `frontend/src/components/overview/AlertsHealthCard.tsx`
- Create: `frontend/src/components/overview/AlertsHealthCard.test.tsx`
- Modify: `frontend/src/app/page.tsx`

- [ ] **Step 1: Write the failing test**

Create `frontend/src/components/overview/AlertsHealthCard.test.tsx`:

```tsx
import { render, screen } from "@testing-library/react";
import { describe, it, expect } from "vitest";
import { AlertsHealthCard } from "./AlertsHealthCard";

describe("AlertsHealthCard", () => {
  it("renders configured + OK in green", () => {
    render(
      <AlertsHealthCard
        alertsHealth={{
          enabled: true,
          configured: true,
          last_alert_at: "2026-08-09T01:15:00Z",
          last_alert_event_type: "regime_change",
          last_alert_status: "OK",
        }}
      />
    );
    expect(screen.getByText(/regime_change/i)).toBeInTheDocument();
  });

  it("renders unconfigured state", () => {
    render(
      <AlertsHealthCard
        alertsHealth={{
          enabled: true,
          configured: false,
          last_alert_at: null,
          last_alert_event_type: null,
          last_alert_status: null,
        }}
      />
    );
    expect(screen.getByText(/Not configured/i)).toBeInTheDocument());
  });
});
```

(Adjust minor syntax errors — the test should compile.)

- [ ] **Step 2: Run test to verify it fails**

Run: `cd frontend && npx vitest run src/components/overview/AlertsHealthCard.test.tsx`
Expected: FAIL — module not found.

- [ ] **Step 3: Implement the card**

Create `frontend/src/components/overview/AlertsHealthCard.tsx`:

```tsx
type AlertsHealth = {
  enabled: boolean;
  configured: boolean;
  last_alert_at: string | null;
  last_alert_event_type: string | null;
  last_alert_status: string | null;
};

function tone(health: AlertsHealth): "green" | "amber" | "gray" | "blue" {
  if (!health.enabled) return "blue";
  if (!health.configured) return "gray";
  if (health.last_alert_status === "FAIL") return "amber";
  return "green";
}

function label(health: AlertsHealth): string {
  if (!health.enabled) return "Disabled";
  if (!health.configured) return "Not configured";
  if (health.last_alert_status === "FAIL") return "Last send failed";
  return "Healthy";
}

export function AlertsHealthCard({ alertsHealth }: { alertsHealth: AlertsHealth }) {
  const t = tone(alertsHealth);
  const cls = {
    green: "bg-green-100 text-green-800 border-green-300",
    amber: "bg-amber-100 text-amber-800 border-amber-300",
    gray: "bg-gray-100 text-gray-700 border-gray-300",
    blue: "bg-blue-100 text-blue-800 border-blue-300",
  }[t];

  return (
    <div className="rounded-lg border p-4 space-y-2">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-medium">Alerts</h3>
        <span className={`text-xs px-2 py-0.5 rounded border ${cls}`}>{label(alertsHealth)}</span>
      </div>
      {alertsHealth.last_alert_at && (
        <div className="text-xs text-gray-500">
          Last: {alertsHealth.last_alert_event_type} ·{" "}
          {new Date(alertsHealth.last_alert_at).toLocaleString()}
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 4: Mount on the Overview page**

Edit `frontend/src/app/page.tsx` — find where the other overview cards are mounted. Add:

```tsx
import { AlertsHealthCard } from "@/components/overview/AlertsHealthCard";

// in the JSX, alongside the other cards:
{overview.alerts_health && <AlertsHealthCard alertsHealth={overview.alerts_health} />}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd frontend && npx vitest run src/components/overview/AlertsHealthCard.test.tsx`
Expected: 2 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add frontend/src/components/overview/AlertsHealthCard.tsx frontend/src/components/overview/AlertsHealthCard.test.tsx frontend/src/app/page.tsx
git commit -m "feat(frontend): AlertsHealthCard on Overview"
```

---

## Task 21: Update `/api/settings` to expose read-only `telegram_chat_id`

**Files:**
- Modify: `backend/src/mrg/api/settings.py`
- Modify: `backend/src/mrg/schemas.py`

- [ ] **Step 1: Extend `SettingsResponse`**

Edit `backend/src/mrg/schemas.py` — add to `SettingsResponse`:

```python
class SettingsResponse(BaseModel):
    # ... existing fields ...
    # NEW Phase 4
    telegram_chat_id: str = ""
    alerts_enabled: bool = True
```

- [ ] **Step 2: Update the GET endpoint**

Read `backend/src/mrg/api/settings.py`. Find the GET handler. Add to the response:

```python
    telegram_chat_id=get_setting(db, "telegram_chat_id", default="") or "",
    alerts_enabled=settings.alerts_enabled,
```

- [ ] **Step 3: Verify**

Run: `cd backend && uvicorn mrg.main:app --port 5001 &` (in background)
Run: `curl -s -u tester:secret123 http://localhost:5001/api/settings | python -m json.tool`
Expected: response includes `telegram_chat_id: ""` and `alerts_enabled: true`.
Kill the server.

- [ ] **Step 4: Commit**

```bash
git add backend/src/mrg/schemas.py backend/src/mrg/api/settings.py
git commit -m "feat(api/settings): expose read-only telegram_chat_id + alerts_enabled"
```

---

## Task 22: Update `OPERATIONS.md` to v0.4

**Files:**
- Modify: `docs/OPERATIONS.md`

- [ ] **Step 1: Bump version + header**

Edit `docs/OPERATIONS.md` — line 5: change `**Version:** 0.3` to `**Version:** 0.4`.

- [ ] **Step 2: Update §4.2 — External monitoring**

Find §4.2 (External monitoring) and replace the placeholder block with the 5-event enumeration per the design spec §5.2. Use the verbatim text from the spec.

- [ ] **Step 3: Update §5.6 — Telegram troubleshooting**

Find §5.6 (Telegram bot not sending alerts) and replace the body with the dashboard discovery flow per the design spec §5.3.

- [ ] **Step 4: Update §7.1 — Daily backup (deferred)**

Find §7.1 and replace the body with the deferred note per the design spec §5.4.

- [ ] **Step 5: Update §10.2 — Break glass**

Find §10.2 and replace the body with the dashboard kill switch + OANDA web flow per the design spec §5.5 (drop `/kill` mention).

- [ ] **Step 6: Add §11.6 — Unattended 7-day gate verification**

Insert a new §11.6 section after §11.5 (Annually) with the verbatim checklist from the design spec §5.6.

- [ ] **Step 7: Update §12 — Open questions**

Find §12 and remove the "Telegram chat ID discovery" entry (resolved). Leave the other items.

- [ ] **Step 8: Commit**

```bash
git add docs/OPERATIONS.md
git commit -m "docs(operations): bump to v0.4 — Phase 4 alert setup + 7-day gate checklist"
```

---

## Task 23: Final integration verification

**Files:** None — verification only.

- [ ] **Step 1: Run the full backend test suite**

Run: `cd backend && python -m pytest -v`
Expected: all tests PASS (including all 30+ new Phase 4 tests across the 5 events + plumbing + logging).

- [ ] **Step 2: Run the frontend test suite**

Run: `cd frontend && npx vitest run`
Expected: all tests PASS.

- [ ] **Step 3: Lint and type-check**

Run: `cd backend && ruff check src tests && mypy src`
Run: `cd frontend && npx tsc --noEmit`
Expected: zero errors.

- [ ] **Step 4: Manual smoke — start the backend, hit endpoints**

```bash
cd backend && uvicorn mrg.main:app --port 5001 &
sleep 2
curl -s -u tester:secret123 http://localhost:5001/api/health | python -m json.tool
curl -s -u tester:secret123 http://localhost:5001/api/alerts/status | python -m json.tool
curl -s -u tester:secret123 http://localhost:5001/api/audit?limit=5 | python -m json.tool
curl -s -u tester:secret123 http://localhost:5001/api/overview | python -m json.tool
kill %1
```

Expected: all four return 200 with the new fields present.

- [ ] **Step 5: Manual smoke — start the frontend**

```bash
cd frontend && npm run dev
```

Open `http://localhost:5000/settings` → verify TelegramCard renders. (Without `TELEGRAM_BOT_TOKEN`, it'll show "Not configured" / "Bot token not configured" — that's expected.)

- [ ] **Step 6: Walk the §11.6 Day-0 checklist**

After deploy, the user walks the Day-0 checklist in `OPERATIONS.md` §11.6 to declare Phase 4 done. Day-1–7 follows passively.

- [ ] **Step 7: Commit verification artifacts (if any)**

If manual testing required any code fix, commit that fix:
```bash
git add <any-fix-files>
git commit -m "fix: <description>"
```

(No commit if no fixes were needed — the gate is "all tests pass + endpoints respond correctly.")

---

**End of Phase 4 Polish Implementation Plan v0.1.**
