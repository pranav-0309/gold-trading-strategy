# Agent guide — start here

A reading path and routing table for an AI coding agent working on this repo. The goal is that you
do not have to rediscover the system from source on every task.

`AGENTS.md` at the repo root is authoritative for rules and commands. These docs add the map and the
domain knowledge. When a doc and the code disagree, **the code is right** — fix the doc as part of
your change.

## 1. Ten-minute onboarding

| Order | File | Why |
|---|---|---|
| 1 | [`../../AGENTS.md`](../../AGENTS.md) | Repo rules, commands, domain gotchas |
| 2 | [`../README.md`](../README.md) | What every document is (living vs dated) |
| 3 | [`architecture.md`](architecture.md) | Processes, folders, wiring, live/backtest flows, "where to change what" |
| 4 | [`glossary.md`](glossary.md) | Decode logs, DB rows, reasons, statistics |
| 5 | Your task's row in §2 below | The detailed guide |
| 6 | [`updating-guide.md`](updating-guide.md) | Before you edit: what must be updated with the code |

Do not read all guides end to end for a small task. Read the architecture map, then the one
domain guide you need.

### Freshness

Bump the row(s) you re-checked against code as part of your change.

| Doc | Last verified |
|---|---|
| [`architecture.md`](architecture.md) | 2026-10-26 |
| [`strategy.md`](strategy.md) | 2026-10-26 |
| [`backtesting.md`](backtesting.md) | 2026-10-26 |
| [`data-and-api.md`](data-and-api.md) | 2026-10-26 |
| [`workflows.md`](workflows.md) | 2026-10-26 |
| [`glossary.md`](glossary.md) | 2026-10-26 |
| [`updating-guide.md`](updating-guide.md) | 2026-10-25 |

## 2. Task routing

| Task | Read | Primary code |
|---|---|---|
| Change an entry rule / detector behaviour | [`strategy.md`](strategy.md) §5, [`workflows.md`](workflows.md) §3 | `backend/app/strategy/detector.py`, `params.py` |
| Add or retune a strategy parameter | [`strategy.md`](strategy.md) §4, §6 | `backend/app/strategy/params.py` |
| Change exits, stops, sizing or risk gates | [`strategy.md`](strategy.md) §2, §6 | `backend/app/risk/engine.py`, `trailing.py`, `params.py`, `backend/app/live/lifecycle.py` |
| Change the method selector (`detector_only` / `multi_agent` / …) | [`strategy.md`](strategy.md) §3 | `backend/app/live/scheduler.py`, `backend/app/backtest/bt_strategy.py`, `backend/app/db/models.py` |
| Run, sweep or judge a backtest | [`backtesting.md`](backtesting.md) | `backend/app/backtest/*`, `backend/scripts/sweep_*.py` |
| Add/change a REST endpoint, WS event or persisted field | [`data-and-api.md`](data-and-api.md) §8 | `backend/app/api/*`, `backend/app/db/models.py`, `frontend/src/api/contract.ts` |
| Change the React dashboard | [`architecture.md`](architecture.md) §4, [`data-and-api.md`](data-and-api.md) §6 | `frontend/src/{views,components,store}/` |
| Debug the live loop / a live trade | [`architecture.md`](architecture.md) §5, [`workflows.md`](workflows.md) §10 | `backend/app/live/*`, `backend/app/main.py` |
| Work on the opt-in 06:30 session-transition strategy | [`strategy.md`](strategy.md) §2, [`../plans/2026-10-25-session-transition-0630.md`](../plans/2026-10-25-session-transition-0630.md) §4–§6 | `backend/app/session_transition/*`, `backend/app/main.py` (wiring) |
| Diagnose a broker/MT5 failure | [`glossary.md`](glossary.md) §8, [`../operations/broker-facts.md`](../operations/broker-facts.md) | `backend/app/broker/*` |
| Change AI agents, prompts or forecast | [`architecture.md`](architecture.md) §2, [`strategy.md`](strategy.md) §3 | `backend/app/agents/*`, `backend/app/llm/*` |
| Understand why a default is what it is | [`strategy.md`](strategy.md) §4, §7 | The cited sweep/report |
| Find the measured broker facts | [`../operations/broker-facts.md`](../operations/broker-facts.md) | `backend/app/backtest/costs.py` |
| Do manual QA | [`../operations/testing-guide.md`](../operations/testing-guide.md) | — |
| Update the docs after a change | [`updating-guide.md`](updating-guide.md) | The files you changed |

## 3. The system in five lines

1. MT5 terminal → a Windows-only worker thread → bar aggregation → MongoDB + WebSocket.
2. FastAPI (`backend/app/main.py`) owns every collaborator on one `AppContext`; all routes are
   authenticated except health and login.
3. The strategy is **one deterministic detector** (`app/strategy/detector.py`) plus a shared risk
   engine; the "versions" are four method selectors, default-off knobs, and sweep runs stored in
   Mongo — not forks of the source.
4. Live and backtest deliberately share the detector/risk implementation. Preserving that parity is
   a hard requirement, not a nicety.
5. Backtests run in-process, one at a time; pipeline runs are single-flight; both return **409**
   when busy by design.

## 4. Ground rules (the ones that break things)

1. **Symbols are exact.** Gold is `XAUUSD-VIP`; `XAUUSD` does not exist. DXY is `USDX.` — the
   trailing dot is part of the name.
2. **Never edit `backend/tests/conftest.py`.** Add local fixtures.
3. **Four commands must pass** before "done" (from `backend/`): `uv run pytest -q`,
   `uv run ruff check app tests`, `uv run ruff format --check app`, `uv run mypy app`.
   Frontend: `npm run build` and `npm run lint` (from `frontend/`).
4. **409 is a feature.** One backtest and one pipeline run at a time; there is no concurrency knob.
5. **Do not flip a validated default** (`time_stop_bars=16`, `risk_reward=2.0`,
   `regime_gate_enabled=False`, `metaFilterMode="off"`, `primaryWeightMode="off"`) without a
   full-history sweep that clears the gates in [`backtesting.md`](backtesting.md) §4.
6. **Config timing is split.** Risk config applies to the next trade; detector params, scheduler
   cutoffs and lifecycle trailing/weekend values need a backend restart — except the two switches
   mapped from `RiskConfig.allowLongs` / `counterTrendEnabled`, which apply per scan (next M15 close).
7. **Contract first.** `frontend/src/api/contract.ts` is the only frontend type source; server DTO
   changes must be additive and reflected there in the same change.
8. **Frozen docs.** Do not rewrite the post-mortem, the handoff findings log, or dated research to
   fit a new result. Write a new record and link it.
9. **No secrets.** Never commit or print `backend/.env`, tokens or passwords. Stay on the demo server.
10. **Import boundaries.** `MetaTrader5` only in `backend/app/broker/mt5_worker.py`; `backtrader`
    only in `backend/app/backtest/{adapter,bt_strategy}.py`; `langgraph` only lazily inside functions
    in `main.py` / `app.live`.

## 5. Where the answers live

| Question | Answer location |
|---|---|
| "Which file do I edit for X?" | [`architecture.md`](architecture.md) §6 |
| "Is this knob shipped or experimental?" | [`strategy.md`](strategy.md) §4 |
| "Where is the backtest entry point?" | [`backtesting.md`](backtesting.md) §1–3 |
| "What does this log line / DB field mean?" | [`glossary.md`](glossary.md) |
| "What breaks if I change this?" | [`workflows.md`](workflows.md) + the relevant domain guide |
| "What did we measure last time?" | [`../strategy/improvement/06-IMPLEMENTATION-REPORT.md`](../strategy/improvement/06-IMPLEMENTATION-REPORT.md), [`../handoffs/strategy-improvement-handoff.md`](../handoffs/strategy-improvement-handoff.md) |
| "What is the newest live-side decision?" | [`../plans/2026-10-18-live-fixes-and-winrate.md`](../plans/2026-10-18-live-fixes-and-winrate.md) |

## 6. Keeping this guide honest

- If you change a file map, a command, a route, a default, or a resolution timing: update the
  matching living guide in this folder **in the same change**.
- If you add a new doc: link it from [`../README.md`](../README.md) and, if it is code-facing, from
  this file.
- If you find a stale statement in a dated record: leave the record alone and add a one-line note in
  the living guide (the time-stop staleness in [`strategy.md`](strategy.md) §4 is the pattern).
