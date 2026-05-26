"use client";

// Centralized Supabase queries. Used with SWR for live-ish data + cache.

import { supabase } from "./supabase";
import type {
  DashboardStats, Job, OutreachEmail, LinkedInNote, TokenUsage,
} from "./types";

// ─── Dashboard stats (single-row view) ─────────────────────────────
export async function getDashboardStats(): Promise<DashboardStats> {
  const { data, error } = await supabase()
    .from("v_jb_dashboard_stats")
    .select("*")
    .single();
  if (error) throw error;
  return data as DashboardStats;
}

// ─── Tier distribution ─────────────────────────────────────────────
export async function getTierMix(): Promise<Record<string, number>> {
  const { data, error } = await supabase()
    .from("jb_scraped_jobs")
    .select("priority_tier")
    .neq("hidden", true);
  if (error) throw error;
  const counts: Record<string, number> = { S: 0, A: 0, B: 0, C: 0, Skip: 0 };
  (data ?? []).forEach((r: any) => {
    const t = (r.priority_tier ?? "C") as string;
    counts[t] = (counts[t] ?? 0) + 1;
  });
  return counts;
}

// ─── 14-day activity series ────────────────────────────────────────
export interface DailyActivity {
  day: string;          // "May 13"
  sent: number;
  replies: number;
  applications: number;
}

export async function getDailyActivity(days = 14): Promise<DailyActivity[]> {
  const cutoff = new Date(Date.now() - days * 86400000).toISOString();
  const [emails, applies] = await Promise.all([
    supabase().from("jb_outreach_emails")
      .select("sent_at, reply_received, reply_received_at")
      .gte("sent_at", cutoff),
    supabase().from("jb_scraped_jobs")
      .select("applied_at, applied_at_manual")
      .or(`applied_at.gte.${cutoff},applied_at_manual.gte.${cutoff}`),
  ]);

  const buckets: Record<string, DailyActivity> = {};
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(Date.now() - i * 86400000);
    const key = d.toISOString().slice(0, 10);
    buckets[key] = {
      day: d.toLocaleDateString("en-US", { month: "short", day: "numeric" }),
      sent: 0, replies: 0, applications: 0,
    };
  }
  const bump = (ts: string | null, key: keyof DailyActivity) => {
    if (!ts) return;
    const d = ts.slice(0, 10);
    if (buckets[d]) (buckets[d] as any)[key]++;
  };
  (emails.data ?? []).forEach((r: any) => {
    bump(r.sent_at, "sent");
    if (r.reply_received) bump(r.reply_received_at, "replies");
  });
  (applies.data ?? []).forEach((r: any) => bump(r.applied_at ?? r.applied_at_manual, "applications"));
  return Object.values(buckets);
}

// ─── Reply rate by country (parsed from location string) ───────────
export async function getReplyRateByCountry(): Promise<Array<{ country: string; sent: number; replies: number; rate: number }>> {
  const { data: emails } = await supabase()
    .from("jb_outreach_emails")
    .select("company_name, reply_received");
  // Join to jobs by company to get a country guess
  const { data: jobs } = await supabase()
    .from("jb_scraped_jobs")
    .select("company_name, location");

  const companyToCountry = new Map<string, string>();
  (jobs ?? []).forEach((j: any) => {
    if (!j.company_name || !j.location) return;
    const c = guessCountry(j.location);
    if (c) companyToCountry.set(j.company_name, c);
  });

  const buckets: Record<string, { sent: number; replies: number }> = {};
  (emails ?? []).forEach((e: any) => {
    const country = companyToCountry.get(e.company_name) ?? "Other";
    buckets[country] = buckets[country] ?? { sent: 0, replies: 0 };
    buckets[country].sent++;
    if (e.reply_received) buckets[country].replies++;
  });

  return Object.entries(buckets)
    .map(([country, v]) => ({ country, sent: v.sent, replies: v.replies, rate: v.sent ? Math.round((v.replies / v.sent) * 100) : 0 }))
    .sort((a, b) => b.sent - a.sent)
    .slice(0, 6);
}

function guessCountry(loc: string): string | null {
  const l = loc.toLowerCase();
  if (/uae|dubai|abu dhabi|emirat/.test(l))                   return "UAE";
  if (/german|berlin|munich|hamburg/.test(l))                 return "Germany";
  if (/united kingdom|\buk\b|london|manchester|edinburgh/.test(l)) return "UK";
  if (/singapore/.test(l))                                    return "Singapore";
  if (/austria|vienna/.test(l))                               return "Austria";
  if (/japan|tokyo|osaka|yokohama/.test(l))                   return "Japan";
  if (/france|paris/.test(l))                                 return "France";
  if (/netherlands|amsterdam/.test(l))                        return "NL";
  if (/sweden|stockholm/.test(l))                             return "Sweden";
  if (/india|chennai|bangalore|bengaluru|mumbai|delhi/.test(l)) return "India";
  if (/usa|united states|new york|san francisco|seattle/.test(l)) return "USA";
  return null;
}

// ─── Recent applications (for the table) ───────────────────────────
export interface RecentRow {
  id: number;
  company: string;
  role: string;
  country: string;
  countryFlag: string;
  contact: string;
  tier: string | null;
  channel: string;
  status: string;
  sent: string;
}

export async function getRecentApplications(n = 12): Promise<RecentRow[]> {
  // Pull most-recently-touched jobs + their latest outreach (if any)
  const { data: jobs } = await supabase()
    .from("jb_scraped_jobs")
    .select("id,title,company_name,location,priority_tier,apply_status,resume_status,applied_at_manual,applied_at,service_processed_at,created_at")
    .neq("hidden", true)
    .order("service_processed_at", { ascending: false, nullsFirst: false })
    .limit(n);

  if (!jobs) return [];

  // Match outreach by company for the "contact" column
  const companies = jobs.map((j: any) => j.company_name).filter(Boolean);
  const { data: emails } = companies.length
    ? await supabase()
        .from("jb_outreach_emails")
        .select("company_name, recipient_name, sent_at, outreach_status, reply_received")
        .in("company_name", companies)
        .order("sent_at", { ascending: false })
    : { data: [] };

  const latestByCo = new Map<string, any>();
  (emails ?? []).forEach((e: any) => {
    if (!latestByCo.has(e.company_name)) latestByCo.set(e.company_name, e);
  });

  return jobs.map((j: any) => {
    const e = latestByCo.get(j.company_name);
    const country = guessCountry(j.location ?? "") ?? "—";
    return {
      id:          j.id,
      company:     j.company_name ?? "—",
      role:        j.title ?? "—",
      country,
      countryFlag: countryFlag(country),
      contact:     e?.recipient_name ?? (e ? "—" : "(no contact yet)"),
      tier:        j.priority_tier,
      channel:     e ? "Email" : (j.apply_path ?? "Manual"),
      status:      e?.reply_received ? "replied"
                    : j.apply_status === "interview" ? "interview"
                    : j.apply_status === "rejected" ? "rejected"
                    : j.apply_status === "applied" ? "applied"
                    : e ? "sent"
                    : (j.resume_status ?? "pending"),
      sent: j.applied_at_manual ?? e?.sent_at ?? j.service_processed_at ?? j.created_at,
    };
  });
}

function countryFlag(c: string): string {
  return ({
    UAE: "🇦🇪", Germany: "🇩🇪", UK: "🇬🇧", Singapore: "🇸🇬", Austria: "🇦🇹",
    Japan: "🇯🇵", France: "🇫🇷", NL: "🇳🇱", Sweden: "🇸🇪", India: "🇮🇳", USA: "🇺🇸",
  } as Record<string, string>)[c] ?? "🌐";
}

// ─── Funnel ────────────────────────────────────────────────────────
export async function getFunnel(): Promise<Array<{ label: string; count: number; pct: number; color: string }>> {
  const s = await getDashboardStats();
  const total = Number(s.jobs_total ?? 0) || 1;
  const sand = ["#E8DCC8", "#D4C4A8", "#A87850", "#C4956A", "#6B8F5E", "#5B8FA8"];
  const scraped     = Number(s.jobs_total);
  const scored      = Math.max(0, Number(s.jobs_high_priority) + Math.max(0, Number(s.resumes_ready) - Number(s.jobs_high_priority)));
  const resumeReady = Number(s.resumes_ready);
  const sent        = Number(s.outreach_emails_total) + Number(s.linkedin_notes_total) + Number(s.applications_sent);
  const replied     = Number(s.outreach_replies);
  const interview   = 0;
  const steps = [
    { label: "Scraped",  count: scraped,     color: sand[0] },
    { label: "Scored",   count: scored,      color: sand[1] },
    { label: "Resume",   count: resumeReady, color: sand[2] },
    { label: "Sent",     count: sent,        color: sand[3] },
    { label: "Replied",  count: replied,     color: sand[4] },
    { label: "Interview",count: interview,   color: sand[5] },
  ];
  return steps.map((s) => ({ ...s, pct: Math.round((s.count / total) * 100) }));
}

// ─── Follow-up queue (>=3 days since send + no reply) ──────────────
export interface FollowupRow {
  id: number;
  company: string;
  contact: string;
  sent_at: string;
  days_since: number;
}

export async function getFollowupQueue(): Promise<FollowupRow[]> {
  const cutoff = new Date(Date.now() - 3 * 86400000).toISOString();
  const { data } = await supabase()
    .from("jb_outreach_emails")
    .select("id, company_name, recipient_name, sent_at, reply_received")
    .lte("sent_at", cutoff)
    .eq("reply_received", false)
    .order("sent_at", { ascending: true })
    .limit(6);
  return (data ?? []).map((e: any) => ({
    id: e.id,
    company: e.company_name ?? "—",
    contact: e.recipient_name ?? "—",
    sent_at: e.sent_at,
    days_since: Math.floor((Date.now() - new Date(e.sent_at).getTime()) / 86400000),
  }));
}

// ─── Filtered jobs (for /applications) ─────────────────────────────
export interface JobsQueryParams {
  search?: string;
  tier?: string;
  apply_status?: string;
  resume_status?: string;
  pinnedOnly?: boolean;
  page: number;
  pageSize: number;
}
export async function listJobs(p: JobsQueryParams): Promise<{ rows: Job[]; total: number }> {
  let q = supabase().from("jb_scraped_jobs")
    .select("*", { count: "exact" })
    .neq("hidden", true)
    .order("pinned",          { ascending: false })
    .order("composite_score", { ascending: false, nullsFirst: false })
    .range(p.page * p.pageSize, (p.page + 1) * p.pageSize - 1);
  if (p.search) {
    const s = `%${p.search}%`;
    q = q.or(`title.ilike.${s},company_name.ilike.${s},location.ilike.${s}`);
  }
  if (p.tier)          q = q.eq("priority_tier",  p.tier);
  if (p.apply_status)  q = q.eq("apply_status",   p.apply_status);
  if (p.resume_status) q = q.eq("resume_status",  p.resume_status);
  if (p.pinnedOnly)    q = q.eq("pinned", true);
  const { data, count, error } = await q;
  if (error) throw error;
  return { rows: (data ?? []) as Job[], total: count ?? 0 };
}

// ─── Mutations from the UI ─────────────────────────────────────────
export async function updateJobApplyStatus(id: number, status: string) {
  const patch: any = { apply_status: status };
  if (status === "applied") patch.applied_at_manual = new Date().toISOString();
  const { error } = await supabase().from("jb_scraped_jobs").update(patch).eq("id", id);
  if (error) throw error;
}
export async function updateJobNotes(id: number, notes: string) {
  const { error } = await supabase().from("jb_scraped_jobs").update({ user_notes: notes }).eq("id", id);
  if (error) throw error;
}
export async function toggleJobPin(id: number, pinned: boolean) {
  const { error } = await supabase().from("jb_scraped_jobs").update({ pinned }).eq("id", id);
  if (error) throw error;
}
export async function updateLinkedInStatus(id: number, status: string) {
  const { error } = await supabase().from("jb_linkedin_notes").update({ note_status: status }).eq("id", id);
  if (error) throw error;
}

// ─── Outreach + LinkedIn lists ─────────────────────────────────────
export async function listOutreach(opts: { search?: string; status?: string; repliesOnly?: boolean }): Promise<OutreachEmail[]> {
  let q = supabase().from("jb_outreach_emails")
    .select("*")
    .order("sent_at", { ascending: false, nullsFirst: false })
    .limit(200);
  if (opts.search) {
    const s = `%${opts.search}%`;
    q = q.or(`subject.ilike.${s},company_name.ilike.${s},recipient_email.ilike.${s},recipient_name.ilike.${s}`);
  }
  if (opts.status)      q = q.eq("outreach_status", opts.status);
  if (opts.repliesOnly) q = q.eq("reply_received", true);
  const { data, error } = await q;
  if (error) throw error;
  return (data ?? []) as OutreachEmail[];
}

export async function listLinkedInNotes(opts: { search?: string; status?: string }): Promise<LinkedInNote[]> {
  let q = supabase().from("jb_linkedin_notes")
    .select("*")
    .order("created_at", { ascending: false })
    .limit(200);
  if (opts.search) {
    const s = `%${opts.search}%`;
    q = q.or(`recipient_name.ilike.${s},company_name.ilike.${s},matched_project.ilike.${s}`);
  }
  if (opts.status) q = q.eq("note_status", opts.status);
  const { data, error } = await q;
  if (error) throw error;
  return (data ?? []) as LinkedInNote[];
}

// ─── Token costs ───────────────────────────────────────────────────
export async function listRecentTokenCalls(n = 80): Promise<TokenUsage[]> {
  const { data, error } = await supabase()
    .from("jb_token_usage")
    .select("*")
    .order("occurred_at", { ascending: false })
    .limit(n);
  if (error) throw error;
  return (data ?? []) as TokenUsage[];
}

export async function getCostsByDimension(dim: "task" | "model", days = 30): Promise<Array<{ key: string; cost: number }>> {
  const cutoff = new Date(Date.now() - days * 86400000).toISOString();
  const { data, error } = await supabase()
    .from("jb_token_usage").select(`${dim}, cost_usd`).gte("occurred_at", cutoff);
  if (error) throw error;
  const agg: Record<string, number> = {};
  (data ?? []).forEach((r: any) => {
    const k = r[dim] ?? "?";
    agg[k] = (agg[k] ?? 0) + Number(r.cost_usd ?? 0);
  });
  return Object.entries(agg).map(([key, cost]) => ({ key, cost })).sort((a, b) => b.cost - a.cost);
}
