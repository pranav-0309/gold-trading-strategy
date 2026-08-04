"use client";

import { Fragment, useState } from "react";
import { JsonView } from "@uiw/react-json-view";

import { Signal } from "@/lib/api";

export function SignalsTable({ signals }: { signals: Signal[] }) {
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  const toggle = (id: string) => {
    const next = new Set(expanded);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setExpanded(next);
  };

  return (
    <table className="w-full">
      <thead>
        <tr>
          <th className="text-left p-2 text-text-muted">Time</th>
          <th className="text-left p-2 text-text-muted">Type</th>
          <th className="text-left p-2 text-text-muted">Side</th>
          <th className="text-left p-2 text-text-muted">Fired</th>
          <th className="text-left p-2 text-text-muted">Reason</th>
        </tr>
      </thead>
      <tbody>
        {signals.map((s) => (
          <Fragment key={s.id}>
            <tr
              className="border-t border-border cursor-pointer"
              onClick={() => toggle(s.id)}
            >
              <td className="p-2">{s.timestamp}</td>
              <td className="p-2">{s.type}</td>
              <td className="p-2">{s.side}</td>
              <td className="p-2">
                {s.fired ? (
                  <span className="bg-state-bull text-bg-base rounded px-2">
                    YES
                  </span>
                ) : (
                  <span className="bg-state-bear text-bg-base rounded px-2">
                    NO
                  </span>
                )}
              </td>
              <td className="p-2">
                {!s.fired && s.reason === "sizing_rejected_hard_floor" ? (
                  <span className="text-state-bear">{s.reason}</span>
                ) : (
                  <>{s.reason}</>
                )}
              </td>
            </tr>
            {expanded.has(s.id) && (
              <tr className="bg-bg-elevated">
                <td colSpan={5} className="p-2">
                  <JsonView value={s.context_json} />
                </td>
              </tr>
            )}
          </Fragment>
        ))}
      </tbody>
    </table>
  );
}