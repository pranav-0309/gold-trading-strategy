# Broker Facts (Phase 0 — recorded 2026-09-14)

Facts verified live against the MT5 terminal. These feed Phase 3 (backtesting) and Phase 4 (TimesFM inputs).

## Terminal & Account

| Item | Value |
|---|---|
| Broker | VT Markets (Pty) Ltd |
| Server | `VTMarkets-Demo` |
| Account login | `1147396` (hedging mode, demo) |
| Terminal build at check time | 5836 (6063 offered via LiveUpdate; Python API works on 5836) |
| Terminal path | `C:\Program Files\MetaTrader 5\terminal64.exe` |
| Data folder | `C:\Users\ACER\AppData\Roaming\MetaQuotes\Terminal\D0E8209F77C8CF37AD8BF550E51FF075` |
| Terminal `MaxBars` (common.ini) | 100,000 — caps single `copy_rates_from_pos` requests; page in chunks < 100k (60k works reliably) |
| Account balance at check | 99,707.48 USD |

## Symbols

| Role | Exact symbol name | Path | Digits | Notes |
|---|---|---|---|---|
| Gold | `XAUUSD-VIP` | `VT\Gold-VIP\XAUUSD-VIP` | 2 | "Gold US Dollar". **Plain `XAUUSD` does NOT exist on this broker.** Contract size 100.0, point 0.01. |
| DXY | `USDX.` (trailing dot) | `VT\CFD-Index.\USDX.` | 3 | "US Dollar Index CFD (USD)". Hidden by default — must `symbol_select` before use. |
| (avoid) | `USDX` (no dot) | `Nasdaq\ETF\USDX` | 2 | SGI Enhanced Core ETF — NOT the dollar index. |
| (avoid) | `DX` | `Nasdaq\Stock\DX` | 2 | Dynex Capital Inc — NOT the dollar index. |
| (avoid) | `XAUUSD.crp` | — | 3 | "Not for trading purposes, currency conversion displays only". |

## History Depth (XAUUSD-VIP, measured 2026-09-14)

| Timeframe | Bars | Start (UTC) | End (UTC) | Span |
|---|---|---|---|---|
| M5 | 100,000 | 2025-04-21 05:15 | 2026-09-16 08:45 | ~1y 4mo |
| M15 | 60,574 | 2024-02-20 22:45 | 2026-09-14 12:45 | ~2y 7mo |
| H1 | 15,156 | 2024-02-20 22:00 | 2026-09-14 12:00 | ~2y 7mo |
| H4 | 3,968 | 2024-02-20 20:00 | 2026-09-14 12:00 | ~2y 7mo |

## Operational notes (learned during verification)

- MT5 Python IPC connection breaks while the terminal is mid-update (LiveUpdate `/update` child process running). Symptom: `initialize()` → `(-10005, 'IPC timeout')`. Fix: wait for the updater to finish or restart the terminal, then retry with backoff.
- A failed `mt5.login()` with placeholder credentials can leave the session unusable for subsequent calls; scripts now skip login when credentials are absent and use the terminal's already-logged-in account.
- Server timestamps from the terminal were GMT+3 when verified (2026-09-22, re-checked 2026-10-27) and **move to GMT+2 when US DST ends** (broker notice 2026-11-01), back to +3 at the US spring change. `copy_rates`/`symbol_info_tick`/`history_deals_get` epochs are the **broker server clock, not UTC** and must be shifted by `MT5_SERVER_UTC_OFFSET_HOURS` (3 in US summer, 2 in US winter, set in `.env`). The worker applies this shift on ingress so bars, ticks, deals, and the session/news windows all share true UTC.
- Earlier notes claimed the offset was **fixed year-round**; that was wrong. Stored bars cannot prove it either way — the market's own schedule is server-local, so a constant shift always looks continuous at a DST boundary. Only a live tick settles the question. `Mt5Client.connect()` measures the raw stamp against UTC (`app/broker/clock.py`, 20-min tolerance) and logs one error + one Telegram line if it ever drifts; a stale quote (weekend/holiday) is treated as unmeasurable, not as drift. `backend/app/risk/session.py` now anchors the rollover block to 17:00–18:00 New York so it follows the same switch automatically.
- When backfilling data written under the *other* offset (e.g. `seed_recent_history.py` run across a DST switch), the single env offset is one hour wrong for that span — check bar boundaries before trusting a cross-boundary backfill.
- `USDX.` (DXY) halts daily and publishes no M15 bars through the rollover while `XAUUSD-VIP` trades through. Routine closures are 8 bars, but longer closings run 9–12 bars and holiday eves reach 13 (measured 2026-09-24 across 2.7 y of stored history: 531 daily 8-bar closures, a handful of 6-bar jitter, and two 13-bar holiday-eve closures). Genuine multi-day DXY halts are 197–293 bars. The forecast window's `max_dxy_fill` budget is 24, which clears every benign closure with margin while still aborting a genuine multi-day halt.

## Execution Costs (measured 2026-10-08)

All numbers below come from the MT5 Python API against the live demo terminal (login 1147396, server `VTMarkets-Demo`, per the table above). Method per row in the "How" column; raw samples in the repo agent session, not committed.

| Cost component | Value (USD) | How measured | Sample |
|---|---|---|---|
| Tick spread | **0.27** | `symbol_info_tick` median `ask − bid`, one sample/sec | 60 live ticks, 2026-10-08 09:25–09:27 UTC; min 0.27 / max 0.28 / p10 0.27 / p90 0.28; feed live (ticks < 120 s old) |
| Deal slippage (close side) | **0.00** | `history_deals_get` + `history_orders_get` (45 d), per-deal: `|deal.price − order.price_open|` on OUT (close) legs | 15/15 matched pairs exactly at the broker stop price; 0 exceptions |
| Deal slippage (entry side) | **not obtainable from MT5 history** (see below) | market-order IN deals carry `order.price_open = 0.0` — MT5 discards the requested price for filled market orders; `orders.py` estimated fills are pre-broker and must not be used (per its module provenance warning) | 17 IN deals in window, 0 with a usable requested price |
| Commission | **0.00** / deal | `history_deals_get` deal `commission` field | 32 symbol deals, all 0.00 |
| Swap | charged on legs held through rollover | deal `swap` field, OUT legs | 4.31 USD total across 16 closed legs (0.69 × 3, 2.24 × 1); 0 when closed before rollover |
| Stops level | 20 points (0.20 USD) | `symbol_info().trade_stops_level` | read 2026-10-08 |
| Min volume | 0.01 lots | `symbol_info().volume_min` / `trade_tick_value` defaults | broker fact (re-confirmed) |

Fallback applied for the unmeasurable component: `DEFAULT_SLIPPAGE_USD = 0.0` in `backend/app/backtest/costs.py` — the measured close-side value used as the default, annotated as a lower bound. Re-measure entries before scaling size (an entry fill could slip worse than a broker-triggered close; typical demo risk is ≤ a few points, but it is **unmeasured here**, not proven zero).

## Measured costs (2026-10-08, re-measurement)

Re-run of the same method against the live demo terminal (`backend/scripts/_measure_costs.py`, throwaway probe), trailing 7 days:

| Cost component | Value (USD) | How measured | Sample |
|---|---|---|---|
| Tick spread | **0.275** (median) | `symbol_info_tick` median `ask − bid`, 1 sample / 0.5 s | 60 live ticks; min 0.27 / max 0.28; broker `spread` field = 27 points |
| Commission | **0.00** / deal | `history_deals_get` (7 d) deal `commission` field | 11 symbol deals, all 0.00 |
| Swap | 2.24 (max non-zero) | deal `swap` field over 7 d | 1/11 deals non-zero (2.24 for 1.0 lot); rest 0.00 |

`DEFAULT_SPREAD_USD` in `backend/app/backtest/costs.py` updated to the re-measured median 0.275; slippage and commission defaults unchanged (0.00, consistent with the table above). Entry-side slippage remains unmeasurable from MT5 history.

### How to re-run the measurement (method, for reproducibility)

1. Tick spread: with the terminal running and logged in, sample `mt5.symbol_info_tick("XAUUSD-VIP")` ~60× at 1 s intervals, keep only fresh ticks (age < 120 s vs local clock), take the median of `ask − bid`. Server clock is +3 in US summer / +2 in US winter; the worker's ingress shift makes stored ticks true UTC.
2. Slippage/commission/swap: `mt5.history_deals_get(now − 45 d, now + 4 h)` plus `history_orders_get` (same window, widened ±4 h for the server clock lead); join deals to orders on `deal.order == order.ticket`; slippage per pair is `|deal.price − order.price_open|`. Entry (IN) legs yield `price_open = 0.0` and are excluded.
3. Live-config check (same probe): the `config` singleton (`_id="risk"`) in Mongo read on 2026-10-08 carries `strategyMethod: "detector_only"`.