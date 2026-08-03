# UI_DESIGN — Dashboard Design

**Document type:** UI/UX Design Specification
**Status:** Pre-implementation
**Version:** 0.3
**Related:** [`PRD.md`](./PRD.md) (v0.4) §6.5, §10, [`ARCHITECTURE.md`](./ARCHITECTURE.md) (v0.4) §6

This document specifies the Next.js dashboard: pages, components, charts, design system, interactions, and accessibility. The PRD has the high-level; this is the per-page detail.

---

## 1. Design System Summary

Already defined in `PRD.md` §10. Key tokens:

| Token | Value | Use |
|---|---|---|
| `bg.base` | `#0A0A0F` | Page background |
| `bg.elevated` | `#14141A` | Cards, panels |
| `border` | `#1F1F28` | Dividers |
| `text.primary` | `#F5F5F7` | Main text |
| `text.muted` | `#8B8B95` | Secondary |
| `accent.gold` | `#D4AF37` | Brand accent (gold asset) |
| `accent.gold.hover` | `#E5C158` | Hover/active state for gold accent (buttons, links) |
| `state.bull` | `#22C55E` | BULL / long / profit |
| `state.bear` | `#EF4444` | BEAR / short / loss |
| `state.mixed` | `#F59E0B` | MIXED / neutral |
| `font.sans` | `Inter` | UI |
| `font.mono` | `JetBrains Mono` | Numbers, prices |

Theme: dark only in v1 (light mode in v1.2 if requested).

---

## 2. Layout Pattern

```
┌──────────────────────────────────────────────────────────────┐
│ TopBar: [MRG]  [Regime: BULL]  [P&L: +$432 +1.2%]  [KILL]    │
├──────────┬───────────────────────────────────────────────────┤
│ Sidebar  │                                                   │
│          │                                                   │
│ Overview │             Page Content                         │
│ Equity   │             (per route)                          │
│ Backtest │                                                   │
│ Trades   │                                                   │
│ Signals  │                                                   │
│ Regime   │                                                   │
│ Live     │                                                   │
│ Settings │                                                   │
│          │                                                   │
├──────────┴───────────────────────────────────────────────────┤
│ Footer: Last data: 2 min ago · Mode: Paper · v0.1.0         │
└──────────────────────────────────────────────────────────────┘
```

- **TopBar (sticky)**: brand, current regime pill, today's P&L, kill switch (always visible)
- **Sidebar (collapsible on mobile)**: nav, with active route highlighted
- **Footer**: data freshness, mode, version — quick health check. The version string in the footer is rendered from `process.env.NEXT_PUBLIC_APP_VERSION` injected at build time from `frontend/package.json` (via Next.js `env` config / `next.config.ts`). The backend's version field in `/api/health` (`version`) is sourced from `mrg.__version__` (see `OPERATIONS.md` §4.1).

---

## 3. Login Page (`/login`)

Since the dashboard has env-var basic auth, the login page is a simple form:

```
┌─────────────────────────────────┐
│         MRG Trading             │
│                                 │
│  Username:  [_______________]   │
│  Password:  [_______________]   │
│                                 │
│  [ ] Remember me                │
│                                 │
│  [        Sign in        ]      │
└─────────────────────────────────┘
```

- On submit: store credentials in `localStorage` (if "Remember me") and pass to API via `Authorization: Basic` header
- On 401: show error "Invalid credentials"
- On 5xx / network error (timeout, DNS failure, CORS): show error "Backend unavailable. Check that the API is reachable and try again." with a [Retry] button. Do **not** clear stored credentials on transient errors — only clear them on 401 so the user is not forced to re-type.
- On success: redirect to `/`
- No "forgot password" flow in v1 (env vars are the source of truth)

---

## 4. Pages (Per-Route)

### 4.1 Overview (`/`)

The home page. Highest information density. One screen tells you everything important.

**Endpoint:** `GET /api/overview` (per `ARCHITECTURE.md` §6).

**Sections (top to bottom):**

1. **Status banner** — current mode (Paper / Live), last data fetch time, system health (green/yellow/red dot)
2. **Regime card** — current state (BULL/BEAR/MIXED), with the 3 condition indicators (TIPS, DXY, VIX) and their values
3. **Open positions card** — table of open positions with side, units, entry, current price, unrealized P&L, current stop
4. **Performance card** — today's P&L ($ and %), week, month, YTD
5. **Recent signals card** — last 10 signals with type, side, fired/not-fired, reason
6. **Equity sparkline** — small line chart of last 30 days of equity
7. **System health card** — OANDA connection, DB read OK, last candle age, last eval time

**Charts used:** sparkline (Recharts)
**Components used:** Card, Badge (regime pill), Table, Skeleton (loading state)

### 4.2 Equity (`/equity`)

Detailed equity and drawdown analysis.

**Endpoint:** `GET /api/equity` (live + paper) and `GET /api/backtest/runs/{id}` (selected backtest). Compare mode uses a separate endpoint `GET /api/equity/compare?run_ids=...` (live vs. backtest overlay).
- Live mode: backend computes the curve from the local `trades` table; supports `?source=live` query param.
- Backtest mode: frontend fetches the selected `backtest_runs.metrics_json.equity_curve`.
- Compare mode: backend returns two aligned series for overlay.

**Sections:**
1. **Equity curve** — full history, with regime color bands
2. **Drawdown underwater** — same time period, % below peak
3. **Monthly returns heatmap** — years × months
4. **Stats table** — all metrics from `BACKTEST.md` §7, applied to live or backtest equity

**Mode selector:** "Live" / "Backtest" / "Compare" — when comparing, overlay both curves
**Charts used:** line chart (equity), area chart (drawdown), heatmap (Recharts or D3)

### 4.3 Backtest (`/backtest`)

List of past backtest runs + ability to start a new one.

**Endpoint:** `GET /api/backtest/runs` (list), `POST /api/backtest/runs` (start new), `GET /api/backtest/runs/{id}` (detail).

**Sections:**
1. **Run list table** — date range, status, key metrics (PF, win rate, max DD)
2. **"New run" button** → opens modal with a **form-based input** (date pickers, capital field, mode radio). YAML editor is intentionally not exposed in the UI in v1 — config is generated server-side from the form and passed to `cli/run_backtest.py`.
3. **Selected run detail** (when row clicked):
   - Same as `/equity` but for the selected backtest
   - Plus: regime coverage chart, by-regime metrics
4. **Compare mode** — select 2-3 runs to overlay

**Components used:** Table, Modal, Tabs (Live | Backtest | Compare), Charts from `/equity`

### 4.4 Trades (`/trades`)

Filterable log of all closed trades.

**Endpoint:** `GET /api/trades` with filter query params (`date_from`, `date_to`, `side`, `regime`, `exit_reason`).

**Columns:**
- Open time
- Close time
- Side
- Units
- Entry price
- Exit price
- P&L ($)
- P&L (R)
- Duration
- Regime at entry
- Regime at exit
- Exit reason

**Filters:** date range, side, regime, exit reason
**Sort:** any column
**Row click:** expand to show the chart around the trade entry/exit
**Export:** CSV download button

**Components used:** TanStack Table (filterable, sortable), DateRangePicker, DropdownMenu (filters)

### 4.5 Signals (`/signals`)

Every signal, fired or not, with full context.

**Endpoint:** `GET /api/signals` with filter query params (`date_from`, `date_to`, `type`, `side`, `fired`).

**Columns:**
- Timestamp
- Type (ENTRY, TRIM_1, TRIM_2, STOP, etc.)
- Side
- Fired (yes/no)
- Reason
- Regime
- Context (expandable JSON)

**Filters:** date range, type, side, fired/not-fired
**Row click:** expand to show full context JSON (rendered with `@uiw/react-json-view` for syntax highlighting and collapsible nodes)
**"Why didn't it fire?" highlighting:** for not-fired signals, show the reason prominently (e.g., "MIXED regime → 50% size, but compute yielded 0.3 units, below minimum")

**Components used:** TanStack Table, JSON viewer (`@uiw/react-json-view`), Badge (fired/not-fired)

### 4.6 Regime (`/regime`)

Timeline of regime states with indicator overlays.

**Endpoint:** `GET /api/regime` (timeline + indicator overlays in one payload).

**Sections:**
1. **Regime timeline** — colored bands for BULL/BEAR/MIXED across time. Default render is a **Recharts `BarChart`** with one bar per day colored by state (simpler, faster, no LWC license concerns). The TradingView LWC option is reserved for the future if marker/overlay richness is needed.
2. **TIPS chart** — line chart with 20-day change overlay
3. **DXY chart** — line chart with 50-day SMA
4. **VIX chart** — line chart with 25 threshold, plus a 5-day-change sparkline next to the chart for at-a-glance trend
5. **Regime stats** — % time in each state, transitions per month

**Charts used:** Recharts (timeline, TIPS, DXY, VIX) plus a small Recharts sparkline for the VIX 5-day change indicator.

**Components used:** Tabs (Timeline | TIPS | DXY | VIX)

### 4.7 Live (`/live`)

Phase 3 page. Active during live mode.

**Endpoint:** `GET /api/live/account`, `GET /api/live/positions`, `POST /api/live/close-position/{id}`, `POST /api/live/kill-switch`.

**Sections:**
1. **Account summary** — balance, margin used, margin available, unrealized P&L
2. **Open positions** — same as Overview, but live-updating every 60s
3. **Manual controls (collapsed):**
   - **Close position** (per position) — opens a per-position confirm modal
   - **Global Kill Switch** — see flow below
4. **Kill switch (prominent)** — the big red button. The page-level "Flatten all" control is intentionally omitted to avoid two ways to flatten (the kill switch is the single, global flatten path).

**Kill switch UX (F5 in PRD):**
- Click kill switch button in top bar (or on this page)
- Modal 1: "Flatten ALL positions. Are you sure?" with [Cancel] [Continue]
- Modal 2: "Type `KILL` in all caps to confirm" — case-sensitive; the input value must equal exactly `KILL` (not `kill`, `Kill `, etc.) before [Confirm] is enabled
- After confirm: loading spinner, then "All positions closed at HH:MM:SS UAE"
- Telegram alert fires
- Service halts new orders; manual restart required

**Components used:** Button (destructive variant), Modal, Input, Toast (for results)

### 4.8 Settings (`/settings`)

Runtime configuration. Read-only in v1 except for select fields.

**Sections:**
1. **Mode** — current mode (Paper / Live), with "Switch mode" button (2-step confirm if going to Live)
2. **Broker** — OANDA account ID, last successful API call, account state
3. **Risk parameters** — `risk_pct`, `max_units_cap`, ATR multiplier (read-only in v1; changes require restart)
4. **Data sources** — last fetch time for each (candles, DXY, TIPS, VIX, events), health indicator
5. **Event calendar** — "Refresh now" button, last refresh time, upcoming events preview
6. **Alerts** — Telegram bot status (Phase 4)
7. **System** — version, uptime, build hash

**Components used:** Card, Badge, Button, Modal (for mode switch confirmation)

---

## 5. Component Inventory (shadcn/ui)

Components used across the dashboard:

| Component | Used in | Notes |
|---|---|---|
| `Button` | All pages | Variants: default, destructive (kill), outline, ghost |
| `Card` | All pages | For content sections |
| `Badge` | TopBar, Tables | Regime pills, status indicators |
| `Table` | Trades, Signals, Live | Basic HTML table (with TanStack Table for sorting) |
| `Modal` | Kill switch, New backtest, Mode switch | shadcn Dialog |
| `Input` | Login, Settings | Text input |
| `DropdownMenu` | Filters, action menus | shadcn |
| `Tabs` | Equity, Backtest, Regime | Live / Backtest / Compare |
| `Toast` | Action feedback | shadcn Sonner |
| `Skeleton` | Loading states | For charts and tables |
| `DateRangePicker` | Trades, Signals | Custom or shadcn-calendar-based |
| `Tooltip` | All pages | For icon explanations |
| `Switch` | Settings (Phase 4) | For Telegram on/off |
| `Sheet` | Mobile nav | Slide-in sidebar on mobile |

Charts (separate from shadcn):
- `TradingView Lightweight Charts` — price chart
- `Recharts` — line, area, bar, heatmap
- `D3` (if needed) — complex custom visualizations

---

## 6. Chart Specs

### 6.1 Price chart (TradingView LWC)

- **Used in:** Trades detail (chart around entry/exit), Regime page (price overlay)
- **Granularity:** 4H (matches strategy)
- **Range:** default 60 days; user-selectable (1W, 1M, 3M, 6M, 1Y, All)
- **Overlays:** SMA 20, SMA 50 (toggleable)
- **Markers:** entry arrows (green up-arrow) and exit arrows (red down-arrow) on the chart, anchored to the exact 4H candle

### 6.2 Equity curve (Recharts)

- **Type:** `LineChart`
- **X-axis:** time
- **Y-axis:** account equity ($)
- **Options:** log scale toggle, regime bands as backdrop

### 6.3 Drawdown underwater (Recharts)

- **Type:** `AreaChart`
- **X-axis:** time
- **Y-axis:** % below peak (negative)
- **Style:** red fill below zero

### 6.4 Monthly returns heatmap (custom)

- Grid: 12 columns (months) × N rows (years)
- Cell color: green for positive (intensity by magnitude), red for negative
- Hover: shows exact value
- Implementation: HTML `<table>` with calculated background-color

### 6.5 Regime timeline

- Default: **Recharts `BarChart`** with one bar per day, colored by regime state (BULL = `state.bull`, BEAR = `state.bear`, MIXED = `state.mixed`). Rationale: lighter than LWC, no extra license, fast render for hundreds of daily bars, color is consistent with regime pills elsewhere in the UI.
- Alternative (future v1.2+): TradingView LWC with `createSeriesMarkers` for richer per-day markers; not in v1.

### 6.6 Indicator charts (TIPS, DXY, VIX)

- Recharts `LineChart` each
- TIPS: with reference line at 0
- DXY: with reference line at 50-day SMA
- VIX: with reference line at 25 (the regime threshold), **plus a small 5-day-change sparkline (`Recharts LineChart`, ~80×24px) next to the VIX chart** showing the `vix_5d_change` series. This gives an at-a-glance read of whether VIX is trending up or down over the last week — the third regime condition depends on both the level and the 5-day direction (see `STRATEGY.md` §5).

---

## 7. State Management

| State | Tool | Why |
|---|---|---|
| **Server state** (data from API) | TanStack Query | Caching, refetching, dedup, mutations with optimistic updates |
| **Global client state** (auth, current mode) | Zustand | Tiny, no boilerplate |
| **Form state** | React Hook Form + Zod | Type-safe validation |
| **URL state** (filters, selected backtest) | Next.js `useSearchParams` | Shareable links |

**Auth state in Zustand:**
```typescript
interface AuthState {
  username: string | null;
  password: string | null;  // base64 encoded
  setCredentials: (u: string, p: string) => void;
  clear: () => void;
  // Persisted to localStorage if "Remember me" was checked
}
```

API client (`lib/api.ts`) reads from this store and adds `Authorization: Basic` header to every request.

The auth store is wrapped with `zustand/middleware`'s `persist` so credentials survive page reloads (when "Remember me" was checked). The persisted slice is `{ username, password }`; on rehydrate, the next API call re-validates the credentials with a single `/api/health` ping — if it returns 401, the store is cleared and the user is bounced to `/login`. This avoids storing credentials that have been rotated on the server side.

---

## 8. Loading and Error States

Every page handles three states:

| State | UX |
|---|---|
| **Loading** | Skeleton placeholders matching the content shape; never blank |
| **Error** | Inline error message with "Retry" button; logged to console for debugging |
| **Empty** | Friendly empty state: "No trades yet. The strategy will log a trade when it enters the first position." |
| **Stale data** | If last fetch > 5 min ago, show a yellow banner: "Data may be stale (last fetch: X min ago)" |

TanStack Query is configured to refetch on focus and on a 60s interval for the most critical data (Overview, Live pages).

---

## 9. Accessibility

- All interactive elements keyboard-accessible (tab order, focus rings)
- All form inputs have labels
- Charts have text alternatives (data tables) accessible via screen reader
- Color is not the only signal: regime pills include text labels (BULL, BEAR, MIXED), not just color
- Contrast ratio ≥ 4.5:1 for text (verified for our dark palette)
- `aria-live` regions for kill-switch confirmations and toasts
- Skip-to-content link at top of page

---

## 10. Responsive Behavior

- **Desktop (≥1280px):** full sidebar, multi-column layouts on Overview and Equity
- **Tablet (768–1279px):** collapsible sidebar, single-column Overview
- **Mobile (<768px):** the sidebar collapses into a shadcn `Sheet` (slide-in drawer) triggered by a hamburger in the TopBar. We deliberately avoid a bottom-nav pattern here because the nav has 8 items (Overview, Equity, Backtest, Trades, Signals, Regime, Live, Settings) — bottom nav with that many destinations crowds the mobile viewport, while a single hamburger button keeps the chrome minimal. Tables are simplified to key columns with full tables revealed on row tap.

The dashboard is optimized for desktop (where you'll monitor it) but usable on tablet/phone for quick checks.

---

## 11. Performance

- Initial page load: < 2s on a fast connection (LCP)
- Time to interactive: < 3s
- Route transitions: < 200ms
- Chart render: < 500ms for 1000 data points
- Bundle size: < 500KB gzipped for the main routes (achieved with code splitting per route)

TanStack Query caches aggressively; no re-fetching on navigation within the same data scope.

---

## 12. Open Questions

1. **Login page vs. browser auth dialog** — current plan is a custom login page. Alternative: use the browser's built-in HTTP basic auth dialog (simpler, uglier, no "Remember me"). Default: custom page.
2. **Light mode** — not in v1. If user wants it, add in v1.2.
3. **Mobile-first vs. desktop-first** — currently desktop-first with mobile fallback. Could flip if user primarily checks on phone.
4. **Custom theme picker** — out of scope for v1.
5. **Accessibility audit tool** — should we run `axe-core` in CI? Yes, easy to add. Defer to a later release.

---

**End of UI_DESIGN v0.3.** This is sufficient to start building the Next.js shell in Phase 0. The Overview page is the first deliverable; the rest follows in subsequent phases.

## Changelog

### v0.2 → v0.3
| Change | Reason |
|---|---|
| Header version links bumped to PRD v0.4 / ARCHITECTURE v0.4; document version bumped to 0.3 | Cross-doc consistency with parallel v0.4 / v1.3 bumps |
| §1 design tokens: added `accent.gold.hover: #E5C158` row | Provide a distinct hover/active state for gold-accent buttons and links (no separate `hover` color was previously defined) |
| §4: added `**Endpoint:** ...` line per page section mapping to `ARCHITECTURE.md` §6 endpoints | Make the UI ↔ API contract explicit per route |
| §4.2 Equity: specified data source per mode (`?source=live` for live, `/api/backtest/runs/{id}` for backtest, separate `/api/equity/compare?run_ids=...` for compare) | Resolve ambiguity in how the equity curve is loaded for each mode selector |
| §4.3 Backtest: committed to form-based input (not YAML editor) — config is generated server-side and passed to `cli/run_backtest.py` | Avoid maintaining a YAML schema in the UI; form is simpler and less error-prone |
| §4.5 Signals: noted `@uiw/react-json-view` for the expandable JSON context | Resolve "JSON viewer" choice (was generic "JSON viewer") |
| §4.6 Regime: switched default timeline to a Recharts `BarChart` per-day (LWC reserved for v1.2+); added a 5-day-change sparkline next to the VIX chart (per `STRATEGY.md` §5 third regime condition) | Recharts is lighter, license-clean, and consistent with the rest of the dashboard; sparkline matches the regime logic |
| §4.7 Live: removed "Recent orders" section (no backend hook); collapsed manual controls to "Close position" (per-position) + global Kill Switch only (removed redundant "Flatten all") | Avoid implying an unbacked feature; keep one clear flatten path |
| §4.7 Live: explicit that the kill switch input is **case-sensitive** and must equal exactly `KILL` | Document the validation rule so the confirm flow is unambiguous |
