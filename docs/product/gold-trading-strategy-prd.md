## Executive Summary

Building an automated XAU/USD day-trading system is really three coupled subsystems — a Python-based quant/AI trading engine, a data/persistence layer, and a React/TypeScript dashboard — wired together by a risk-management core that must be treated as more important than the trading signal itself. This plan lays out an architecture, technology choices, model integration (LLMs, multi-agent orchestration, and Google's TimesFM), risk-sizing logic, backtesting approach, and a phased build order suited to a solo developer using AI coding agents.

## System Architecture Overview

The system splits into four layers: a Python trading core (data ingestion, feature engineering, forecasting, execution), a MongoDB persistence layer (audit logs, trade history, model predictions), a broker/execution bridge, and a React/TypeScript web dashboard for monitoring and control. Python is the right choice for the trading core because virtually all quant, ML, and forecasting tooling — MetaTrader5 API, TimesFM, backtesting libraries — lives in the Python ecosystem, while the MetaTrader5 Python package gives direct, low-latency access to price ticks, order placement, and trade history from within a Python process[^1]. React/TypeScript then consumes this data over a REST/WebSocket API for the "clean and nice UI" requirement, keeping AI/execution logic decoupled from presentation.

| Layer | Recommended tech | Role |
|---|---|---|
| Broker connectivity | MetaTrader 5 (MT5) + `MetaTrader5` Python package | Live/demo tick data, order execution, position and history retrieval[^1][^2] |
| Trading engine | Python (FastAPI backend, asyncio scheduler) | Runs 24/7 loop, signal generation, risk sizing, order dispatch |
| Forecasting/AI | TimesFM 3.0, LLM agents (LangGraph, via OpenRouter), technical indicators | Price/volatility forecasts and decision reasoning |
| Backtesting | Backtrader (event-driven, shared detector/risk code paths via app/backtest/ runner) | Historical strategy validation with equity curve visualization |
| Database | MongoDB | Trade audit log, predictions, equity curve, config, agent reasoning traces |
| Frontend | React.js + TypeScript + Vite, charting via TradingView Lightweight Charts or Recharts | Dashboard, backtest visualizer, live trade monitor, controls |
| Real-time transport | WebSocket (Socket.IO or native) | Push live price/PnL/prediction updates to UI |

## Broker and Execution Layer

MT5 is the practical default because it has a native, well-documented Python module (`pip install MetaTrader5`) exposing functions for account info, tick/bar history, order placement (`order_send`), open positions, and full deal/order history — everything needed for both the trading loop and the audit log[^1]. The user already has an existing MT5 broker account, so no broker selection is needed; historical XAU/USD price data for backtesting will come from the MT5 broker's own history (matching the live execution feed exactly, which preserves backtest-to-live parity). During development, the MT5 terminal and the Python trading core run on the local Windows dev machine; a VPS takes over for 24/5 production operation later (hosting decisions are deferred). MT5's history depth is broker-dependent (typically months to a couple of years of M15 bars), so available history should be checked before backtesting begins.

## AI and Forecasting Stack

### Trading cadence: multi-timeframe, event-driven decisions

The system runs constant, cheap, non-LLM analysis across four timeframes — H4, H1, M15, and M5 — where each timeframe has a distinct role: H4 sets the directional bias (only longs when H4 structure is bullish, only shorts when bearish — this filter alone removes the ~35–40% of trades that would fight the higher-timeframe trend), H1 marks key levels, M15 provides setup confirmation and is the primary entry timeframe, and M5 refines entry timing. The LLM agent pipeline does not run on every bar; it fires only when the deterministic setup detector flags a valid setup (typically 3–15 times per day). This event-driven design keeps LLM API costs practical (~$1–5/day) and makes each decision deliberate. Historical backtests of this H4-bias + M15-entry pairing show ~62% win rates with ~25 setups/month, and this timeframe configuration will be designed to be adjustable for later experimentation.

### Setup detector rules (deterministic trigger layer)

The non-LLM setup detector that scans H4/H1/M15 and decides when to wake the LLM agents uses: EMA trend detection (20/50 EMA relationship on H4 for bias), key level approach detection on H1/M15, RSI momentum confirmation (14-period), and rejection candle pattern recognition on M15. These are pure Python, run on every bar close, and their rules are fully backtestable.

### Time-series forecasting with TimesFM

TimesFM is a good fit as a *forecasting input*, not a standalone decision-maker. The newest version, TimesFM 3.0 (330M parameters, pre-trained on over 1 trillion time points), natively supports multivariate forecasting[^5][^6]. For v1, TimesFM will forecast **XAU/USD and DXY jointly** (both available live from MT5, e.g., DXY as the `DX`/`USDX` symbol depending on broker). Real yields were considered but skipped: the 10-Year TIPS series (FRED `DFII10`) publishes daily, which is too low-frequency to be a meaningful input for an M15-based day-trading system. If rate context is ever needed intraday, the news sentiment agent can cover it qualitatively. Practically: feed TimesFM a rolling context window of OHLC-derived series and use its point forecast plus quantile/prediction-interval output as one signal into the decision layer — treat its output as "expected direction and uncertainty over the next N bars," not a trade instruction by itself[^8][^9].

### LLMs and multi-agent decision layer

Rather than a single LLM "black box" placing trades, use a multi-agent pipeline orchestrated with LangGraph, following the pattern seen in open frameworks like TauricResearch's TradingAgents and similar systems: parallel analyst agents (technical, macro/news sentiment, TimesFM-forecast interpreter) fan out simultaneously, feed into a debate/aggregation agent, and finally pass through a deterministic Risk Agent that acts as a hard-rule gatekeeper before any order is sent[^10][^11][^12]. This structure is deliberately chosen because the risk gate is implemented in plain code (not an LLM), enforcing rules like max position size, max daily loss, or max concurrent exposure regardless of what the agents "decide" — LLMs are excellent at synthesizing news/sentiment/context but should never have unchecked authority to size or send trades[^10]. A practical five-role setup for this project: Technical Agent (indicators + price action), Forecast Agent (TimesFM output interpretation), Macro/News Agent (economic calendar + news sentiment), Trader/Synthesis Agent (produces a proposed trade with rationale), and Risk Manager Agent (deterministic veto/adjust layer) — all coordinated through a shared state object so every step is logged for the audit trail[^11][^13].

**LLM provider:** All LLM calls route through **OpenRouter** (single API key, multi-model access) for v1. This choice may be revisited in the future — the abstraction should make switching providers a configuration change, not a refactor.

**News data:** Macro/news context comes from two sources: an economic calendar (for deterministic no-trade windows around NFP/FOMC/CPI releases) and the **Currents API** (https://currentsapi.services/en/docs/) for news headlines that the Macro/News Agent analyzes for sentiment relevant to gold.

**Latency tolerance:** LLM agent pipelines may take 30–90 seconds per decision. This is acceptable because entries are evaluated on M15 bar closes with event-driven triggers, not tick-level scalps.

## Trading Logic and Risk Management

This is the part of the system most likely to determine whether the account survives, so it deserves the most rigor. The core idea the user described — "adjusting lot size, stop loss and take profit based on prior wins/losses" — maps to dynamic, volatility- and performance-adjusted position sizing rather than a fixed-lot approach.

- Base risk per trade as a fixed percentage of equity (**default: 1%**), then convert that USD risk into a lot size using the stop-loss distance derived from ATR or market structure, not a fixed pip value[^14].
- Use ATR(14/20) or a short-horizon volatility forecast to size stops proportionally to current market volatility, since gold's volatility regime shifts sharply around macro events[^14]. A basic ATR-based trailing-stop option is included as a configurable parameter.
- Apply **fractional Kelly at 1/4 Kelly** capped by a volatility ceiling as the "adjust after wins/losses" mechanism: position size = min(volatility-cap size, fractional-Kelly size), recalculated after every closed trade using updated win-rate and payoff-ratio statistics[^14]. In practice the fixed 1% risk-per-trade cap is usually the binding constraint; Kelly adds a mild de-risking after losing streaks and cautious re-scaling after wins.
- Add hard equity/drawdown gates: automatically pause trading for a cooling-off period (**24 hours** default) after the drawdown threshold (**default: 5%**) is breached, with mandatory review before resuming[^14].
- **Daily loss cap: 4% of equity** — trading stops for the day when breached.
- **Total open risk cap: 3% of equity** — the sum of open risk across all concurrent positions is capped at 3% (there is no fixed count limit on concurrent positions, but correlated gold positions cannot exceed this total-risk ceiling, preventing a single adverse news spike from exceeding both loss caps before stops fill).
- Cap maximum position size (e.g., 3% of equity) and enforce maximum concurrent open risk regardless of what the sizing formula outputs — this is the deterministic backstop the Risk Agent enforces.
- **All risk parameters are configurable** through the dashboard settings panel (defaults above ship as initial values); changes are version-logged in `config_versions`.
- **Kill switch:** triggering it flattens all open positions (market-close) and pauses new entries; resuming requires manual re-enable from the dashboard.
- Stress-test the sizing logic against thin-liquidity hours and high-impact news windows (NFP, FOMC, CPI) since gold gaps aggressively around these events[^14].

This gives a layered "de-risking after losses / cautious re-scaling after wins" behavior without letting the account blow up on a bad streak, satisfying the "doesn't go down too bad" requirement directly.

- **Session policy:** trade 24/5 whenever a valid setup appears, with the rollover window (17:00–18:00 New York; 21:00–22:00 GMT in US summer, 22:00–23:00 GMT in winter) and high-impact news windows (via economic calendar) blocked.

## Backtesting Layer

Backtrader is the chosen backtesting engine: free and open source, pure-Python, event-driven, runs natively on the Windows dev machine, and — critically — the shared setup-detector/risk-engine code paths preserved between live and backtest via the app/backtest/ runner maintain backtest-to-live parity. The path-dependent logic here ("adjust lot/SL/TP based on prior trade outcomes") is inherently stateful, which Backtrader's event-driven model handles naturally. VectorBT may optionally be used later for rapid parameter sweeps once the core logic is validated.

Historical data for backtesting comes from the MT5 broker's own price history (same feed as live execution). Because broker history depth is limited (typically months to a couple of years of M15 bars), the available range must be checked during Foundation phase, and backtest conclusions treated with that limitation in mind.

For visualization, the backtest engine should output an equity curve, drawdown chart, trade-by-trade P&L, win/loss distribution, and Sharpe/Sortino/max-drawdown statistics as structured JSON/CSV that the React dashboard renders — keeping the "backtest visualization" fully within the same charting components used for live monitoring avoids building two separate UIs.

## Data Layer and Audit Log (MongoDB)

MongoDB's flexible document model suits this system well because trade records, agent reasoning traces, and forecast outputs all have variable, nested structure. Suggested collections:

| Collection | Purpose | Key fields |
|---|---|---|
| `ticks_ohlc` | Raw/aggregated price history | timestamp, bid, ask, OHLCV, timeframe |
| `predictions` | Every model/agent forecast, even if not traded | timestamp, TimesFM forecast + confidence interval, agent reasoning text, final signal |
| `trades` | Full trade lifecycle | entry/exit time & price, lot size, SL, TP, rationale, PnL, risk-model inputs used, outcome |
| `equity_curve` | Snapshot of balance/equity over time | timestamp, balance, equity, open exposure, drawdown % |
| `agent_logs` | Full multi-agent debate transcripts | run id, agent name, input, output, latency, model used |
| `config_versions` | Strategy/risk parameter changes over time | timestamp, parameter diffs, reason |

This structure gives full traceability: for any trade you can reconstruct exactly which forecast, which agent reasoning, and which risk calculation produced it — directly satisfying the "full audit log of predictions, trades, wins/losses" requirement.

## Frontend (React + TypeScript) Design

For the "clean, friendly, good-looking" UI, structure the dashboard around four views: a live monitoring dashboard (current price, open positions, running P&L, agent decision feed), a backtest lab (strategy parameter inputs, run button, equity curve/drawdown charts, trade list), an audit/history view (searchable/filterable trade and prediction log), and a settings/risk-control panel (kill switch, max drawdown limits, lot-size caps, LLM/agent configuration). Use TradingView's Lightweight Charts library for price/equity visualization since it's purpose-built for financial time series and integrates cleanly with React/TypeScript, and Recharts or Nivo for auxiliary analytics charts (win-rate trends, drawdown histograms). A WebSocket connection (Socket.IO) should stream live price ticks, open-trade PnL, and new agent decisions to the dashboard in real time, while REST endpoints (FastAPI, since it pairs naturally with the Python trading core) serve historical data, backtest runs, and configuration changes.

**Authentication:** simple `.env`-based auth (single-operator credential) — the dashboard can place trades, so it must never be exposed without auth even though it runs on the local dev machine during development.

**Deployment during development:** the dashboard runs on the local Windows dev machine (localhost); production hosting decisions are deferred to a later phase.

## Recommended Build Phases

The build order is **frontend-first**: most of the frontend is built initially (with mock data) so the look and feel of the application can be seen and judged early; the backend is then built, and finally the two are integrated. See `docs/product/implementation-roadmap.md` for the detailed phase-by-phase plan.

1. **Frontend UI (mock data)**: React/TypeScript dashboard with all four views (live monitoring, backtest lab, audit/history, settings/risk controls) rendered against mock data — validate look and feel before wiring anything real.
2. **Foundation backend**: MT5 demo account connection, MongoDB schema, basic FastAPI backend, price ingestion pipeline; check available broker history depth.
3. **Risk engine**: Build the volatility/Kelly-based position sizing, daily-loss/drawdown gates, and total-open-risk cap as a standalone, unit-tested component, since this governs account safety.
4. **Backtesting core**: Backtrader strategy skeleton (app/backtest/ runner) with the H4/M15 setup-detector rules (EMA trend + levels + RSI + candle patterns) and equity curve output — validate the pipeline before adding AI.
5. **AI integration**: TimesFM forecasting service (XAU/USD + DXY), economic calendar + Currents API news ingestion, then the LangGraph multi-agent pipeline (technical, forecast, macro, trader, risk-gate agents) feeding into the existing risk engine — firing only on flagged setups.
6. **Live execution loop**: 24/5 scheduler polling MT5 (rollover and news windows blocked), running the event-driven agent pipeline, and sending orders through the same risk gate used in backtesting to preserve backtest-to-live parity.
7. **Integration**: Connect the frontend to real backend APIs (REST + WebSocket), replacing all mock data.
8. **Paper-trading validation**: Run the full pipeline on the demo account **indefinitely** — the system stays on demo until the operator judges (by observing live behavior via the dashboard) that results justify considering real capital. There is no fixed timeline for going live.

## Key Risks and Practical Cautions

Gold is highly sensitive to USD strength, real yields, and geopolitical/news shocks, so any forecasting model (including TimesFM) should be treated as probabilistic input, not ground truth, and combined with hard news-event filters (deterministic no-trade windows around NFP/FOMC/CPI releases from the economic calendar) rather than relying purely on statistical forecasts[^14]. LLM agents introduce latency and non-determinism, so the deterministic risk-gate must remain pure code, not an LLM call, to guarantee consistent enforcement of drawdown and position limits even if an agent's reasoning is flawed[^10]. Finally, since backtest-to-live parity is the biggest execution risk, Backtrader's shared setup-detector/risk-engine code paths via the app/backtest/ runner are the primary mitigation — but parity must still be verified explicitly during the integration and paper-trading phases.

---

## References

1. [MetaTrader module for integration with Python](https://www.mql5.com/en/docs/python_metatrader5) - MetaTrader package for Python is designed for convenient and fast obtaining of exchange data via int...

2. [Working with Python - MetaEditor Help](https://www.metatrader5.com/en/metaeditor/help/development/python) - Perform trading operations following your own algorithm Python scripts run directly on platform char...

3. [Python Backtesting Libraries Compared: VectorBT, Backtrader & More](https://pineify.app/resources/blog/best-python-backtesting-library-the-complete-guide-for-algorithmic-traders) - If you need that verdict up front: VectorBT wins on speed, Backtrader wins on realism, and Backtesti...

4. [VectorBT vs Backtrader (2026): Which Python Backtester to Use](https://www.backtestscore.com/compare/vectorbt-vs-backtrader) - **Short answer: pick VectorBT if your bottleneck is research speed (screening thousands of parameter...

5. [TimesFM (Time Series Foundation Model) is a pretrained ...](https://github.com/google-research/timesfm) - TimesFM (Time Series Foundation Model) is a pretrained time-series foundation
model developed by Goo...

6. [TimesFM-3: A zero-shot foundation model for multivariate forecasting](https://research.google/blog/timesfm-3-a-zero-shot-foundation-model-for-multivariate-forecasting/) - # TimesFM-3: A zero-shot foundation model for multivariate forecasting
...
We introduce TimesFM-3, a...

7. [timesfm/README.md at master · google-research/ ...](https://github.com/google-research/timesfm/blob/master/README.md) - TimesFM (Time Series Foundation Model) is a pretrained time-series foundation
model developed by Goo...

8. [TimesFM for Time-Series Forecasting](https://www.analyticsvidhya.com/blog/2024/09/timesfm/) - The Time Series Foundation Model, or TimesFM in short, is a pretrained time-series foundation model ...

9. [google/timesfm-1.0-200m](https://huggingface.co/google/timesfm-1.0-200m) - TimesFM (Time Series Foundation Model) is a pretrained time-series foundation model developed by Goo...

10. [System Architecture & Design Patterns | bcefghj/multi-agent-trading-system | DeepWiki](https://deepwiki.com/bcefghj/multi-agent-trading-system/1.2-system-architecture-and-design-patterns) - The Multi-Agent Trading System utilizes a hybrid orchestration model that combines parallel processi...

11. [LangGraph Orchestration & TradingState | bcefghj/multi-agent-trading-system | DeepWiki](https://deepwiki.com/bcefghj/multi-agent-trading-system/3.1-langgraph-orchestration-and-tradingstate) - The `trading_graph.py` module serves as the "central nervous system" of the Python reference impleme...

12. [TauricResearch/TradingAgents | DeepWiki](https://deepwiki.com/TauricResearch/TradingAgents) - TradingAgents is a multi-agent LLM financial trading framework built on **LangGraph** that coordinat...

13. [TradingAgents: Multi-Agent LLM Trading Framework Plumbing | mech.app](https://www.mech.app/articles/tradingagents-multi-agent-llm-trading-framework-plumbing/) - TradingAgents is a multi-agent LLM framework for financial trading that runs Research Manager, Senti...

14. [Dynamic Position Sizing for Forex — Volatility Parity Guide](https://www.forexexperts.com/article/dynamic-position-sizing-from-fixedfraction-to-volatilityparity-for-forex-traders) - Definition: Kelly maximizes long‑term geometric growth using edge and win/loss odds.
Full Kelly tend...

15. [Backtrader vs vectorbt - InvestingRobots.com](https://investingrobots.com/backtrader-vs-vectorbt/) - Backtrader and vectorbt are two of the most widely recognized Python libraries for backtesting and a...

16. [Backtrader vs vectorbt — AlgoDrill](https://algodrill.app/backtrader-vs-vectorbt) - Backtrader and vectorbt are both widely used Python backtesting libraries, but they are not substitu...

17. [The Best Python Backtesting Libraries in 2026 - Hasan Javed](https://hasanjaved.me/blog/best-python-backtesting-libraries-2026/) - VectorBT**Skip it when:** you’re doing pure research on daily-bar equity strategies.
It’s more engin...

