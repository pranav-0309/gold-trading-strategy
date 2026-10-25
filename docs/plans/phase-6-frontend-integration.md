# Phase 6 — Frontend Integration (real REST + WebSocket, mock removal)

Plan for building Phase 6 per `docs/product/implementation-roadmap.md`: replace every
frontend mock service with the real backend built in Phases 2–5, leaving all
views, components, animations, and the monochrome design language untouched
(except the roadmap-required connection/latency/loading states plus the
small UX polish the operator explicitly allowed).

The contract frozen in `frontend/src/api/contract.ts` is the meeting point:
the backend already implements it (§4 maps every contract method to its
route). The stores (`store/market.ts`, `store/app.ts`, `store/audit.ts`,
`store/backtest.ts`) keep their public shapes; only their transports change.
Components are never modified for data reasons — if a component must change,
it is a plan deviation, not a silent edit.

**Operator decisions (binding for the implementer, from pre-plan questions):**

| Question | Decision | Consequence for this plan |
|---|---|---|
| Closed-trades endpoint | **Build it in Phase 6** | §5 adds a small additive `GET /api/trades` route + repository read on the backend, then wires the audit view to it. This is the only backend code in the phase. |
| Login UX | **Add a username field** | The mock accepted any password; the real `POST /auth/login` needs `{username, password}` and returns a bearer token. LoginView gains a username input (§7). |
| Backtest engine | **Backtrader (operator correction, verified)** | The roadmap/PRD say NautilusTrader, but the repo implements Backtrader (`backtrader` in `pyproject.toml`, `app/backtest/bt_strategy.py`, zero `nautilus` matches). The plan references the Backtrader runner throughout; see the docs-drift note in §14. The unanswered poll-vs-cancel sub-question is locked here as **poll + cancel** (a `DELETE /backtests/{id}` cancel route exists, so wiring it is near-free). |
| Visual scope | **Allow small UX polish** | Beyond the required loading/error/reconnect/latency states (§12), the implementer may fix small visual defects found while wiring (skeletons, spacing, empty states). No redesigns, no animation-system changes, no new views. |

---

## 1. Goal & Verify

**Roadmap goal:** replace all frontend mock services with the real
REST/WebSocket backend.

**Roadmap verify:** full user journeys work against the live demo system —
watch the dashboard as the loop trades, run a backtest from the UI, search
the audit trail, change a risk parameter and see it enforced, trigger and
release the kill switch.

**Phase 6 verify (concrete):** `api/mock/` is deleted and nothing imports it
(verified by repo-wide search); `tsc -b`, `oxlint`, and `vite build` are
clean; every journey below is exercised manually against the demo backend
with MT5 + Mongo running and passes: login → live dashboard streams real
ticks/positions/account; agent feed populates from a real pipeline run; audit
view lists real closed trades and agent runs with working drill-down; a real
Backtrader backtest is launched, polled, cancelled, and re-run to completion
from the Backtest Lab; a risk-parameter save appears in the version log and
is enforced; kill-switch flattens demo positions, pauses, and resumes;
killing the backend mid-session shows the reconnect state and recovers
without a reload.

---

## 2. Locked Decisions (Phase 6)

| Decision | Choice | Rationale |
|---|---|---|
| Transport shape | **Keep every zustand store's public shape; swap transports underneath** | Components were built against the stores, not the mocks. Same discipline as Phases 2–5 (additive, seam-respecting). |
| HTTP client | **One `api/real/client.ts` fetch wrapper** (base URL, bearer header, envelope errors, 401 → logout) | Every REST call funnels through one place for auth, error mapping, and token expiry — no per-store fetch logic. |
| WS client | **One `api/real/socket.ts` client** (token query param, exponential-backoff reconnect, connection-state store) | Reconnect handling is roadmap-required cross-cutting behavior; centralizing it keeps the stores thin. |
| Auth storage | **Bearer token in `localStorage`, expiry from `LoginResponse.expiresAt`, re-login on expiry** (no refresh endpoint exists) | Matches the existing `xau-session`/`xau-theme` persistence pattern; simplest correct option against the Phase 2 auth design. |
| Position P&L | **Trust the server DTO; delete client-side P&L recompute** | `GET /api/positions` and `position_update` events carry server-computed `currentPrice`/`pnl`. The mock-era `computePositionPnl` walk in `market.ts` is deleted, not adapted. |
| Backtest progress | **Poll `GET /backtests/{id}` (~2s), progress bar + elapsed timer; cancel via `DELETE`** | Real runs take minutes; the mock's fake stage messages ("Simulating 1,842 bars…") have no server equivalent and are dropped (§9). |
| Single-flight backtest | **Surface the 409, don't queue** | `POST /backtests` returns 409 while a run is active. The UI shows "a run is already in progress" with a link to it — no client-side queue. |
| Kill-switch errors | **Treat 503 as paused-with-warning** | The backend pauses first and flattens second, so a 503 means "paused, but N positions failed to close" with a detail list — the UI must show both facts, not a generic error (§10). |
| Loop controls | **Read-only status indicator on Live view; start/stop in Settings** | The roadmap doesn't require loop controls in the UI, but Phase 5 built the routes and the monitor needs visibility. Minimal surface, no new views. |
| Docs drift | **Do not "fix" roadmap/PRD engine references in this phase** | The NautilusTrader→Backtrader divergence is recorded in §14 as a follow-up docs task, not implemented here. |

---

## 3. Scope Boundary

**Phase 6 delivers:** the contract-audit first step (§14); the one backend
addition (`GET /api/trades`, §5); the real REST client + WS client with
reconnect (§6); auth/token plumbing + username login (§7); the four store
swaps (§8); live Backtest Lab against the Backtrader runner (§9); end-to-end
kill switch + `system_state` handling (§10); connection/latency/loading
states (§12); full mock deletion (§13); manual journey verification (§1).

**Phase 6 does NOT deliver:** any change to detector/risk/pipeline/loop
logic (called over HTTP/WS, never modified); any change to the backtest
runner, cost model, or stats; TimesFM/prompt/model changes; new views, new
routes, or redesigns; production/VPS deployment (unchanged per roadmap
dependency notes); multi-operator auth or token refresh (no such backend
exists).

---

## 4. Endpoint Map (contract method → real route)

Verified against `backend/app/api/` at plan time. The implementer's first
job is the contract audit in §14, which re-confirms each row (field names,
envelopes, query params) before any store is touched.

| Contract (`TradingApi` / `AuthApi` / `LoopApi`) | Backend route | Notes |
|---|---|---|
| `login({username, password})` | `POST /auth/login` → `{token, expiresAt}` | Public (no auth). New username field on the form. |
| `getAccountSummary()` | `GET /api/account/summary` | Server-computed caps/percentages; replaces `computeAccountSummary`. |
| `getPositions()` | `GET /api/positions` | Server-computed `currentPrice`/`pnl`; fallback to entry price pre-first-tick (backend docstring). |
| `getHistory(timeframe)` | `GET /api/history?timeframe=&limit=` | Default limit 500, max 2000. `M1` rejected (422) — the UI only uses M5/M15/H1/H4. |
| `getTrades(filter?)` | **NEW `GET /api/trades` (§5)** | The only missing route. Query params mirror the agent-runs convention (`direction`/`outcome`/`session`/`from`/`to`/`limit`). |
| `getAgentRuns(filter?)` | `GET /api/agent-runs?outcome=&from=&to=&limit=` | 422 on bad outcome; newest-first. |
| Agent drill-down | `GET /api/agent-runs/{run_id}` | Full run + setup bundle + forecast ref + provenance — richer than the list row; use for the DetailSheet. |
| `getRiskConfig()` / `saveRiskConfig(cfg, reason)` | `GET /api/risk-config` / `PUT /api/risk-config` | **Audit first:** confirm the PUT request-body shape (config + reason) against `routes_config.py` — the contract's `(cfg, reason)` signature must map exactly. |
| `getConfigVersions()` | `GET /api/config-versions` | Unchanged semantics. |
| `startBacktest(params)` | `POST /api/backtests` | Returns the full run (not just an id). 409 `ConcurrencyBusy` while active; 422 when the window has no stored M15 history. |
| `getBacktestRun(id)` / `getBacktestHistory()` | `GET /api/backtests/{run_id}` / `GET /api/backtests` | History returns summaries (curves/trades omitted); full curves/trades come from the single-run GET. `error` payload when `failed` (already in the contract). |
| Cancel backtest | `DELETE /api/backtests/{run_id}` | 409 on terminal runs. The store's `cancel()` maps here (§9). |
| `triggerKillSwitch()` / `resumeTrading()` | `POST /api/kill-switch` / `POST /api/resume` | Kill returns void on full success, 503 with failure list on partial flatten; both publish `system_state` on WS (§10). |
| `getLoopStatus()` / `startLoop()` / `stopLoop(reason)` | `GET /api/loop/status`, `POST /api/loop/start`, `POST /api/loop/stop` | Minimal UI surface (§11). Note `stop` requires `{reason}`. |
| WS stream | `GET /ws/stream?token=` (WebSocket) | Native WS (no Socket.IO dependency — nothing to install). Auth failure closes with 4401 pre-accept. Events: `tick`, `position_update` (+`closed`), `agent_event`, `account_snapshot` (+`formingCandle`/`lastCompletedCandle`), `system_state`, `loop_*` emissions from Phase 5. **Audit first:** confirm the broadcaster's envelope field naming maps 1:1 onto the contract's `StreamEvent` union — any mismatch is adapted once, inside the socket client. |

Backend error conventions (already established, the fetch wrapper maps
them): 401 missing/bad token, 422 validation, 404 unknown id, 409
busy/terminal-state conflict, 502/503 broker-or-DB failure with the JSON
error envelope.

---

## 5. Backend Addition: `GET /api/trades` (the only backend code)

Everything the audit view needs exists in Mongo (`trades` collection,
lifecycle arrays from Phase 5) except a read path. This is a small,
additive, Phase-2-convention-following addition — no existing route is
touched.

- **Repository read:** newest-first closed-trade listing over the `trades`
  collection with optional filters (direction, outcome, session, `from`/`to`
  timestamps) and a capped `limit` (same default/max pattern as
  `routes_agents.py` / `routes_backtest.py`). Open lifecycle legs (no exit
  yet) are excluded — this endpoint serves *closed* trades for the audit
  trail; open positions come from `GET /api/positions`.
- **Route:** `GET /api/trades` under `/api`, behind `require_auth`, returning
  the contract `Trade` shape (field-name mapping verified in the §14 audit:
  ticket→`id`, ms timestamps, `rMultiple`, `mfe`/`mae`, `session`,
  `agentRunId` link where the lifecycle record carries it).
- **Error mapping:** DB failure → 502/503 per the existing convention; bad
  filter values → 422.
- **Tests:** route tests in the Phase 2/3 style (auth-gated, 401 without
  token, filter combinations, limit caps, empty-store behavior) against the
  throwaway test database. `ruff` + `mypy --strict` clean.

If the audit reveals the lifecycle records already carry everything the
contract's `Trade` needs, this stays a thin read; any field that cannot be
served honestly (e.g. `mfe`/`mae` if never persisted) is documented as a
gap with a named follow-up, not fabricated.

---

## 6. Frontend Module Layout

```
frontend/src/
├── api/
│   ├── contract.ts            # UNTOUCHED — still the single source of truth
│   ├── real/
│   │   ├── client.ts          # Authenticated fetch wrapper (base URL, bearer,
│   │   │                      # envelope errors, 401 → logout signal)
│   │   ├── auth.ts            # login(), token load/save/clear, expiry check
│   │   ├── rest.ts            # TradingApi + LoopApi over client.ts
│   │   └── socket.ts          # WS client: connect(?token=), backoff reconnect,
│   │                          # envelope→StreamEvent mapping, connection-state
│   └── mock/                  # DELETED in §13 (rest, stream, generators, backtest)
├── store/
│   ├── connection.ts          # NEW: 'connecting'|'live'|'reconnecting'|'offline'
│   │                          # + last-event age + manual retry trigger
│   ├── market.ts              # Same public shape; real rest+socket inside;
│   │                          # server P&L replaces client recompute
│   ├── app.ts                 # Real auth + risk-config + kill-switch wiring
│   ├── audit.ts               # Real trades/runs + server-side filter params
│   └── backtest.ts            # Real start/poll/cancel lifecycle
├── views/ + components/       # Unchanged except: LoginView (username field),
                               # connection banner mount, latency displays,
                               # backtest progress copy, allowed polish (§12)
└── .env / .env.example        # Already contain VITE_API_BASE_URL + VITE_WS_URL —
                               # verified present; no new keys expected
```

**Hard rules:** components import store hooks and `contract.ts` types only
(same rule as Phase 1, with `api/real/*` allowed solely inside stores).
No new runtime dependencies — `fetch` + native `WebSocket` cover everything
(the backend deliberately uses native WS, so no Socket.IO client is added).
No view-model reshaping inside `rest.ts`: server DTOs are returned as-is
once the audit confirms they match the contract; the single envelope-mapping
exception lives in `socket.ts`.

---

## 7. Auth & Login

- `LoginView` / `LoginForm` gain a **username input** above the password
  field (operator decision). Both are sent to `POST /auth/login`.
- On success the token + `expiresAt` persist in `localStorage` (alongside
  the existing `xau-session`/`xau-theme` keys); every REST call attaches
  `Authorization: Bearer <token>` and the WS connects with `?token=`.
- On 401 (or detected expiry) the client clears the token and returns to
  the login screen with a "session expired" note — never a silent stuck
  state, never an auto-retry loop with a dead token.
- Logout clears the token and closes the socket.
- The hold-to-confirm kill-switch and session persistence behaviors are
  otherwise unchanged.

---

## 8. Store Swaps (public shapes unchanged)

**`market.ts`** — `init()` hydrates from real REST (account, positions,
agent runs, per-timeframe history); `start()` opens the real socket instead
of `mockStream`; `handleEvent` keeps its switch but the `account_snapshot`
branch stops recomputing P&L client-side (server positions are authoritative)
while keeping the M5 `lastCompletedCandle` append + `mergeM5` hydration-race
logic verbatim. `refreshCandles` calls real `getHistory`. The
`onSystemStateChange` mock subscription is replaced by the socket's
`system_state` event driving both this store and `app.ts` consistently.

**`app.ts`** — `loadSettings`/`saveRiskConfig` hit the real config routes
(the version-log prepend behavior is kept, now with server-issued versions);
`triggerKillSwitch`/`resumeTrading` hit the real control routes with the
§10 error semantics; `login`/`logout` become token-based (§7). The dock and
top bar react to the same `systemState` as today — that global-reaction
wiring is explicitly preserved.

**`audit.ts`** — `load()` fetches real trades (new §5 endpoint) + agent
runs; filter UI passes `TradeFilter`/`AgentRunFilter` through as server
query params instead of filtering the mock cache in memory. The drill-down
sheet fetches `GET /api/agent-runs/{run_id}` for the full transcript,
forecast reference, and risk inputs. Loading floor/skeleton behavior is
kept; genuine empty results (no trades yet on a fresh demo) get a proper
empty state (§12).

**`backtest.ts`** — the largest store change, detailed in §9. The
`mergeRows` newest-first history logic and `select`/`teardown` semantics are
kept; the mock-run engine underneath is replaced.

---

## 9. Backtest Lab Live (Backtrader runner)

- **Start:** form validation unchanged; `POST /api/backtests` with the same
  `BacktestParams`. Map 422 (empty-history window) to an inline form error
  naming the date range; map 409 (run active) to a notice linking to the
  in-progress run — no client-side queue.
- **Progress:** poll `GET /backtests/{id}` on a short interval (~2s,
  module constant) while `status` is `queued`/`running`; render the
  server's `progress` 0..1 plus an elapsed timer. The mock's staged text
  ("Loading history…", "Simulating N bars…") is dropped — there is no
  server equivalent, and inventing stages would be fake precision. A
  neutral "Run queued / running…" label plus progress bar replaces it.
- **Cancel:** the existing cancel control calls `DELETE /backtests/{id}`;
  terminal-run 409s resolve locally (the run already finished — fetch it).
  Unmount/teardown invalidates polling exactly as the current token logic
  does for mock timers.
- **Results:** completed runs render from the single-run GET (full
  `equityCurve`, `drawdownCurve`, `trades`, `stats`) through the existing
  equity/drawdown charts, stats panel, and trade list — those components
  already consume the contract shapes. `failed` runs render the server's
  `error` payload (already in the contract) instead of charts.
- **History:** `GET /api/backtests` summaries seed the run-history sidebar;
  selecting a summary fetches its full run for display (summaries omit
  curves/trades for weight — the store must not render a summary as if it
  were complete).

---

## 10. Kill Switch End-to-End

- The dock icon, Settings card, and hold-to-confirm dialog are unchanged;
  they now call `POST /api/kill-switch` / `POST /api/resume`.
- **Success:** `system_state: paused` arrives on WS; positions list empties
  via the subsequent `position_update` (not by locally clearing — the
  server is the truth; the mock-era `setOpenPositions([])` local clear is
  deleted). Top bar + dock react through the existing global state.
- **Partial flatten (503):** show paused state *plus* a warning listing the
  failed tickets from the error detail — the backend deliberately pauses
  before flattening, so "paused with N unclosed" is the honest display.
- **Resume:** `POST /api/resume` → `system_state: running`. Killed
  positions stay closed (same semantics as the mock).
- Manual journey (§1) covers trigger-during-open-positions on demo and
  release, observing both the HTTP result and the WS event.

---

## 11. WebSocket Client & Loop Visibility

- **Connect:** `VITE_WS_URL + /ws/stream?token=<token>`, opened on store
  `start()` (post-login), closed on logout/unmount. Token refresh = reconnect
  after re-login (tokens are time-limited, §7).
- **Reconnect:** exponential backoff with a cap, surfaced through the new
  `connection.ts` store (`connecting` → `live` → `reconnecting` → `offline`
  after the cap). On reconnect, stores re-hydrate REST snapshots (account,
  positions, history tail) before trusting deltas again — deltas missed
  during the outage are never backfilled from the socket.
- **Auth rejection (4401):** do not retry with the same token — route to
  re-login.
- **Latency indicators (roadmap-required):** agent-feed entries already
  carry per-step `latencyMs` — display per-agent latency chips in the feed
  and a run-total in the drill-down. Add a lightweight "data age" readout
  (ms since last `tick`/`account_snapshot`) in the top bar so a stalled
  stream is visible even while the socket claims to be open.
- **Loop visibility (minimal):** Live view shows a small loop-status
  indicator (`running`/`halted`/`stopped` + reason) from
  `GET /api/loop/status` (polled slowly, ~10s, or on demand); Settings gains
  a compact loop card with start/stop (stop requires a reason, per the
  route). No new views; no loop-log streaming in v1.

---

## 12. Cross-Cutting States & Allowed Polish

Already partially present (`settingsLoading`/`settingsError`,
`historyLoading`/`historyError`, audit skeleton floors) — extend to every
data surface, reusing the existing skeleton/empty-state patterns:

- **Loading:** skeletons on first paint per view (keep the deliberate-beat
  floors; they now cover real latency, not mock delay).
- **Error:** per-panel error with retry (backend down, 502/503 broker/DB
  failure) — errors name the failing surface ("Positions unavailable"),
  never a bare stack or status code.
- **Empty:** honest empty states where the demo backend legitimately has no
  data yet (no closed trades, no agent runs before the first setup, no
  backtests ever run, no open positions) — each with the next action
  ("Run a backtest", "Waiting for the next setup…").
- **Reconnect banner:** global, non-blocking, from `connection.ts`
  (`reconnecting…` with retry, `offline` with manual retry) — mounted once
  in the shell, never per-view.
- **Latency/staleness:** §11 indicators; risk-cap bars keep their
  threshold coloring against real values.
- **Allowed polish (operator decision):** small fixes found while wiring
  (skeleton sizing, spacing, copy for the states above) are in scope.
  Out of scope: restyling views, changing the animation system, touching
  the dock magnification, chart-library swaps.

---

## 13. Mock Removal

Final step before verification (never first — the swap needs the mocks as
a behavior reference until each store is proven against the real backend):

- Delete `frontend/src/api/mock/` (`rest.ts`, `stream.ts`, `generators.ts`,
  `backtest.ts`).
- Remove all mock-only imports and helpers: `mockApi`,
  `onSystemStateChange`, `setOpenPositions`, `getMockPrice`/`setMockPrice`,
  `computePositionPnl`/`computePositionPnlPct` (and their `market.ts` use),
  `runMockBacktest`, `STAGE_MESSAGES`/`stageMessages`, `computeAccountSummary`.
- Repo-wide search for `mock` (case-insensitive) must return only historical
  mentions in docs/plans, zero code references. `tsc -b`, `oxlint`, and
  `vite build` clean with the directory gone.

---

## 14. Contract Audit (do this first) & Docs-Drift Note

**Audit (step 0, before any store swap):** the implementer walks §4 row by
row against the running backend and records the outcome: exact request-body
shapes (especially `PUT /risk-config` and `POST /loop/stop`), exact WS
envelope field naming vs the `StreamEvent` union, `Position` id semantics
(ticket?), `Trade` field coverage for the new §5 endpoint, and pagination /
limit defaults. Mismatches are resolved by amending this plan — never by
quietly reshaping data in the client.

**Docs drift (recorded, not fixed here):** `docs/product/implementation-roadmap.md`
(Phase 3, Phase 6 backtest-lab bullet) and `docs/product/gold-trading-strategy-prd.md`
(backtesting section) prescribe NautilusTrader; Phases 3–5 implemented
Backtrader (shared detector/engine code paths preserved — the parity
property the roadmap actually cares about). The follow-up is a small docs
task: update the roadmap/PRD engine references and rationale to Backtrader.
It is explicitly out of Phase 6 scope so the diff stays a pure integration.

---

## 15. Testing Strategy

No frontend test runner exists (`package.json` has no vitest/jest —
`build` is `tsc -b && vite build`, `lint` is `oxlint`). Phase 6 does not
install one; verification is static checks plus the manual journeys in §1:

| Area | Check |
|---|---|
| Static | `tsc -b` + `oxlint` + `vite build` clean, including after mock deletion (§13 search) |
| Auth | Bad credentials rejected; token persisted across reload; expired token returns to login with notice; WS 4401 routes to login, not retry |
| Live | Real ticks move hero price/chart; `position_update` replaces positions wholesale; `account_snapshot` updates account + forming candle; agent feed entry appears from a real pipeline run with latency chips |
| Audit | Real trades + runs list; filters narrow server-side; drill-down loads full run detail; empty states on fresh demo data |
| Backtest | Start → poll → complete renders charts/stats/trades; cancel mid-run marks cancelled; second-start 409 notice; bad-window 422 inline error; failed run shows server error |
| Risk | Save persists, version log prepends server version, invalid values rejected per server validation |
| Kill switch | Flatten + pause + resume against demo positions; 503 partial-flatten path reviewed (forced if possible, otherwise code-reviewed against the route docstring) |
| Resilience | Backend killed mid-session → reconnect banner → recovery without reload; WS outage shows data-age staleness |
| Backend addition | New `GET /api/trades` route tests (auth, filters, limits, empty store) + `ruff` + `mypy --strict` clean |

---

## 16. Build Order

Each step ends with the app runnable (`npm run dev` against the demo
backend); no long broken stretches. Backend-first where the frontend
depends on it.

| # | Step | Verify |
|---|---|---|
| 0 | Contract audit (§14): record every row of §4 against the live backend | Written audit note; plan amended for any mismatch before stores are touched |
| 1 | Backend `GET /api/trades` (§5) + route tests | New tests green; `ruff` + `mypy --strict` clean |
| 2 | `api/real/client.ts` + `auth.ts` (fetch wrapper, token lifecycle, 401 handling) | Login/logout/token-expiry flows work against the real backend in isolation |
| 3 | LoginView username field + real auth (§7) | Bad creds rejected; reload persists; expiry returns to login |
| 4 | `api/real/socket.ts` + `store/connection.ts` (connect, backoff reconnect, 4401, data-age) | Kill-backend drill shows banner → recovery without reload |
| 5 | `market.ts` swap (real init + events, server P&L, `system_state`) | Live dashboard streams real ticks/positions/account; chart timeframes load |
| 6 | `app.ts` swap (settings, kill switch, resume) | Risk save + version log real; kill-switch journey passes on demo |
| 7 | `audit.ts` swap + drill-down detail route | Real trades/runs, server filters, full transcripts, empty states |
| 8 | `backtest.ts` swap (start/poll/cancel/history, §9) | Full lifecycle: run → cancel → re-run → complete with charts |
| 9 | Loop indicator + Settings loop card (§11) | Status visible; start/stop round-trips with reason |
| 10 | Cross-cutting pass (§12) + allowed polish | Every view has loading/error/empty; banner mounted once |
| 11 | Mock deletion (§13) | Zero code `mock` references; `tsc -b` + `oxlint` + `vite build` clean |
| 12 | Full journey verification (§1) against the demo loop | All six journeys pass with the Phase 5 loop live; findings filed as follow-ups, not scope creep |

---

## 17. Dependencies & Environment

**Add:** nothing on either side. Frontend needs no new packages (`fetch` +
native `WebSocket` suffice; no Socket.IO client). Backend addition (§5) uses
the existing FastAPI + PyMongo stack.

**`.env`:** no new keys. Frontend `.env`/`.env.example` already carry
`VITE_API_BASE_URL` + `VITE_WS_URL` (both `http://localhost:8000`, matching
the local-dev-machine target); backend keys are unchanged. If the audit
finds the WS base URL needs a `ws://` scheme rather than `http://`, the
socket client normalizes it — not an env change.

---

## 18. Definition of Done (Roadmap Verify Mapping)

| Roadmap verify | Where satisfied |
|---|---|
| Watch the dashboard as the loop trades | §8 `market.ts` + §11 loop indicator; §16 step 12 with the Phase 5 loop live |
| Run a backtest from the UI | §9 Backtrader start/poll/cancel/complete; step 8 |
| Search the audit trail | §8 `audit.ts` on the §5 endpoint + detail route; step 7 |
| Change a risk parameter and see it enforced | Real config save (§8) + version log; enforcement itself is Phase 3/5 behavior, observed via the dashboard |
| Trigger and release the kill switch | §10 end-to-end; step 6 |
| Loading/error/empty, reconnection, latency | §11 + §12; resilience rows in §15 |

Plus, per this plan: zero mock references; contract file untouched;
components untouched except login/indicators/states/polish; `tsc -b`,
`oxlint`, `vite build`, `pytest` (backend addition), `ruff`, and
`mypy --strict` clean.

---

## 19. Risks & Operational Notes

- **The §14 audit is the phase's chief risk control.** Every prior phase was
  additive-only, so small shape skews (envelope naming, PUT bodies, id
  semantics) may have accumulated unseen. Finding them in step 0 is cheap;
  finding them in step 12 is a rewrite. Do not skip the audit.
- **New-endpoint field gaps.** If lifecycle records lack anything the
  contract's `Trade` requires (`mfe`/`mae`, session), say so in the plan
  amendment and show the gap honestly — never synthesize values.
- **Backtest runs are long and single-flight.** Users will stare at a
  progress bar for minutes and will collide with the 409. The 409 notice
  and elapsed timer are load-bearing UX, not decoration; do not ship the
  swap without them.
- **Kill-switch 503 is the dangerous success.** "Paused but not flat" must
  be unmissable in the UI — it is the one state where the dashboard looks
  safe (paused) while positions remain open.
- **Reconnect re-hydration over deltas.** Anything missed during an outage
  is recovered via REST snapshots, never reconstructed from socket deltas
  — deltas are not a log and must not be treated as one.
- **Token expiry mid-session.** The operator watches for hours; expiry
  handling (§7) must be graceful and loud, not a silent data freeze that
  looks like a quiet market.
- **Loop start/stop is not the kill switch.** The Settings loop card (§11)
  must visually distinguish "stop entries, manage positions" from
  "flatten everything and pause" — confusing the two in the UI is an
  operator-safety defect.

(End of file)
