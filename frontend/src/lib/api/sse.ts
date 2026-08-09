export type EventType =
  | 'trades' | 'signals' | 'regime' | 'overview' | 'position'
  | 'snapshot' | 'dropped'
  | 'orders' | 'kill_switch' | 'reconciliation'
  | 'alerts';

export interface SSEOptions {
  types: EventType[];
  onEvent: (type: EventType, data: any) => void;
  onSnapshot?: (data: any) => void;
  onDropped?: () => void;
  url?: string;
}

export function createSSE(opts: SSEOptions): () => void {
  const params = new URLSearchParams({ types: opts.types.join(',') });
  const url = `${opts.url ?? '/api/events/stream'}?${params}`;
  const es = new EventSource(url, { withCredentials: true });

  es.addEventListener('snapshot', (e: MessageEvent) => {
    opts.onSnapshot?.(JSON.parse(e.data));
  });
  for (const t of opts.types) {
    es.addEventListener(t, (e: MessageEvent) => {
      opts.onEvent(t, JSON.parse(e.data));
    });
  }
  es.addEventListener('dropped', () => opts.onDropped?.());

  return () => es.close();
}
