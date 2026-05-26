"use client";

import { useMemo } from "react";
import { Line } from "react-chartjs-2";
import { PALETTE } from "@/lib/theme";
import { ensureChartRegistered } from "./ChartSetup";
import type { DailyActivity } from "@/lib/queries";

ensureChartRegistered();

export function ActivityChart({ data }: { data: DailyActivity[] }) {
  const cfg = useMemo(() => ({
    labels: data.map((d) => d.day),
    datasets: [
      {
        label: "Sent",
        data: data.map((d) => d.sent),
        borderColor: PALETTE.sand500,
        backgroundColor: PALETTE.sand500 + "22",
        fill: true,
        tension: 0.4,
        pointRadius: 3,
        pointBackgroundColor: PALETTE.sand500,
        borderWidth: 1.5,
      },
      {
        label: "Replies",
        data: data.map((d) => d.replies),
        borderColor: PALETTE.ok,
        backgroundColor: "transparent",
        tension: 0.4,
        pointRadius: 3,
        pointBackgroundColor: PALETTE.ok,
        borderWidth: 1.5,
        borderDash: [4, 2],
      },
      {
        label: "Applications",
        data: data.map((d) => d.applications),
        borderColor: PALETTE.info,
        backgroundColor: "transparent",
        tension: 0.4,
        pointRadius: 3,
        pointBackgroundColor: PALETTE.info,
        borderWidth: 1.5,
        borderDash: [2, 3],
      },
    ],
  }), [data]);

  return (
    <div className="relative w-full" style={{ height: 180 }}>
      <Line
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
              displayColors: true,
            },
          },
          scales: {
            x: {
              ticks: { font: { size: 10 }, color: PALETTE.faint, maxTicksLimit: 7 },
              grid: { color: PALETTE.soft, lineWidth: 0.5, drawTicks: false },
            },
            y: {
              ticks: { font: { size: 10 }, color: PALETTE.faint, stepSize: 2 },
              grid: { color: PALETTE.soft, lineWidth: 0.5, drawTicks: false },
              min: 0,
            },
          },
        }}
      />
    </div>
  );
}
