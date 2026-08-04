"use client";

import { BarChart, Bar, XAxis, YAxis, Cell, ResponsiveContainer, Tooltip } from "recharts";

import { RegimeDay } from "@/lib/api";

const STATE_COLOR: Record<string, string> = {
  BULL: "#22C55E",
  BEAR: "#EF4444",
  MIXED: "#F59E0B",
};

export function RegimeTimeline({ timeline }: { timeline: RegimeDay[] }) {
  const data = timeline.map((d) => ({ date: d.date, value: 1, state: d.state }));
  return (
    <ResponsiveContainer width="100%" height={200}>
      <BarChart data={data}>
        <XAxis dataKey="date" />
        <YAxis hide />
        <Tooltip />
        <Bar dataKey="value">
          {data.map((d, i) => (
            <Cell key={i} fill={STATE_COLOR[d.state] ?? "#888"} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}