"use client";

import { useMemo } from "react";
import { Doughnut } from "react-chartjs-2";
import { PALETTE } from "@/lib/theme";
import { ensureChartRegistered } from "./ChartSetup";

ensureChartRegistered();

const COLORS = [PALETTE.sand500, PALETTE.sand600, PALETTE.sand400, PALETTE.sand300, PALETTE.muted];

export function TierChart({ counts }: { counts: Record<string, number> }) {
  const total = Object.values(counts).reduce((a, b) => a + b, 0) || 1;
  const order: Array<keyof typeof counts | string> = ["S", "A", "B", "C", "Skip"];

  const cfg = useMemo(() => ({
    labels: order,
    datasets: [{
      data: order.map((k) => counts[k] ?? 0),
      backgroundColor: COLORS,
      borderWidth: 0,
      hoverOffset: 4,
    }],
  }), [counts]);

  return (
    <>
      <div className="relative w-full" style={{ height: 160 }}>
        <Doughnut
          data={cfg}
          options={{
            responsive: true,
            maintainAspectRatio: false,
            cutout: "68%",
            plugins: {
              legend: { display: false },
              tooltip: {
                backgroundColor: "#3D2E1E",
                titleColor: "#FAF8F4",
                bodyColor: "#FAF8F4",
                padding: 8,
                cornerRadius: 6,
                callbacks: {
                  label: (ctx) => ` ${ctx.label}: ${ctx.raw} (${Math.round((Number(ctx.raw)/total)*100)}%)`,
                },
              },
            },
          }}
        />
      </div>
      <div className="flex flex-wrap gap-2.5 justify-center mt-2">
        {order.map((k, i) => {
          const v = counts[k] ?? 0;
          if (!v) return null;
          return (
            <span key={k} className="inline-flex items-center gap-1.5 text-[11px] text-muted">
              <span className="w-2 h-2 rounded-sm" style={{ background: COLORS[i] }} />
              {k}-tier {Math.round((v/total)*100)}%
            </span>
          );
        })}
      </div>
    </>
  );
}
