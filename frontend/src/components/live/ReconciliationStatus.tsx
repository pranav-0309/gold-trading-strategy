'use client';

import { manualReconcile } from '@/lib/api/live';

interface ReconciliationStatusProps {
  lastReconcileAt: string | null;
  lastReconcileStatus: string | null;
}

export function ReconciliationStatus({ lastReconcileAt, lastReconcileStatus }: ReconciliationStatusProps) {
  const color =
    lastReconcileStatus === 'CRITICAL' ? 'bg-red-500'
    : lastReconcileStatus === 'WARN' ? 'bg-amber-500'
    : lastReconcileStatus === 'OK' ? 'bg-green-500'
    : 'bg-gray-400';
  return (
    <div data-testid="reconciliation-status">
      <span className={`${color} text-white text-xs px-2 py-1 rounded mr-2`}>
        {lastReconcileStatus || 'UNKNOWN'}
      </span>
      <span className="text-xs text-gray-600">
        {lastReconcileAt ? `last: ${new Date(lastReconcileAt).toLocaleString()}` : 'never'}
      </span>
      <button
        onClick={() => manualReconcile()}
        className="ml-2 text-xs underline"
      >
        Reconcile now
      </button>
    </div>
  );
}
