import {ProductThumb} from '@/modules/catalog/ProductThumb';
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useState } from "react";
import { Plus, PackageCheck } from "lucide-react";
import type { PurchaseOrder, POStatus } from "@/lib/api";
import { Badge, Button, Card, CardContent } from "@/components/ui/primitives";
import { Empty, statusLabels, POStatusBadge, Progress, money } from "./ui";

const thClass = "px-3 py-2.5 text-[11px] leading-4 font-medium text-slate-500";
const tdClass = "break-words px-3 py-3 align-top text-xs leading-5 text-slate-700";

export function PurchaseOrdersTab({ orders, canManage, canApprove, canReceive, busy, onNew, onEdit, onOpen,
  onReceive, onTransition, onReason }: {
  orders: PurchaseOrder[]; canManage: boolean; canApprove: boolean; canReceive: boolean; busy: boolean;
  onNew: () => void; onEdit: (p: PurchaseOrder) => void; onOpen: (id: string) => void; onReceive: (p: PurchaseOrder) => void;
  onTransition: (p: PurchaseOrder, action: "submit" | "approve") => void;
  onReason: (p: PurchaseOrder, action: "reject" | "cancel" | "close-remaining") => void;
}) {
  const [status, setStatus] = useState<POStatus | "">("");
  const rows = orders.filter(p => !status || p.status === status);
  return <div className="d-pad"><div className="d-head"><div><h3>采购订单</h3><p>点击单号查看送货、质检、审批快照和对账记录。</p></div>
    <select aria-label="采购单状态筛选" value={status} onChange={e=>setStatus(e.target.value as POStatus|"")}><option value="">全部状态</option>{Object.entries(statusLabels).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>
    <Button disabled={!canManage} onClick={onNew}><Plus className="h-4 w-4" />新建采购单</Button></div>
    <Card className="po-table"><CardContent className="overflow-x-auto p-0"><ResponsiveTable data-procurement-table="orders" className="w-full min-w-[840px] table-fixed text-left"><colgroup>{[21, 20, 19, 14, 11, 15].map((width, index) => <col key={index} style={{ width: `${width}%` }} />)}</colgroup><thead className="bg-slate-50"><tr>{["采购单 / 来源", "供应商 / 目标仓", "SKU 与收货进度", "整单金额", "状态", "操作"].map(t => <th key={t} className={thClass}>{t}</th>)}</tr></thead><tbody className="divide-y divide-slate-100">{rows.map(po => <tr key={po.id} className="transition hover:bg-slate-50/60"><td className={tdClass}><button title="查看采购单详情（PO）" className="cursor-pointer break-all text-left font-mono font-semibold text-indigo-700 hover:underline" onClick={() => onOpen(po.id)}>{po.po_no}</button><div className="mt-2 flex flex-wrap gap-1">{po.source_recommendation_id && <Badge>补货建议</Badge>}{po.source_draft_id && <Badge tone="indigo">AI 拟单</Badge>}</div><p className="mt-2 text-[11px] text-slate-400">预计到货 {po.expected_date || "—"}</p></td>
      <td className={tdClass}><div className="max-w-44">{po.supplier_name}</div><p className="mt-2 text-[11px] text-slate-400">{po.warehouse_name || po.warehouse_id}</p></td>
      <td className={tdClass}><div className="space-y-3">{po.items.map(i => <div key={i.id}><div className="flex flex-wrap justify-between gap-1"><b><ProductThumb code={i.sku_code}/>{i.sku_code}</b><span className="tabular-nums text-slate-400">{i.received_qty} / {i.ordered_qty}</span></div><Progress received={i.received_qty} ordered={i.ordered_qty} /></div>)}</div><p className="mt-2 text-[10px] text-slate-400">已收 / 订购 · {po.receipt_count} 次收货</p></td>
      <td className={`${tdClass} font-semibold tabular-nums`}>{money(po.total_amount, po.currency)}</td><td className={tdClass}><POStatusBadge status={po.status} />{po.closed_reason && <p className="mt-2 max-w-28 text-[11px] text-amber-700">{po.closed_reason}</p>}</td>
      <td className={tdClass}><div className="flex flex-col items-stretch gap-1.5">
        {canManage && ["draft", "rejected"].includes(po.status) && <><Button size="sm" variant="outline" disabled={busy} onClick={() => onEdit(po)}>编辑</Button><Button size="sm" disabled={busy} onClick={() => onTransition(po, "submit")}>提交审批</Button></>}
        {po.status === "submitted" && (canApprove ? <><Button size="sm" disabled={busy} onClick={() => onTransition(po, "approve")}>审批通过</Button><Button size="sm" variant="outline" disabled={busy} onClick={() => onReason(po, "reject")}>驳回</Button></> : canManage && <span className="self-center text-[11px] text-amber-700">待管理员审批</span>)}
        {canManage && ["draft", "submitted", "rejected"].includes(po.status) && <Button size="sm" variant="ghost" disabled={busy} onClick={() => onReason(po, "cancel")}>取消</Button>}
        {["approved", "partially_received"].includes(po.status) && <>{canReceive && <Button size="sm" disabled={busy} onClick={() => onReceive(po)}><PackageCheck className="h-3.5 w-3.5" />质检收货</Button>}{canManage && <Button size="sm" variant="outline" disabled={busy} onClick={() => onReason(po, "close-remaining")}>短装结案</Button>}</>}
        <Button size="sm" variant="ghost" onClick={() => onOpen(po.id)}>详情追溯</Button>
      </div></td></tr>)}</tbody></ResponsiveTable>{!rows.length && <Empty />}</CardContent></Card>
  </div>;
}
