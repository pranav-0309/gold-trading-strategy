# Documentation index

This folder is the documentation set for the gold-trading strategy repo. It mixes two kinds of
material, and confusing them is the main source of wrong conclusions:

- **Living guides** — describe the code as it is now. If they disagree with the code, the code wins
  and the guide should be fixed.
- **Dated records** — plans, post-mortems, research, experiment reports. They describe what was
  believed or measured *on a date*. Do not rewrite them to match a new result; write a new record.

Repo rules for coding agents live in [`../AGENTS.md`](../AGENTS.md). The agent-facing entry point is
[`agent/README.md`](agent/README.md).

## Start here

| You are… | Read, in order |
|---|---|
| A coding agent new to the repo | [`../AGENTS.md`](../AGENTS.md) → [`agent/README.md`](agent/README.md) → [`agent/architecture.md`](agent/architecture.md) → the domain guide for your task |
| A human operator running the system | [`operations/testing-guide.md`](operations/testing-guide.md) → [`operations/broker-facts.md`](operations/broker-facts.md) |
| Looking for the current strategy state | [`agent/strategy.md`](agent/strategy.md) → [`strategy/improvement/06-IMPLEMENTATION-REPORT.md`](strategy/improvement/06-IMPLEMENTATION-REPORT.md) → [`plans/2026-10-18-live-fixes-and-winrate.md`](plans/2026-10-18-live-fixes-and-winrate.md) |
| Investigating a past live loss | [`strategy/postmortem-2026-09-24-live-losses.md`](strategy/postmortem-2026-09-24-live-losses.md) → [`strategy/remediation-plan.md`](strategy/remediation-plan.md) → [`handoffs/strategy-improvement-handoff.md`](handoffs/strategy-improvement-handoff.md) |

## Agent guides (`docs/agent/`) — living, code-grounded

| Doc | Answers | Read when |
|---|---|---|
| [`agent/README.md`](agent/README.md) | Onboarding, task routing, ground rules | Always first |
| [`agent/architecture.md`](agent/architecture.md) | What runs where; every backend/frontend folder; wiring; live and backtest flows; "where to change what" | Any structural change |
| [`agent/strategy.md`](agent/strategy.md) | Where the strategy lives; the 4 decision methods; which knobs are shipped vs experimental; detector rules; parity | Any strategy/parameter/exit change |
| [`agent/backtesting.md`](agent/backtesting.md) | Engine map, run lifecycle, validation (CPCV/PBO/DSR), script catalogue, results, failures | Running or judging a backtest |
| [`agent/data-and-api.md`](agent/data-and-api.md) | Mongo collections, models, all REST routes, WS messages, auth, settings, frontend contract | Adding an endpoint/field; debugging data |
| [`agent/workflows.md`](agent/workflows.md) | Task recipes, command sheet, test map, debugging playbook, definition of done | Before editing and before claiming done |
| [`agent/glossary.md`](agent/glossary.md) | Every domain/statistics term as this code defines it; gotcha list | Reading logs, DB rows, prompts, or old docs |
| [`agent/updating-guide.md`](agent/updating-guide.md) | What to update when code changes, change→doc map, drift checks, doc change log | Before editing code; before claiming done |

## Operations (`docs/operations/`) — ground truth

| Doc | Contents | Status |
|---|---|---|
| [`operations/broker-facts.md`](operations/broker-facts.md) | Measured symbols, history depth, costs, broker clock, operational notes | Measured facts; re-measure before changing cost defaults |
| [`operations/testing-guide.md`](operations/testing-guide.md) | Full manual QA: setup, env vars, per-view procedures, API/WS checks, troubleshooting | Living; update when the UI or routes change |

## Product (`docs/product/`)

| Doc | Contents | Status |
|---|---|---|
| [`product/gold-trading-strategy-prd.md`](product/gold-trading-strategy-prd.md) | Original product requirements: architecture, agent design, risk model, backtest plan | v1 requirements; design intent, not a code map |
| [`product/implementation-roadmap.md`](product/implementation-roadmap.md) | Phase 0–7 build order and verification criteria | Historical build plan |

## Strategy evidence (`docs/strategy/`)

| Doc | Contents | Status |
|---|---|---|
| [`strategy/postmortem-2026-09-24-live-losses.md`](strategy/postmortem-2026-09-24-live-losses.md) | Frozen incident analysis of the four live losses | **Frozen** — do not edit to fit new results |
| [`strategy/remediation-plan.md`](strategy/remediation-plan.md) | Fix plan spawned by the post-mortem, with implementation summary | Dated; superseded in parts by `improvement/06` |
| [`strategy/improvement/00-EXECUTIVE-SUMMARY.md`](strategy/improvement/00-EXECUTIVE-SUMMARY.md) | One-paragraph verdict + reading order | Start of the improvement program |
| [`strategy/improvement/01-DIAGNOSIS-AND-EVIDENCE.md`](strategy/improvement/01-DIAGNOSIS-AND-EVIDENCE.md) | Live/backtest diagnosis with evidence | Dated analysis |
| [`strategy/improvement/02-TARGET-ARCHITECTURE.md`](strategy/improvement/02-TARGET-ARCHITECTURE.md) | Target detector/exits/risk design | Design intent |
| [`strategy/improvement/03-SELF-IMPROVING-SYSTEM.md`](strategy/improvement/03-SELF-IMPROVING-SYSTEM.md) | Meta-labeling, regime gate, bandits, validation | Design intent |
| [`strategy/improvement/04-RESEARCH-AND-REFERENCES.md`](strategy/improvement/04-RESEARCH-AND-REFERENCES.md) | Intraday gold research and myths | Research record |
| [`strategy/improvement/05-IMPLEMENTATION-ROADMAP.md`](strategy/improvement/05-IMPLEMENTATION-ROADMAP.md) | Phased plan with exit criteria | Historical plan |
| [`strategy/improvement/06-IMPLEMENTATION-REPORT.md`](strategy/improvement/06-IMPLEMENTATION-REPORT.md) | What shipped, what stayed inert, empirical results | **Best single source of measured results** — note the known staleness in `agent/strategy.md` §4 |

## Plans (`docs/plans/`) — dated build records

| Doc | Contents |
|---|---|
| [`plans/phase-1-frontend-mock.md`](plans/phase-1-frontend-mock.md) | Phase 1 UI with mock data |
| [`plans/phase-2-backend-foundation.md`](plans/phase-2-backend-foundation.md) | MT5 worker, aggregation, Mongo, API, auth |
| [`plans/phase-3-risk-backtest.md`](plans/phase-3-risk-backtest.md) | Risk engine, detector, Backtrader, runner |
| [`plans/phase-4-ai-integration.md`](plans/phase-4-ai-integration.md) | TimesFM, news, LangGraph agents |
| [`plans/phase-4-code-review.md`](plans/phase-4-code-review.md) | Review findings for Phase 4 |
| [`plans/phase-5-live-loop.md`](plans/phase-5-live-loop.md) | 24/5 loop, bar parity, lifecycle, equity, watchdog |
| [`plans/phase-5-code-review.md`](plans/phase-5-code-review.md) | Review findings for Phase 5 |
| [`plans/phase-6-frontend-integration.md`](plans/phase-6-frontend-integration.md) | Real REST + WS integration, mock removal |
| [`plans/vercel-ai-gateway-migration.md`](plans/vercel-ai-gateway-migration.md) | AI Gateway transport + reasoning migration |
| [`plans/macro-exa-calculator.md`](plans/macro-exa-calculator.md) | Agentic Exa macro tools + forecast calculator |
| [`plans/2026-10-18-live-fixes-and-winrate.md`](plans/2026-10-18-live-fixes-and-winrate.md) | **Newest live-side evidence and shipping decisions** (ts16, rr=2.0, exit judge) |
| [`plans/2026-10-25-session-transition-0630.md`](plans/2026-10-25-session-transition-0630.md) | **Second strategy, implemented** (Phases 1–4; demo rollout pending): 06:30-broker 10-min momentum, own slot, UI config, Telegram; Phase 0 evidence; reproduction check shows a thinner edge than first reported |
| [`plans/2026-10-27-0830-fixed-pip-tp-review.md`](plans/2026-10-27-0830-fixed-pip-tp-review.md) | **The single operative ST plan** (ready to implement): 08:30 entry, live Jev direction judge, TP 872 / SL 300 / 09:15-whichever-first; the 872-pip evidence, barrier arithmetic, 50.0% walk-forward direction result, SL-lock and bracket rejections, US-DST broker clock facts (+3 summer / +2 winter; §2 correction 2026-11-01), 2026-10-27 skip record, manual MT5 handling, kill rules |
| [`plans/2026-10-27-near-tp-exit-capture.md`](plans/2026-10-27-near-tp-exit-capture.md) | **Near-TP exit review** (proposal): ticket 864466991 forensics, why the 0.20R give-back missed a 0.30R print, M5 replay grid (0.32/0.20 → +$740 on 41 trades), judge cadence vs deterministic guard, quote freshness, ST gate, validation and rollout |

## Handoffs (`docs/handoffs/`)

| Doc | Contents |
|---|---|
| [`handoffs/strategy-improvement-handoff.md`](handoffs/strategy-improvement-handoff.md) | Orchestrator handoff: mission, phases, validation gates, full empirical findings log |

## Research (`docs/research/`) — dated market analysis

| Doc | Contents |
|---|---|
| [`research/19-23-Oct-analysis-and-research-findings.md`](research/19-23-Oct-analysis-and-research-findings.md) | What happened 19–23 Oct 2026 and what to change next week |
| [`research/research-gold-oct2026.md`](research/research-gold-oct2026.md) | Macro research with sources, dates, confidence levels |
| [`research/verification-user-claims.md`](research/verification-user-claims.md) | Claim-by-claim verification against exact bars |

## Conventions

1. **Code over docs.** When a living guide disagrees with the code, trust the code and update the guide.
2. **Dated docs stay dated.** Post-mortems, plans and research are evidence records. Add a new file
   rather than rewriting an old conclusion. If a dated doc is factually stale, note it in the living
   guide (as `agent/strategy.md` does for the time stop) instead of editing history.
3. **Measurements belong in `operations/`.** Broker facts, history depth and costs are measured, not
   assumed; record the date and method.
4. **One index.** A new document must be added to this file, and code-facing docs must be linked from
   [`agent/README.md`](agent/README.md).
5. **No secrets.** Never put credentials, tokens or account passwords in docs. `backend/.env` is
   git-ignored; `backend/.env.example` carries placeholders only.
