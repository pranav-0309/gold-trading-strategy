"use client";

import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from "recharts";

export interface EquityPoint {
  ts: string;
  equity: number;
}

export function EquityCurve({ data }: { data: EquityPoint[] }) {
  return (
    <ResponsiveContainer width="100%" height={300}>
      <LineChart data={data}>
        <CartesianGrid stroke="#333" strokeDasharray="3 3" />
        <XAxis dataKey="ts" tick={{ fill: "#888", fontSize: 11 }} />
        <YAxis tick={{ fill: "#888", fontSize: 11 }} domain={["auto", "auto"]} />
        <Tooltip
          contentStyle={{ background: "#1a1a1a", border: "1px solid #333" }}
          labelStyle={{ color: "#d4af37" }}
        />
        <Line type="monotone" dataKey="equity" stroke="#d4af37" strokeWidth={1.5} dot={false} />
      </LineChart>
    </ResponsiveContainer>
  );
}