"use client";

import { useMemo } from "react";
import { Doughnut } from "react-chartjs-2";
import { PALETTE } from "@/lib/theme";
import { ensureChartRegistered } from "./ChartSetup";

ensureChartRegistered();

const PALETTE_LIST = [
  PALETTE.sand500, PALETTE.sand600, PALETTE.sand700, PALETTE.sand400,
  PALETTE.info, PALETTE.ok, PALETTE.bad, PALETTE.muted, PALETTE.sand300,
];

export function CostPie({
  rows,
}: {
  rows: Array<{ key: string; cost: number }>;
}) {
  const cfg = useMemo(() => ({
    labels: rows.map((r) => r.key),
    datasets: [{
      data: rows.map((r) => Number(r.cost.toFixed(4))),
      backgroundColor: rows.map((_, i) => PALETTE_LIST[i % PALETTE_LIST.length]),
      borderWidth: 0,
      hoverOffset: 4,
    }],
  }), [rows]);

  const total = rows.reduce((a, b) => a + b.cost, 0) || 1;

  return (
    <div className="relative w-full" style={{ height: 200 }}>
      <Doughnut
        data={cfg}
        options={{
          responsive: true,
          maintainAspectRatio: false,
          cutout: "62%",
          plugins: {
            legend: {
              position: "right",
              labels: { color: PALETTE.body, font: { size: 11 }, boxWidth: 10, padding: 8 },
            },
            tooltip: {
              backgroundColor: "#3D2E1E",
              titleColor: "#FAF8F4",
              bodyColor: "#FAF8F4",
              padding: 8,
              cornerRadius: 6,
              callbacks: {
                label: (ctx) => ` ${ctx.label}: $${Number(ctx.raw).toFixed(4)} (${Math.round((Number(ctx.raw)/total)*100)}%)`,
              },
            },
          },
        }}
      />
    </div>
  );
}
