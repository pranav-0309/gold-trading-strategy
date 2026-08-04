"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { fetchRegime } from "@/lib/api";
import { RegimeTimeline } from "@/components/charts/RegimeTimeline";
import { IndicatorChart } from "@/components/charts/IndicatorChart";

type Tab = "timeline" | "TIPS10Y" | "DXY" | "VIX";

export default function RegimePage() {
  const dateFrom = new Date(Date.now() - 90 * 86400_000).toISOString();
  const { data, isLoading } = useQuery({
    queryKey: ["regime", dateFrom],
    queryFn: () => fetchRegime({ date_from: dateFrom }),
  });
  const [tab, setTab] = useState<Tab>("timeline");

  if (isLoading) return <div className="p-4">Loading...</div>;
  if (!data) return null;

  return (
    <div className="p-4">
      <h1 className="text-2xl font-bold mb-4">Regime</h1>
      <div className="flex gap-2 mb-4">
        {(["timeline", "TIPS10Y", "DXY", "VIX"] as Tab[]).map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`px-3 py-1 rounded ${tab === t ? "bg-accent-gold text-bg-base" : "bg-bg-elevated"}`}
          >
            {t}
          </button>
        ))}
      </div>
      {tab === "timeline" && (
        <>
          <RegimeTimeline timeline={data.timeline} />
          <div className="text-text-muted mt-2 text-sm">
            BULL: {data.stats.days_bull} days · BEAR: {data.stats.days_bear} days · MIXED: {data.stats.days_mixed} days
          </div>
        </>
      )}
      {tab === "TIPS10Y" && <IndicatorChart data={data.indicators.TIPS10Y ?? []} reference={0} />}
      {tab === "DXY" && <IndicatorChart data={data.indicators.DXY ?? []} />}
      {tab === "VIX" && <IndicatorChart data={data.indicators.VIX ?? []} reference={25} />}
    </div>
  );
}