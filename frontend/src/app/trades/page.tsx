"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { fetchTrades } from "@/lib/api";
import { TradesTable } from "@/components/tables/TradesTable";
import { createSSE } from "@/lib/api/sse";

export default function TradesPage() {
  const [days, setDays] = useState(30);
  const [mode, setMode] = useState<"" | "paper" | "live">("");
  const dateFrom = new Date(Date.now() - days * 86400_000).toISOString();

  const { data, isLoading, error } = useQuery({
    queryKey: ["trades", days, mode],
    queryFn: () =>
      fetchTrades({
        date_from: dateFrom,
        limit: 200,
        ...(mode ? { mode } : {}),
      }),
  });

  useEffect(() => {
    const cleanup = createSSE({
      types: ["trades"],
      onSnapshot: () => {},
      onEvent: (type) => {
        if (type === "trades") window.location.reload();
      },
    });
    return cleanup;
  }, []);

  if (isLoading) return <div className="p-4">Loading...</div>;
  if (error) return <div className="p-4">Error loading trades.</div>;

  return (
    <div className="p-4">
      <div className="flex justify-between items-center mb-4">
        <h1 className="text-2xl font-bold">Trades</h1>
        <div className="flex gap-2">
          <select
            value={mode}
            onChange={(e) => setMode(e.target.value as "" | "paper" | "live")}
            className="bg-bg-elevated border border-border rounded px-2 py-1"
          >
            <option value="">All modes</option>
            <option value="paper">Paper</option>
            <option value="live">Live</option>
          </select>
          <select
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            className="bg-bg-elevated border border-border rounded px-2 py-1"
          >
            <option value={7}>Last 7 days</option>
            <option value={30}>Last 30 days</option>
            <option value={90}>Last 90 days</option>
          </select>
          <a
            href={`${process.env.NEXT_PUBLIC_API_URL}/api/trades?format=csv&date_from=${dateFrom}${mode ? `&mode=${mode}` : ""}`}
            className="bg-accent-gold text-bg-base rounded px-3 py-1"
          >
            Export CSV
          </a>
        </div>
      </div>
      {data && data.trades.length === 0 ? (
        <div className="text-text-muted">No trades in the selected period.</div>
      ) : (
        <TradesTable trades={data?.trades ?? []} />
      )}
    </div>
  );
}
