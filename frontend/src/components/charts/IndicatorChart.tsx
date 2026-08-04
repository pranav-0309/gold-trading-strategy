"use client";

import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  ResponsiveContainer,
  Tooltip,
  ReferenceLine,
} from "recharts";

import { IndicatorPoint } from "@/lib/api";

export function IndicatorChart({
  data,
  color = "#D4AF37",
  reference,
}: {
  data: IndicatorPoint[];
  color?: string;
  reference?: number;
}) {
  return (
    <ResponsiveContainer width="100%" height={250}>
      <LineChart data={data}>
        <XAxis dataKey="date" />
        <YAxis />
        <Tooltip />
        <Line type="monotone" dataKey="value" stroke={color} dot={false} />
        {reference !== undefined && (
          <ReferenceLine y={reference} stroke="#888" strokeDasharray="3 3" />
        )}
      </LineChart>
    </ResponsiveContainer>
  );
}