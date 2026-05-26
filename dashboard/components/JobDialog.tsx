"use client";

import { useEffect, useState } from "react";
import {
  IconX, IconExternalLink, IconDownload, IconClipboard, IconStar, IconStarFilled,
} from "@tabler/icons-react";

import { Pill, StatusPill, TierPill } from "@/components/Pill";
import { fmtRel, statusClass, tierClass } from "@/lib/format";
import { updateJobApplyStatus, updateJobNotes, toggleJobPin } from "@/lib/queries";
import type { Job, ApplyStatus } from "@/lib/types";

const STATUS_OPTIONS: ApplyStatus[] = [
  "pending", "applied", "rejected", "interview", "offer", "ghosted", "withdrawn",
];

export function JobDialog({
  job, onClose, onChange,
}: {
  job: Job;
  onClose: () => void;
  onChange: (j: Job) => void;
}) {
  const [draft, setDraft] = useState<Job>(job);
  const [showPdf, setShowPdf] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => { setDraft(job); setShowPdf(false); }, [job.id]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function changeStatus(s: ApplyStatus) {
    setBusy(true);
    try {
      await updateJobApplyStatus(draft.id, s);
      const patch: Partial<Job> = { apply_status: s };
      if (s === "applied") patch.applied_at_manual = new Date().toISOString();
      const next = { ...draft, ...patch };
      setDraft(next);
      onChange(next);
    } finally { setBusy(false); }
  }

  async function saveNotes() {
    if (draft.user_notes === job.user_notes) return;
    await updateJobNotes(draft.id, draft.user_notes ?? "");
    onChange(draft);
  }

  async function togglePin() {
    const next = !draft.pinned;
    await toggleJobPin(draft.id, next);
    const updated = { ...draft, pinned: next };
    setDraft(updated);
    onChange(updated);
  }

  const applyUrl = draft.apply_url ?? draft.job_url ?? "";
  const pdfUrl   = draft.resume_id ? `/api/resumes/${draft.resume_id}` : null;

  return (
    <div className="fixed inset-0 z-40 flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-ink/40 backdrop-blur-sm animate-fade-in" onClick={onClose} />
      <div className="relative w-full max-w-4xl max-h-[90vh] bg-paper rounded-lg border-border hairline shadow-xl flex flex-col animate-fade-in">

        {/* Header */}
        <header className="px-7 py-5 hairline-b border-border flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2 mb-1.5">
              <TierPill tier={draft.priority_tier} />
              <Pill className={statusClass(draft.resume_status ?? "pending")}>
                resume: {draft.resume_status ?? "pending"}
              </Pill>
              {draft.apply_path === "outreach_only" && (
                <Pill className="bg-warn-bg text-warn-ink">outreach path</Pill>
              )}
              <button onClick={togglePin} className="text-faint hover:text-sand-500 transition-colors ml-1">
                {draft.pinned ? <IconStarFilled size={14} className="text-sand-500" /> : <IconStar size={14} />}
              </button>
            </div>
            <h2 className="text-[20px] font-medium text-ink leading-tight truncate">{draft.title}</h2>
            <div className="text-[13px] text-muted mt-0.5 truncate">
              {draft.company_name}
              {draft.location && <><span className="mx-1.5 text-border">·</span>{draft.location}</>}
            </div>
          </div>
          <button onClick={onClose} className="text-faint hover:text-ink p-1 -mr-1">
            <IconX size={20} />
          </button>
        </header>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-7 py-5">

          {/* Action row */}
          <div className="flex flex-wrap items-center gap-2 mb-6">
            {applyUrl && (
              <a href={applyUrl} target="_blank" rel="noreferrer"
                 className="bg-sand-500 hover:bg-sand-600 text-canvas text-[13px] px-4 py-2 rounded-md inline-flex items-center gap-1.5 transition-colors">
                <IconExternalLink size={14} /> Open apply URL
              </a>
            )}
            {pdfUrl && (
              <>
                <a href={pdfUrl} download className="bg-good-bg text-good-ink hover:bg-good-bg/70 text-[13px] px-4 py-2 rounded-md inline-flex items-center gap-1.5">
                  <IconDownload size={14} /> Resume
                </a>
                <button onClick={() => setShowPdf((v) => !v)} className="bg-chip text-sand-800 hover:bg-sand-300/70 text-[13px] px-4 py-2 rounded-md">
                  {showPdf ? "Hide preview" : "Preview"}
                </button>
              </>
            )}
            <button onClick={() => navigator.clipboard.writeText(applyUrl).catch(() => {})}
                    className="bg-chip text-sand-800 hover:bg-sand-300/70 text-[13px] px-4 py-2 rounded-md inline-flex items-center gap-1.5">
              <IconClipboard size={14} /> Copy URL
            </button>

            <div className="ml-auto flex items-center gap-2">
              <span className="text-[11px] text-faint">mark as</span>
              <select
                value={draft.apply_status ?? "pending"}
                disabled={busy}
                onChange={(e) => changeStatus(e.target.value as ApplyStatus)}
                className="bg-canvas border-border hairline rounded-md px-3 py-1.5 text-[13px] focus:outline-none focus:ring-2 focus:ring-sand-500/30"
              >
                {STATUS_OPTIONS.map((s) => <option key={s} value={s}>{cap(s)}</option>)}
              </select>
            </div>
          </div>

          {/* Resume preview */}
          {showPdf && pdfUrl && (
            <div className="mb-6 rounded-lg overflow-hidden border-border hairline">
              <iframe src={pdfUrl} className="w-full h-[600px] bg-white" />
            </div>
          )}

          {/* Grid: JD + sidebar */}
          <div className="grid grid-cols-3 gap-6">
            <div className="col-span-2">
              <div className="text-[11px] text-faint tracking-wider mb-2 uppercase">Job description</div>
              <div className="text-[13px] text-ink leading-relaxed whitespace-pre-wrap">
                {draft.description || <span className="text-faint">(no description)</span>}
              </div>
            </div>

            <aside className="col-span-1 space-y-3">
              <div className="card !p-4 space-y-3">
                <Stat label="Match score" value={`${draft.composite_score ?? 0} / 100`} big />
                <Stat label="Seniority"    value={draft.seniority_level ?? "—"} />
                <Stat label="Type"         value={draft.employment_type ?? "—"} />
                <Stat label="Applied"      value={fmtRel(draft.applied_at_manual)} />
              </div>

              <div className="card !p-4">
                <div className="text-[11px] text-faint tracking-wider mb-2 uppercase">Notes</div>
                <textarea
                  value={draft.user_notes ?? ""}
                  onChange={(e) => setDraft({ ...draft, user_notes: e.target.value })}
                  onBlur={saveNotes}
                  placeholder="Why interesting? Recruiter? Salary range?"
                  className="w-full h-28 bg-canvas border-border hairline rounded-md px-2.5 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-sand-500/30 resize-none"
                />
              </div>
            </aside>
          </div>
        </div>
      </div>
    </div>
  );
}

function Stat({ label, value, big = false }: { label: string; value: React.ReactNode; big?: boolean }) {
  return (
    <div>
      <div className="text-[10px] text-faint tracking-wider uppercase">{label}</div>
      <div className={big ? "text-[22px] font-medium text-ink leading-none mt-1" : "text-[13px] text-ink mt-0.5"}>{value}</div>
    </div>
  );
}

function cap(s: string) { return s.charAt(0).toUpperCase() + s.slice(1); }
