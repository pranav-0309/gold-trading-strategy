'use client';

import { useState } from 'react';
import { confirmKillSwitch, initKillSwitch } from '@/lib/api/live';

interface KillSwitchButtonProps {
  variant?: 'compact' | 'full';
  onSuccess?: () => void;
}

export function KillSwitchButton({ variant = 'full', onSuccess }: KillSwitchButtonProps) {
  const [step, setStep] = useState<'idle' | 'confirm' | 'typed'>('idle');
  const [token, setToken] = useState<string | null>(null);
  const [typed, setTyped] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const start = async () => {
    setError(null);
    setLoading(true);
    try {
      const init = await initKillSwitch();
      setToken(init.token);
      setStep('confirm');
    } catch (e: any) {
      setError(e.message || 'Failed to start');
    } finally {
      setLoading(false);
    }
  };

  const confirm = async () => {
    if (!token || typed !== 'KILL') return;
    setError(null);
    setLoading(true);
    try {
      await confirmKillSwitch(token);
      setStep('idle');
      setTyped('');
      setToken(null);
      onSuccess?.();
    } catch (e: any) {
      setError(e.message || 'Failed to confirm');
    } finally {
      setLoading(false);
    }
  };

  if (variant === 'compact') {
    return (
      <button
        onClick={start}
        className="bg-red-600 text-white text-xs px-2 py-1 rounded hover:bg-red-700"
        data-testid="kill-switch-compact"
      >
        KILL
      </button>
    );
  }

  return (
    <div data-testid="kill-switch-full">
      {step === 'idle' && (
        <button
          onClick={start}
          disabled={loading}
          className="bg-red-600 text-white px-4 py-2 rounded hover:bg-red-700"
        >
          {loading ? 'Starting...' : 'KILL SWITCH'}
        </button>
      )}
      {step === 'confirm' && (
        <div className="border border-red-500 p-4 rounded">
          <p className="mb-2">Flatten ALL positions. This is irreversible.</p>
          <input
            data-testid="kill-switch-typed"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="Type KILL"
            className="border px-2 py-1 mr-2"
          />
          <button
            data-testid="kill-switch-confirm"
            onClick={confirm}
            disabled={typed !== 'KILL' || loading}
            className="bg-red-600 text-white px-4 py-1 rounded disabled:opacity-50"
          >
            {loading ? 'Confirming...' : 'Confirm'}
          </button>
          <button onClick={() => { setStep('idle'); setToken(null); setTyped(''); }} className="ml-2 px-4 py-1">
            Cancel
          </button>
        </div>
      )}
      {error && <p className="text-red-600 mt-2">{error}</p>}
    </div>
  );
}
