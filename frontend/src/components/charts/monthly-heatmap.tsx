"use client";

export interface MonthlyReturn {
  month: string;
  ret: number;
}

function monthColor(ret: number): string {
  if (ret > 0) {
    const intensity = Math.min(ret * 5, 1);
    return `rgba(39, 174, 96, ${intensity})`;
  } else if (ret < 0) {
    const intensity = Math.min(-ret * 5, 1);
    return `rgba(192, 57, 43, ${intensity})`;
  }
  return "#333";
}

export function MonthlyHeatmap({ data }: { data: MonthlyReturn[] }) {
  const byYear: Record<string, Record<number, number>> = {};
  for (const m of data) {
    const [year, month] = m.month.split("-").map(Number);
    if (!byYear[year]) byYear[year] = {};
    byYear[year][month] = m.ret;
  }
  const years = Object.keys(byYear).sort();
  const months = Array.from({ length: 12 }, (_, i) => i + 1);

  return (
    <table className="w-full border-collapse text-xs">
      <thead>
        <tr>
          <th className="border border-[#333] p-1">Year</th>
          {months.map((m) => (
            <th key={m} className="border border-[#333] p-1">
              {m.toString().padStart(2, "0")}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {years.map((y) => (
          <tr key={y}>
            <td className="border border-[#333] p-1 text-[#888]">{y}</td>
            {months.map((m) => {
              const ret = byYear[y][m];
              if (ret === undefined) {
                return <td key={m} className="border border-[#333] p-1" />;
              }
              return (
                <td
                  key={m}
                  className="border border-[#333] p-1 text-center"
                  style={{ background: monthColor(ret) }}
                >
                  {(ret * 100).toFixed(1)}%
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}