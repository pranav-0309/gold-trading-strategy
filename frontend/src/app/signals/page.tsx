"use client";

import { useQuery } from "@tanstack/react-query";

import { fetchSignals } from "@/lib/api";
import { SignalsTable } from "@/components/tables/SignalsTable";

export default function SignalsPage() {
  const dateFrom = new Date(Date.now() - 7 * 86400_000).toISOString();
  const { data, isLoading, error } = useQuery({
    queryKey: ["signals", dateFrom],
    queryFn: () => fetchSignals({ date_from: dateFrom, limit: 200 }),
  });

  if (isLoading) return <div className="p-4">Loading...</div>;
  if (error) return <div className="p-4">Error loading signals.</div>;

  return (
    <div className="p-4">
      <h1 className="text-2xl font-bold mb-4">Signals</h1>
      {data && data.signals.length === 0 ? (
        <div className="text-text-muted">No signals in the last 7 days.</div>
      ) : (
        <SignalsTable signals={data?.signals ?? []} />
      )}
    </div>
  );
}