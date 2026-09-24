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
- Server timestamps from the terminal are GMT+3 (re-verified 2026-09-22; earlier notes said GMT+4). `copy_rates`/`symbol_info_tick`/`history_deals_get` epochs are the **broker server clock, not UTC** and must be shifted by `MT5_SERVER_UTC_OFFSET_HOURS` (set to 3 in `.env`). The worker applies this shift on ingress so bars, ticks, deals, and the session/news windows all share true UTC.
- `USDX.` (DXY) halts daily and publishes no M15 bars through the rollover while `XAUUSD-VIP` trades through. Routine closures are 8 bars, but longer closings run 9–12 bars and holiday eves reach 13 (measured 2026-09-24 across 2.7 y of stored history: 531 daily 8-bar closures, a handful of 6-bar jitter, and two 13-bar holiday-eve closures). Genuine multi-day DXY halts are 197–293 bars. The forecast window's `max_dxy_fill` budget is 24, which clears every benign closure with margin while still aborting a genuine multi-day halt.