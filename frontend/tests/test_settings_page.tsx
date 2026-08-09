import '@testing-library/jest-dom/vitest';
import { expect, test, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import SettingsPage from '@/app/settings/page';

vi.mock('@/lib/api/settings', () => ({
  getSettings: vi.fn().mockResolvedValue({
    mode: 'live', kill_switch_state: 'OFF', shadow_mode: false,
    shadow_daily_loss_cap_usd: 5, max_units_cap: 5,
    last_reconcile_at: null, last_reconcile_status: null,
  }),
  updateSettings: vi.fn().mockResolvedValue({}),
  runNow: vi.fn().mockResolvedValue({}),
}));

vi.mock('@/lib/api/live', () => ({
  manualReconcile: vi.fn(),
}));

vi.mock('@/lib/api/sse', () => ({
  createSSE: vi.fn().mockReturnValue(() => {}),
}));

test('saves risk card mutations', async () => {
  const qc = new QueryClient();
  render(
    <QueryClientProvider client={qc}>
      <SettingsPage />
    </QueryClientProvider>,
  );
  await waitFor(() => expect(screen.getByTestId('max-units-input')).toBeInTheDocument());

  fireEvent.change(screen.getByTestId('max-units-input'), { target: { value: '7' } });
  fireEvent.click(screen.getByTestId('save-button'));

  await waitFor(() => expect(screen.getByText('Saved')).toBeInTheDocument());
});