import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useEffect, useState } from "react";
import { FileClock, ArrowRight, PackageCheck } from "lucide-react";
import { apiFetch, type PurchaseOrderDetail } from "@/lib/api";
import { Badge } from "@/components/ui/primitives";
import { Modal, ErrorBox, errorText, money, timestamp, POStatusBadge, Progress, thClass, tdClass } from "./ui";

export function TraceDrawer({ poId, onClose }: { poId: string; onClose: () => void }) {
  const [data, setData] = useState<PurchaseOrderDetail | null>(null), [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    apiFetch<PurchaseOrderDetail>(`/api/procurement/purchase-orders/${poId}`, { signal: controller.signal })
      .then(setData).catch(e => { if (!controller.signal.aborted) setError(errorText(e)); });
    return () => controller.abort();
  }, [poId]);
  return <Modal title="采购单全链路追溯" onClose={onClose} drawer>
    {error && <ErrorBox>{error}</ErrorBox>}
    {!data && !error && <p className="py-16 text-center text-sm text-slate-500">正在加载单据、收货记录与审计轨迹…</p>}
    {data && <div className="space-y-6">
      <div><div className="flex flex-wrap items-center justify-between gap-2"><h3 className="font-mono text-lg font-bold text-slate-900">{data.po_no}</h3><POStatusBadge status={data.status} /></div>
        <div className="mt-3 grid gap-2 text-xs text-slate-600 sm:grid-cols-2"><span>供应商：{data.supplier_name}</span><span>目标仓：{data.warehouse_name}</span><span>下单日期：{data.order_date}</span><span>预计到货：{data.expected_date || "未指定"}</span><span>单据金额：<b className="text-slate-900">{money(data.total_amount, data.currency)}</b></span><span>采购备注：{data.note || "—"}</span></div>
      </div>
      <div className="rounded-xl border border-indigo-100 bg-indigo-50/50 p-4"><div className="flex items-center gap-2 text-sm font-semibold text-slate-800"><FileClock className="h-4 w-4 text-indigo-600" />来源与审批节点</div>
        <div className="mt-3 flex flex-wrap items-center gap-2 text-xs"><Badge tone="slate">{data.source_recommendation_id ? "补货建议" : data.source_draft_id ? "智能补货" : "人工建单"}</Badge><ArrowRight className="h-3 w-3 text-slate-400" />{data.source_draft_id && <><Badge tone="indigo">AI 草稿</Badge><ArrowRight className="h-3 w-3 text-slate-400" /></>}<Badge tone={data.approved_by ? "emerald" : "amber"}>{data.approved_by ? `审批人 ${data.approved_by}` : ["approved", "partially_received", "received", "closed"].includes(data.status) ? "历史审批记录未导入" : "尚未审批"}</Badge><ArrowRight className="h-3 w-3 text-slate-400" /><POStatusBadge status={data.status} /></div>
        <div className="mt-3 space-y-1 text-xs text-slate-600"><p>审批时间：{timestamp(data.approved_at)}</p>
          {data.source_recommendation && ("restricted" in data.source_recommendation ? <p className="rounded bg-amber-50 p-2 text-amber-800">{data.source_recommendation.message}</p> : <p>来源建议单：<span className="font-mono">{data.source_recommendation.rec_no}</span></p>)}
          {data.source_draft?.payload.replacement_sources?.map(src => <p key={src.item_id} className="text-amber-800">
            拟单时排除逾期原单 {src.po_no} 的 {src.qty} 件，恢复供货后请到风险中心复核。
          </p>)}
          {data.source_draft && <p className="break-all">来源 AI 草稿：{data.source_draft.title.replace(/\bPO\b/g, "采购单")} · {data.source_draft.id}</p>}
          {data.closed_reason && <p className="text-amber-800">短装结案原因：{data.closed_reason}</p>}</div>
      </div>
      <section><h3 className="mb-3 text-sm font-semibold">采购明细与收货进度</h3><div className="overflow-x-auto rounded-xl border border-slate-200"><ResponsiveTable className="w-full text-left"><thead className="bg-slate-50"><tr>{["SKU", "订购 / 已收 / 剩余", "单价"].map(t => <th key={t} className={thClass}>{t}</th>)}</tr></thead><tbody className="divide-y divide-slate-100">{data.items.map(i => <tr key={i.id}><td className={`${tdClass} font-semibold`}>{i.sku_code}</td><td className={tdClass}>{i.ordered_qty} / {i.received_qty} / {i.remaining_qty}<Progress ordered={i.ordered_qty} received={i.received_qty} /></td><td className={tdClass}>{money(i.unit_cost, data.currency)}</td></tr>)}</tbody></ResponsiveTable></div></section>
      <section><h3 className="mb-3 flex items-center gap-2 text-sm font-semibold"><PackageCheck className="h-4 w-4 text-emerald-600" />历次收货记录 <Badge>{data.receipts.length}</Badge></h3>
        {!data.receipts.length && <p className="rounded-lg bg-slate-50 p-4 text-xs text-slate-500">尚未收货，审批完成后可进行质检入库。</p>}
        <div className="space-y-3">{data.receipts.map(r => <div key={r.id} className="rounded-xl border border-slate-200 p-4"><div className="flex flex-wrap justify-between gap-2"><b className="font-mono text-xs">{r.receipt_no}</b><span className="text-xs text-slate-500">{timestamp(r.received_at)} · {r.received_by}</span></div><p className="mt-2 text-xs text-slate-500">{r.note || "无收货备注"}</p>
          {r.items.map(i => <div key={i.id} className="mt-3 space-y-2 border-t border-slate-100 pt-3"><div className="flex flex-wrap items-center gap-2"><b className="text-xs">{i.sku_code}</b><Badge tone="emerald">良品 {i.passed_qty}</Badge><Badge tone="rose">次品 {i.damaged_qty}</Badge><Badge tone="amber">待检 {i.hold_qty}</Badge><span className="text-xs text-slate-500">合计 {i.received_qty}</span></div>
            <div className="space-y-1 break-all font-mono text-[11px] text-indigo-700">{i.inventory_txn_nos.length ? i.inventory_txn_nos.map(n => <p key={n}>{n}</p>) : <span className="font-sans text-slate-400">历史逐笔库存流水未导入</span>}</div></div>)}</div>)}</div>
      </section>
      <section><h3 className="mb-4 text-sm font-semibold">审计日志时间线</h3><ol className="ml-2 space-y-4 border-l border-slate-200 pl-5">{data.audit_logs.map(log => <li key={log.id} className="relative"><span className="absolute -left-[25px] top-1 h-2 w-2 rounded-full border-2 border-indigo-500 bg-white" /><div className="flex flex-wrap justify-between gap-1 text-xs"><b className="break-all text-slate-700">{log.action}</b><span className="text-slate-400">{timestamp(log.created_at)}</span></div><p className="mt-1 text-[11px] text-slate-500">操作人 {log.user_id}</p>{log.detail && <details className="mt-1 text-xs text-slate-500"><summary className="cursor-pointer text-indigo-600">查看操作依据与参数</summary><pre className="mt-2 max-h-44 overflow-auto rounded-lg bg-slate-50 p-3 whitespace-pre-wrap break-all">{log.detail}</pre></details>}</li>)}</ol></section>
    </div>}
  </Modal>;
}
