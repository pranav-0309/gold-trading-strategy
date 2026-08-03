"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { RegimePill } from "@/components/regime-pill";
import { AuthError, fetchOverview, type OverviewResponse } from "@/lib/api";
import { useAuthStore } from "@/lib/store";

function formatPrice(n: number | undefined | null): string {
  if (n == null) return "—";
  return n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatPct(n: number | undefined | null): string {
  if (n == null) return "—";
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(2)}%`;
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
