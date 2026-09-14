## Executive Summary

Building an automated XAU/USD day-trading system is really three coupled subsystems — a Python-based quant/AI trading engine, a data/persistence layer, and a React/TypeScript dashboard — wired together by a risk-management core that must be treated as more important than the trading signal itself. This plan lays out an architecture, technology choices, model integration (LLMs, multi-agent orchestration, and Google's TimesFM), risk-sizing logic, backtesting approach, and a phased build order suited to a solo developer using AI coding agents.

## System Architecture Overview

The system splits into four layers: a Python trading core (data ingestion, feature engineering, forecasting, execution), a MongoDB persistence layer (audit logs, trade history, model predictions), a broker/execution bridge, and a React/TypeScript web dashboard for monitoring and control. Python is the right choice for the trading core because virtually all quant, ML, and forecasting tooling — MetaTrader5 API, TimesFM, backtesting libraries — lives in the Python ecosystem, while the MetaTrader5 Python package gives direct, low-latency access to price ticks, order placement, and trade history from within a Python process[^1]. React/TypeScript then consumes this data over a REST/WebSocket API for the "clean and nice UI" requirement, keeping AI/execution logic decoupled from presentation.

| Layer | Recommended tech | Role |
|---|---|---|
| Broker connectivity | MetaTrader 5 (MT5) + `MetaTrader5` Python package | Live/demo tick data, order execution, position and history retrieval[^1][^2] |
| Trading engine | Python (FastAPI backend, asyncio scheduler) | Runs 24/7 loop, signal generation, risk sizing, order dispatch |
| Forecasting/AI | TimesFM 3.0, LLM agents (LangGraph), technical indicators | Price/volatility forecasts and decision reasoning |
| Backtesting | Backtrader (event-driven) or VectorBT (vectorized) | Historical strategy validation with equity curve visualization[^3][^4] |
| Database | MongoDB | Trade audit log, predictions, equity curve, config, agent reasoning traces |
| Frontend | React.js + TypeScript + Vite, charting via TradingView Lightweight Charts or Recharts | Dashboard, backtest visualizer, live trade monitor, controls |
| Real-time transport | WebSocket (Socket.IO or native) | Push live price/PnL/prediction updates to UI |

## Broker and Execution Layer

MT5 is the practical default because it has a native, well-documented Python module (`pip install MetaTrader5`) exposing functions for account info, tick/bar history, order placement (`order_send`), open positions, and full deal/order history — everything needed for both the trading loop and the audit log[^1]. Since MT5 itself runs on Windows (or via Wine/VM on Linux), a common pattern is to run the MT5 terminal on a small VPS, with a Python service connected to it locally, exposing results to the rest of the stack via MongoDB and an API — this also naturally satisfies the "24/7" requirement since a VPS doesn't need your laptop running. Alternatives like OANDA's REST API or cTrader Open API are pure-cloud and avoid the Windows/VPS dependency, at the cost of slightly less mature Python tooling than MT5's official package.

## AI and Forecasting Stack

### Time-series forecasting with TimesFM

TimesFM is a good fit as a *forecasting input*, not a standalone decision-maker. The newest version, TimesFM 3.0 (330M parameters, pre-trained on over 1 trillion time points), natively supports multivariate forecasting — meaning it can jointly forecast XAU/USD price alongside correlated series such as DXY, real yields, or volatility indices in a single pass, which single-series models can't do[^5][^6]. It runs zero-shot (no training needed), works from a simple pandas/array interface, and can be installed via `pip install timesfm[torch]`, making it straightforward for an AI coding agent to wire into a Python inference service[^7]. Practically: feed TimesFM a rolling context window of OHLC/tick-derived series (e.g., 512–16k points depending on version) and use its point forecast plus quantile/prediction-interval output as one signal into the decision layer — treat its output as "expected direction and uncertainty over the next N bars," not a trade instruction by itself, since it doesn't inherently know about spreads, news events, or your account risk[^8][^9].

### LLMs and multi-agent decision layer

Rather than a single LLM "black box" placing trades, use a multi-agent pipeline orchestrated with LangGraph, following the pattern seen in open frameworks like TauricResearch's TradingAgents and similar systems: parallel analyst agents (technical, macro/news sentiment, TimesFM-forecast interpreter) fan out simultaneously, feed into a debate/aggregation agent, and finally pass through a deterministic Risk Agent that acts as a hard-rule gatekeeper before any order is sent[^10][^11][^12]. This structure is deliberately chosen because the risk gate is implemented in plain code (not an LLM), enforcing rules like max position size, max daily loss, or max concurrent exposure regardless of what the agents "decide" — LLMs are excellent at synthesizing news/sentiment/context but should never have unchecked authority to size or send trades[^10]. A practical five-role setup for this project: Technical Agent (indicators + price action), Forecast Agent (TimesFM output interpretation), Macro/News Agent (economic calendar, DXY, rate-decision context), Trader/Synthesis Agent (produces a proposed trade with rationale), and Risk Manager Agent (deterministic veto/adjust layer) — all coordinated through a shared state object so every step is logged for the audit trail[^11][^13].

## Trading Logic and Risk Management

This is the part of the system most likely to determine whether the account survives, so it deserves the most rigor. The core idea the user described — "adjusting lot size, stop loss and take profit based on prior wins/losses" — maps to dynamic, volatility- and performance-adjusted position sizing rather than a fixed-lot approach.

- Base risk per trade as a fixed percentage of equity (commonly 0.5–1%), then convert that USD risk into a lot size using the stop-loss distance derived from ATR or market structure, not a fixed pip value[^14].
- Use ATR(14/20) or a short-horizon volatility forecast to size stops proportionally to current market volatility, since gold's volatility regime shifts sharply around macro events[^14].
- Apply fractional Kelly (e.g., 1/4–1/3 Kelly) capped by a volatility ceiling as the "adjust after wins/losses" mechanism: position size = min(volatility-cap size, fractional-Kelly size), recalculated after every closed trade using updated win-rate and payoff-ratio statistics[^14].
- Add hard equity/drawdown gates: automatically pause trading for a cooling-off period (e.g., 24–48 hours) after a defined drawdown threshold (e.g., 5–8%) is breached, with mandatory review before resuming[^14].
- Cap maximum position size (e.g., 3% of equity) and enforce maximum concurrent open risk regardless of what the sizing formula outputs — this is the deterministic backstop the Risk Agent enforces.
- Stress-test the sizing logic against thin-liquidity hours and high-impact news windows (NFP, FOMC, CPI) since gold gaps aggressively around these events[^14].

This gives a layered "de-risking after losses / cautious re-scaling after wins" behavior without letting the account blow up on a bad streak, satisfying the "doesn't go down too bad" requirement directly.

## Backtesting Layer

Two Python libraries dominate: Backtrader (event-driven, bar-by-bar, closely mirrors live execution and order lifecycle including brackets/trailing stops) and VectorBT (vectorized/Numba-accelerated, extremely fast for sweeping thousands of parameter combinations but not designed to mirror live execution logic)[^15][^4]. Backtrader is unmaintained since 2023 but still functional and free, and its event-driven model is the better match here because the "adjust lot/SL/TP based on prior trade outcomes" logic is inherently path-dependent (state carries from trade to trade), which vectorized engines like VectorBT handle awkwardly[^16][^4]. A pragmatic approach: use Backtrader (or a modern event-driven alternative like NautilusTrader, which shares code between backtest and live execution) as the primary backtest engine for realistic path-dependent strategy validation, and optionally use VectorBT separately for rapid parameter-sweep research once the core logic is validated[^17][^4].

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

## Recommended Build Phases

1. **Foundation**: MT5 demo account connection, MongoDB schema, basic FastAPI backend, price ingestion pipeline.
2. **Backtesting core**: Implement Backtrader strategy skeleton with fixed-rule logic (e.g., moving-average/ATR breakout) and equity curve output — validate the pipeline before adding AI.
3. **Risk engine**: Build the volatility/Kelly-based position sizing and drawdown-gate module as a standalone, unit-tested component, since this governs account safety.
4. **AI integration**: Add TimesFM forecasting service, then layer in the LangGraph multi-agent pipeline (technical, forecast, macro, trader, risk-gate agents) feeding into the existing risk engine.
5. **Live execution loop**: 24/7 scheduler polling MT5, running the agent pipeline, and sending orders through the same risk gate used in backtesting to preserve backtest-to-live parity.
6. **Dashboard**: React/TypeScript UI consuming REST + WebSocket APIs, starting with live monitoring, then backtest lab, then audit log and settings.
7. **Paper-trading validation**: Run the full pipeline on a demo account for several weeks, comparing live behavior against backtest expectations before considering real capital.

## Key Risks and Practical Cautions

Gold is highly sensitive to USD strength, real yields, and geopolitical/news shocks, so any forecasting model (including TimesFM) should be treated as probabilistic input, not ground truth, and combined with hard news-event filters (e.g., pause trading around NFP/FOMC/CPI releases) rather than relying purely on statistical forecasts[^14]. LLM agents introduce latency and non-determinism, so the deterministic risk-gate must remain pure code, not an LLM call, to guarantee consistent enforcement of drawdown and position limits even if an agent's reasoning is flawed[^10]. Finally, since Backtrader's open-source codebase has been unmaintained since 2023 and VectorBT's free tier lacks live-trading and can be awkward for path-dependent logic, budget time to validate backtest-to-live parity carefully, or evaluate NautilusTrader as a more modern event-driven alternative that shares code between backtest and live modes[^16][^17][^4].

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

