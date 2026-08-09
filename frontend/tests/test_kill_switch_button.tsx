import '@testing-library/jest-dom/vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { KillSwitchButton } from '@/components/live/KillSwitchButton';

vi.mock('@/lib/api/live', () => ({
  initKillSwitch: vi.fn().mockResolvedValue({ token: 'test-token', expires_at: '2099-01-01' }),
  confirmKillSwitch: vi.fn().mockResolvedValue({ closed_positions: 1, kill_switch_state: 'ON' }),
}));

describe('KillSwitchButton', () => {
  test('confirm button disabled until typed === "KILL"', async () => {
    render(<KillSwitchButton />);
    const fullWrapper = screen.getByTestId('kill-switch-full');
    const startButton = fullWrapper.querySelector('button')!;
    fireEvent.click(startButton);

    const input = await screen.findByTestId('kill-switch-typed');
    const confirm = await screen.findByTestId('kill-switch-confirm');

    fireEvent.change(input, { target: { value: 'kill' } });
    expect(confirm).toBeDisabled();

    fireEvent.change(input, { target: { value: 'KILL ' } });
    expect(confirm).toBeDisabled();

    fireEvent.change(input, { target: { value: 'KILL' } });
    expect(confirm).not.toBeDisabled();
  });
});
