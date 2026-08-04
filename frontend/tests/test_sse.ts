import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createSSE } from '../src/app/api/_lib/sse';

describe('createSSE', () => {
  beforeEach(() => {
    (global as any).EventSource = vi.fn(function (url: string, opts: any) {
      this.url = url;
      this.withCredentials = opts?.withCredentials ?? false;
      this.listeners = {};
      this.close = vi.fn();
      this.addEventListener = (type: string, cb: any) => {
        this.listeners[type] = cb;
      };
    });
  });

  it('opens EventSource with the URL and types', () => {
    const onEvent = vi.fn();
    const cleanup = createSSE({ types: ['trades', 'signals'], onEvent });
    const es = (global as any).EventSource.mock.instances[0];
    expect(es.url).toBe('/api/events/stream?types=trades,signals');
    expect(es.withCredentials).toBe(true);
    cleanup();
  });

  it('triggers onEvent when a typed event fires', () => {
    const onEvent = vi.fn();
    createSSE({ types: ['trades'], onEvent });
    const es = (global as any).EventSource.mock.instances[0];
    es.listeners['trades']({ data: JSON.stringify({trades: [{id: 't1'}]}) });
    expect(onEvent).toHaveBeenCalledWith('trades', {trades: [{id: 't1'}]});
  });

  it('triggers onSnapshot for snapshot event', () => {
    const onSnapshot = vi.fn();
    createSSE({ types: ['trades'], onEvent: vi.fn(), onSnapshot });
    const es = (global as any).EventSource.mock.instances[0];
    es.listeners['snapshot']({ data: JSON.stringify({last_eval_at: '2026-08-04'}) });
    expect(onSnapshot).toHaveBeenCalledWith({last_eval_at: '2026-08-04'});
  });
});
