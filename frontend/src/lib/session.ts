import type { TradingSession } from '@/api/contract'

/** GMT-hour -> session label. Rollover label is the fixed 21:00–22:00 GMT estimate (the real block is 17:00–18:00 New York); Asian 22:00–07:00. */
export function sessionForHourUtc(hourUtc: number): TradingSession {
  if (hourUtc >= 0 && hourUtc < 7) return 'asian'
  if (hourUtc < 13) return 'london'
  if (hourUtc < 21) return 'newyork'
  if (hourUtc < 22) return 'rollover'
  return 'asian'
}
