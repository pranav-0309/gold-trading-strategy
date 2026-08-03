"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { EquityCurve } from "@/components/charts/equity-curve";
import { DrawdownChart } from "@/components/charts/drawdown-chart";
import { MonthlyHeatmap } from "@/components/charts/monthly-heatmap";
import { AuthError, fetchBacktestRun, fetchBacktestRuns, type BacktestRunSummary, type BacktestRunDetail } from "@/lib/api";
import { useAuthStore } from "@/lib/store";

export default function EquityPage() {
  const router = useRouter();
  const clear = useAuthStore((s) => s.clear);
  const [runs, setRuns] = useState<BacktestRunSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<BacktestRunDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const list = await fetchBacktestRuns();
        if (!cancelled) {
          setRuns(list);
          if (list.length > 0) setSelected(list[0].id);
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof AuthError) {
          clear();
          router.replace("/login");
          return;
        }
        setError(err instanceof Error ? err.message : "Failed");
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
    if (!selected) return;
    let cancelled = false;
    fetchBacktestRun(selected).then((d) => {
      if (!cancelled) setDetail(d);
    }).catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [selected]);

  if (loading) {
    return <main className="mx-auto max-w-5xl p-8 text-[var(--color-text-muted)]">Loading...</main>;
  }

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-8">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold text-[var(--color-accent-gold)]">Equity</h1>
        <div className="flex items-center gap-3">
          <select
            value={selected ?? ""}
            onChange={(e) => setSelected(e.target.value)}
            className="rounded border border-[#333] bg-[#1a1a1a] px-2 py-1 text-sm"
          >
            {runs.map((r) => (
              <option key={r.id} value={r.id}>
                {r.id.slice(0, 8)} {r.segment ? `(${r.segment})` : ""}
              </option>
            ))}
          </select>
          <Button variant="outline" size="sm" onClick={() => { clear(); router.replace("/login"); }}>
            Sign out
          </Button>
        </div>
      </header>

      {error && <div className="text-sm text-[var(--color-state-bear)]">{error}</div>}

      {detail && (
        <>
          <Card>
            <CardHeader>
              <CardTitle>Equity curve</CardTitle>
              <Badge>{detail.status}</Badge>
            </CardHeader>
            <CardContent>
              {detail.equity_curve.length > 0 ? (
                <EquityCurve
                  data={detail.equity_curve.map(([ts, equity]) => ({ ts, equity }))}
                />
              ) : (
                <div className="text-sm text-[var(--color-text-muted)]">No data</div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Drawdown</CardTitle>
            </CardHeader>
            <CardContent>
              {detail.drawdown_curve.length > 0 ? (
                <DrawdownChart
                  data={detail.drawdown_curve.map(([ts, dd]) => ({ ts, dd }))}
                />
              ) : (
                <div className="text-sm text-[var(--color-text-muted)]">No data</div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Monthly returns</CardTitle>
            </CardHeader>
            <CardContent>
              <MonthlyHeatmap
                data={detail.monthly_returns.map(([month, ret]) => ({ month, ret }))}
              />
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Stats</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="grid grid-cols-2 gap-2 font-mono text-sm md:grid-cols-3">
                {Object.entries(detail.metrics).map(([k, v]) => (
                  <div key={k} className="flex items-center justify-between">
                    <span className="text-[var(--color-text-muted)]">{k}</span>
                    <span>{typeof v === "number" ? v.toFixed(4) : String(v)}</span>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
        </>
      )}
    </main>
  );
}
