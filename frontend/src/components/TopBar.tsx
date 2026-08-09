'use client';

import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { getSettings } from '@/lib/api/settings';
import { ModeBadge } from './live/ModeBadge';
import { KillSwitchButton } from './live/KillSwitchButton';

export function TopBar() {
  const { data: settings } = useQuery({
    queryKey: ['settings'],
    queryFn: getSettings,
    refetchInterval: 30000,
  });

  const mode = settings?.mode ?? 'paper';
  const shadowMode = settings?.shadow_mode ?? false;

  return (
    <header className="border-b border-gray-800 bg-[var(--color-bg-base)] px-6 py-3 flex items-center justify-between">
      <div className="flex items-center gap-4">
        <Link href="/" className="font-bold text-lg">MRG</Link>
        <nav className="flex gap-4 text-sm">
          <Link href="/overview" className="hover:underline">Overview</Link>
          <Link href="/trades" className="hover:underline">Trades</Link>
          <Link href="/equity" className="hover:underline">Equity</Link>
          <Link href="/regime" className="hover:underline">Regime</Link>
          <Link href="/signals" className="hover:underline">Signals</Link>
          {mode === 'live' && (
            <Link href="/live" className="hover:underline text-green-400">Live</Link>
          )}
          <Link href="/settings" className="hover:underline">Settings</Link>
        </nav>
      </div>
      <div className="flex items-center gap-2">
        {mode === 'live' && (
          <>
            <ModeBadge mode="live" shadowMode={shadowMode} />
            <KillSwitchButton variant="compact" />
          </>
        )}
      </div>
    </header>
  );
}
