const API_URL = process.env.NEXT_PUBLIC_API_URL || '';

export interface LiveAccount {
  account_id: string;
  balance: number;
  currency: string;
  margin_used: number;
  margin_available: number;
  unrealized_pnl: number;
  tradeable: boolean;
  last_updated_at: string | null;
}

export interface LivePosition {
  id: string;
  instrument: string;
  side: string;
  units: number;
  avg_price: number;
  unrealized_pnl: number;
  current_stop: number | null;
  opened_at: string;
}

export interface DailyPnl {
  today: number;
  week: number;
  month: number;
  trailing_30d_dd: number;
  shadow_cap_status: { enabled: boolean; total_pnl: number; cap: number };
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, { credentials: 'include' });
  if (!res.ok) throw new Error(`${path} fetch failed: ${res.status}`);
  return res.json();
}

async function post<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(`${path} fetch failed: ${res.status}`);
  return res.json();
}

export const fetchLiveAccount = () => get<LiveAccount>('/api/live/account');
export const fetchLivePositions = () => get<{ positions: LivePosition[] }>('/api/live/positions');
export const fetchDailyPnl = () => get<DailyPnl>('/api/live/daily-pnl');
export const initKillSwitch = () => post<{ token: string; expires_at: string }>('/api/live/close-all/init');
export const confirmKillSwitch = (token: string) =>
  post<{ closed_positions: number; kill_switch_state: 'ON' }>(
    '/api/live/close-all/confirm', { token, typed: 'KILL' },
  );
export const manualReconcile = () => post<{ status: string; mismatches: unknown[]; checked_at: string }>(
  '/api/live/reconcile',
);
