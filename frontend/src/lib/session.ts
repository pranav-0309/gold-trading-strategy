import type { TradingSession } from '@/api/contract'

/** GMT-hour -> session. Rollover is 21:00–22:00 GMT; Asian 22:00–07:00. */
export function sessionForHourUtc(hourUtc: number): TradingSession {
  if (hourUtc >= 0 && hourUtc < 7) return 'asian'
  if (hourUtc < 13) return 'london'
  if (hourUtc < 21) return 'newyork'
  if (hourUtc < 22) return 'rollover'
  return 'asian'
}
