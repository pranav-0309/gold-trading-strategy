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

export interface OverviewResponse {
  regime: RegimeInfo | null;
  last_close: LastClose | null;
  system: HealthResponse["components"];
  mode: "paper" | "live";
  version: string;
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
