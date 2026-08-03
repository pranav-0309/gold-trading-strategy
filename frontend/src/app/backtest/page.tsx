"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { EquityCurve } from "@/components/charts/equity-curve";
import { DrawdownChart } from "@/components/charts/drawdown-chart";
import { MonthlyHeatmap } from "@/components/charts/monthly-heatmap";
import { RegimeCoverageBar } from "@/components/charts/regime-coverage-bar";
import { PfByRegimeBar } from "@/components/charts/pf-by-regime-bar";
import {
  AuthError,
  createBacktestRun,
  fetchBacktestRun,
  fetchBacktestRuns,
  type BacktestRunDetail,
  type BacktestRunSummary,
} from "@/lib/api";
import { useAuthStore } from "@/lib/store";

export default function BacktestPage() {
  const router = useRouter();
  const clear = useAuthStore((s) => s.clear);
  const [runs, setRuns] = useState<BacktestRunSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<BacktestRunDetail | null>(null);
  const [showModal, setShowModal] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function refresh() {
    try {
      const list = await fetchBacktestRuns();
      setRuns(list);
    } catch (err) {
      if (err instanceof AuthError) {
        clear();
        router.replace("/login");
      }
    }
  }

  useEffect(() => {
    refresh();
  }, []);

  useEffect(() => {
    if (!selected) return;
    fetchBacktestRun(selected).then(setDetail).catch(() => {});
  }, [selected]);

  async function handleCreate(form: HTMLFormElement) {
    const data = new FormData(form);
    await createBacktestRun({
      mode: (data.get("mode") as "full" | "small_account") ?? "full",
      start_date: String(data.get("start_date") ?? "2010-01-01"),
      end_date: String(data.get("end_date") ?? "2026-07-31"),
      initial_capital: Number(data.get("initial_capital") ?? 100000),
      initial_capital_small: Number(data.get("initial_capital_small") ?? 1000),
      risk_pct: Number(data.get("risk_pct") ?? 0.01),
      slippage_dollars: Number(data.get("slippage_dollars") ?? 0.5),
    });
    setShowModal(false);
    await refresh();
  }

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-8">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold text-[var(--color-accent-gold)]">Backtest</h1>
        <div className="flex gap-2">
          <Button onClick={() => setShowModal(true)}>New run</Button>
          <Button variant="outline" size="sm" onClick={() => { clear(); router.replace("/login"); }}>
            Sign out
          </Button>
        </div>
      </header>

      {error && <div className="text-sm text-[var(--color-state-bear)]">{error}</div>}

      <Card>
        <CardHeader>
          <CardTitle>Runs</CardTitle>
        </CardHeader>
        <CardContent>
          <table className="w-full text-sm">
            <thead>
              <tr className="text-[var(--color-text-muted)]">
                <th className="text-left">ID</th>
                <th>Mode</th>
                <th>Segment</th>
                <th>Status</th>
                <th>PF</th>
                <th>Win%</th>
                <th>Max DD</th>
                <th>#Trades</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr
                  key={r.id}
                  onClick={() => setSelected(r.id)}
                  className={selected === r.id ? "bg-[#2a2a2a]" : ""}
                  style={{ cursor: "pointer" }}
                >
                  <td className="font-mono text-xs">{r.id.slice(0, 8)}</td>
                  <td><Badge>{r.mode ?? "-"}</Badge></td>
                  <td>{r.segment ?? "-"}</td>
                  <td>{r.status}</td>
                  <td>{r.profit_factor?.toFixed(2) ?? "-"}</td>
                  <td>{r.win_rate !== null ? `${(r.win_rate * 100).toFixed(1)}%` : "-"}</td>
                  <td>{r.max_drawdown_pct !== null ? `${(r.max_drawdown_pct * 100).toFixed(1)}%` : "-"}</td>
                  <td>{r.num_trades ?? "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      {detail && (
        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle>Equity curve</CardTitle>
            </CardHeader>
            <CardContent>
              {detail.equity_curve.length > 0 ? (
                <EquityCurve data={detail.equity_curve.map(([ts, equity]) => ({ ts, equity }))} />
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
              <DrawdownChart data={detail.drawdown_curve.map(([ts, dd]) => ({ ts, dd }))} />
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>Monthly returns</CardTitle>
            </CardHeader>
            <CardContent>
              <MonthlyHeatmap data={detail.monthly_returns.map(([m, r]) => ({ month: m, ret: r }))} />
            </CardContent>
          </Card>
          <div className="grid grid-cols-2 gap-4">
            <Card>
              <CardHeader>
                <CardTitle>Regime coverage</CardTitle>
              </CardHeader>
              <CardContent>
                <RegimeCoverageBar data={detail.regime_coverage} />
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>PF by entry regime</CardTitle>
              </CardHeader>
              <CardContent>
                <PfByRegimeBar
                  data={detail.by_regime_metrics as Record<string, { profit_factor: number; win_rate: number; num_trades: number }>}
                />
              </CardContent>
            </Card>
          </div>
        </div>
      )}

      {showModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50">
          <Card className="w-[400px]">
            <CardHeader>
              <CardTitle>New backtest run</CardTitle>
            </CardHeader>
            <CardContent>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  handleCreate(e.currentTarget);
                }}
                className="space-y-3 text-sm"
              >
                <div>
                  <label className="block text-[var(--color-text-muted)]">Mode</label>
                  <select name="mode" className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1">
                    <option value="full">Full</option>
                    <option value="small_account">Small account</option>
                  </select>
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Start date</label>
                  <input name="start_date" type="date" defaultValue="2010-01-01"
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">End date</label>
                  <input name="end_date" type="date" defaultValue="2026-07-31"
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Initial capital (full)</label>
                  <input name="initial_capital" type="number" defaultValue={100000}
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Initial capital (small)</label>
                  <input name="initial_capital_small" type="number" defaultValue={1000}
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Risk %</label>
                  <input name="risk_pct" type="number" step="0.001" defaultValue={0.01}
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div>
                  <label className="block text-[var(--color-text-muted)]">Slippage $</label>
                  <input name="slippage_dollars" type="number" step="0.1" defaultValue={0.5}
                    className="w-full rounded border border-[#333] bg-[#1a1a1a] p-1" />
                </div>
                <div className="flex justify-end gap-2 pt-2">
                  <Button type="button" variant="outline" onClick={() => setShowModal(false)}>
                    Cancel
                  </Button>
                  <Button type="submit">Run</Button>
                </div>
              </form>
            </CardContent>
          </Card>
        </div>
      )}
    </main>
  );
}
