/**
 * Live Monitoring — the operator console's default view.
 *
 * Reads the market store (the stream is started once at the Shell root) and
 * composes: hero bid/ask + session clock, the LWC price panel with timeframe
 * tabs, the account risk-cap card, the open-position blotter and the live
 * agent decision feed.
 */
import { useEffect, useMemo, useState } from 'react'
import type { Candle, Timeframe } from '@/api/contract'
import { TIMEFRAMES } from '@/api/contract'
import { useMarketStore } from '@/store/market'
import { sessionForHourUtc } from '@/lib/session'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ErrorState } from '@/components/audit/bits'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { PriceChart, type SetupMarker } from '@/components/charts/PriceChart'
import { HeroPrice } from '@/components/live/HeroPrice'
import { LoopStatusPill } from '@/components/live/LoopStatusPill'
import { AccountCard } from '@/components/live/AccountCard'
import { PositionsTable } from '@/components/live/PositionsTable'
import { AgentFeed } from '@/components/live/AgentFeed'

/** Snap an agent run's trigger time (ms) onto the nearest candle at-or-before it. */
function nearestCandleTime(candles: Candle[], ms: number): number | null {
  if (candles.length === 0) return null
  const target = Math.floor(ms / 1000)
  let lo = 0
  let hi = candles.length - 1
  let found = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (candles[mid].time <= target) {
      found = mid
      lo = mid + 1
    } else {
      hi = mid - 1
    }
  }
  return found < 0 ? null : candles[found].time
}

export default function LiveView() {
  const [timeframe, setTimeframe] = useState<Timeframe>('M5')
  const [clock, setClock] = useState(() => new Date())

  const tick = useMarketStore((s) => s.tick)
  const price = useMarketStore((s) => s.price)
  const spread = useMarketStore((s) => s.spread)
  const candles = useMarketStore((s) => s.candles)
  const formingCandle = useMarketStore((s) => s.formingCandle)
  const positions = useMarketStore((s) => s.positions)
  const account = useMarketStore((s) => s.account)
  const agentRuns = useMarketStore((s) => s.agentRuns)
  const initError = useMarketStore((s) => s.initError)
  const candlesError = useMarketStore((s) => s.candlesError)
  const init = useMarketStore((s) => s.init)
  const refreshCandles = useMarketStore((s) => s.refreshCandles)

  useEffect(() => {
    const id = setInterval(() => setClock(new Date()), 1000)
    return () => clearInterval(id)
  }, [])

  // Load a timeframe's history the first time its tab is shown.
  useEffect(() => {
    if (useMarketStore.getState().candles[timeframe].length === 0) {
      void useMarketStore.getState().refreshCandles(timeframe)
    }
  }, [timeframe])

  const activeCandles = candles[timeframe]
  const loading = account === null
  // First tick-or-snapshot gates the hero price: until then bid/ask stay 0 so
  // HeroPrice renders its built-in placeholder instead of flashing 0.00.
  const priceHydrated = tick !== null || account !== null
  // Initial hydration failed and nothing has arrived since (no REST snapshot,
  // no socket account_snapshot): name the surface with a retry instead of
  // eternal skeletons. init() is idempotent — safe to re-run.
  const showInitError = initError !== null && account === null

  const setups = useMemo<SetupMarker[]>(() => {
    const times = activeCandles.map((c) => c.time)
    if (times.length === 0) return []
    const out: SetupMarker[] = []
    for (const run of agentRuns) {
      if (run.outcome !== 'trade' || !run.proposedTrade) continue
      const time = nearestCandleTime(activeCandles, run.triggeredAt)
      if (time == null) continue
      out.push({
        time,
        direction: run.proposedTrade.direction,
        label: run.setup.timeframe,
      })
    }
    return out
  }, [agentRuns, activeCandles])

  const session = sessionForHourUtc(clock.getUTCHours())

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-3 px-4 py-6">
      {/* Hero row */}
      <Card data-view-card className="gap-0 py-4">
        <CardContent>
          <HeroPrice
            bid={priceHydrated ? (tick?.bid ?? 0) : 0}
            ask={priceHydrated ? (tick?.ask ?? 0) : 0}
            spread={priceHydrated ? spread : 0}
            h4Candles={candles.H4}
            session={session}
          />
        </CardContent>
      </Card>

      <div className="grid grid-cols-12 gap-3">
        {/* Loop status — indicator only; start/stop lives in Settings. */}
        <div className="col-span-12 flex">
          <LoopStatusPill />
        </div>

        {showInitError ? (
          <div className="col-span-12">
            <Card data-view-card>
              <CardContent>
                <ErrorState label="live data" onRetry={() => void init()} />
              </CardContent>
            </Card>
          </div>
        ) : null}

        {/* Price chart */}
        <div className="col-span-12 lg:col-span-8">
          <div data-view-chart className="h-full rounded-xl bg-card ring-1 ring-foreground/10">
            <Tabs
              value={timeframe}
              onValueChange={(v) => {
                setTimeframe(v as Timeframe)
                useMarketStore.setState({ candlesError: null })
              }}
              className="gap-0"
            >
              <div className="flex items-center justify-between px-4 pt-3">
                <p className="font-mono text-[10px] tracking-widest text-muted-foreground uppercase">
                  XAU/USD · {timeframe}
                </p>
                <TabsList variant="line">
                  {TIMEFRAMES.map((tf) => (
                    <TabsTrigger key={tf} value={tf} className="font-mono text-xs">
                      {tf}
                    </TabsTrigger>
                  ))}
                </TabsList>
              </div>
              {candlesError !== null ? (
                <div className="flex items-center justify-between gap-2 px-4 pt-2">
                  <p
                    role="alert"
                    className="font-mono text-[11px] text-muted-foreground"
                  >
                    Couldn&apos;t refresh {timeframe} candles — showing
                    last-known bars
                  </p>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => void refreshCandles(timeframe)}
                  >
                    Retry
                  </Button>
                </div>
              ) : null}
              {TIMEFRAMES.map((tf) => (
                <TabsContent key={tf} value={tf} className="px-2 pb-2">
                  {tf === timeframe ? (
                    <PriceChart
                      timeframe={tf}
                      candles={activeCandles}
                      formingCandle={formingCandle}
                      price={price}
                      setups={setups}
                    />
                  ) : null}
                </TabsContent>
              ))}            </Tabs>
          </div>
        </div>

        {/* Account summary */}
        <div className="col-span-12 lg:col-span-4">
          <AccountCard account={account} />
        </div>

        {/* Open positions */}
        <div className="col-span-12 lg:col-span-8">
          <PositionsTable positions={positions} loading={loading} />
        </div>

        {/* Agent feed */}
        <div className="col-span-12 lg:col-span-4">
          <AgentFeed runs={agentRuns} loading={loading} />
        </div>
      </div>
    </div>
  )
}
