/**
 * PriceChart — live XAU/USD candlestick panel on TradingView Lightweight Charts v5.
 *
 * Owns one chart instance: candlesticks + EMA 20 / EMA 50 overlays + setup
 * markers (agent runs that resulted in a trade). The last bar tracks the live
 * stream — the stream-aggregated forming M5 candle where available, otherwise
 * the current bid on the candle series' own bar boundary.
 */
import { useEffect, useRef } from 'react'
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
} from 'lightweight-charts'
import type {
  CandlestickData,
  IChartApi,
  ISeriesApi,
  ISeriesMarkersPluginApi,
  LineData,
  SeriesMarker,
  Time,
  UTCTimestamp,
} from 'lightweight-charts'
import type { Candle, Timeframe } from '@/api/contract'
import { TIMEFRAME_SECONDS } from '@/api/contract'
import type { Theme } from '@/store/app'
import { useAppStore } from '@/store/app'
import { useMarketStore } from '@/store/market'

/** A setup to pin on the chart; `time` is unix seconds (run.triggeredAt / 1000). */
export interface SetupMarker {
  time: number
  direction: 'long' | 'short'
  label: string
}

interface PriceChartProps {
  timeframe: Timeframe
  candles: Candle[]
  formingCandle: Candle | null
  price: number
  setups: SetupMarker[]
}

interface Palette {
  text: string
  grid: string
  border: string
  labelBg: string
  up: string
  down: string
  ema20: string
  ema50: string
}

const PALETTES: Record<Theme, Palette> = {
  dark: {
    text: '#a3a3a3',
    grid: 'rgba(250, 250, 250, 0.045)',
    border: 'rgba(250, 250, 250, 0.09)',
    labelBg: '#1a1a1a',
    up: '#10b981',
    down: '#f43f5e',
    ema20: 'rgba(250, 250, 250, 0.8)',
    ema50: 'rgba(250, 250, 250, 0.38)',
  },
  light: {
    text: '#737373',
    grid: 'rgba(10, 10, 10, 0.05)',
    border: 'rgba(10, 10, 10, 0.1)',
    labelBg: '#ffffff',
    up: '#059669',
    down: '#dc2626',
    ema20: 'rgba(10, 10, 10, 0.8)',
    ema50: 'rgba(10, 10, 10, 0.38)',
  },
}

/** Pan-left paging: fetch older bars once the left edge comes this close to index 0. */
const NEAR_EDGE_BARS = 50

function toCandleData(c: Candle): CandlestickData<Time> {
  return {
    time: c.time as UTCTimestamp,
    open: c.open,
    high: c.high,
    low: c.low,
    close: c.close,
  }
}

/** Exponential moving average seeded with the SMA of the first `period` closes. */
function ema(closes: number[], times: number[], period: number): LineData<Time>[] {
  if (closes.length < period) return []
  const k = 2 / (period + 1)
  let seed = 0
  for (let i = 0; i < period; i++) seed += closes[i]
  let prev = seed / period
  if (!Number.isFinite(prev)) return []
  const out: LineData<Time>[] = [{ time: times[period - 1] as UTCTimestamp, value: prev }]
  for (let i = period; i < closes.length; i++) {
    prev = closes[i] * k + prev * (1 - k)
    if (!Number.isFinite(prev)) return out
    out.push({ time: times[i] as UTCTimestamp, value: prev })
  }
  return out
}

/** Latest candle time at-or-before `t`, or null when `t` precedes the history. */
function snapToCandle(times: number[], t: number): number | null {
  let lo = 0
  let hi = times.length - 1
  let found = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (times[mid] <= t) {
      found = mid
      lo = mid + 1
    } else {
      hi = mid - 1
    }
  }
  return found < 0 ? null : times[found]
}

function buildMarkers(
  setups: SetupMarker[],
  times: number[],
  pal: Palette,
): SeriesMarker<Time>[] {
  if (times.length === 0) return []
  const first = times[0]
  const markers: SeriesMarker<Time>[] = []
  for (const setup of setups) {
    if (setup.time < first) continue
    const time = snapToCandle(times, setup.time)
    if (time == null) continue
    const long = setup.direction === 'long'
    markers.push({
      time: time as UTCTimestamp,
      position: long ? 'belowBar' : 'aboveBar',
      shape: long ? 'arrowUp' : 'arrowDown',
      color: long ? pal.up : pal.down,
      text: setup.label,
      size: 0.6,
    })
  }
  return markers.sort((a, b) => (a.time as number) - (b.time as number))
}

export function PriceChart({ timeframe, candles, formingCandle, price, setups }: PriceChartProps) {
  const theme = useAppStore((s) => s.theme)
  const olderLoading = useMarketStore((s) => s.olderLoading[timeframe])
  const historyExhausted = useMarketStore((s) => s.historyExhausted[timeframe])
  const containerRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const candleRef = useRef<ISeriesApi<'Candlestick'> | null>(null)
  const ema20Ref = useRef<ISeriesApi<'Line'> | null>(null)
  const ema50Ref = useRef<ISeriesApi<'Line'> | null>(null)
  const markersRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null)
  const lastCandleRef = useRef<Candle | null>(null)
  const fittedTfRef = useRef<Timeframe | null>(null)

  // --- chart lifecycle ------------------------------------------------------
  useEffect(() => {
    const container = containerRef.current
    if (!container) return
    const pal = PALETTES[useAppStore.getState().theme]

    const chart = createChart(container, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: 'transparent' },
        textColor: pal.text,
        fontFamily: 'Google Sans Code, ui-monospace, monospace',
        fontSize: 10,
      },
      grid: {
        vertLines: { color: pal.grid },
        horzLines: { color: pal.grid },
      },
      rightPriceScale: {
        borderColor: pal.border,
        scaleMargins: { top: 0.08, bottom: 0.08 },
      },
      timeScale: {
        borderColor: pal.border,
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 4,
        barSpacing: 7,
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: {
          color: pal.text,
          width: 1,
          style: LineStyle.LargeDashed,
          labelBackgroundColor: pal.labelBg,
        },
        horzLine: {
          color: pal.text,
          width: 1,
          style: LineStyle.LargeDashed,
          labelBackgroundColor: pal.labelBg,
        },
      },
      localization: { locale: 'en-US' },
    })

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: pal.up,
      downColor: pal.down,
      borderVisible: false,
      wickUpColor: pal.up,
      wickDownColor: pal.down,
      priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
    })
    const ema20 = chart.addSeries(LineSeries, {
      color: pal.ema20,
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    })
    const ema50 = chart.addSeries(LineSeries, {
      color: pal.ema50,
      lineWidth: 1,
      lineStyle: LineStyle.Dotted,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    })
    const markers = createSeriesMarkers(candleSeries, [])

    chartRef.current = chart
    candleRef.current = candleSeries
    ema20Ref.current = ema20
    ema50Ref.current = ema50
    markersRef.current = markers

    return () => {
      markers.detach()
      chart.remove()
      chartRef.current = null
      candleRef.current = null
      ema20Ref.current = null
      ema50Ref.current = null
      markersRef.current = null
      lastCandleRef.current = null
      fittedTfRef.current = null
    }
  }, [])

  // --- pan-left paging: auto-load older bars near the left edge --------------
  // Dedicated effect so the chart instance stays stable while the timeframe
  // closure stays fresh. Reads via getState (no store subscription here);
  // loadOlder is internally guarded — one in-flight page at a time.
  useEffect(() => {
    const chart = chartRef.current
    if (!chart) return
    const handler = (range: { from: number; to: number } | null) => {
      if (!range) return
      if (range.from >= NEAR_EDGE_BARS) return
      if (useMarketStore.getState().candles[timeframe].length === 0) return
      void useMarketStore.getState().loadOlder(timeframe)
    }
    chart.timeScale().subscribeVisibleLogicalRangeChange(handler)
    return () => {
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(handler)
    }
  }, [timeframe])

  // --- theme re-apply ------------------------------------------------------
  useEffect(() => {
    const chart = chartRef.current
    if (!chart) return
    const pal = PALETTES[theme]
    chart.applyOptions({
      layout: { textColor: pal.text },
      grid: { vertLines: { color: pal.grid }, horzLines: { color: pal.grid } },
      rightPriceScale: { borderColor: pal.border },
      timeScale: { borderColor: pal.border },
      crosshair: {
        vertLine: { color: pal.text, labelBackgroundColor: pal.labelBg },
        horzLine: { color: pal.text, labelBackgroundColor: pal.labelBg },
      },
    })
    candleRef.current?.applyOptions({
      upColor: pal.up,
      downColor: pal.down,
      wickUpColor: pal.up,
      wickDownColor: pal.down,
    })
    ema20Ref.current?.applyOptions({ color: pal.ema20 })
    ema50Ref.current?.applyOptions({ color: pal.ema50 })
  }, [theme])

  // --- full series data ----------------------------------------------------
  useEffect(() => {
    const chart = chartRef.current
    const candleSeries = candleRef.current
    const ema20 = ema20Ref.current
    const ema50 = ema50Ref.current
    const markers = markersRef.current
    if (!chart || !candleSeries || !ema20 || !ema50 || !markers) return

    const pal = PALETTES[theme]
    const times = candles.map((c) => c.time)
    candleSeries.setData(candles.map(toCandleData))
    ema20.setData(ema(candles.map((c) => c.close), times, 20))
    ema50.setData(ema(candles.map((c) => c.close), times, 50))
    markers.setMarkers(buildMarkers(setups, times, pal))
    lastCandleRef.current = candles.length > 0 ? candles[candles.length - 1] : null

    if (candles.length > 0 && fittedTfRef.current !== timeframe) {
      fittedTfRef.current = timeframe
      chart.timeScale().fitContent()
    }
  }, [candles, setups, timeframe, theme])

  // --- live last bar -------------------------------------------------------
  // Every timeframe drives the right edge from the live price. M5 prefers the
  // server-aggregated forming candle (real OHLC) and falls back to the tick
  // price for the second or two before the first snapshot arrives — otherwise
  // the bar would sit dead until the next snapshot.
  useEffect(() => {
    const series = candleRef.current
    if (!series) return

    let bar: Candle | null = null
    if (timeframe === 'M5' && formingCandle) {
      bar = formingCandle
    } else if (price > 0) {
      const sec = TIMEFRAME_SECONDS[timeframe]
      const barOpen = Math.floor(Date.now() / 1000 / sec) * sec
      const last = lastCandleRef.current
      if (last && barOpen === last.time) {
        bar = {
          time: barOpen,
          open: last.open,
          high: Math.max(last.high, price),
          low: Math.min(last.low, price),
          close: price,
          volume: last.volume,
        }
      } else if (last && barOpen > last.time) {
        bar = { time: barOpen, open: price, high: price, low: price, close: price, volume: 0 }
      }
    }

    if (!bar) return
    const prev = lastCandleRef.current
    if (prev && bar.time < prev.time) return
    series.update(toCandleData(bar))
    lastCandleRef.current = bar
  }, [timeframe, formingCandle, price])

  return (
    <div className="relative h-[420px] w-full">
      <div ref={containerRef} className="absolute inset-0" />
      <div className="pointer-events-none absolute top-1.5 left-2 flex items-center gap-3 font-mono text-[10px] text-muted-foreground">
        <span className="flex items-center gap-1">
          <span className="h-px w-3 bg-foreground/80" />
          EMA 20
        </span>
        <span className="flex items-center gap-1">
          <span className="h-px w-3 bg-foreground/40" />
          EMA 50
        </span>
      </div>
      {candles.length === 0 ? (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <p className="font-mono text-xs text-muted-foreground">Waiting for candle history…</p>
        </div>
      ) : null}
      {olderLoading ? (
        <div className="pointer-events-none absolute top-7 left-2">
          <p className="font-mono text-[10px] text-muted-foreground">Loading older bars…</p>
        </div>
      ) : null}
      {!olderLoading && historyExhausted && candles.length > 0 ? (
        <div className="pointer-events-none absolute top-7 left-2">
          <p className="font-mono text-[10px] text-muted-foreground/70">Start of history</p>
        </div>
      ) : null}
    </div>
  )
}
