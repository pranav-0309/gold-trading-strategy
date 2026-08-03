"use client";

import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from "recharts";

export interface DrawdownPoint {
  ts: string;
  dd: number;
}

export function DrawdownChart({ data }: { data: DrawdownPoint[] }) {
  return (
    <ResponsiveContainer width="100%" height={200}>
      <AreaChart data={data}>
        <CartesianGrid stroke="#333" strokeDasharray="3 3" />
        <XAxis dataKey="ts" tick={{ fill: "#888", fontSize: 11 }} />
        <YAxis tick={{ fill: "#888", fontSize: 11 }} tickFormatter={(v) => `${(v * 100).toFixed(1)}%`} />
        <Tooltip
          contentStyle={{ background: "#1a1a1a", border: "1px solid #333" }}
          formatter={(v: number) => [`${(v * 100).toFixed(2)}%`, "DD"]}
        />
        <Area type="monotone" dataKey="dd" stroke="#c0392b" fill="#c0392b" fillOpacity={0.5} />
      </AreaChart>
    </ResponsiveContainer>
  );
}