"use client";

import { getApiUrl, getAuthHeader } from "@/lib/store";

export interface HealthResponse {
  status: "ok" | "degraded" | "error";
  components: {
    database: "ok" | "error";
    oanda_api: "ok" | "error" | "unknown";
    last_candle_age_seconds: number | null;
    last_regime_eval_at: string | null;
    last_signal_eval_at: string | null;
    open_positions: number;
  };
  version: string;
  mode: "paper" | "live";
}

export interface RegimeInfo {
  date: string;
  state: "BULL" | "BEAR" | "MIXED";
  persistent_days: number;
  tips_value: number;
  tips_20d_change: number;
  dxy_value: number;
  dxy_sma: number;
  vix_value: number;
  vix_5d_change: number;
  tips_bullish: boolean;
  dxy_bullish: boolean;
  vix_bullish: boolean;
}

export interface LastClose {
  instrument: string;
  granularity: string;
  timestamp: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface OverviewOpenPosition {
  id: string;
  side: string;
  remaining_units: number;
  entry_price: number;
  current_stop: number;
  unrealized_pnl: number;
}

export interface OverviewRecentSignal {
  id: string;
  timestamp: string;
  type: string;
  side: string;
  fired: boolean;
  reason: string;
}

export interface OverviewSystemHealth {
  last_eval_at: string | null;
  mode: string;
}

export interface OverviewResponse {
  regime: RegimeInfo | null;
  last_close: LastClose | null;
  system: HealthResponse["components"];
  mode: "paper" | "live";
  version: string;
  pnl_today: number;
  pnl_week: number;
  pnl_month: number;
  open_positions: OverviewOpenPosition[];
  recent_signals: OverviewRecentSignal[];
  system_health: OverviewSystemHealth;
  alerts_health?: {
    enabled: boolean;
    configured: boolean;
    last_alert_at: string | null;
    last_alert_event_type: string | null;
    last_alert_status: string | null;
  };
}

export class AuthError extends Error {
  constructor() {
    super("Unauthorized");
    this.name = "AuthError";
  }
}

async function getJson<T>(path: string, withAuth: boolean): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (withAuth) {
    Object.assign(headers, getAuthHeader());
  }
  const res = await fetch(`${getApiUrl()}${path}`, { headers });
  if (res.status === 401) throw new AuthError();
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`${path} failed: ${res.status} ${text}`);
  }
  return res.json() as Promise<T>;
}

export async function login(username: string, password: string): Promise<boolean> {
  const res = await fetch(`${getApiUrl()}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  return res.ok;
}

export function fetchHealth(): Promise<HealthResponse> {
  return getJson<HealthResponse>("/api/health", false);
}

export function fetchOverview(): Promise<OverviewResponse> {
  return getJson<OverviewResponse>("/api/overview", true);
}

export interface BacktestRunSummary {
  id: string;
  started_at: string;
  completed_at: string | null;
  status: string;
  mode: "full" | "small_account" | null;
  segment: string | null;
  start_date: string | null;
  end_date: string | null;
  profit_factor: number | null;
  win_rate: number | null;
  max_drawdown_pct: number | null;
  num_trades: number | null;
}

export interface BacktestRunRequest {
  mode: "full" | "small_account";
  start_date: string;
  end_date: string;
  initial_capital?: number;
  initial_capital_small?: number;
  risk_pct?: number;
  slippage_dollars?: number;
  commission_dollars?: number;
  rolling_oos_enabled?: boolean;
}

export interface BacktestRunCreated {
  id: string;
  status: "RUNNING";
}

export interface BacktestRunDetail extends BacktestRunSummary {
  config: Record<string, unknown>;
  metrics: Record<string, number>;
  equity_curve: Array<[string, number]>;
  drawdown_curve: Array<[string, number]>;
  trades: unknown[];
  signals: unknown[];
  monthly_returns: Array<[string, number]>;
  regime_coverage: Record<string, number>;
  by_regime_metrics: Record<string, Record<string, number>>;
  error_message: string | null;
}

export function fetchBacktestRuns(): Promise<BacktestRunSummary[]> {
  return getJson<BacktestRunSummary[]>("/api/backtest/runs", true);
}

export function createBacktestRun(
  req: BacktestRunRequest,
): Promise<BacktestRunCreated> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  Object.assign(headers, getAuthHeader());
  return fetch(`${getApiUrl()}/api/backtest/runs`, {
    method: "POST",
    headers,
    body: JSON.stringify(req),
  }).then((res) => {
    if (res.status === 401) throw new AuthError();
    if (!res.ok) throw new Error(`/api/backtest/runs failed: ${res.status}`);
    return res.json() as Promise<BacktestRunCreated>;
  });
}

export function fetchBacktestRun(id: string): Promise<BacktestRunDetail> {
  return getJson<BacktestRunDetail>(`/api/backtest/runs/${id}`, true);
}

export function chartFileUrl(runId: string, name: string): string {
  return `${getApiUrl()}/api/backtest/runs/${runId}/files/${name}.png`;
}

export interface Trade {
  id: string;
  position_id: string;
  opened_at: string;
  closed_at: string;
  side: string;
  units: number;
  entry_price: number;
  exit_price: number;
  pnl: number;
  r_multiple: number | null;
  regime_at_entry: string;
  regime_at_exit: string;
  exit_reason: string;
}

export interface TradesResponse {
  trades: Trade[];
  total_count: number;
  pnl_summary: { total_pnl: number; wins: number; losses: number };
}

export async function fetchTrades(filters: {
  mode?: "paper" | "live";
  date_from?: string;
  date_to?: string;
  side?: string;
  regime?: string;
  exit_reason?: string;
  limit?: number;
}): Promise<TradesResponse> {
  const params = new URLSearchParams();
  if (filters.mode) params.set("mode", filters.mode);
  if (filters.date_from) params.set("date_from", filters.date_from);
  if (filters.date_to) params.set("date_to", filters.date_to);
  if (filters.side) params.set("side", filters.side);
  if (filters.regime) params.set("regime", filters.regime);
  if (filters.exit_reason) params.set("exit_reason", filters.exit_reason);
  params.set("limit", String(filters.limit ?? 200));
  const res = await fetch(`${getApiUrl()}/api/trades?${params}`, {
    credentials: "include",
  });
  if (!res.ok) throw new Error(`trades fetch failed: ${res.status}`);
  return res.json() as Promise<TradesResponse>;
}

export interface Signal {
  id: string;
  timestamp: string;
  type: string;
  side: string;
  fired: boolean;
  reason: string;
  context_json: Record<string, any>;
  position_id: string | null;
}

export interface SignalsResponse {
  signals: Signal[];
  total_count: number;
  by_type: Record<string, number>;
}

export async function fetchSignals(filters: {
  date_from?: string;
  date_to?: string;
  type?: string;
  side?: string;
  fired?: number;
  limit?: number;
}): Promise<SignalsResponse> {
  const params = new URLSearchParams();
  if (filters.date_from) params.set("date_from", filters.date_from);
  if (filters.date_to) params.set("date_to", filters.date_to);
  if (filters.type) params.set("type", filters.type);
  if (filters.side) params.set("side", filters.side);
  if (filters.fired !== undefined) params.set("fired", String(filters.fired));
  params.set("limit", String(filters.limit ?? 200));
  const res = await fetch(`${getApiUrl()}/api/signals?${params}`, {
    credentials: "include",
  });
  if (!res.ok) throw new Error(`signals fetch failed: ${res.status}`);
  return res.json() as Promise<SignalsResponse>;
}

export interface RegimeDay {
  date: string;
  state: string;
  tips_bullish: boolean;
  dxy_bullish: boolean;
  vix_bullish: boolean;
  persistent_days: number;
}

export interface IndicatorPoint {
  date: string;
  value: number;
  extra: Record<string, any>;
}

export interface RegimeResponse {
  timeline: RegimeDay[];
  indicators: Record<string, IndicatorPoint[]>;
  stats: { days_bull: number; days_bear: number; days_mixed: number };
}

export async function fetchRegime(filters: {
  date_from?: string;
  date_to?: string;
}): Promise<RegimeResponse> {
  const params = new URLSearchParams();
  if (filters.date_from) params.set("date_from", filters.date_from);
  if (filters.date_to) params.set("date_to", filters.date_to);
  const res = await fetch(`${getApiUrl()}/api/regime?${params}`, {
    credentials: "include",
  });
  if (!res.ok) throw new Error(`regime fetch failed: ${res.status}`);
  return res.json() as Promise<RegimeResponse>;
}

export interface EquityResponse {
  equity_curve: Array<[string, number]>;
  drawdown_curve: Array<[string, number]>;
  monthly_returns: Array<[string, number]>;
  metrics: Record<string, number>;
}

export async function fetchEquity(mode: 'paper' | 'live', date_from?: string): Promise<EquityResponse> {
  const params = new URLSearchParams({ mode });
  if (date_from) params.set('date_from', date_from);
  const res = await fetch(`${getApiUrl()}/api/equity?${params}`, { credentials: 'include' });
  if (!res.ok) throw new Error(`equity fetch failed: ${res.status}`);
  return res.json();
}
