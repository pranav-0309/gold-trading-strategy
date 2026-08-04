"use client";

import {
  useReactTable,
  getCoreRowModel,
  flexRender,
  ColumnDef,
} from "@tanstack/react-table";

import { Trade } from "@/lib/api";

const columns: ColumnDef<Trade>[] = [
  { accessorKey: "closed_at", header: "Close time" },
  { accessorKey: "side", header: "Side" },
  { accessorKey: "units", header: "Units" },
  { accessorKey: "entry_price", header: "Entry" },
  { accessorKey: "exit_price", header: "Exit" },
  { accessorKey: "pnl", header: "P&L ($)" },
  { accessorKey: "r_multiple", header: "R" },
  { accessorKey: "regime_at_entry", header: "Regime in" },
  { accessorKey: "regime_at_exit", header: "Regime out" },
  { accessorKey: "exit_reason", header: "Exit" },
];

export function TradesTable({ trades }: { trades: Trade[] }) {
  const table = useReactTable({
    data: trades,
    columns,
    getCoreRowModel: getCoreRowModel(),
  });

  return (
    <table className="w-full">
      <thead>
        {table.getHeaderGroups().map((hg) => (
          <tr key={hg.id}>
            {hg.headers.map((h) => (
              <th key={h.id} className="text-left p-2 text-text-muted">
                {flexRender(h.column.columnDef.header, h.getContext())}
              </th>
            ))}
          </tr>
        ))}
      </thead>
      <tbody>
        {table.getRowModel().rows.map((row) => (
          <tr key={row.id} className="border-t border-border">
            {row.getVisibleCells().map((cell) => (
              <td key={cell.id} className="p-2">
                {flexRender(cell.column.columnDef.cell, cell.getContext())}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
