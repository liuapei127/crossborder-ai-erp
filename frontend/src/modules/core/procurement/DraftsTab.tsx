import { useEffect, useState } from "react";
import { Sparkles, Truck } from "lucide-react";
import { type AIActionDraft, type PurchaseSelection, type ProcurementMeta, type PurchaseOrder } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { PurchaseDraftApproval } from "@/components/ai/AIPanel";
import { draftLabels, Empty, inputClass, timestamp } from "./ui";

export function DraftsTab({ drafts, highlightRef, meta, orders, canApprove, aiBusy, onExecuted, onOpenPO, onSupplier }: {
  highlightRef?: string | null;
  drafts: AIActionDraft[]; meta: ProcurementMeta; orders: PurchaseOrder[]; canApprove: boolean; aiBusy: boolean;
  onExecuted: (id?: string) => void; onOpenPO: (id: string) => void; onSupplier: () => void;
}) {
  const [status, setStatus] = useState("");
  useEffect(() => {
    if (highlightRef) document.getElementById("purchase-draft-" + highlightRef)?.scrollIntoView({block: "center"});
  }, [drafts, highlightRef]);
  const rows = drafts.filter(d => !status || d.status === status);
  return <div className="space-y-5">
    <Card><CardHeader className="flex flex-wrap items-center justify-between gap-2"><div><h2 className="text-sm font-semibold">采购草稿与历史版本</h2><p className="mt-1 text-xs text-slate-400">同一 SKU 仅保留一份待审方案。可驳回后按新条件重提，历史快照保留。</p></div><select aria-label="AI 草稿状态" className={`${inputClass} max-w-36`} value={status} onChange={e => setStatus(e.target.value)}><option value="">全部状态</option>{Object.entries(draftLabels).map(([s, l]) => <option key={s} value={s}>{l}</option>)}</select></CardHeader>
      <CardContent className="space-y-3">{rows.map(draft => {
        const selection = draft.payload.selection as PurchaseSelection | undefined;
        const po = orders.find(p => p.po_no === draft.executed_ref_id);
        return <article key={draft.id} id={"purchase-draft-" + draft.id} className={"rounded-xl border border-slate-200 p-4 " + (highlightRef === draft.id ? "ring-2 ring-indigo-500" : "")}><div className="mb-3 flex flex-wrap items-start justify-between gap-2"><div className="min-w-0"><div className="text-sm font-semibold">{draft.title.replace(/\bPO\b/g, "采购单")}</div><p className="mt-1 break-all text-[11px] text-slate-400">{draft.id} · {timestamp(draft.created_at)} · {draft.created_by}</p></div><Badge tone={draft.status === "pending_approval" ? "amber" : draft.status === "executed" ? "emerald" : "slate"}>{draftLabels[draft.status] || draft.status}</Badge></div>
          {draft.status === "pending_approval" && draft.action_type === "create_purchase_order" ? <PurchaseDraftApproval
            draft={{ draft_id: draft.id, action_type: draft.action_type, status: draft.status, title: draft.title, request_key: draft.request_key, graph_thread_id: draft.graph_thread_id, payload: draft.payload }}
            procurementMeta={meta} canApprove={canApprove} onExecuted={onExecuted} onOpenPO={onOpenPO} /> : <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500"><span>{draft.executed_ref_id ? `已生成采购单 ${draft.executed_ref_id}` : draft.status === "expired" ? "草稿已过期，请重新运行补货分析。" : draft.status === "rejected" ? "人工已驳回，关联建议可重新处理。" : "历史草稿记录"}</span>{po && <Button variant="outline" size="sm" onClick={() => onOpenPO(po.id)}>查看采购单详情 →</Button>}</div>}
          {selection && draft.status !== "pending_approval" && <div className="mt-2 text-xs leading-5 text-slate-600">
            <p>{String(draft.payload.formula)} · 计划 {selection.case.order_date}</p>
            {selection.transfer_plans.map(m => <p key={m.plan_no}>关联调拨 {m.plan_no} · {m.qty} 件 ·
              {draft.status === "executed" ? "请在库存模块按单号查看或提交审批" : "采购未通过，调拨草稿已取消"}</p>)}
          </div>}
        </article>;
      })}{!rows.length && <Empty>暂无对应草稿，在补货工作台完成诊断并确认拟单后会显示在这里。</Empty>}</CardContent>
    </Card>
    <section><div className="mb-3 flex flex-wrap items-center justify-between gap-3"><div><h2 className="text-sm font-semibold text-slate-900">供应商交付表现</h2><p className="mt-1 text-xs text-slate-400">交期、准时率和质检通过率，为采购选择提供依据。</p></div><Button variant="outline" title="运行 Agent 02，按交期、准时率和质检合格率生成供应商评估" disabled={aiBusy} onClick={onSupplier}><Sparkles className="h-4 w-4" />AI 评估供应商</Button></div>
      <div className="grid gap-3 lg:grid-cols-3">{meta.suppliers.map(s => <Card key={s.id}><CardContent><div className="mb-3 flex items-start gap-2"><div className="rounded-lg bg-slate-100 p-2"><Truck className="h-4 w-4 text-slate-500" /></div><div><div className="text-sm font-semibold">{s.name}</div><div className="mt-1 text-[11px] text-slate-400">{s.code} · {s.currency}</div></div></div><div className="grid grid-cols-3 gap-3 border-t border-slate-100 pt-3 text-xs"><div className="text-slate-400">交期<div className="mt-1 text-base font-semibold text-slate-800">{s.lead_time_days}<span className="text-[10px] font-normal"> 天</span></div></div><div className="text-slate-400">准时率<div className={`mt-1 text-base font-semibold ${Number(s.on_time_rate) < 0.9 ? "text-amber-600" : "text-emerald-600"}`}>{(Number(s.on_time_rate) * 100).toFixed(0)}%</div></div><div className="text-slate-400">质检合格<div className="mt-1 text-base font-semibold text-emerald-600">{(Number(s.qc_pass_rate) * 100).toFixed(0)}%</div></div></div></CardContent></Card>)}</div>
    </section>
  </div>;
}
