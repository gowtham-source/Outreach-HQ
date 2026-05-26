// Formatters — used everywhere in the dashboard. Keep them tiny + pure.

import { formatDistanceToNow, format } from "date-fns";

export function fmtInt(n: number | string | null | undefined): string {
  const v = Number(n ?? 0);
  if (!isFinite(v)) return "0";
  return new Intl.NumberFormat("en-US").format(v);
}

export function fmtMoney(n: number | string | null | undefined, decimals = 4): string {
  const v = Number(n ?? 0);
  return `$${v.toFixed(decimals)}`;
}

export function fmtPct(n: number | null | undefined): string {
  return `${Math.round(Number(n ?? 0))}%`;
}

export function fmtRel(ts: string | null | undefined): string {
  if (!ts) return "—";
  try {
    return formatDistanceToNow(new Date(ts), { addSuffix: true });
  } catch {
    return "—";
  }
}

export function fmtDateShort(ts: string | null | undefined): string {
  if (!ts) return "—";
  try {
    return format(new Date(ts), "MMM d");
  } catch {
    return "—";
  }
}

export function truncate(s: string | null | undefined, n = 60): string {
  if (!s) return "";
  return s.length > n ? s.slice(0, n) + "…" : s;
}

// ── status / tier → pill class ─────────────────────────────────────
// Returns Tailwind classes for the .pill component. Matches the warm
// palette in the reference design exactly.
export function tierClass(tier: string | null | undefined): string {
  switch ((tier ?? "").toUpperCase()) {
    case "S": return "bg-[#F5EDE0] text-[#8B6344]";
    case "A": return "bg-[#E5EEE2] text-[#4A7040]";
    case "B": return "bg-[#E0EBF0] text-[#2D6080]";
    case "C": return "bg-[#EDE8E2] text-[#7A6652]";
    default:  return "bg-[#EDE8E2] text-[#7A6652]";
  }
}

export function statusClass(status: string | null | undefined): string {
  switch ((status ?? "").toLowerCase()) {
    case "sent":      return "bg-[#F5EDE0] text-[#8B6344]";
    case "replied":   return "bg-[#E5EEE2] text-[#4A7040]";
    case "interview": return "bg-[#E0EBF0] text-[#2D6080]";
    case "offer":     return "bg-[#E0EBF0] text-[#2D6080]";
    case "rejected":  return "bg-[#F0E2E2] text-[#8B3A36]";
    case "applied":   return "bg-[#E5EEE2] text-[#4A7040]";
    case "ready":     return "bg-[#E5EEE2] text-[#4A7040]";
    case "failed":    return "bg-[#F0E2E2] text-[#8B3A36]";
    case "ghosted":   return "bg-[#EDE8E2] text-[#7A6652]";
    case "pending":   return "bg-[#EDE8E2] text-[#7A6652]";
    case "draft":     return "bg-[#EDE8E2] text-[#7A6652]";
    default:          return "bg-[#EDE8E2] text-[#7A6652]";
  }
}
