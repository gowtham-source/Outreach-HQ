"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";
import Link from "next/link";
import {
  IconStar, IconStarFilled, IconExternalLink, IconDownload, IconSearch, IconEye, IconX,
} from "@tabler/icons-react";

import { TopBar } from "@/components/TopBar";
import { TabRow, DASHBOARD_TABS } from "@/components/TabRow";
import { Card } from "@/components/Card";
import { Pill, TierPill, StatusPill } from "@/components/Pill";
import { JobDialog } from "@/components/JobDialog";
import {
  listJobs, toggleJobPin, updateJobApplyStatus,
} from "@/lib/queries";
import { fmtRel, statusClass, tierClass, truncate } from "@/lib/format";
import { supabase } from "@/lib/supabase";
import type { Job, ApplyStatus } from "@/lib/types";

const PAGE_SIZE = 50;
const STATUS_OPTIONS: ApplyStatus[] = [
  "pending", "applied", "rejected", "interview", "offer", "ghosted", "withdrawn",
];

export default function Applications() {
  const [search, setSearch] = useState("");
  const [tier, setTier] = useState("");
  const [applyStatus, setApplyStatus] = useState("");
  const [resumeStatus, setResumeStatus] = useState("");
  const [pinnedOnly, setPinnedOnly] = useState(false);
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<Job | null>(null);

  const key = [
    "jobs", search, tier, applyStatus, resumeStatus, pinnedOnly, page,
  ];
  const { data, isLoading, mutate } = useSWR(
    key,
    () => listJobs({ search, tier, apply_status: applyStatus, resume_status: resumeStatus, pinnedOnly, page, pageSize: PAGE_SIZE }),
    { refreshInterval: 30000, keepPreviousData: true },
  );

  // ?id= deep link → open dialog
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const id = params.get("id");
    if (id) {
      supabase().from("jb_scraped_jobs").select("*").eq("id", id).single()
        .then(({ data }) => { if (data) setSelected(data as Job); });
    }
  }, []);

  // sync the open job's id into URL
  useEffect(() => {
    const u = new URL(window.location.href);
    if (selected) u.searchParams.set("id", String(selected.id));
    else u.searchParams.delete("id");
    history.replaceState(null, "", u.toString());
  }, [selected]);

  return (
    <div className="text-ink">
      <TopBar
        title="Applications"
        subtitle={`${data?.total ?? 0} jobs · ${data?.rows.length ?? 0} shown`}
        onRefresh={() => mutate()}
      />
      <TabRow tabs={DASHBOARD_TABS} />

      {/* Filters */}
      <Card className="mb-3 !p-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[260px] max-w-md">
            <IconSearch size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-faint" />
            <input
              value={search}
              onChange={(e) => { setSearch(e.target.value); setPage(0); }}
              placeholder="Search title, company, location…"
              className="w-full pl-9 pr-3 py-2 bg-canvas border-border hairline rounded-md text-[13px] placeholder:text-faint focus:outline-none focus:ring-2 focus:ring-sand-500/30"
            />
          </div>

          <FilterSelect value={tier}         onChange={(v) => { setTier(v); setPage(0); }}
                        placeholder="All tiers" options={["S","A","B","C"]} />
          <FilterSelect value={applyStatus}  onChange={(v) => { setApplyStatus(v); setPage(0); }}
                        placeholder="Any status" options={STATUS_OPTIONS} />
          <FilterSelect value={resumeStatus} onChange={(v) => { setResumeStatus(v); setPage(0); }}
                        placeholder="Any resume" options={["ready","pending","generating","failed"]} />

          <label className="inline-flex items-center gap-2 bg-canvas border-border hairline rounded-md px-3 py-2 text-[13px] cursor-pointer">
            <input type="checkbox" checked={pinnedOnly}
                   onChange={(e) => { setPinnedOnly(e.target.checked); setPage(0); }}
                   className="accent-sand-500 w-3.5 h-3.5" />
            Pinned
          </label>
        </div>
      </Card>

      {/* Table */}
      <Card className="!p-0 overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-[13px]">
            <thead>
              <tr className="text-left text-faint text-[11px] bg-canvas hairline-b border-border">
                <th className="py-3 px-3 font-medium w-8"></th>
                <th className="py-3 px-3 font-medium">Title</th>
                <th className="py-3 px-3 font-medium">Company</th>
                <th className="py-3 px-3 font-medium">Location</th>
                <th className="py-3 px-3 font-medium">Tier</th>
                <th className="py-3 px-3 font-medium">Resume</th>
                <th className="py-3 px-3 font-medium">Status</th>
                <th className="py-3 px-3 font-medium">Touched</th>
                <th className="py-3 px-3 font-medium text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {(data?.rows ?? []).map((j) => (
                <Row key={j.id} job={j}
                     onOpen={() => setSelected(j)}
                     onPin={async () => {
                       await toggleJobPin(j.id, !j.pinned);
                       mutate();
                     }}
                     onStatus={async (s) => {
                       await updateJobApplyStatus(j.id, s);
                       mutate();
                     }} />
              ))}
            </tbody>
          </table>

          {!isLoading && (data?.rows.length ?? 0) === 0 && (
            <div className="py-16 text-center text-faint">No jobs match these filters.</div>
          )}
          {isLoading && (
            <div className="py-16 text-center text-faint">loading…</div>
          )}
        </div>

        {/* Pagination */}
        <footer className="flex items-center justify-between px-4 py-3 hairline-t border-border text-[12px] text-muted">
          <div>
            Page <strong className="text-ink">{page + 1}</strong> of{" "}
            <strong className="text-ink">{Math.max(1, Math.ceil((data?.total ?? 0) / PAGE_SIZE))}</strong>
          </div>
          <div className="flex gap-2">
            <button
              disabled={page === 0}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              className="px-3 py-1 rounded-md bg-canvas border-border hairline hover:bg-soft disabled:opacity-30"
            >← Prev</button>
            <button
              disabled={(page + 1) * PAGE_SIZE >= (data?.total ?? 0)}
              onClick={() => setPage((p) => p + 1)}
              className="px-3 py-1 rounded-md bg-canvas border-border hairline hover:bg-soft disabled:opacity-30"
            >Next →</button>
          </div>
        </footer>
      </Card>

      {selected && (
        <JobDialog
          job={selected}
          onClose={() => setSelected(null)}
          onChange={(j) => { setSelected(j); mutate(); }}
        />
      )}
    </div>
  );
}

// ── helpers ────────────────────────────────────────────────────────

function FilterSelect({
  value, onChange, placeholder, options,
}: {
  value: string;
  onChange: (v: string) => void;
  placeholder: string;
  options: string[];
}) {
  return (
    <select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="bg-canvas border-border hairline rounded-md px-3 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-sand-500/30"
    >
      <option value="">{placeholder}</option>
      {options.map((o) => <option key={o} value={o}>{cap(o)}</option>)}
    </select>
  );
}

function PdfModal({ url, onClose }: { url: string; onClose: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-ink/50 backdrop-blur-sm" onClick={onClose} />
      <div className="relative w-full max-w-4xl h-[90vh] bg-paper rounded-lg border-border hairline shadow-2xl flex flex-col">
        <div className="flex items-center justify-between px-4 py-2.5 hairline-b border-border">
          <span className="text-[13px] font-medium text-ink">Resume Preview</span>
          <div className="flex items-center gap-2">
            <a href={url} download
               className="bg-good-bg text-good-ink hover:bg-good-bg/70 text-[11px] px-2.5 py-1 rounded inline-flex items-center gap-1">
              <IconDownload size={11} /> Download
            </a>
            <button onClick={onClose} className="text-faint hover:text-ink p-1">
              <IconX size={16} />
            </button>
          </div>
        </div>
        <iframe src={url} className="flex-1 w-full rounded-b-lg" />
      </div>
    </div>
  );
}

function Row({
  job, onOpen, onPin, onStatus,
}: {
  job: Job;
  onOpen: () => void;
  onPin: () => void;
  onStatus: (s: ApplyStatus) => void;
}) {
  const [pdfOpen, setPdfOpen] = useState(false);
  const pdfUrl = job.resume_id ? `/api/resumes/${job.resume_id}` : null;
  return (<>
    {pdfOpen && pdfUrl && <PdfModal url={pdfUrl} onClose={() => setPdfOpen(false)} />}
    <tr className="hover:bg-soft/40 transition-colors cursor-pointer hairline-b border-[#F0EAE0]"
        onClick={onOpen}>
      <td className="py-2 px-3" onClick={(e) => { e.stopPropagation(); onPin(); }}>
        {job.pinned
          ? <IconStarFilled size={14} className="text-sand-500" />
          : <IconStar size={14} className="text-faint hover:text-sand-500" />}
      </td>
      <td className="py-2.5 px-3 max-w-xs">
        <div className="font-medium text-ink truncate">{job.title}</div>
        <div className="text-faint text-[11px] truncate mt-0.5">{truncate(job.description ?? "", 90)}</div>
      </td>
      <td className="py-2.5 px-3 text-ink">{job.company_name}</td>
      <td className="py-2.5 px-3 text-muted text-[11px]">{job.location}</td>
      <td className="py-2.5 px-3">
        <Pill className={tierClass(job.priority_tier)}>
          {job.priority_tier ?? "?"} · {job.composite_score ?? 0}
        </Pill>
      </td>
      <td className="py-2.5 px-3">
        <StatusPill status={job.resume_status ?? "pending"} />
      </td>
      <td className="py-2.5 px-3" onClick={(e) => e.stopPropagation()}>
        <select
          value={job.apply_status ?? "pending"}
          onChange={(e) => onStatus(e.target.value as ApplyStatus)}
          className="bg-canvas border-border hairline rounded-md px-2 py-1 text-[11px] focus:outline-none focus:ring-2 focus:ring-sand-500/30"
        >
          {["pending","applied","rejected","interview","offer","ghosted","withdrawn"].map((s) =>
            <option key={s} value={s}>{cap(s)}</option>)}
        </select>
      </td>
      <td className="py-2.5 px-3 text-faint text-[11px]">
        {fmtRel(job.service_processed_at ?? job.applied_at_manual ?? job.created_at)}
      </td>
      <td className="py-2.5 px-3 text-right" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-end gap-1.5">
          {pdfUrl && job.resume_status === "ready" && (
            <>
              <button onClick={() => setPdfOpen(true)}
                 className="bg-chip text-sand-800 hover:bg-sand-300/70 text-[11px] px-2 py-1 rounded inline-flex items-center gap-1"
                 title="Preview resume PDF">
                <IconEye size={11} /> View
              </button>
              <a href={pdfUrl} download
                 className="bg-good-bg text-good-ink hover:bg-good-bg/70 text-[11px] px-2 py-1 rounded inline-flex items-center gap-1"
                 title="Download resume PDF">
                <IconDownload size={11} /> PDF
              </a>
            </>
          )}
          {(job.apply_url || job.job_url) && (
            <a href={job.apply_url ?? job.job_url ?? ""} target="_blank" rel="noreferrer"
               className="bg-chip text-sand-800 hover:bg-sand-300/70 text-[11px] px-2 py-1 rounded inline-flex items-center gap-1"
               title="Open apply URL">
              <IconExternalLink size={11} /> Apply
            </a>
          )}
        </div>
      </td>
    </tr>
  </> );
}

function cap(s: string) { return s.charAt(0).toUpperCase() + s.slice(1); }
