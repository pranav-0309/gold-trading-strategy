# AGENTS.md — gold-trading-strategy

Monorepo: `backend/` (FastAPI, Python ≥3.12, `uv`) + `frontend/` (React 19 + TS + Vite + Tailwind v4). No CI workflows; verify locally. Full manual QA in `docs/operations/testing-guide.md`; broker ground truth in `docs/operations/broker-facts.md`. Start at `docs/agent/README.md` for the architecture/task map; `docs/README.md` indexes every doc. When a change alters behaviour or the file map, follow `docs/agent/updating-guide.md` and update the living docs in the same commit.

## Backend (`backend/`)

- Setup/run (from `backend/`): `uv sync --group dev`, then `uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload`
- Verify: `uv run pytest -q` · `uv run ruff check app tests` · `uv run ruff format --check app` · `uv run mypy app` (strict, `files=["app"]`)
- Entry: `app/main.py` — `create_app()` + `lifespan` wires everything; single `AppContext` on `app.state.ctx`. Routers in `app/api/`.
- Settings: `app/settings.py` via pydantic-settings from `backend/.env`. Empty string = unset; unknown keys ignored. **Restart backend after any `.env` change.**
- Tests: `asyncio_mode = "auto"` — no async decorators, no `event_loop` fixture. `tests/conftest.py` is foundation-owned — **never edit it**; define extra fixtures locally. `test_db` is function-scoped, unique DB per session, **skips (not fails)** if MongoDB unreachable.
- DB: MongoDB `mongodb://localhost:27017`, db `gold_trading`. Indexes auto-created on boot (`ensure_indexes`) — no migrations.
- Useful scripts: `uv run python scripts/<name>.py` — `verify_env.py`, `broker_history_depth.py`, `run_pipeline_once.py` (needs `AI_GATEWAY_API_KEY`), `live_dry_run.py`, `seed_recent_history.py` / `pull_full_history.py`, `check_dxy_symbol.py`.

## Frontend (`frontend/`)

- Run: `npm install` once, then `npm run dev` (→ `http://localhost:5173`). `npm run build` = `tsc -b && vite build`; `npm run lint` = `oxlint`. **Restart `npm run dev` after editing `frontend/.env`** (Vite bakes env).
- Env: `VITE_API_BASE_URL` + `VITE_WS_URL`, both `http://localhost:8000`.
- Contract: `src/api/contract.ts` is the **single source of truth** — components must only import types from there. Views: `LiveView / BacktestView / AuditView / SettingsView` + `LoginView`; state in `src/store/*.ts` (zustand); alias `@` → `src/`.
- Auth: `Authorization: Bearer <token>` on REST, `?token=` on `/ws/stream` (close `4401` without token).

## Domain gotchas (do not "fix")

- Symbols are exact: gold is `XAUUSD-VIP` (plain `XAUUSD` does not exist); DXY is `USDX.` — **trailing dot significant** (`USDX`/`DX` are different instruments).
- MT5 Python package is **Windows-only**; terminal at `C:\Program Files\MetaTrader 5\terminal64.exe`. `(-10005, 'IPC timeout')` = terminal mid-update → wait/restart terminal, retry with backoff.
- Boot: missing gold symbol = fatal; any other broker failure = degraded mode (API serves DB data, `/health/ready` reports it).
- Single-flight by design → `409`: one backtest at a time (`BacktestRunner.has_active`), one pipeline run at a time. No concurrency knob.
- Quiet loop is often correct: rollover (17:00–18:00 New York, i.e. 21:00–22:00 GMT in US summer and 22:00–23:00 GMT in US winter), Friday cutoff, and calendar news windows block entries by design.
- Config granularity: risk config resolves per trade (edits apply to next trade); scheduler cutoffs + lifecycle trailing/weekend resolve once at wiring (need restart). Exception — `RiskConfig.allowLongs` / `counterTrendEnabled` overlay `StrategyParams.allow_longs` / `counter_trend_enabled` **per scan** (`LiveScheduler._resolve_strategy_params`; lands on the next M15 close, ≤~35 s after the save, no restart). Never re-declare `WEEKEND_FLAT`/`FRIDAY_CUTOFF` in `Settings` — read `RiskConfig`. Live and backtest both use `StrategyParams()` defaults for parity.
- `services/pipeline` pulls `langgraph` transitively — `app.live` and `main.py` top level must **lazily import** it (see `_pipeline_busy`, `_pipeline_runner`).
- Ruff line-length 100, target `py312`; MT5 import alias is `mt5`. Never commit `.env`, tokens, or passwords.
