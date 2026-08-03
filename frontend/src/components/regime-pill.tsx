"use client";

import { Badge } from "@/components/ui/badge";
import type { RegimeInfo } from "@/lib/api";

const STATE_VARIANT = {
  BULL: "bull",
  BEAR: "bear",
  MIXED: "mixed",
} as const;

export function RegimePill({ regime }: { regime: RegimeInfo | null }) {
  if (!regime) {
    return <Badge variant="default">No data</Badge>;
  }
  return (
    <Badge variant={STATE_VARIANT[regime.state]}>
      Regime: {regime.state}
      <span className="ml-1 text-[10px] opacity-70">
        {regime.persistent_days}d
      </span>
    </Badge>
  );
}
