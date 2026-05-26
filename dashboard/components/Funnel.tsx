"use client";

import { fmtInt } from "@/lib/format";

export interface FunnelStep {
  label: string;
  count: number;
  pct: number;
  color: string;
}

export function Funnel({ steps }: { steps: FunnelStep[] }) {
  return (
    <div className="flex flex-col gap-2">
      {steps.map((s) => (
        <div key={s.label} className="flex items-center gap-2">
          <div className="w-[72px] text-right text-[12px] text-muted shrink-0">{s.label}</div>
          <div className="flex-1 bg-soft rounded h-5 overflow-hidden">
            <div
              className="h-full rounded flex items-center justify-end pr-1.5 text-[11px] font-medium transition-[width] duration-700"
              style={{
                width: `${Math.max(s.pct, 1)}%`,
                background: s.color,
                color: s.pct > 20 ? "#FAF8F4" : "#3D2E1E",
              }}
            >
              {s.pct > 15 ? `${s.pct}%` : ""}
            </div>
          </div>
          <div className="w-[40px] text-right text-[12px] text-faint shrink-0 tabular-nums">
            {fmtInt(s.count)}
          </div>
        </div>
      ))}
    </div>
  );
}
