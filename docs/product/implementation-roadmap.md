# XAU/USD Automated Day-Trading System — Implementation Roadmap

Companion to `docs/product/gold-trading-strategy-prd.md`. All decisions recorded in the PRD are final for v1; this document defines *how* we build it, in what order, and how each phase is verified.

**Build strategy: frontend-first.** Most of the frontend is built initially against mock data so the look and feel of the application can be seen and judged early. The backend is then built independently. Finally, the two are integrated, mock data is removed, and the system goes into indefinite demo trading.

```
Phase 0 ──► Phase 1 ──► Phase 2 ──► Phase 3 ──► Phase 4 ──► Phase 5 ──► Phase 6
Project     Frontend    Backend      Risk +      AI          Live loop   Frontend/
setup       (mock)      foundation   backtest    agents                  integration
            (look &     (MT5, DB,    core        (TimesFM,   + demo      + demo
              feel)       API)         (Backtrader)  LangGraph)  trading     validation
```

---

## Phase 0 — Project Setup & Scaffolding

**Goal:** Monorepo structure, tooling, and environments ready so frontend and backend phases can proceed without rework.

**Tasks**
- [ ] Scaffold monorepo: `frontend/` (React + TypeScript + Vite), `backend/` (Python 3.11+, FastAPI)
- [ ] Backend tooling: `pyproject.toml` (uv/pip), ruff + mypy, pytest
- [ ] Frontend tooling: ESLint + Prettier, Tailwind (or chosen styling), component scaffolding
- [ ] `.env.example` files both sides (MT5 credentials, OpenRouter API key, Currents API key, MongoDB URI, dashboard auth credential)
- [ ] Verify local environment: MT5 terminal installed and logged in to existing account, Python can `import MetaTrader5`, Node toolchain works
- [ ] Verify broker history depth: script to pull maximum available XAU/USD M15/H1/H4 bars and record the date range (informs all later backtesting)
- [ ] Verify DXY symbol availability on the broker (e.g., `DX` / `USDX`) and record the exact symbol name

**Verify:** `pytest` runs an empty suite, `npm run dev` renders a blank page, history-depth script prints a date range.

---

## Phase 1 — Frontend UI with Mock Data (look & feel first)

**Goal:** Complete, navigable, good-looking dashboard with all four views rendered from mock data. No backend exists yet — this phase is purely about UI quality. All data flows through a mock service layer whose interfaces match the eventual real API contract (defined here), so Phase 7 integration is a swap, not a rewrite.

**API contract first:** Before building views, define the mock service layer's TypeScript interfaces (REST endpoints and WebSocket event shapes) — these become the contract the backend implements in Phase 2+.

**View 1 — Live Monitoring Dashboard**
- [ ] Current XAU/USD price (streaming mock ticks), session clock (London/NY/Asian, rollover indicator)
- [ ] Open positions table: direction, lots, entry, SL, TP, live P&L
- [ ] Agent decision feed: live stream of agent runs (setup detected → analyst outputs → decision) with rationale text
- [ ] Account summary: balance, equity, open risk, daily P&L vs 4% cap, drawdown vs 5% gate
- [ ] Price chart: TradingView Lightweight Charts, candlesticks with EMA overlays, markers for setups/trades

**View 2 — Backtest Lab**
- [ ] Parameter input form (risk %, Kelly fraction, session windows, timeframe pair config, trailing stop on/off)
- [ ] Run button with progress indication
- [ ] Results: equity curve + drawdown chart (Lightweight/Recharts), trade list, stats panel (Sharpe, Sortino, max drawdown, win rate, payoff ratio)

**View 3 — Audit / History**
- [ ] Searchable, filterable trade log (date, direction, outcome, P&L)
- [ ] Prediction log: every agent run, even those that didn't trade, with reasoning trace
- [ ] Trade detail drill-down: full agent debate transcript, risk calculation inputs, TimesFM forecast that produced the trade

**View 4 — Settings / Risk Controls**
- [ ] Risk parameter editor (1% risk/trade, 4% daily loss, 5% drawdown gate, 24h cooling-off, 3% total open risk cap, 1/4 Kelly — as editable defaults)
- [ ] Kill switch button (flatten all + pause, confirm dialog, manual re-enable flow)
- [ ] Agent/LLM configuration (model selection, OpenRouter settings)
- [ ] Config change history (version log display)
- [ ] `.env`-based login screen

**Verify:** All four views render smoothly with realistic mock data; streaming mock feels live; the look and feel is approved by the operator before Phase 2 begins.

---

## Phase 2 — Backend Foundation

**Goal:** Core backend infrastructure: MT5 connectivity, MongoDB persistence, and the FastAPI service skeleton.

**Tasks**
- [ ] MT5 connector module: connect/login, symbol info, tick & bar subscription, order placement, position & history retrieval — wrapped in an interface so the rest of the system never imports `MetaTrader5` directly
- [ ] MongoDB schema + collections: `ticks_ohlc`, `predictions`, `trades`, `equity_curve`, `agent_logs`, `config_versions`
- [ ] Price ingestion pipeline: subscribe to XAU/USD (+ DXY) ticks/bars, aggregate to M5/M15/H1/H4, persist to `ticks_ohlc`
- [ ] FastAPI skeleton: routes matching the Phase 1 API contract (initially returning DB data or stubs), Socket.IO/WebSocket server scaffold
- [ ] Config service: load/save risk & strategy parameters, write diffs to `config_versions`
- [ ] Auth middleware: `.env`-credential check on all API routes
- [ ] Logging/observability base: structured logs, health endpoint

**Verify:** Script connects to live MT5 demo, streams ticks into MongoDB; API serves real OHLC data for the chart contract; unit tests pass on connector edge cases (disconnect, symbol missing, market closed).

---

## Phase 3 — Risk Engine + Backtesting Core

**Goal:** The account-safety layer and a working, validated backtest of the deterministic strategy — before any AI. Built as standalone, fully unit-tested modules.

**Risk engine (pure code, no LLM involvement)**
- [ ] Position sizing: 1% equity risk → lot size from ATR-based SL distance
- [ ] Fractional Kelly (1/4) adjustment from rolling win-rate/payoff stats, capped by fixed 1% risk
- [ ] Daily loss cap (4%) → halt trading for the day
- [ ] Drawdown gate (5%) → 24h cooling-off with manual review
- [ ] Total open risk cap (3%) across concurrent positions
- [ ] Session filter: 24/5 minus rollover (21:00–22:00 GMT) minus news windows
- [ ] Kill-switch implementation: flatten all + pause + manual re-enable
- [ ] ATR-based trailing stop option (configurable)
- [ ] Time-based exit rule: close stale positions before weekend close (configurable)

**Backtesting (Backtrader)**
- [ ] Setup detector as shared, pure-Python component (used identically in backtest & live): H4 20/50 EMA bias, H1 key levels, M15 RSI + rejection candle patterns
- [ ] Backtrader strategy wiring via the app/backtest/ runner (bt_strategy.py): feed setup detector + risk engine, simulate fills with realistic spread/slippage
- [ ] Load MT5 history (from Phase 0 depth check) into Backtrader
- [ ] Backtest runner service: accept parameters, run, persist results + per-trade risk-model inputs to MongoDB
- [ ] Results JSON matching the Phase 1 backtest-lab contract (equity curve, drawdown, trade list, Sharpe/Sortino/max-DD/win rate)

**Verify:** Extensive unit tests on risk engine (every gate, every boundary — this code is the account's survival layer); backtest of the deterministic strategy runs end-to-end on real broker history and produces results the frontend mock shape can render; every risk gate violation in a crafted scenario is caught.

---

## Phase 4 — AI Integration

**Goal:** TimesFM forecasting, news ingestion, and the LangGraph multi-agent pipeline — firing only on setups flagged by the Phase 3 detector.

**TimesFM forecasting service**
- [ ] `timesfm[torch]` inference service: multivariate XAU/USD + DXY forecast, point + quantile outputs
- [ ] Rolling context window management from `ticks_ohlc`
- [ ] Persist every forecast to `predictions` (even if no trade follows)

**News & macro ingestion**
- [ ] Economic calendar integration (source: free calendar API / scraped ForexFactory) → deterministic no-trade windows (NFP/FOMC/CPI) consumed by the risk engine
- [ ] Currents API client: fetch gold/USD-relevant headlines for the Macro/News Agent; cache + rate-limit

**LangGraph multi-agent pipeline**
- [ ] Shared `TradingState` object + LangGraph orchestration skeleton
- [ ] Technical Agent: indicators + price action summary from live bars
- [ ] Forecast Agent: TimesFM output interpretation (direction + uncertainty)
- [ ] Macro/News Agent: calendar status + headline sentiment via Currents API
- [ ] Trader/Synthesis Agent: proposed trade (direction, entry, SL, TP, rationale) or pass
- [ ] Risk Manager Agent: deterministic gate — wraps Phase 3 risk engine, final authority, plain code
- [ ] OpenRouter client with provider abstraction (model/provider = config, not code)
- [ ] Full pipeline logging: every agent's input/output/latency/model to `agent_logs`

**Verify:** Pipeline runs on demand against a real flagged setup; end-to-end a setup produces agent transcripts in MongoDB and a gated (or vetoed) proposed trade; cost per pipeline run measured and reasonable; unit tests cover agent output parsing and malformed-LLM-response handling.

---

## Phase 5 — Live Execution Loop (demo account)

**Goal:** The 24/5 autonomous trading loop on the MT5 demo account, using the same risk gate and setup detector code paths as backtesting.

**Tasks**
- [ ] asyncio scheduler: poll bar closes on M5/M15/H1/H4; run setup detector on every relevant close
- [ ] Event-driven trigger: flagged setup → run agent pipeline (Phase 4) → risk gate (Phase 3) → order via MT5 connector (Phase 2)
- [ ] Trade lifecycle management: open → modify (trailing/BE) → close (SL/TP/time/kill), persist full lifecycle to `trades`
- [ ] Equity snapshotter: periodic balance/equity/open-risk/drawdown to `equity_curve`
- [ ] Session filter + calendar filter enforcement in the loop (rollover/news no-trade windows)
- [ ] Graceful shutdown/restart: state recovery after crash (open positions reconciled from MT5, no orphan logic)
- [ ] Paper-trading monitor: dashboard live view shows the loop's decisions in real time

**Verify:** Loop runs for several days unattended on demo; every decision traceable end-to-end (bar close → detector → agents → gate → order); forced-failure tests (MT5 disconnect, LLM timeout, news spike) all fail safe; backtest-vs-live behavior spot-check on identical recent bars.

---

## Phase 6 — Frontend Integration

**Goal:** Replace all frontend mock services with the real REST/WebSocket backend.

**Tasks**
- [ ] WebSocket wiring: live price/PnL/agent-feed streams to the live dashboard
- [ ] REST wiring: positions, trades, predictions, audit history, config, kill switch, backtest lab (run + results)
- [ ] Backtest lab live: launch real Backtrader runs from the UI and render persisted results
- [ ] Kill-switch end-to-end: dashboard button → flatten + pause → manual re-enable
- [ ] Remove all mock data layers
- [ ] Cross-cutting: loading/error/empty states, reconnection handling, latency indicators for agent runs

**Verify:** Full user journeys work against the live demo system: watch the dashboard as the loop trades, run a backtest from the UI, search the audit trail, change a risk parameter and see it enforced, trigger and release the kill switch.

---

## Phase 7 — Indefinite Paper-Trading Validation

**Goal:** Run the complete system on the demo account for as long as the operator wants. **There is no fixed timeline and no automatic go-live** — the system stays on demo until the operator judges by observing live behavior (via the dashboard and audit trail) that results justify considering real capital.

**Ongoing during this phase**
- [ ] Continuous monitoring via dashboard; weekly review of equity curve, drawdown, win/loss, agent reasoning quality
- [ ] Compare live behavior against backtest expectations; investigate divergences
- [ ] Tune strategy/risk parameters via the settings panel; each change version-logged
- [ ] Track LLM API spend and pipeline latency over time
- [ ] Only after sustained operator confidence: a **separate future decision** about real capital and production hosting (out of scope for now)

**Verify:** Sustained operator judgment that the system behaves as designed: no risk-gate violations, no unexplained trades, complete auditability, drawdown behavior within tolerance.

---

## Dependency Notes

- **Phases 1 and 2 are independent** — backend foundation can start while frontend polish continues if desired (though frontend look-and-feel approval is the gate for backend priorities).
- **Phase 3 depends on Phase 2** (MT5 data, MongoDB) and defines the risk-gate contract Phases 4–5 must respect.
- **Phase 4 depends on Phase 3** — agents wrap the existing risk engine; the detector triggers the pipeline.
- **Phase 5 depends on 2, 3, 4** — it is the composition of everything.
- **Phase 6 depends on 1 + 5** — mock-to-real swap is safe precisely because Phase 1 defined the API contract first.
- **Hosting/production deployment is deliberately deferred** — all phases target the local Windows dev machine with MT5 running locally. A VPS move is a later, isolated step that should not require code changes (everything reads from `.env`).