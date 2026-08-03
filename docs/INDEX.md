# INDEX — Gold Trading Platform

**Codename:** `MRG`
**Version:** 1.0
**Status:** Planning complete, Phase 0 starting
**Last updated:** 2026-08-01

---

## Project Overview

A self-hosted, single-user trading system that runs the **TIPS-DXY Regime Gold Breakout** strategy on XAU/USD via OANDA, with end-to-end visibility (backtest → paper → live) through a Next.js dashboard.

- **Asset:** XAU/USD (spot gold)
- **Broker:** OANDA UK (FCA), v20 REST API
- **Time zone:** UAE (UTC+4)
- **Stack:** Python 3.12 (backend) + Next.js 15 (frontend) + SQLite + Docker, deployed to Railway

---

## Document Map

| # | Document | Purpose | Status | Phase |
|---|---|---|---|---|
| 1 | [`STRATEGY.md`](./STRATEGY.md) | Trading rules — TIPS-DXY Regime Gold Breakout | ✅ v1.3 (locked) | All |
| 2 | [`PRD.md`](./PRD.md) | Product requirements — what we're building | ✅ v0.4 (8 open questions resolved) | All |
| 3 | [`ARCHITECTURE.md`](./ARCHITECTURE.md) | Implementation design — module layout, DDL, API, Docker, Railway | ✅ v0.3 (draft) | All |
| 4 | [`UI_DESIGN.md`](./UI_DESIGN.md) | Dashboard design — pages, components, shadcn/ui selections, design tokens | ✅ v0.2 | 0–1 |
| 5 | [`BACKTEST.md`](./BACKTEST.md) | Backtest engine spec, rolling out-of-sample methodology, metrics definitions | ✅ v0.3 | 1 |
| 6 | [`PAPER_TRADING.md`](./PAPER_TRADING.md) | Paper trading rules, OANDA Practice integration, metrics tracking | ✅ v0.3 | 2 |
| 7 | [`LIVE_TRADING.md`](./LIVE_TRADING.md) | Live trading rules, broker adapter details, kill switch, reconciliation | ✅ v0.3 | 3 |
| 8 | [`OPERATIONS.md`](./OPERATIONS.md) | Runbook — restart, kill switch, common errors, monitoring, alerts | ✅ v0.2 | 4 |
| 9 | [`DATA_PIPELINE.md`](./DATA_PIPELINE.md) | Data sources (OANDA, yfinance, FRED, FMP), ingestion jobs, fallbacks | ✅ v0.2 | 0 |

---

## Reading Order

**For a new reader (or future you, 6 months from now):**

1. **[`STRATEGY.md`](./STRATEGY.md)** — the *what* and *why* of the trading rules
2. **[`PRD.md`](./PRD.md)** — the *what* of the system being built
3. **[`ARCHITECTURE.md`](./ARCHITECTURE.md)** — the *how* of the system
4. **Phase-specific docs** as they get written, in build order

**For implementation work in a specific phase:**

- Phase 0 (Foundation): `STRATEGY.md` §3,4,5,6,7 → `PRD.md` §5,6,8 → `ARCHITECTURE.md` §1,2,3,7,9,10
- Phase 1 (Backtest): + `PRD.md` §12 → `ARCHITECTURE.md` §4,14 → `BACKTEST.md` (full spec); for $200 deployment, also `BACKTEST.md` §15 small-account backtest addendum
- Phase 2 (Paper): + `PRD.md` §11 → `ARCHITECTURE.md` §11,12 → `PAPER_TRADING.md`
- Phase 3 (Live): + `PRD.md` §11 → `ARCHITECTURE.md` §5,6,12 → `LIVE_TRADING.md`
- Phase 4 (Polish): + `PRD.md` §7 → `ARCHITECTURE.md` §13, §15, §16 → `OPERATIONS.md`

---

## Conventions

- **Naming:** `UPPER_SNAKE.md` for top-level docs
- **Versioning:** `MAJOR.MINOR`. MAJOR bump = structural change. MINOR bump = content update (e.g., adding a section, resolving open questions). Example: PRD went 0.1 → 0.3 when the 8 open questions were resolved; 0.3 → 0.4 added small account mode.
- **Status markers:**
  - `✅ v0.X` — drafted, open questions resolved, ready to be referenced by code
  - `📝 Planned` — not yet written
  - `🚧 In progress` — being written or revised
- **Cross-references:** docs link to each other by relative path (`./PRD.md`, `./ARCHITECTURE.md`)

---

## Reference

- **[`perplexity_chat/chat.md`](./perplexity_chat/chat.md)** — original research from Perplexity that seeded the strategy. **Reference only** — superseded by `STRATEGY.md` v1.3. The critical review and adjustments (Donchian 50 instead of 20, removed volume filter, added circuit breakers, etc.) are documented in `STRATEGY.md` §17 changelog.

---

## Build Phases (from PRD)

| Phase | Goal | Gate |
|---|---|---|
| 0 | Foundation: repo, OANDA client, data ingestion, Next.js scaffold | Dashboard renders real data from OANDA Practice |
| 1 | Backtest engine with rolling out-of-sample methodology | All hard-floor targets from `STRATEGY.md` §12 met |
| 2 | Paper trading | ≥3 months / ≥30 trades, metrics meet `STRATEGY.md` §14 |
| 3 | Live trading | 30 days of shadow-running with $5 daily-loss cap |
| 4 | Polish (alerts, logging, backups, runbook) | Operates unattended for 7 days |

---

**This index is updated as docs are added. Last update: 2026-08-01.**
