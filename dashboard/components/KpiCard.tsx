"use client";

import { IconArrowUp, IconArrowDown, IconClock } from "@tabler/icons-react";
import clsx from "clsx";
import type { ReactNode } from "react";

export interface KpiProps {
  label: string;
  value: ReactNode;
  delta?: string;
  deltaDir?: "up" | "down" | "neutral";
  accent: string;        // hex (top bar color)
}

export function KpiCard({ label, value, delta, deltaDir = "neutral", accent }: KpiProps) {
  const Icon =
    deltaDir === "up"   ? IconArrowUp :
    deltaDir === "down" ? IconArrowDown :
                          IconClock;
  const deltaColor =
    deltaDir === "up"   ? "text-ok"   :
    deltaDir === "down" ? "text-bad"  :
                          "text-faint";

  return (
    <div className="relative bg-paper rounded-lg border-border hairline overflow-hidden px-4 py-3.5 shadow-card">
      <span
        className="absolute top-0 left-0 right-0 h-[3px] rounded-t-lg"
        style={{ background: accent }}
      />
      <div className="text-[11px] text-faint tracking-wide mb-1.5">{label}</div>
      <div className="text-[22px] font-medium text-ink leading-none">{value}</div>
      {delta && (
        <div className={clsx("text-[11px] mt-1.5 inline-flex items-center gap-1", deltaColor)}>
          <Icon size={10} stroke={2.5} />
          {delta}
        </div>
      )}
    </div>
  );
}
