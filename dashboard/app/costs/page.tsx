"use client";

import useSWR from "swr";
import { TopBar } from "@/components/TopBar";
import { TabRow, DASHBOARD_TABS } from "@/components/TabRow";
import { Card, CardTitle } from "@/components/Card";
import { KpiCard } from "@/components/KpiCard";
import { CostPie } from "@/components/charts/CostPie";
import { getCostsByDimension, listRecentTokenCalls } from "@/lib/queries";
import { fmtInt, fmtMoney, fmtRel } from "@/lib/format";
import { supabase } from "@/lib/supabase";

async function fetchTotals(days = 7) {
  const cutoff = new Date(Date.now() - days * 86400000).toISOString();
  const { data } = await supabase().from("jb_token_usage")
    .select("input_tokens,output_tokens,reasoning_tokens,cost_usd")
    .gte("occurred_at", cutoff);
  let totalCost = 0, totalIn = 0, totalOut = 0, totalThink = 0;
  (data ?? []).forEach((r: any) => {
    totalCost  += Number(r.cost_usd ?? 0);
    totalIn    += Number(r.input_tokens ?? 0);
    totalOut   += Number(r.output_tokens ?? 0);
    totalThink += Number(r.reasoning_tokens ?? 0);
  });
  return { totalCost, totalIn, totalOut, totalThink, calls: data?.length ?? 0 };
}

export default function Costs() {
  const { data: totals, mutate } = useSWR("totals7", () => fetchTotals(7),  { refreshInterval: 30000 });
  const { data: byTask  } = useSWR("byTask",  () => getCostsByDimension("task", 30),  { refreshInterval: 30000 });
  const { data: byModel } = useSWR("byModel", () => getCostsByDimension("model", 30), { refreshInterval: 30000 });
  const { data: recent  } = useSWR("recentTokens", () => listRecentTokenCalls(80),    { refreshInterval: 30000 });

  return (
    <div className="text-ink">
      <TopBar title="Token Costs" subtitle="Per call · per model · per task — for clear unit economics" onRefresh={() => mutate()} />
      <TabRow tabs={DASHBOARD_TABS} />

      <div className="grid gap-3 mb-5 grid-cols-2 md:grid-cols-4">
        <KpiCard label="Cost (7d)"        accent="#6B8F5E" value={fmtMoney(totals?.totalCost)}    delta={`${totals?.calls ?? 0} calls`} deltaDir="neutral" />
        <KpiCard label="Input tokens"     accent="#A87850" value={fmtInt(totals?.totalIn)}        delta="7d total" deltaDir="neutral" />
        <KpiCard label="Output tokens"    accent="#5B8FA8" value={fmtInt(totals?.totalOut)}       delta="7d total" deltaDir="neutral" />
        <KpiCard label="Thinking tokens"  accent="#C4956A" value={fmtInt(totals?.totalThink)}     delta="reasoning" deltaDir="neutral" />
      </div>

      <div className="grid gap-3 mb-3 grid-cols-1 lg:grid-cols-2">
        <Card>
          <CardTitle title="Cost by task" sub="last 30 days" />
          {byTask && byTask.length > 0
            ? <CostPie rows={byTask} />
            : <div className="text-faint text-center py-12 text-[12px]">no usage logged yet</div>}
        </Card>
        <Card>
          <CardTitle title="Cost by model" sub="last 30 days" />
          {byModel && byModel.length > 0
            ? <CostPie rows={byModel.map((r) => ({ key: r.key.replace("gemini-", ""), cost: r.cost }))} />
            : <div className="text-faint text-center py-12 text-[12px]">no usage logged yet</div>}
        </Card>
      </div>

      <Card className="!p-0 overflow-hidden">
        <header className="px-4 py-3 hairline-b border-border">
          <h2 className="text-[13px] font-medium">Recent calls</h2>
        </header>
        <div className="overflow-x-auto">
          <table className="w-full text-[13px]">
            <thead>
              <tr className="text-left text-faint text-[11px] bg-canvas hairline-b border-border">
                <th className="py-2.5 px-3 font-medium">When</th>
                <th className="py-2.5 px-3 font-medium">Task</th>
                <th className="py-2.5 px-3 font-medium">Model</th>
                <th className="py-2.5 px-3 font-medium text-right">In</th>
                <th className="py-2.5 px-3 font-medium text-right">Out</th>
                <th className="py-2.5 px-3 font-medium text-right">Latency</th>
                <th className="py-2.5 px-3 font-medium text-right">Cost</th>
              </tr>
            </thead>
            <tbody>
              {(recent ?? []).map((r) => (
                <tr key={r.id} className="hover:bg-soft/40 transition-colors hairline-b border-[#F0EAE0]">
                  <td className="py-2 px-3 text-faint text-[11px] whitespace-nowrap">{fmtRel(r.occurred_at)}</td>
                  <td className="py-2 px-3">
                    <span className="bg-chip text-sand-800 text-[10px] px-2 py-0.5 rounded-full">{r.task}</span>
                    {r.sub_task && <span className="text-faint text-[10px] ml-1">{r.sub_task}</span>}
                  </td>
                  <td className="py-2 px-3 text-muted text-[11px] font-mono">{(r.model ?? "").replace("gemini-", "")}</td>
                  <td className="py-2 px-3 text-right tabular-nums">{fmtInt(r.input_tokens)}</td>
                  <td className="py-2 px-3 text-right tabular-nums">{fmtInt(r.output_tokens)}</td>
                  <td className="py-2 px-3 text-right text-faint text-[11px] tabular-nums">{r.latency_ms ? `${r.latency_ms}ms` : "—"}</td>
                  <td className="py-2 px-3 text-right text-good-ink tabular-nums">{fmtMoney(r.cost_usd)}</td>
                </tr>
              ))}
              {(!recent || recent.length === 0) && (
                <tr><td colSpan={7} className="py-12 text-center text-faint">no LLM calls logged yet</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
