'use client';

import { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  fetchLiveAccount,
  fetchLivePositions,
  fetchDailyPnl,
} from '@/lib/api/live';
import { getSettings } from '@/lib/api/settings';
import { KillSwitchButton } from '@/components/live/KillSwitchButton';
import { ReconciliationStatus } from '@/components/live/ReconciliationStatus';
import { ModeBadge } from '@/components/live/ModeBadge';
import { createSSE } from '@/lib/api/sse';

export default function LivePage() {
  const qc = useQueryClient();

  const account = useQuery({
    queryKey: ['live-account'],
    queryFn: fetchLiveAccount,
    refetchInterval: 60000,
  });

  const positions = useQuery({
    queryKey: ['live-positions'],
    queryFn: fetchLivePositions,
  });

  const dailyPnl = useQuery({
    queryKey: ['live-daily-pnl'],
    queryFn: fetchDailyPnl,
  });

  const settings = useQuery({
    queryKey: ['settings'],
    queryFn: getSettings,
  });

  useEffect(() => {
    const cleanup = createSSE({
      types: ['orders', 'kill_switch', 'reconciliation', 'overview', 'position'],
      onEvent: (type, data) => {
        if (type === 'overview') {
          qc.setQueryData(['live-account'], (old: any) => ({ ...old, ...data }));
        }
        if (type === 'position') {
          qc.setQueryData(['live-positions'], (old: any) => ({
            positions: data.position ? [data.position] : [],
          }));
        }
        if (type === 'kill_switch' || type === 'reconciliation') {
          qc.invalidateQueries({ queryKey: ['settings'] });
        }
      },
    });
    return cleanup;
  }, [qc]);

  if (!account.data || !positions.data) return <div className="p-6">Loading...</div>;

  const mode = settings.data?.mode ?? 'paper';
  if (mode !== 'live') {
    return (
      <div className="p-6">
        <p>
          Live mode is not active. Switch to live mode from{' '}
          <a href="/settings" className="underline">/settings</a> after the paper trading gate has passed.
        </p>
      </div>
    );
  }

  return (
    <div className="p-6 space-y-6">
      <header className="flex justify-between items-center">
        <h1 className="text-2xl font-bold">Live Trading</h1>
        <div className="flex gap-2">
          <ModeBadge mode="live" shadowMode={settings.data?.shadow_mode} />
          <KillSwitchButton variant="full" />
        </div>
      </header>

      <section className="grid grid-cols-4 gap-4">
        <div className="border p-4 rounded">
          <h2 className="text-sm text-gray-600">Balance</h2>
          <p className="text-2xl">{account.data.balance.toFixed(2)} {account.data.currency}</p>
        </div>
        <div className="border p-4 rounded">
          <h2 className="text-sm text-gray-600">Margin Available</h2>
          <p className="text-2xl">{account.data.margin_available.toFixed(2)}</p>
        </div>
        <div className="border p-4 rounded">
          <h2 className="text-sm text-gray-600">Unrealized P&L</h2>
          <p className="text-2xl">{account.data.unrealized_pnl.toFixed(2)}</p>
        </div>
        <div className="border p-4 rounded">
          <h2 className="text-sm text-gray-600">Open Positions</h2>
          <p className="text-2xl">{positions.data.positions.length}</p>
        </div>
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Open Positions</h2>
        <table className="w-full text-sm">
          <thead>
            <tr>
              <th>Instrument</th><th>Side</th><th>Units</th>
              <th>Avg Price</th><th>Stop</th><th>P&L</th>
            </tr>
          </thead>
          <tbody>
            {positions.data.positions.map((p) => (
              <tr key={p.id}>
                <td>{p.instrument}</td>
                <td>{p.side}</td>
                <td>{p.units}</td>
                <td>{p.avg_price.toFixed(2)}</td>
                <td>{p.current_stop?.toFixed(2) ?? '-'}</td>
                <td className={p.unrealized_pnl >= 0 ? 'text-green-600' : 'text-red-600'}>
                  {p.unrealized_pnl.toFixed(2)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {positions.data.positions.length === 0 && (
          <p className="text-gray-600">No open positions.</p>
        )}
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Reconciliation</h2>
        <ReconciliationStatus
          lastReconcileAt={settings.data?.last_reconcile_at ?? null}
          lastReconcileStatus={settings.data?.last_reconcile_status ?? null}
        />
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Daily P&L</h2>
        {dailyPnl.data && (
          <div className="grid grid-cols-4 gap-4 text-sm">
            <div><strong>Today:</strong> {dailyPnl.data.today.toFixed(2)}</div>
            <div><strong>Week:</strong> {dailyPnl.data.week.toFixed(2)}</div>
            <div><strong>Month:</strong> {dailyPnl.data.month.toFixed(2)}</div>
            <div><strong>30d DD:</strong> {dailyPnl.data.trailing_30d_dd.toFixed(2)}</div>
          </div>
        )}
      </section>
    </div>
  );
}
