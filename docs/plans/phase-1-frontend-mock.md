# Phase 1 — Frontend UI with Mock Data (Look & Feel First)

Plan for building the complete Phase 1 frontend per `docs/product/implementation-roadmap.md`.
No backend exists yet — every byte of data comes from a typed mock service layer whose
interfaces become the real API contract (Phase 6 swaps implementations, not components).

---

## 1. Design Language

**Monochrome terminal aesthetic.** Pure black/white/neutral surfaces, with the single
concession of muted emerald/rose for P&L values (and semantic states) because a trading
UI must be scannable instantly. Everything else — backgrounds, borders, text, icons,
charts — is strictly grayscale.

| Token | Light | Dark |
|---|---|---|
| Background | `#fafafa` | `#0a0a0a` |
| Surface (cards) | `#ffffff` | `#111111` |
| Border | `#e5e5e5` | `#1f1f1f` |
| Text primary | `#0a0a0a` | `#fafafa` |
| Text muted | `#737373` | `#a3a3a3` |
| Profit (semantic exception) | `#059669` | `#10b981` |
| Loss (semantic exception) | `#dc2626` | `#f43f5e` |

**Typography**

- **IBM Plex Serif** — titles, view headings, big numbers (hero price, equity), login
  branding. The serif gives the terminal a "financial institution" gravitas.
- **Google Sans Flex** — body text, labels, tables, forms, nav. Variable axes used for
  hierarchy (weight + optical size), loaded via Google Fonts CDN.
- **Google Sans Code** (mono) — timestamps, tickers, agent log transcripts, JSON-ish
  data readouts where monospace aids scanning.

Both loaded from Google Fonts (`IBM+Plex+Serif`, `Google+Sans+Flex`, `Google+Sans+Code`).

**Density & spacing:** compact, data-dense layouts (12px base gaps, tight tables) — this
is an operator terminal, not a marketing site. Generous whitespace reserved for hero
numbers and view headers.

**Radii:** small radii (`rounded-lg` max) — sharp, technical feel.
**Shadows:** minimal; elevation via subtle border contrast, not shadows.
**Icons:** lucide-react only, stroke 1.5px, sized 14–16px inline, 20–24 in the dock.

**Theme:** dark mode default, light mode full parity, class-based toggle
(`document.documentElement.classList`), persisted in `localStorage`, no-flash inline
script in `index.html`. Theme toggle lives in the top status bar.

---

## 2. Tech Stack & Dependencies to Add

Already present: React 19, Vite 8, Tailwind 4, oxlint, prettier, TypeScript 6.

| Add | Purpose |
|---|---|
| `gsap` + `@gsap/react` | All animation (dock magnification, transitions, counters, reveals) |
| `lucide-react` | Icon set (the only icon source) |
| `lightweight-charts` | Live price chart (View 1) — candlesticks, EMA overlays, markers |
| `recharts` | Backtest equity/drawdown curves, auxiliary analytics (View 2, 3) |
| `zustand` | Mock data store + streaming tick engine state |
| `shadcn/ui` (CLI init) | Component base: Button, Card, Dialog, Sheet, Table, Tabs, Tooltip, Select, Input, Switch, Badge, Sonner (toasts), ScrollArea, DropdownMenu, Skeleton, Command |

shadcn is initialized for Tailwind v4 with a neutral base palette (no default theme
colors — we override tokens to the monochrome scale above). Charts use shadcn's Chart
wrapper (Recharts underneath) for backtest/audit, and raw Lightweight Charts for the
live price panel.

No router library — four views + login are a simple state switch (zustand), because a
dock-driven app shell doesn't need URL routing for v1.

---

## 3. Architecture

```
src/
├── api/                     # THE contract (backend implements this in Phase 2+)
│   ├── contract.ts          # TypeScript interfaces for all REST resources + WS events
│   └── mock/                # Mock implementations only (deleted in Phase 6)
│       ├── rest.ts          # All REST-shaped methods, returning Promise<T>
│       ├── stream.ts        # WebSocket-shaped: mock tick/decision/PnL emitters
│       ├── generators.ts    # Deterministic-ish fake data factories (seeded)
│       └── backtest.ts      # Simulated backtest run (progress events + results)
├── store/
│   ├── app.ts               # View state, auth session, theme
│   └── market.ts            # Live market/positions/account state (fed by stream.ts)
├── components/
│   ├── shell/               # Dock, TopBar, ViewContainer, ThemeToggle
│   ├── ui/                  # shadcn primitives (CLI-generated) + shared overrides
│   ├── charts/              # PriceChart (LWC), EquityChart, DrawdownChart (shadcn/Recharts)
│   ├── motion/              # Reusable GSAP primitives: Reveal, CountUp, StaggerList
│   └── [view components]    # components/live/, components/backtest/, etc.
├── views/
│   ├── LoginView.tsx
│   ├── LiveView.tsx
│   ├── BacktestView.tsx
│   ├── AuditView.tsx
│   └── SettingsView.tsx
├── lib/                     # utils, formatting (money, pips, dates), session clock logic
├── App.tsx                  # Auth gate → Shell + active view
└── index.css                # Tailwind 4 theme tokens (colors, fonts, dark variant)
```

**Mock streaming engine** (`api/mock/stream.ts`): a `setInterval`-driven generator that
emits realistic XAU/USD ticks (random walk around ~$2,650 with per-session volatility),
updates open-position P&L, occasionally pushes agent-decision events, and updates account
metrics. Views subscribe through the zustand store exactly the way they'll later
subscribe to real WebSocket data.

**API contract first** (per roadmap): `api/contract.ts` is written before any view. It
defines REST resource shapes (`Position`, `Trade`, `AgentRun`, `RiskConfig`, `BacktestRun`,
`BacktestResults`, `ConfigVersion`, `AccountSummary`) and WS event shapes
(`tick`, `position_update`, `agent_event`, `account_snapshot`). Every mock and every
component imports from `contract.ts` only — nothing else.

---

## 4. App Shell

### 4.1 Login (split screen)

- **Left (creative side):** full-height black panel (inverted in light mode). A large
  IBM Plex Serif "XAU/USD" masthead with a gold-trading twist: a live-feeling
  generative **price line drawing itself across the panel** (GSAP SVG path animation of
  a mock candlestick silhouette), annotated with lucide `TrendingUp`/`Activity` marks,
  session labels (London/NY/Asian) and faint grid lines — a monochrome "chart as art"
  backdrop. Small caption: "Automated Day-Trading System · Operator Console".
- **Right:** single password field + unlock button ("Enter console" with
  `ArrowRight`/`KeyRound` icon), nothing else. Any password succeeds (mock); GSAP
  panel-split exit animation slides the two halves out in opposite directions into the
  app shell.
- Session persisted in `localStorage` (mock); the auth gate wraps everything.

### 4.2 macOS-style Dock (primary navigation)

Bottom-center, always visible, glassmorphism bar (`backdrop-blur`, subtle 1px border,
translucent surface).

- Items: Live (`Activity`), Backtest (`FlaskConical`), Audit (`ScrollText`),
  Settings (`Settings2`), — separated by a divider — Kill Switch (`Power`), and
  Theme Toggle (`Sun`/`Moon`).
- **Magnification engine:** authentic macOS distance-based magnification — each icon's
  scale/y-offset is a continuous function of pointer distance to that icon, recomputed
  on pointer move. Implemented with GSAP `gsap.quickTo()` per icon (scale + y + width)
  so rapid side-to-side pointer sweeps are lag-free; neighboring icons get partial
  magnification creating the classic "wave" as the pointer travels across the dock.
  Icon scale range 1.0→1.6, influence radius ~2 icons each side, spring-like
  `ease: "power3.out"` decay.
- Active view indicator: small dot under the icon (GSAP dot-slide animation between
  items, like macOS minimize).
- Tooltips on hover (shadcn Tooltip) with view name.
- Dock entrance: GSAP spring-up stagger on app load / after login.
- Kill switch dock icon reflects live state: neutral outline normally, pulsing filled
  red-dot badge when kill switch is armed/paused (clicking opens the same confirm
  dialog as in Settings).

### 4.3 Top Status Bar (all views, always visible)

Slim (~40px) bar, left → right:

1. Wordmark: "XAU/USD" (Plex Serif, small) + system state pill (`Running` green-dot /
   `Paused` red-dot — monochrome pill, dot uses semantic color only)
2. Session clock: current session (London/NY/Asian) + GMT time, rollover window
   indicator (21:00–22:00 GMT shows `MoonStar` "Rollover" state)
3. Daily P&L vs 4% cap: mini progress bar + value
4. Drawdown vs 5% gate: mini progress bar + value
5. Equity + balance (CountUp ticker, mono)
6. Theme toggle (Sun/Moon with GSAP rotate-swap)

The bars fill with semantic color only when crossing thresholds (≥70% amber nudge,
≥90% red) — otherwise neutral. This is the "safety telemetry always in view" surface.

### 4.4 View transitions

Dock click → current view GSAP fades/slides out (y: 12, 0.25s), new view staggers in:
cards rise + fade with 40ms stagger, charts draw in (clip-path wipe left→right), numbers
count up from 0 to value. `ViewContainer` centralizes this.

---

## 5. Views

### View 1 — Live Monitoring (`LiveView`)

Layout (desktop-first, 12-col grid, full height minus dock):

- **Hero row:** current XAU/USD bid/ask price — large Plex Serif number with live
  CountUp on every mock tick, bid/ask spread in mono, 24h change badge
  (`ArrowUpRight`/`ArrowDownRight`, mono). Session clock chip cluster.
- **Price chart panel (span 8):** TradingView Lightweight Charts — candlesticks, EMA 20
  + EMA 50 overlays, trade/setup markers, session shading, timeframe switch
  (M5/M15/H1/H4 tabs). GSAP panel entrance + a subtle "new candle pop" on tick updates
  at the right edge (handled via LWC update, no jank).
- **Account summary card (span 4):** balance, equity, open risk (vs 3% cap),
  daily P&L (vs 4% cap), drawdown (vs 5% gate) — each a mono value + micro progress
  bar. Risk-cap proximity animates bar color (neutral → amber → red).
- **Open positions table (span 8):** direction badge (Long/Short with
  `ArrowUpRight`/`ArrowDownRight`), lots, entry, SL, TP, live P&L (semantic green/red,
  CountUp per tick), duration. Empty state: "No open positions" with icon.
- **Agent decision feed (span 4):** live-streaming vertical feed of agent runs:
  "Setup detected → Technical → Forecast → Macro → Decision" entries appearing with
  GSAP slide-in, each expandable (accordion) to show per-agent rationale text, model
  used, latency. New entries arrive from mock stream every ~30–90s. Status icons per
  agent (`LineChart`, `BrainCircuit`, `Newspaper`, `Scale`, `ShieldCheck`).

### View 2 — Backtest Lab (`BacktestView`)

Two-column: parameter form (left, ~span 4) / results (right, span 8).

- **Form:** risk % (1%), Kelly fraction (¼), session window pickers, timeframe pair
  config (H4 bias / M15 entry presets + custom), trailing stop toggle, date range
  selector, ATR period. shadcn inputs/sliders/switches. Preset chips
  ("Default v1", "Aggressive", "Conservative") fill the form with GSAP micro-feedback.
- **Run button:** starts mock run — simulated progress: indeterminate shimmer →
  staged progress messages ("Loading history…", "Simulating 1,842 bars…", "Computing
  stats…") with a progress bar and elapsed timer, ~6–10s total, cancelable.
- **Results:** equity curve chart (shadcn/Recharts area, GSAP draw-in), drawdown chart
  beneath it (same X axis), stats panel (Plex Serif big numbers): Sharpe, Sortino, max
  drawdown, win rate, payoff ratio, total trades, net P&L. Trade list table below:
  sortable columns (in/out, direction, lots, P&L, duration, R multiple). Run history
  sidebar listing previous mock runs (click to re-render results).

### View 3 — Audit / History (`AuditView`)

Tabbed: **Trades** | **Agent Runs** (shadcn Tabs).

- **Trades tab:** searchable (Command palette-style filter box), filterable
  (date range, direction, outcome, session) table of closed trades. P&L in semantic
  color, everything else mono/neutral. Filters animate in with a Sheet or inline
  dropdowns.
- **Agent Runs tab:** chronological log of *every* agent run (traded or not) — the
  "no silent decisions" view. Each row: timestamp, trigger setup, models used, latency,
  outcome badge (Trade placed / Passed / Risk-gate veto).
- **Detail drill-down (both tabs):** clicking a row opens a right-side Sheet sliding in
  (GSAP) with the full story: TimesFM forecast (mini chart of the forecast interval),
  per-agent debate transcript (styled chat-log with agent avatars/icons), risk
  calculation inputs (equity at entry, ATR, SL distance, computed lots, Kelly
  adjustment), and the final decision rationale.

### View 4 — Settings / Risk Controls (`SettingsView`)

Sectioned, calm, generous spacing:

- **Risk parameters editor:** the PRD defaults as editable fields with inline
  validation and reset-to-default buttons: risk/trade 1%, daily loss 4%, drawdown
  gate 5%, cooling-off 24h, open-risk cap 3%, Kelly ¼. "Save changes" triggers a mock
  version-log entry + Sonner toast + a GSAP confirmation pulse on the section.
- **Kill switch:** a deliberate, scary-by-design control — outlined card with `Power`
  icon, status ("ACTIVE" / "PAUSED — all positions flattened"). Pressing it opens a
  shadcn Dialog with hold-to-confirm button (press-and-hold 1.5s with a GSAP radial
  fill; releasing early cancels — no accidental flattening). Confirmed state flips
  global system-state to Paused (top bar + dock react immediately). Manual re-enable
  is a second hold-to-confirm with a "cooling" countdown.
- **Agent/LLM config:** model selection dropdowns per agent (mock model list),
  OpenRouter settings (API key masked input, base URL), temperature sliders, a
  monthly-spend estimate readout.
- **Config change history:** version log table (timestamp, diff chips showing
  `param: old → new`, reason) — feeds the same mock store the editor writes to.

---

## 6. GSAP Animation Inventory

| Where | Animation |
|---|---|
| Dock | Distance-based magnification via `quickTo` per icon (rapid side-to-side safe); dot-slide active indicator; spring-up entrance |
| Login | SVG price-path line-drawing loop on left panel; split-panel exit on unlock; input focus micro-shifts |
| View transitions | Out (fade+y) → in (stagger cards, clip-path wipe charts) |
| Numbers | `CountUp` on live price, equity, P&L ticks (throttled, tab-aware via `gsap.ticker`) |
| Live feed | New agent events slide-in; badge pop on decision |
| Backtest results | Charts draw-in, stat numbers count up, trade-table rows stagger |
| Sheets/dialogs | Sheet slide-in with `power4.out`, dialog scale-in `back.out(1.4)` |
| Kill switch | Hold-to-confirm radial fill; global pause state pulse |
| Charts | Lightweight Charts candle "pop" on latest bar; Recharts area path draw-in |
| Misc | Toast slide, tooltip fade, table row hover lift, form field focus rings (subtle) |

All animations: `prefers-reduced-motion` respected (GSAP `matchMedia` — swap to
instant states). No layout-thrash properties (transform/opacity/clip-path only).

---

## 7. Mock Data Design

Seeded pseudo-random generators so runs are reproducible:

- **Price engine:** random-walk ticks (σ varies by session: Asian calm, London/NY
  active), aggregatable to M5 candles for the chart; seeded initial history of ~500
  candles per timeframe.
- **Positions:** 0–3 concurrent open positions with plausible entries/SL/TP derived
  from mock ATR; P&L recomputed each tick.
- **Agent runs:** pre-authored rationale text pools per agent role (technical,
  forecast, macro, trader, risk) so the feed reads naturally; outcomes weighted
  (trade / pass / veto).
- **Trades:** ~120 closed trades spanning 3 months for audit tables + drill-down
  transcripts; P&L distribution tuned to look like the PRD's ~62% win-rate profile.
- **Backtest:** parameter-sweep-shaped results — equity curve, drawdown series,
  ~80 trades, stats computed from the same mock series (not hardcoded numbers).

---

## 8. Build Order

Each step ends with the app runnable (`npm run dev`) — no long broken stretches.

| # | Step | Verify |
|---|---|---|
| 1 | Design tokens in `index.css` (Tailwind 4 `@theme`: mono palette, fonts, dark variant); Google Fonts links; ThemeToggle + no-flash script; shadcn init + base components | Toggle works, persists, no flash on reload |
| 2 | `api/contract.ts` — full typed contract; `api/mock/*` — generators, REST methods, streaming tick engine; zustand stores | Unit sanity: run generators in console, shapes typecheck |
| 3 | Shell: TopBar (live metrics bound to mock stream), **Dock with GSAP magnification** (stress-tested with rapid pointer sweeps), ViewContainer transitions | Shell renders with placeholder view; dock feels smooth |
| 4 | **Login split-screen** with animated price-path backdrop + auth gate | Any password enters; session persists; exit animation plays |
| 5 | **Live view**: hero price, LWC price chart (EMAs, markers, timeframe tabs), account card, positions table, agent feed | Streaming mock feels live; P&L ticks; feed populates |
| 6 | **Backtest lab**: form, mock run progress, equity + drawdown charts, stats, trade list, run history | Full fake run renders believable results |
| 7 | **Audit view**: tabs, search/filter, tables, detail Sheet with transcript/forecast/risk-inputs | Drill-down tells a complete story per trade/run |
| 8 | **Settings view**: risk editor, hold-to-confirm kill switch (wired to global state + top bar + dock), LLM config, version log | Kill switch round-trips state everywhere; changes log |
| 9 | **Polish pass**: GSAP inventory gaps, empty/loading/error states, `prefers-reduced-motion`, responsive (dock + grid collapse at 1024px/768px), oxlint + `tsc -b` + build clean | Full click-through of all journeys; look & feel sign-off |

**Definition of done (roadmap gate):** all four views render smoothly with realistic
mock data, streaming feels live, and the operator approves the look & feel before
Phase 2 starts.

---

## 9. Notes & Future Swaps

- Everything under `api/mock/` is deleted in Phase 6; components only ever import
  `api/contract.ts` types and store hooks, so integration is an implementation swap.
- Charts: if LWC styling ever fights the monochrome tokens, its series colors are
  fully configurable (up/down candles map to semantic colors, EMAs to neutrals).
- The dock's kill-switch and the top bar are deliberately global (zustand
  `systemState`), so Phase 6 wires one endpoint to many surfaces.