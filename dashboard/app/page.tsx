"use client";

import useSWR from "swr";
import Link from "next/link";
import { IconArrowUpRight } from "@tabler/icons-react";

import { TopBar } from "@/components/TopBar";
import { TabRow, DASHBOARD_TABS } from "@/components/TabRow";
import { KpiCard } from "@/components/KpiCard";
import { Card, CardTitle } from "@/components/Card";
import { Funnel } from "@/components/Funnel";
import { Pill } from "@/components/Pill";
import { ActivityChart } from "@/components/charts/ActivityChart";
import { TierChart } from "@/components/charts/TierChart";
import { CountryChart } from "@/components/charts/CountryChart";
import { tierClass, statusClass, fmtInt, fmtRel, fmtDateShort } from "@/lib/format";
import {
  getDashboardStats, getTierMix, getDailyActivity, getReplyRateByCountry,
  getRecentApplications, getFunnel, getFollowupQueue,
} from "@/lib/queries";

export default function Overview() {
  const { data: stats, mutate: rStats } = useSWR("stats", getDashboardStats, { refreshInterval: 30000 });
  const { data: tier  } = useSWR("tier",   getTierMix,          { refreshInterval: 30000 });
  const { data: act   } = useSWR("act",    () => getDailyActivity(14), { refreshInterval: 30000 });
  const { data: countries } = useSWR("countries", getReplyRateByCountry, { refreshInterval: 30000 });
  const { data: recent } = useSWR("recent", () => getRecentApplications(8), { refreshInterval: 30000 });
  const { data: funnel } = useSWR("funnel", getFunnel,          { refreshInterval: 30000 });
  const { data: queue  } = useSWR("queue",  getFollowupQueue,   { refreshInterval: 30000 });

  return (
    <div className="text-ink">
      <TopBar
        title="Outreach HQ"
        subtitle={`Gowtham M${stats ? ` · ${fmtInt(stats.jobs_total)} jobs · synced just now` : ""}`}
        onRefresh={() => { rStats(); }}
      />
      <TabRow tabs={DASHBOARD_TABS} />

      {/* ── KPI row ─────────────────────────────────────────────── */}
      <div className="grid gap-3 mb-5 grid-cols-2 md:grid-cols-3 lg:grid-cols-6">
        <KpiCard label="Jobs scraped"      accent="#C4956A"
                 value={fmtInt(stats?.jobs_total)}
                 delta={`${fmtInt(stats?.jobs_high_priority)} S/A priority`} deltaDir="up" />
        <KpiCard label="Resumes ready"     accent="#A87850"
                 value={fmtInt(stats?.resumes_ready)}
                 delta={(stats?.resumes_failed ?? 0) > 0 ? `${stats?.resumes_failed} failed` : "none failed"}
                 deltaDir={(stats?.resumes_failed ?? 0) > 0 ? "down" : "up"} />
        <KpiCard label="Emails sent"       accent="#8B6344"
                 value={fmtInt(stats?.outreach_emails_total)}
                 delta={`${fmtInt(stats?.linkedin_notes_total)} LI notes`} deltaDir="neutral" />
        <KpiCard label="Replies received"  accent="#6B8F5E"
                 value={fmtInt(stats?.outreach_replies)}
                 delta={stats?.outreach_emails_total
                   ? `${Math.round((Number(stats.outreach_replies)/Number(stats.outreach_emails_total))*100)}% rate`
                   : "—"}
                 deltaDir="up" />
        <KpiCard label="Applications"      accent="#5B8FA8"
                 value={fmtInt(stats?.applications_sent)}
                 delta={`${fmtInt(stats?.applications_pending)} pending`} deltaDir="neutral" />
        <KpiCard label="Total cost"        accent="#B05A54"
                 value={`$${Number(stats?.total_cost_usd ?? 0).toFixed(3)}`}
                 delta={`${fmtInt(stats?.total_tokens)} tokens`} deltaDir="neutral" />
      </div>

      {/* ── Row 2: activity + tier ──────────────────────────────── */}
      <div className="grid gap-3 mb-3 grid-cols-1 lg:grid-cols-[1.6fr_1fr]">
        <Card>
          <CardTitle title="Daily activity" sub="last 14 days" />
          <div className="flex flex-wrap gap-2.5 mb-2.5">
            <Legend dot="#C4956A" label="Sent" />
            <Legend dot="#6B8F5E" label="Replies" />
            <Legend dot="#5B8FA8" label="Applications" />
          </div>
          {act && <ActivityChart data={act} />}
        </Card>

        <Card>
          <CardTitle title="Tier breakdown" sub="by priority" />
          {tier && <TierChart counts={tier} />}
        </Card>
      </div>

      {/* ── Row 3: country + channel split + proof points ───────── */}
      <div className="grid gap-3 mb-3 grid-cols-1 lg:grid-cols-3">
        <Card>
          <CardTitle title="Reply rate by country" />
          {countries && countries.length > 0
            ? <CountryChart rows={countries} />
            : <Empty>No outreach yet — send a few and this lights up.</Empty>}
        </Card>

        <Card>
          <CardTitle title="Channel split" />
          <div className="flex flex-col gap-3 mt-1">
            <ChannelBar label="Email"        pct={channelPct(stats?.outreach_emails_total, stats?.linkedin_notes_total)} color="#C4956A" />
            <ChannelBar label="LinkedIn DM"  pct={channelPct(stats?.linkedin_notes_total,  stats?.outreach_emails_total)} color="#A87850" />
          </div>
          <div className="hairline-t border-border pt-3 mt-3">
            <div className="flex items-stretch">
              <Mini value={fmtInt(stats?.applications_sent)} label="applied" />
              <div className="w-px bg-border mx-0.5" />
              <Mini value={fmtInt(stats?.applications_pending)} label="pending" />
              <div className="w-px bg-border mx-0.5" />
              <Mini value={stats?.outreach_emails_total
                  ? `${Math.round((Number(stats.outreach_replies)/Number(stats.outreach_emails_total))*100)}%`
                  : "—"} label="reply rate" />
            </div>
          </div>
        </Card>

        <Card>
          <CardTitle title="Pipeline funnel" />
          {funnel && <Funnel steps={funnel} />}
        </Card>
      </div>

      {/* ── Recent table ────────────────────────────────────────── */}
      <Card className="mb-3">
        <CardTitle
          title="Recent applications"
          sub="last 8 — click any row for details"
          right={
            <Link href="/applications" className="text-[11px] text-sand-700 hover:text-sand-900 inline-flex items-center gap-1">
              See all <IconArrowUpRight size={12} />
            </Link>
          }
        />
        <div className="overflow-x-auto">
          <table className="w-full text-[12px]">
            <thead>
              <tr className="text-left text-faint text-[11px]">
                <th className="font-medium py-1 px-2 hairline-b border-border">Company</th>
                <th className="font-medium py-1 px-2 hairline-b border-border">Role</th>
                <th className="font-medium py-1 px-2 hairline-b border-border">Country</th>
                <th className="font-medium py-1 px-2 hairline-b border-border">Contact</th>
                <th className="font-medium py-1 px-2 hairline-b border-border">Tier</th>
                <th className="font-medium py-1 px-2 hairline-b border-border">Channel</th>
                <th className="font-medium py-1 px-2 hairline-b border-border">Status</th>
                <th className="font-medium py-1 px-2 hairline-b border-border">When</th>
              </tr>
            </thead>
            <tbody>
              {(recent ?? []).map((r) => (
                <tr key={r.id} className="hover:bg-soft/40 transition-colors">
                  <td className="py-2 px-2 font-medium hairline-b border-[#F0EAE0]">
                    <Link href={`/applications?id=${r.id}`} className="hover:underline">{r.company}</Link>
                  </td>
                  <td className="py-2 px-2 text-muted hairline-b border-[#F0EAE0]">{r.role}</td>
                  <td className="py-2 px-2 hairline-b border-[#F0EAE0]"><span className="mr-1">{r.countryFlag}</span>{r.country}</td>
                  <td className="py-2 px-2 text-muted hairline-b border-[#F0EAE0]">{r.contact}</td>
                  <td className="py-2 px-2 hairline-b border-[#F0EAE0]">
                    <Pill className={tierClass(r.tier)}>{r.tier ?? "?"}</Pill>
                  </td>
                  <td className="py-2 px-2 text-muted text-[11px] hairline-b border-[#F0EAE0]">{r.channel}</td>
                  <td className="py-2 px-2 hairline-b border-[#F0EAE0]">
                    <Pill className={statusClass(r.status)}>{r.status}</Pill>
                  </td>
                  <td className="py-2 px-2 text-faint text-[11px] hairline-b border-[#F0EAE0]">{fmtDateShort(r.sent)}</td>
                </tr>
              ))}
              {(!recent || recent.length === 0) && (
                <tr><td colSpan={8} className="py-6 text-center text-faint">no activity yet — run <code className="font-mono text-[11px] bg-soft px-1 rounded">uv run python -m src.service</code></td></tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>

      {/* ── Follow-up queue ─────────────────────────────────────── */}
      <Card>
        <CardTitle title="Follow-up queue" sub="≥ 3 days since send · no reply" />
        <div className="flex flex-col gap-2">
          {(queue ?? []).map((q) => (
            <div key={q.id} className="flex items-center justify-between bg-canvas rounded-lg border-border hairline px-3 py-2.5">
              <div>
                <div className="text-[13px] font-medium text-ink">{q.company}</div>
                <div className="text-[11px] text-faint mt-0.5">{q.contact} · sent {fmtDateShort(q.sent_at)}</div>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-[11px] text-bad-ink">{q.days_since}d ago</span>
                <Link href="/outreach" className="bg-chip text-sand-800 hover:bg-sand-300/70 text-[11px] px-3 py-1 rounded-md inline-flex items-center gap-1">
                  Follow up <IconArrowUpRight size={11} />
                </Link>
              </div>
            </div>
          ))}
          {(!queue || queue.length === 0) && <Empty>Inbox-zero. Nothing needs a nudge right now.</Empty>}
        </div>
      </Card>
    </div>
  );
}

// ── tiny helpers ────────────────────────────────────────────────────

function Legend({ dot, label }: { dot: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
      <span className="w-2 h-2 rounded-sm" style={{ background: dot }} />
      {label}
    </span>
  );
}

function ChannelBar({ label, pct, color }: { label: string; pct: number; color: string }) {
  return (
    <div>
      <div className="flex justify-between text-[12px] mb-1">
        <span className="text-muted">{label}</span>
        <span className="text-ink font-medium">{pct}%</span>
      </div>
      <div className="bg-soft rounded h-2">
        <div className="h-full rounded transition-[width] duration-700" style={{ width: `${pct}%`, background: color }} />
      </div>
    </div>
  );
}

function Mini({ value, label }: { value: React.ReactNode; label: string }) {
  return (
    <div className="flex-1 text-center py-2 px-1">
      <div className="text-[18px] font-medium text-ink leading-none">{value}</div>
      <div className="text-[10px] text-faint mt-1">{label}</div>
    </div>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <div className="text-[12px] text-faint py-6 text-center">{children}</div>;
}

function channelPct(a?: number | null, b?: number | null) {
  const total = Number(a ?? 0) + Number(b ?? 0);
  if (total === 0) return 0;
  return Math.round((Number(a ?? 0) / total) * 100);
}
