/**
 * Mock backtest runner — staged progress simulation over 6–10 seconds.
 *
 * Emits progress updates (status messages + smooth increments) through
 * `onUpdate`, then completes with full results from `generateBacktestRun`.
 * Cancelable: the returned handle's `cancel()` stops the simulation and the
 * run is finalized as 'cancelled'. Deleted in Phase 6.
 */
import type { BacktestParams, BacktestRun } from '../contract';
import { generateBacktestRun } from './generators';

export interface MockBacktestHandle {
  cancel(): void;
}

const STAGES: { message: string; weight: number }[] = [
  { message: 'Loading broker history…', weight: 0.12 },
  { message: 'Simulating 1,847 bars…', weight: 0.6 },
  { message: 'Applying risk gates & Kelly sizing…', weight: 0.12 },
  { message: 'Computing statistics…', weight: 0.1 },
  { message: 'Building equity curve…', weight: 0.06 },
];

const STAGE_MESSAGES = STAGES.map((s) => s.message);
export { STAGE_MESSAGES };

export function runMockBacktest(
  params: BacktestParams,
  onUpdate: (run: BacktestRun) => void,
): MockBacktestHandle {
  const startedAt = Date.now();
  const runId = `bt-live-${startedAt.toString(36)}`;
  let cancelled = false;
  let finished = false;

  const result = generateBacktestRun(params, {
    seed: (startedAt ^ params.riskPct * 7919 ^ params.atrPeriod * 31) >>> 0,
    now: startedAt,
  });
  const finalRun: BacktestRun = { ...result, id: runId, startedAt };

  const totalMs = 6000 + Math.random() * 4000; // 6–10s
  const tickMs = 80;
  const totalTicks = Math.ceil(totalMs / tickMs);

  let currentStage = 0;
  let ticksDone = 0;

  const timer = setInterval(() => {
    if (cancelled || finished) return;
    ticksDone++;
    const rawProgress = Math.min(1, ticksDone / totalTicks);

    // Smooth the progress with an ease-out so it starts fast and settles.
    const eased = 1 - (1 - rawProgress) ** 2;
    const progress = Math.round(eased * 1000) / 1000;

    let cumulative = 0;
    let stage = 0;
    for (let i = 0; i < STAGES.length; i++) {
      cumulative += STAGES[i].weight;
      if (eased <= cumulative || i === STAGES.length - 1) {
        stage = i;
        break;
      }
    }
    if (stage !== currentStage) currentStage = stage;

    onUpdate({
      id: runId,
      params,
      status: 'running',
      progress,
      startedAt,
    });

    if (rawProgress >= 1) {
      finished = true;
      clearInterval(timer);
      onUpdate({
        ...finalRun,
        status: 'complete',
        progress: 1,
        finishedAt: Date.now(),
      });
    }
  }, tickMs);

  return {
    cancel() {
      if (cancelled || finished) return;
      cancelled = true;
      clearInterval(timer);
      onUpdate({
        id: runId,
        params,
        status: 'cancelled',
        progress: Math.min(0.999, ticksDone / totalTicks),
        startedAt,
        finishedAt: Date.now(),
      });
    },
  };
}