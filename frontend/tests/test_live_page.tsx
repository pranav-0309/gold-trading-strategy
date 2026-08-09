import '@testing-library/jest-dom/vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { expect, test, vi } from 'vitest';
import LivePage from '@/app/live/page';

vi.mock('@/lib/api/live', () => ({
  fetchLiveAccount: vi.fn().mockResolvedValue({
    account_id: 'X', balance: 100000, currency: 'USD',
    margin_used: 0, margin_available: 100000, unrealized_pnl: 0,
    tradeable: true, last_updated_at: '2026-08-07T12:00:00Z',
  }),
  fetchLivePositions: vi.fn().mockResolvedValue({ positions: [] }),
  fetchDailyPnl: vi.fn().mockResolvedValue({
    today: 0, week: 0, month: 0, trailing_30d_dd: 0,
    shadow_cap_status: { enabled: false, total_pnl: 0, cap: 5 },
  }),
  manualReconcile: vi.fn(),
  initKillSwitch: vi.fn(),
  confirmKillSwitch: vi.fn(),
}));

vi.mock('@/lib/api/settings', () => ({
  getSettings: vi.fn().mockResolvedValue({
    mode: 'live', kill_switch_state: 'OFF', shadow_mode: false,
    shadow_daily_loss_cap_usd: 5, max_units_cap: 5,
    last_reconcile_at: '2026-08-07T12:00:00Z', last_reconcile_status: 'OK',
  }),
  updateSettings: vi.fn(),
  runNow: vi.fn(),
}));

vi.mock('@/lib/api/sse', () => ({
  createSSE: vi.fn().mockReturnValue(() => {}),
}));

test('renders live trading page in live mode', async () => {
  const qc = new QueryClient();
  render(
    <QueryClientProvider client={qc}>
      <LivePage />
    </QueryClientProvider>,
  );
  await waitFor(() => expect(screen.getByText('Live Trading')).toBeInTheDocument());
  expect(screen.getByText('No open positions.')).toBeInTheDocument();
});
