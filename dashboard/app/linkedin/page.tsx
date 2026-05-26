"use client";

import { useState } from "react";
import useSWR from "swr";
import {
  IconSearch, IconClipboard, IconBrandLinkedin, IconX,
} from "@tabler/icons-react";

import { TopBar } from "@/components/TopBar";
import { TabRow, DASHBOARD_TABS } from "@/components/TabRow";
import { Card } from "@/components/Card";
import { Pill, StatusPill } from "@/components/Pill";
import { listLinkedInNotes, updateLinkedInStatus } from "@/lib/queries";
import type { LinkedInNote } from "@/lib/types";

export default function LinkedInPage() {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [selected, setSelected] = useState<LinkedInNote | null>(null);

  const { data, isLoading, mutate } = useSWR(
    ["li", search, status],
    () => listLinkedInNotes({ search, status }),
    { refreshInterval: 30000 },
  );

  async function copyAndOpen(n: LinkedInNote) {
    try { await navigator.clipboard.writeText(n.note_body ?? ""); } catch {}
    if (n.recipient_linkedin_url) window.open(n.recipient_linkedin_url, "_blank");
    if ((n.note_status ?? "draft") === "draft") {
      await updateLinkedInStatus(n.id, "sent");
      mutate();
    }
  }

  return (
    <div className="text-ink">
      <TopBar title="LinkedIn Notes" subtitle={`${data?.length ?? 0} drafts`} onRefresh={() => mutate()} />
      <TabRow tabs={DASHBOARD_TABS} />

      <Card className="!p-3 mb-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[260px] max-w-md">
            <IconSearch size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-faint" />
            <input value={search} onChange={(e) => setSearch(e.target.value)}
                   placeholder="Search company, person, project…"
                   className="w-full pl-9 pr-3 py-2 bg-canvas border-border hairline rounded-md text-[13px] placeholder:text-faint focus:outline-none focus:ring-2 focus:ring-sand-500/30" />
          </div>
          <select value={status} onChange={(e) => setStatus(e.target.value)}
                  className="bg-canvas border-border hairline rounded-md px-3 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-sand-500/30">
            <option value="">Any status</option>
            <option value="draft">Draft</option>
            <option value="sent">Sent</option>
            <option value="replied">Replied</option>
            <option value="ghosted">Ghosted</option>
          </select>
        </div>
      </Card>

      <div className="grid gap-3 grid-cols-1 lg:grid-cols-2">
        {(data ?? []).map((n) => (
          <article key={n.id}
                   onClick={() => setSelected(n)}
                   className="bg-paper rounded-lg border-border hairline p-5 hover:border-sand-500/40 hover:shadow-card transition-all cursor-pointer">
            <header className="flex items-start justify-between gap-3 mb-3">
              <div className="min-w-0">
                <div className="font-medium truncate">{n.recipient_name ?? "—"}</div>
                <div className="text-faint text-[11px] truncate mt-0.5">
                  {(n.recipient_role ?? "")}{n.recipient_role && n.company_name ? " · " : ""}{n.company_name ?? ""}
                </div>
              </div>
              <StatusPill status={n.note_status ?? "draft"} />
            </header>
            <p className="text-[13px] leading-relaxed text-ink line-clamp-3">{n.note_body}</p>
            <footer className="mt-4 flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
              <button onClick={() => copyAndOpen(n)}
                      className="flex-1 bg-sand-500 hover:bg-sand-600 text-canvas text-[12px] font-medium px-3 py-1.5 rounded-md inline-flex items-center justify-center gap-1.5">
                <IconClipboard size={12} /> Copy &amp; open profile
              </button>
              <button onClick={() => navigator.clipboard.writeText(n.note_body ?? "").catch(() => {})}
                      className="bg-chip text-sand-800 hover:bg-sand-300/70 px-2.5 py-1.5 rounded-md">
                <IconClipboard size={12} />
              </button>
              {n.recipient_linkedin_url && (
                <a href={n.recipient_linkedin_url} target="_blank" rel="noreferrer"
                   className="bg-cool-bg text-cool-ink hover:bg-cool-bg/70 px-2.5 py-1.5 rounded-md">
                  <IconBrandLinkedin size={12} />
                </a>
              )}
              <select value={n.note_status ?? "draft"}
                      onChange={async (e) => { await updateLinkedInStatus(n.id, e.target.value); mutate(); }}
                      className="bg-canvas border-border hairline rounded-md px-2 py-1.5 text-[11px] focus:outline-none focus:ring-2 focus:ring-sand-500/30">
                {["draft","sent","replied","ghosted"].map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </footer>
          </article>
        ))}
      </div>

      {!isLoading && (data?.length ?? 0) === 0 && (
        <div className="py-16 text-center text-faint">No LinkedIn notes drafted yet.</div>
      )}
      {isLoading && <div className="py-16 text-center text-faint">loading…</div>}

      {selected && (
        <div className="fixed inset-0 z-40 flex items-center justify-center p-4">
          <div className="absolute inset-0 bg-ink/40 backdrop-blur-sm" onClick={() => setSelected(null)} />
          <div className="relative w-full max-w-2xl max-h-[88vh] bg-paper rounded-lg border-border hairline shadow-xl flex flex-col">
            <header className="px-7 py-5 hairline-b border-border flex items-start justify-between gap-4">
              <div className="min-w-0">
                <h2 className="text-[18px] font-medium leading-tight truncate">{selected.recipient_name ?? "—"}</h2>
                <div className="text-[12px] text-muted mt-1 truncate">
                  {(selected.recipient_role ?? "")}
                  {selected.recipient_role && selected.company_name && <span className="mx-1.5 text-border">·</span>}
                  {selected.company_name ?? ""}
                </div>
              </div>
              <button onClick={() => setSelected(null)} className="text-faint hover:text-ink"><IconX size={20} /></button>
            </header>
            <div className="flex-1 overflow-y-auto px-7 py-5 space-y-4">
              <div className="flex gap-2">
                <button onClick={() => copyAndOpen(selected)}
                        className="flex-1 bg-sand-500 hover:bg-sand-600 text-canvas font-medium text-[13px] px-4 py-2.5 rounded-md inline-flex items-center justify-center gap-2">
                  <IconClipboard size={14} /> Copy note &amp; open profile
                </button>
                {selected.recipient_linkedin_url && (
                  <a href={selected.recipient_linkedin_url} target="_blank" rel="noreferrer"
                     className="bg-cool-bg text-cool-ink hover:bg-cool-bg/70 px-4 py-2.5 rounded-md text-[13px] inline-flex items-center gap-2">
                    <IconBrandLinkedin size={14} /> Profile
                  </a>
                )}
              </div>
              {(selected.matched_project || selected.about_company) && (
                <div className="bg-warn-bg/40 border border-warn-bg rounded-lg p-3.5 space-y-2">
                  {selected.about_company && (
                    <div>
                      <div className="text-[10px] text-warn-ink tracking-wider uppercase mb-1">About the company</div>
                      <div className="text-[13px]">{selected.about_company}</div>
                    </div>
                  )}
                  {selected.matched_project && (
                    <div>
                      <div className="text-[10px] text-warn-ink tracking-wider uppercase mb-1">Why this match</div>
                      <div className="text-[13px]">{selected.matched_project}</div>
                    </div>
                  )}
                </div>
              )}
              <div>
                <div className="text-[11px] text-faint tracking-wider uppercase mb-2">
                  Note body <span className="normal-case text-faint">({(selected.note_body ?? "").length}/300)</span>
                </div>
                <pre className="bg-canvas border-border hairline rounded-md p-4 text-[13px] leading-relaxed whitespace-pre-wrap font-sans">
{selected.note_body}
                </pre>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
