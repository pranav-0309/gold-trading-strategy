'use client';

import { useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { getSettings, updateSettings, runNow } from '@/lib/api/settings';
import { manualReconcile } from '@/lib/api/live';
import { createSSE } from '@/lib/api/sse';
import { TelegramCard } from '@/components/settings/TelegramCard';

export default function SettingsPage() {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ['settings'], queryFn: getSettings });
  const [maxUnits, setMaxUnits] = useState(5);
  const [shadowCap, setShadowCap] = useState(5);
  const [shadowMode, setShadowMode] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  useEffect(() => {
    if (data) {
      setMaxUnits(data.max_units_cap);
      setShadowCap(data.shadow_daily_loss_cap_usd);
      setShadowMode(data.shadow_mode);
    }
  }, [data]);

  useEffect(() => {
    const cleanup = createSSE({
      types: ['orders', 'reconciliation', 'kill_switch'],
      onEvent: () => qc.invalidateQueries({ queryKey: ['settings'] }),
    });
    return cleanup;
  }, [qc]);

  const save = async () => {
    try {
      await updateSettings({
        max_units_cap: maxUnits,
        shadow_daily_loss_cap_usd: shadowCap,
        shadow_mode: shadowMode,
      });
      setToast('Saved');
      qc.invalidateQueries({ queryKey: ['settings'] });
    } catch (e: any) {
      setToast(`Error: ${e.message}`);
    }
    setTimeout(() => setToast(null), 3000);
  };

  if (!data) return <div className="p-6">Loading...</div>;

  return (
    <div className="p-6 space-y-6">
      <h1 className="text-2xl font-bold">Settings</h1>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Mode</h2>
        <p>Current: <strong>{data.mode}</strong></p>
        <p className="text-sm text-gray-600">Mode change requires backend restart.</p>
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Broker</h2>
        <p>Account ID: {data.mode === 'live' ? 'see OANDA web' : '(practice)'}</p>
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Risk Parameters</h2>
        <label className="block mb-2">
          Max units cap:&nbsp;
          <input
            type="number" min="1" value={maxUnits}
            onChange={(e) => setMaxUnits(Number(e.target.value))}
            className="border px-2 py-1"
            data-testid="max-units-input"
          />
        </label>
        <label className="block mb-2">
          Shadow daily loss cap (USD):&nbsp;
          <input
            type="number" min="0.01" step="0.01" value={shadowCap}
            onChange={(e) => setShadowCap(Number(e.target.value))}
            className="border px-2 py-1"
          />
        </label>
        <label className="block mb-2">
          <input
            type="checkbox" checked={shadowMode}
            onChange={(e) => setShadowMode(e.target.checked)}
            data-testid="shadow-mode-checkbox"
          /> Shadow mode (auto-flatten on cap)
        </label>
        <button onClick={save} className="bg-blue-500 text-white px-4 py-1 rounded" data-testid="save-button">
          Save
        </button>
        {toast && <p className="mt-2 text-sm">{toast}</p>}
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Manual Controls</h2>
        <button onClick={() => runNow()} className="bg-blue-500 text-white px-4 py-1 rounded mr-2">
          Run now
        </button>
        <button onClick={() => manualReconcile()} className="bg-blue-500 text-white px-4 py-1 rounded">
          Reconcile now
        </button>
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">System</h2>
        <p>Last reconcile: {data.last_reconcile_at || 'never'} ({data.last_reconcile_status || '-'})</p>
      </section>

      <section className="border p-4 rounded">
        <h2 className="text-lg font-semibold mb-2">Telegram alerts</h2>
        <TelegramCard />
      </section>
    </div>
  );
}