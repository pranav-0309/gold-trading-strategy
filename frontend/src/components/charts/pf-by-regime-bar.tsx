"use client";

import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, Cell, ReferenceLine } from "recharts";

const COLORS: Record<string, string> = {
  BULL: "#27ae60",
  BEAR: "#c0392b",
  MIXED: "#f1c40f",
};

export function PfByRegimeBar({ data }: { data: Record<string, { profit_factor: number; win_rate: number; num_trades: number }> }) {
  const points = Object.entries(data).map(([state, m]) => ({
    state,
    pf: m.profit_factor,
  }));
  return (
    <ResponsiveContainer width="100%" height={200}>
      <BarChart data={points}>
        <CartesianGrid stroke="#333" strokeDasharray="3 3" />
        <XAxis dataKey="state" tick={{ fill: "#888", fontSize: 11 }} />
        <YAxis tick={{ fill: "#888", fontSize: 11 }} />
        <Tooltip contentStyle={{ background: "#1a1a1a", border: "1px solid #333" }} />
        <ReferenceLine y={1.0} stroke="#fff" strokeDasharray="3 3" />
        <Bar dataKey="pf">
          {points.map((p) => (
            <Cell key={p.state} fill={COLORS[p.state] ?? "#888"} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}