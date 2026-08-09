const API_URL = process.env.NEXT_PUBLIC_API_URL || '';

export interface AppSettings {
  mode: 'paper' | 'live';
  kill_switch_state: string;
  shadow_mode: boolean;
  shadow_daily_loss_cap_usd: number;
  max_units_cap: number;
  last_reconcile_at: string | null;
  last_reconcile_status: string | null;
}

export interface SettingsUpdate {
  kill_switch_state?: string;
  shadow_mode?: boolean;
  shadow_daily_loss_cap_usd?: number;
  max_units_cap?: number;
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, { credentials: 'include' });
  if (!res.ok) throw new Error(`${path} fetch failed: ${res.status}`);
  return res.json();
}

async function put<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    method: 'PUT',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${path} put failed: ${res.status}`);
  return res.json();
}

async function post(path: string): Promise<void> {
  const res = await fetch(`${API_URL}${path}`, {
    method: 'POST', credentials: 'include',
  });
  if (!res.ok) throw new Error(`${path} post failed: ${res.status}`);
}

export const getSettings = () => get<AppSettings>('/api/settings');
export const updateSettings = (body: SettingsUpdate) => put<AppSettings>('/api/settings', body);
export const runNow = () => post('/api/settings/run-now');
