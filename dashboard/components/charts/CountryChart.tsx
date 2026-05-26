"use client";

import { useMemo } from "react";
import { Bar } from "react-chartjs-2";
import { PALETTE } from "@/lib/theme";
import { ensureChartRegistered } from "./ChartSetup";

ensureChartRegistered();

export function CountryChart({
  rows,
}: {
  rows: Array<{ country: string; sent: number; replies: number; rate: number }>;
}) {
  const colors = [PALETTE.sand500, PALETTE.sand600, PALETTE.sand700, PALETTE.sand600, PALETTE.sand400, PALETTE.sand300];

  const cfg = useMemo(() => ({
    labels: rows.map((r) => r.country),
    datasets: [{
      label: "Reply rate %",
      data: rows.map((r) => r.rate),
      backgroundColor: rows.map((_, i) => colors[i % colors.length]),
      borderRadius: 4,
      borderSkipped: false as const,
    }],
  }), [rows]);

  return (
    <div className="relative w-full" style={{ height: 160 }}>
      <Bar
        data={cfg}
        options={{
          responsive: true,
          maintainAspectRatio: false,
          plugins: {
            legend: { display: false },
            tooltip: {
              backgroundColor: "#3D2E1E",
              titleColor: "#FAF8F4",
              bodyColor: "#FAF8F4",
              padding: 8,
              cornerRadius: 6,
              callbacks: {
                label: (ctx) => {
                  const r = rows[ctx.dataIndex];
                  return ` ${r.rate}% (${r.replies}/${r.sent} sent)`;
                },
              },
            },
          },
          scales: {
            x: {
              ticks: { font: { size: 10 }, color: PALETTE.faint },
              grid: { display: false },
            },
            y: {
              ticks: { font: { size: 10 }, color: PALETTE.faint, callback: (v) => `${v}%` },
              grid: { color: PALETTE.soft, lineWidth: 0.5, drawTicks: false },
              min: 0,
              max: Math.max(...rows.map((r) => r.rate), 20) + 10,
            },
          },
        }}
      />
    </div>
  );
}
