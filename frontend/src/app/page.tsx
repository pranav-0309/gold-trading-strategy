"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { RegimePill } from "@/components/regime-pill";
import { ModeBadge } from "@/components/live/ModeBadge";
import { ReconciliationStatus } from "@/components/live/ReconciliationStatus";
import { AlertsHealthCard } from "@/components/overview/AlertsHealthCard";
import { AuthError, fetchOverview, type OverviewResponse } from "@/lib/api";
import { getSettings } from "@/lib/api/settings";
import { useAuthStore } from "@/lib/store";
import { createSSE } from "@/lib/api/sse";

function formatPrice(n: number | undefined | null): string {
  if (n == null) return "—";
  return n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatPct(n: number | undefined | null): string {
  if (n == null) return "—";
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(2)}%`;
}

function formatPnl(n: number | undefined | null): string {
  if (n == null) return "—";
  const sign = n > 0 ? "+" : n < 0 ? "-" : "";
  return `${sign}$${Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function ageLabel(seconds: number | null): string {
  if (seconds == null) return "no candles yet";
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
  return `${Math.round(seconds / 3600)}h ago`;
}

export default function OverviewPage() {
  const router = useRouter();
  const clear = useAuthStore((s) => s.clear);
  const [data, setData] = useState<OverviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const settings = useQuery({ queryKey: ["settings"], queryFn: getSettings });

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const res = await fetchOverview();
        if (!cancelled) {
          setData(res);
          setError(null);
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof AuthError) {
          clear();
          router.replace("/login");
          return;
        }
        setError(err instanceof Error ? err.message : "Failed to load overview");
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    load();
    return () => {
      cancelled = true;
    };
  }, [clear, router]);

  useEffect(() => {
    const cleanup = createSSE({
      types: ["overview"],
      onEvent: (type) => {
        if (type === "overview") {
          fetchOverview()
            .then((res) => setData(res))
            .catch(() => {
              /* swallow — initial load handles auth errors */
            });
        }
      },
    });
    return cleanup;
  }, []);

  if (loading) {
    return (
      <main className="mx-auto max-w-5xl p-8">
        <div className="text-[var(--color-text-muted)]">Loading…</div>
      </main>
    );
  }

  if (error && !data) {
    return (
      <main className="mx-auto max-w-5xl p-8">
        <Card>
          <CardHeader>
            <CardTitle>Error</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-[var(--color-state-bear)]">{error}</div>
            <Button className="mt-4" onClick={() => router.replace("/login")}>
              Back to sign in
            </Button>
          </CardContent>
        </Card>
      </main>
    );
  }

  if (!data) return null;

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-8">
      <header className="flex items-center justify-between">
        <div className="flex items-center gap-4">
          <span className="text-xl font-semibold text-[var(--color-accent-gold)]">MRG</span>
          <RegimePill regime={data.regime} />
        </div>
        <div className="flex items-center gap-3">
          <Badge variant={data.mode === "paper" ? "gold" : "default"}>Mode: {data.mode}</Badge>
          <Badge variant="default">v{data.version}</Badge>
          <Button variant="outline" size="sm" onClick={() => { clear(); router.replace("/login"); }}>
            Sign out
          </Button>
        </div>
      </header>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Regime</CardTitle>
          </CardHeader>
          <CardContent>
            {data.regime ? (
              <div className="space-y-2 font-mono text-sm">
                <Row label="State" value={data.regime.state} />
                <Row label="Date" value={data.regime.date} />
                <Row label="Persistent" value={`${data.regime.persistent_days}d`} />
                <Row label="TIPS 20d" value={formatPct(data.regime.tips_20d_change)} />
                <Row label="DXY vs 50d SMA" value={`${formatPrice(data.regime.dxy_value)} / ${formatPrice(data.regime.dxy_sma)}`} />
                <Row label="VIX" value={`${formatPrice(data.regime.vix_value)} (5d ${formatPct(data.regime.vix_5d_change)})`} />
              </div>
            ) : (
              <div className="text-sm text-[var(--color-text-muted)]">
                No regime evaluated yet. The first eval runs at 01:15 UAE after the daily indicators land.
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Last 4H Close</CardTitle>
          </CardHeader>
          <CardContent>
            {data.last_close ? (
              <div className="space-y-2 font-mono text-sm">
                <Row label="Instrument" value={data.last_close.instrument} />
                <Row label="Timestamp (UTC)" value={data.last_close.timestamp} />
                <Row label="Open" value={formatPrice(data.last_close.open)} />
                <Row label="High" value={formatPrice(data.last_close.high)} />
                <Row label="Low" value={formatPrice(data.last_close.low)} />
                <Row label="Close" value={formatPrice(data.last_close.close)} />
                <Row label="Volume" value={data.last_close.volume.toLocaleString()} />
              </div>
            ) : (
              <div className="text-sm text-[var(--color-text-muted)]">
                No candles ingested yet. The first ingest runs at 04:05 UAE.
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>System Health</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-1 gap-2 font-mono text-sm md:grid-cols-2">
            <Row label="Status" value={data.system.database === "ok" ? "ok" : "degraded"} />
            <Row label="DB" value={data.system.database} />
            <Row label="OANDA API" value={data.system.oanda_api} />
            <Row label="Last candle" value={ageLabel(data.system.last_candle_age_seconds)} />
            <Row label="Last regime eval" value={data.system.last_regime_eval_at ?? "—"} />
            <Row label="Last signal eval" value={data.system.last_signal_eval_at ?? "—"} />
            <Row label="Open positions" value={String(data.system.open_positions)} />
          </div>
        </CardContent>
      </Card>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Mode</CardTitle>
          </CardHeader>
          <CardContent>
            <ModeBadge
              mode={settings.data?.mode ?? data.mode}
              shadowMode={settings.data?.shadow_mode}
            />
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Reconciliation</CardTitle>
          </CardHeader>
          <CardContent>
            <ReconciliationStatus
              lastReconcileAt={settings.data?.last_reconcile_at ?? null}
              lastReconcileStatus={settings.data?.last_reconcile_status ?? null}
            />
          </CardContent>
        </Card>
      </div>

      {data.alerts_health && <AlertsHealthCard alertsHealth={data.alerts_health} />}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle>P&L Today</CardTitle>
          </CardHeader>
          <CardContent>
            <div
              className={`font-mono text-3xl ${data.pnl_today >= 0 ? "text-[var(--color-state-bull)]" : "text-[var(--color-state-bear)]"}`}
            >
              {formatPnl(data.pnl_today)}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>P&L Week</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="font-mono text-2xl">{formatPnl(data.pnl_week)}</div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>P&L Month</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="font-mono text-2xl">{formatPnl(data.pnl_month)}</div>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Open Positions</CardTitle>
        </CardHeader>
        <CardContent>
          {data.open_positions.length === 0 ? (
            <div className="text-sm text-[var(--color-text-muted)]">No open positions</div>
          ) : (
            <table className="w-full font-mono text-sm">
              <thead>
                <tr className="text-left text-[var(--color-text-muted)]">
                  <th className="py-1">Side</th>
                  <th className="py-1">Units</th>
                  <th className="py-1">Entry</th>
                  <th className="py-1">Stop</th>
                  <th className="py-1 text-right">Unrealized</th>
                </tr>
              </thead>
              <tbody>
                {data.open_positions.map((p) => (
                  <tr key={p.id} className="border-t border-[var(--color-border)]">
                    <td className="py-1">{p.side}</td>
                    <td className="py-1">{p.remaining_units.toLocaleString()}</td>
                    <td className="py-1">{formatPrice(p.entry_price)}</td>
                    <td className="py-1">{formatPrice(p.current_stop)}</td>
                    <td
                      className={`py-1 text-right ${p.unrealized_pnl >= 0 ? "text-[var(--color-state-bull)]" : "text-[var(--color-state-bear)]"}`}
                    >
                      {formatPnl(p.unrealized_pnl)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Recent Signals</CardTitle>
        </CardHeader>
        <CardContent>
          {data.recent_signals.length === 0 ? (
            <div className="text-sm text-[var(--color-text-muted)]">No signals yet</div>
          ) : (
            <ul className="divide-y divide-[var(--color-border)] text-sm">
              {data.recent_signals.map((s) => (
                <li key={s.id} className="flex items-center gap-3 py-1">
                  <span className="font-mono text-xs text-[var(--color-text-muted)]">
                    {s.timestamp}
                  </span>
                  <span
                    className={s.fired ? "text-[var(--color-state-bull)]" : "text-[var(--color-state-bear)]"}
                  >
                    {s.fired ? "✓" : "✗"}
                  </span>
                  <span className="font-mono">{s.type}</span>
                  <span className="font-mono text-[var(--color-text-muted)]">{s.side}</span>
                  <span className="truncate">{s.reason}</span>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      {error && (
        <div className="text-sm text-[var(--color-state-bear)]">{error}</div>
      )}
    </main>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-[var(--color-text-muted)]">{label}</span>
      <span>{value}</span>
    </div>
  );
}
