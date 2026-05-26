"use client";

// One-time Chart.js registration — required in any component that uses
// react-chartjs-2 with tree-shaken builds.
import {
  Chart as ChartJS,
  CategoryScale, LinearScale, PointElement, LineElement,
  BarElement, ArcElement, Tooltip, Legend, Filler,
} from "chart.js";

let _registered = false;

export function ensureChartRegistered() {
  if (_registered) return;
  ChartJS.register(
    CategoryScale, LinearScale, PointElement, LineElement,
    BarElement, ArcElement, Tooltip, Legend, Filler,
  );
  _registered = true;
}
