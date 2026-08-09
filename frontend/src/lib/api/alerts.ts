// Alerts API client wrappers (Phase 4)

export type AlertsStatusResponse = {
  enabled: boolean;
  bot_token_configured: boolean;
  chat_id: string;
  chat_id_discovered_at: string | null;
  last_alert_at: string | null;
  last_alert_event_type: string | null;
  last_alert_status: string | null;
};

export type AlertsTestResponse = {
  status: "OK" | "CHAT_NOT_FOUND" | "AUTH_ERROR" | "NO_CHAT_ID" | "SERVER_ERROR" | "INTERNAL_ERROR";
  message_id?: number;
  error?: string;
};

export type AlertsDiscoverResponse = {
  chat_id: string;
  sent_test: boolean;
  error?: string;
};

export type AuditEntry = {
  ts: string;
  component: string;
  level: string;
  message: string;
  context?: Record<string, unknown>;
};

export type AuditResponse = {
  rows: AuditEntry[];
  total: number;
};

async function jsonFetch<T>(input: RequestInfo, init?: RequestInit): Promise<T> {
  const r = await fetch(input, { credentials: "include", ...init });
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
  return r.json();
}

export function fetchAlertsStatus(): Promise<AlertsStatusResponse> {
  return jsonFetch("/api/alerts/status");
}

export function sendTestAlert(): Promise<AlertsTestResponse> {
  return jsonFetch("/api/alerts/test", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
}

export function discoverChat(): Promise<AlertsDiscoverResponse> {
  return jsonFetch("/api/alerts/discover", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
}

export function fetchAudit(params: { component?: string; level?: string; limit?: number } = {}): Promise<AuditResponse> {
  const q = new URLSearchParams();
  if (params.component) q.set("component", params.component);
  if (params.level) q.set("level", params.level);
  if (params.limit) q.set("limit", String(params.limit));
  return jsonFetch(`/api/audit?${q.toString()}`);
}
