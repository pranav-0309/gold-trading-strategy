/**
 * Mock live-stream engine — WebSocket-shaped event emitter.
 *
 * Emits `tick` (250–500ms), `account_snapshot` (~2s, with forming/completed M5
 * candles), `agent_event` (every ~35–90s), and `position_update` when an open
 * position hits SL/TP (~5% chance per snapshot pass). All intervals are
 * cleared on stop(); handlers are registered via `on()`.
 *
 * Deleted in Phase 6 — replaced by the real WebSocket connection.
 */
import type {
  AccountSnapshotEvent,
  Candle,
  Position,
  StreamEvent,
  StreamHandler,
  Tick,
  Trade,
} from '../contract';
import { TIMEFRAME_SECONDS } from '../contract';
import { createSeed, generateAgentRun, SESSION_VOLATILITY, sessionForTime } from './generators';
import {
  addClosedTrade,
  closePosition,
  computeAccountSummary,
  getMockPrice,
  onSystemStateChange,
  recomputePositions,
  setMockPrice,
} from './rest';

const M5_SEC = TIMEFRAME_SECONDS.M5;

export class MockStream {
  private handlers = new Set<StreamHandler>();
  private timers: ReturnType<typeof setInterval>[] = [];
  private unsubscribeSystemState: (() => void) | null = null;
  private running = false;

  private price: number;
  private bid = 0;
  private ask = 0;
  private forming: Candle | null = null;
  private lastCompleted: Candle | null = null;
  private lastSnapshotCompleted = false;
  private nextAgentAt = 0;

  constructor() {
    this.price = getMockPrice();
  }

  on(handler: StreamHandler): () => void {
    this.handlers.add(handler);
    return () => this.handlers.delete(handler);
  }

  start(): void {
    if (this.running) return; // idempotent (React StrictMode double-mount safe)
    this.running = true;
    this.unsubscribeSystemState = onSystemStateChange(() => {
      // Mirror kill-switch/resume into the stream as an account snapshot.
      this.emitAccountSnapshot();
    });
    this.nextAgentAt = Date.now() + this.randRange(20_000, 55_000);
    this.timers.push(setInterval(() => this.emitTick(), this.randRange(250, 500)));
    this.timers.push(setInterval(() => this.emitAccountSnapshot(), 2000));
    this.timers.push(setInterval(() => this.maybeClosePositions(), 4000));
    this.timers.push(setInterval(() => this.maybeEmitAgentRun(), 5000));
  }

  stop(): void {
    if (!this.running) return;
    this.running = false;
    for (const t of this.timers) clearInterval(t);
    this.timers = [];
    this.unsubscribeSystemState?.();
    this.unsubscribeSystemState = null;
    this.handlers.clear();
  }

  isRunning(): boolean {
    return this.running;
  }

  // -- internals ------------------------------------------------------------

  private rng = createSeed(0x9e3779b9);

  private randRange(min: number, max: number): number {
    return Math.round(min + this.rng() * (max - min));
  }

  private emit(event: StreamEvent): void {
    for (const h of this.handlers) h(event);
  }

  /** Session-scaled random-walk step in USD. */
  private stepVol(): number {
    const session = sessionForTime(Date.now());
    const base = 0.35;
    return (this.rng() - 0.5) * 2 * base * SESSION_VOLATILITY[session];
  }

  private emitTick(): void {
    this.price = Math.round((this.price + this.stepVol()) * 100) / 100;
    if (this.price < 2500) this.price = 2500;
    if (this.price > 2800) this.price = 2800;
    setMockPrice(this.price);
    // Spread 30–50 cents, straddling mid.
    const spread = 0.3 + this.rng() * 0.2;
    this.bid = Math.round((this.price - spread / 2) * 100) / 100;
    this.ask = Math.round((this.price + spread / 2) * 100) / 100;
    const tick: Tick = { symbol: 'XAUUSD', bid: this.bid, ask: this.ask, timestamp: Date.now() };
    this.aggregateTick(tick);
    this.emit({ type: 'tick', tick });
  }

  /** Aggregate ticks into a forming M5 candle; roll on the 5-minute boundary. */
  private aggregateTick(tick: Tick): void {
    const barOpen = Math.floor(tick.timestamp / (M5_SEC * 1000)) * M5_SEC;
    if (!this.forming || this.forming.time !== barOpen) {
      if (this.forming) {
        this.lastCompleted = { ...this.forming };
        this.lastSnapshotCompleted = true;
      }
      this.forming = {
        time: barOpen,
        open: tick.bid,
        high: tick.bid,
        low: tick.bid,
        close: tick.bid,
        volume: 1,
      };
    } else {
      const f = this.forming;
      f.high = Math.max(f.high, tick.bid);
      f.low = Math.min(f.low, tick.bid);
      f.close = tick.bid;
      f.volume += 1;
    }
  }

  private emitAccountSnapshot(): void {
    const snapshot: AccountSnapshotEvent = {
      type: 'account_snapshot',
      account: this.computeAccount(),
      formingCandle: this.forming ? { ...this.forming } : null,
      lastCompletedCandle: this.lastSnapshotCompleted && this.lastCompleted ? { ...this.lastCompleted } : null,
    };
    this.lastSnapshotCompleted = false;
    this.emit(snapshot);
  }

  private computeAccount(): AccountSnapshotEvent['account'] {
    recomputePositions(this.price);
    return computeAccountSummary();
  }

  private maybeClosePositions(): void {
    const positions = recomputePositions(this.price);
    for (const p of positions) {
      const hitTp = p.direction === 'long' ? this.price >= p.tp : this.price <= p.tp;
      const hitSl = p.direction === 'long' ? this.price <= p.sl : this.price >= p.sl;
      if (!hitTp && !hitSl) continue;
      if (this.rng() > 0.05) continue; // rare: ~5% gate on eligible positions
      const exitPrice = hitTp ? p.tp : p.sl;
      const trade: Trade = closePosition(p, exitPrice);
      addClosedTrade(trade);
      const remaining = recomputePositions(this.price).map((x) => ({ ...x }));
      const closedPos: Position = { ...p, currentPrice: exitPrice };
      this.emit({
        type: 'position_update',
        positions: remaining,
        closed: { position: closedPos, trade },
      });
    }
  }

  private maybeEmitAgentRun(): void {
    if (Date.now() < this.nextAgentAt) return;
    this.nextAgentAt = Date.now() + this.randRange(35_000, 90_000);
    const run = generateAgentRun(Date.now(), { seed: Date.now() >>> 0, price: this.price });
    this.emit({ type: 'agent_event', run });
  }
}

/** Module-level singleton — the store re-exports it. */
export const mockStream = new MockStream();