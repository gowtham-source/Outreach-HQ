"use client";

import { useState } from "react";
import useSWR from "swr";
import {
  IconSearch, IconClipboard, IconMail, IconX,
} from "@tabler/icons-react";

import { TopBar } from "@/components/TopBar";
import { TabRow, DASHBOARD_TABS } from "@/components/TabRow";
import { Card } from "@/components/Card";
import { Pill, StatusPill } from "@/components/Pill";
import { listOutreach } from "@/lib/queries";
import { fmtRel, fmtDateShort, statusClass } from "@/lib/format";
import type { OutreachEmail } from "@/lib/types";

export default function OutreachPage() {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [repliesOnly, setRepliesOnly] = useState(false);
  const [selected, setSelected] = useState<OutreachEmail | null>(null);

  const { data, isLoading, mutate } = useSWR(
    ["outreach", search, status, repliesOnly],
    () => listOutreach({ search, status, repliesOnly }),
    { refreshInterval: 30000 },
  );

  return (
    <div className="text-ink">
      <TopBar title="Outreach" subtitle={`${data?.length ?? 0} emails`} onRefresh={() => mutate()} />
      <TabRow tabs={DASHBOARD_TABS} />

      <Card className="!p-3 mb-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[260px] max-w-md">
            <IconSearch size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-faint" />
            <input value={search} onChange={(e) => setSearch(e.target.value)}
                   placeholder="Search company, person, subject…"
                   className="w-full pl-9 pr-3 py-2 bg-canvas border-border hairline rounded-md text-[13px] placeholder:text-faint focus:outline-none focus:ring-2 focus:ring-sand-500/30" />
          </div>
          <select value={status} onChange={(e) => setStatus(e.target.value)}
                  className="bg-canvas border-border hairline rounded-md px-3 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-sand-500/30">
            <option value="">Any status</option>
            <option value="sent">Sent</option>
            <option value="replied">Replied</option>
            <option value="rejected">Rejected</option>
            <option value="interview">Interview</option>
            <option value="ghosted">Ghosted</option>
          </select>
          <label className="inline-flex items-center gap-2 bg-canvas border-border hairline rounded-md px-3 py-2 text-[13px] cursor-pointer">
            <input type="checkbox" checked={repliesOnly} onChange={(e) => setRepliesOnly(e.target.checked)}
                   className="accent-sand-500 w-3.5 h-3.5" />
            Replies only
          </label>
        </div>
      </Card>

      <Card className="!p-0 overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-[13px]">
            <thead>
              <tr className="text-left text-faint text-[11px] bg-canvas hairline-b border-border">
                <th className="py-3 px-3 font-medium">Sent</th>
                <th className="py-3 px-3 font-medium">Company / Recipient</th>
                <th className="py-3 px-3 font-medium">Persona</th>
                <th className="py-3 px-3 font-medium">Subject</th>
                <th className="py-3 px-3 font-medium">Status</th>
                <th className="py-3 px-3 font-medium">Reply</th>
                <th className="py-3 px-3 font-medium text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {(data ?? []).map((e) => (
                <tr key={e.id} className="hover:bg-soft/40 transition-colors cursor-pointer hairline-b border-[#F0EAE0]"
                    onClick={() => setSelected(e)}>
                  <td className="py-2.5 px-3 text-faint text-[11px] whitespace-nowrap">{fmtDateShort(e.sent_at ?? e.created_at)}</td>
                  <td className="py-2.5 px-3 max-w-xs">
                    <div className="font-medium truncate">{e.company_name ?? e.matched_project ?? "—"}</div>
                    <div className="text-faint text-[11px] truncate mt-0.5">{e.recipient_email ?? e.recipient_name ?? ""}</div>
                  </td>
                  <td className="py-2.5 px-3">
                    <Pill className="bg-chip text-sand-800">{e.persona ?? "other"}</Pill>
                  </td>
                  <td className="py-2.5 px-3 text-muted max-w-md truncate">{e.subject}</td>
                  <td className="py-2.5 px-3"><StatusPill status={e.outreach_status ?? (e.dry_run ? "dry_run" : "sent")} /></td>
                  <td className={`py-2.5 px-3 text-[11px] ${e.reply_received ? "text-good-ink" : "text-faint"}`}>
                    {e.reply_received ? `✓ ${fmtRel(e.reply_received_at)}` : "—"}
                  </td>
                  <td className="py-2.5 px-3 text-right" onClick={(ev) => ev.stopPropagation()}>
                    <div className="flex items-center justify-end gap-1.5">
                      <button onClick={() => navigator.clipboard.writeText(e.body ?? "").catch(() => {})}
                              className="bg-chip text-sand-800 hover:bg-sand-300/70 text-[11px] px-2 py-1 rounded inline-flex items-center gap-1">
                        <IconClipboard size={11} />
                      </button>
                      {e.recipient_email && (
                        <a href={`mailto:${e.recipient_email}?subject=${encodeURIComponent(e.subject ?? "")}&body=${encodeURIComponent(e.body ?? "")}`}
                           className="bg-good-bg text-good-ink hover:bg-good-bg/70 text-[11px] px-2 py-1 rounded inline-flex items-center gap-1">
                          <IconMail size={11} />
                        </a>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!isLoading && (data?.length ?? 0) === 0 && (
            <div className="py-16 text-center text-faint">No outreach emails yet.</div>
          )}
          {isLoading && <div className="py-16 text-center text-faint">loading…</div>}
        </div>
      </Card>

      {selected && <EmailDialog email={selected} onClose={() => setSelected(null)} />}
    </div>
  );
}

function EmailDialog({ email, onClose }: { email: OutreachEmail; onClose: () => void }) {
  return (
    <div className="fixed inset-0 z-40 flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-ink/40 backdrop-blur-sm" onClick={onClose} />
      <div className="relative w-full max-w-3xl max-h-[88vh] bg-paper rounded-lg border-border hairline shadow-xl flex flex-col">
        <header className="px-7 py-5 hairline-b border-border flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="text-[11px] text-faint mb-1">{fmtRel(email.sent_at ?? email.created_at)}</div>
            <h2 className="text-[18px] font-medium leading-tight truncate">{email.subject}</h2>
            <div className="text-[12px] text-muted mt-1 truncate">
              {email.recipient_name ?? "—"}
              {email.recipient_email && <><span className="mx-1.5 text-border">·</span>{email.recipient_email}</>}
              {email.company_name && <><span className="mx-1.5 text-border">·</span>{email.company_name}</>}
            </div>
          </div>
          <button onClick={onClose} className="text-faint hover:text-ink p-1 -mr-1"><IconX size={20} /></button>
        </header>

        <div className="flex-1 overflow-y-auto px-7 py-5 space-y-4">
          {(email.matched_project || email.personalization) && (
            <div className="bg-warn-bg/40 border border-warn-bg rounded-lg p-3.5">
              <div className="text-[10px] text-warn-ink tracking-wider uppercase mb-1.5">Why this match</div>
              {email.matched_project && (
                <div className="text-[13px]"><span className="text-faint">Pitched: </span>{email.matched_project}</div>
              )}
              {email.personalization && (
                <div className="text-[13px] mt-1">{email.personalization}</div>
              )}
            </div>
          )}
          <div>
            <div className="flex items-center justify-between text-[11px] text-faint tracking-wider uppercase mb-2">
              <span>Email body</span>
              <button onClick={() => navigator.clipboard.writeText(email.body ?? "").catch(() => {})}
                      className="text-sand-700 hover:text-sand-900 normal-case lowercase">copy</button>
            </div>
            <pre className="text-[13px] leading-relaxed whitespace-pre-wrap font-sans">{email.body || "(no body)"}</pre>
          </div>
          {email.reply_received && (
            <div className="bg-good-bg/40 border border-good-bg rounded-lg p-3.5">
              <div className="text-[10px] text-good-ink tracking-wider uppercase mb-1.5">
                Reply received · {fmtRel(email.reply_received_at)}
              </div>
              <div className="text-[13px] whitespace-pre-wrap">{email.reply_snippet ?? "(no snippet)"}</div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
