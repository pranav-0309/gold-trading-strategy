/**
 * Real REST API — `TradingApi` + `LoopApi` over the authenticated client.
 *
 * Server DTOs are returned as-is (no reshaping). History defaults to the
 * server default (500); callers that need the full chart window pass `limit`
 * explicitly (server max 2000). Older pages pass `before` (unix seconds,
 * exclusive) to page left; undefined values are skipped by the client so the
 * initial fetch sends no `before`. Other list endpoints rely on the server
 * defaults (agent-runs/backtests/config-versions: 50) — no paging UI exists
 * in Phase 6, so no `limit` is sent for those.
 *
 * `getTrades` targets `GET /api/trades` with `from/to/direction/outcome/session`
 * params (mirroring the agent-runs `from`/`to` aliases).
 */

import type {
  AccountSummary,
  AgentRun,
  AgentRunFilter,
  AiCredits,
  BacktestParams,
  BacktestRun,
  Candle,
  ConfigVersion,
  CostFilter,
  CostSummary,
  LlmUsage,
  LoopApi,
  LoopStatus,
  Position,
  RiskConfig,
  Timeframe,
  Trade,
  TradeFilter,
  TradingApi,
} from '../contract';
import { apiRequest } from './client';

function tradeQuery(filter?: TradeFilter): Record<string, string | number | undefined> {
  return {
    from: filter?.from,
    to: filter?.to,
    direction: filter?.direction,
    outcome: filter?.outcome,
    session: filter?.session,
  };
}

function agentRunQuery(
  filter?: AgentRunFilter,
): Record<string, string | number | undefined> {
  return {
    outcome: filter?.outcome,
    from: filter?.from,
    to: filter?.to,
  };
}

export const realTradingApi = {
  getAccountSummary: (): Promise<AccountSummary> =>
    apiRequest<AccountSummary>('/api/account/summary'),

  getPositions: (): Promise<Position[]> => apiRequest<Position[]>('/api/positions'),

  getHistory: (timeframe: Timeframe, limit?: number, before?: number): Promise<Candle[]> =>
    apiRequest<Candle[]>('/api/history', { query: { timeframe, limit, before } }),

  getTrades: (filter?: TradeFilter): Promise<Trade[]> =>
    apiRequest<Trade[]>('/api/trades', { query: tradeQuery(filter) }),

  getAgentRuns: (filter?: AgentRunFilter): Promise<AgentRun[]> =>
    apiRequest<AgentRun[]>('/api/agent-runs', { query: agentRunQuery(filter) }),

  getAgentRun: (id: string): Promise<AgentRun> =>
    apiRequest<AgentRun>(`/api/agent-runs/${encodeURIComponent(id)}`),

  getAiCosts: (filter?: CostFilter): Promise<LlmUsage[]> =>
    apiRequest<LlmUsage[]>('/api/ai-costs', {
      query: {
        runId: filter?.runId,
        agent: filter?.agent,
        model: filter?.model,
        from: filter?.from,
        to: filter?.to,
        limit: filter?.limit,
      },
    }),

  getAiCostSummary: (filter?: CostFilter & { groupBy?: string }): Promise<CostSummary> =>
    apiRequest<CostSummary>('/api/ai-costs/summary', {
      query: {
        from: filter?.from,
        to: filter?.to,
        groupBy: filter?.groupBy,
      },
    }),

  getAiCredits: (): Promise<AiCredits> => apiRequest<AiCredits>('/api/ai-credits'),

  getRiskConfig: (): Promise<RiskConfig> => apiRequest<RiskConfig>('/api/risk-config'),

  saveRiskConfig: (cfg: RiskConfig, reason: string): Promise<ConfigVersion> =>
    apiRequest<ConfigVersion>('/api/risk-config', {
      method: 'PUT',
      body: { config: cfg, reason },
    }),

  getConfigVersions: (): Promise<ConfigVersion[]> =>
    apiRequest<ConfigVersion[]>('/api/config-versions'),

  startBacktest: (params: BacktestParams): Promise<BacktestRun> =>
    apiRequest<BacktestRun>('/api/backtests', { method: 'POST', body: params }),

  getBacktestRun: (id: string): Promise<BacktestRun> =>
    apiRequest<BacktestRun>(`/api/backtests/${encodeURIComponent(id)}`),

  getBacktestHistory: (): Promise<BacktestRun[]> =>
    apiRequest<BacktestRun[]>('/api/backtests'),

  cancelBacktest: (id: string): Promise<BacktestRun> =>
    apiRequest<BacktestRun>(`/api/backtests/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),

  // Kill/resume return an empty 200 body; the client resolves undefined.
  // A partial flatten surfaces as 503 with the failure list in `detail`.
  triggerKillSwitch: async (): Promise<void> => {
    await apiRequest<unknown>('/api/kill-switch', { method: 'POST' });
  },

  resumeTrading: async (): Promise<void> => {
    await apiRequest<unknown>('/api/resume', { method: 'POST' });
  },
} satisfies TradingApi;

export const realLoopApi = {
  getLoopStatus: (): Promise<LoopStatus> => apiRequest<LoopStatus>('/api/loop/status'),

  // Start takes no body; 409 when already running.
  startLoop: (): Promise<LoopStatus> =>
    apiRequest<LoopStatus>('/api/loop/start', { method: 'POST' }),

  // Stop requires {reason} (1..280 chars, server-validated as 422 otherwise).
  stopLoop: (reason: string): Promise<LoopStatus> =>
    apiRequest<LoopStatus>('/api/loop/stop', { method: 'POST', body: { reason } }),
} satisfies LoopApi;
