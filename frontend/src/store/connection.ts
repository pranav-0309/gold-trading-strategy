/**
 * Connection store — liveness of the real WebSocket stream.
 *
 * Mirrors the socket client's status broadcasts (no socket logic lives here)
 * and adds what the UI needs: `lastEventAt` for the TopBar data-age readout,
 * `consecutiveFailures` for degradation hints, a manual `retry()` trigger,
 * and `rehydratedEpoch` — bumped on every (re)connect to `live` after the
 * first, so stores re-fetch REST snapshots before trusting deltas again
 * (deltas missed during an outage are never backfilled).
 */
import { create } from 'zustand';
import { getStatus, onStatusChange, reconnectNow, subscribe } from '../api/real/socket';
import type { ConnectionStatus } from '../api/real/socket';

export type { ConnectionStatus };

export interface ConnectionState {
  status: ConnectionStatus;
  /** Unix ms of the last received stream event, null before the first. */
  lastEventAt: number | null;
  /** Backoff attempt count from the socket client (0 while live). */
  consecutiveFailures: number;
  /**
   * Increments on each transition to `live` after the first connection.
   * Consumers re-fetch REST snapshots when this changes.
   */
  rehydratedEpoch: number;
  /** Cancel any pending backoff and redial immediately. */
  retry: () => void;
}

export const useConnectionStore = create<ConnectionState>((set, get) => {
  let hadLive = false;
  let wired = false;

  function ensureWired(): void {
    if (wired) return;
    wired = true;
    onStatusChange(({ status, attempt }) => {
      if (status === 'live') {
        const bump = hadLive ? 1 : 0;
        hadLive = true;
        set({ status, consecutiveFailures: 0, rehydratedEpoch: get().rehydratedEpoch + bump });
      } else {
        set({ status, consecutiveFailures: attempt });
      }
    });
    subscribe(() => {
      set({ lastEventAt: Date.now() });
    });
  }

  ensureWired();

  return {
    status: getStatus(),
    lastEventAt: null,
    consecutiveFailures: 0,
    rehydratedEpoch: 0,
    retry: () => {
      reconnectNow();
    },
  };
});
