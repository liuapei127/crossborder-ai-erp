import { useState, type FormEvent } from "react";
import { RefreshCw, PackageCheck, RotateCcw } from "lucide-react";
import { apiFetch, type PurchaseOrder, type ReceivePOResponse } from "@/lib/api";
import { Badge, Button } from "@/components/ui/primitives";
import { Modal, inputClass, ErrorBox, errorText, statusLabels } from "./ui";

function newKey() { return `rcv-${crypto.randomUUID()}`; }
interface ReceiptPayload { po_item_id: string; passed_qty: number; damaged_qty: number; hold_qty: number; request_key: string; note: string }
export function ReceiptDialog({ po, onClose, onReceived }: { po: PurchaseOrder; onClose: () => void; onReceived: () => void }) {
  const [current, setCurrent] = useState(po);
  const [itemId, setItemId] = useState(po.items.find(i => i.remaining_qty > 0)?.id || "");
  const [passed, setPassed] = useState(""), [damaged, setDamaged] = useState(""), [hold, setHold] = useState("");
  const [key, setKey] = useState(newKey), [note, setNote] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ReceivePOResponse | null>(null), [last, setLast] = useState<ReceiptPayload | null>(null);
  const item = current.items.find(i => i.id === itemId);
  const quantities = [passed, damaged, hold].map(value => Number(value || 0));
  const total = quantities.reduce((sum, qty) => sum + qty, 0);
  const validBuckets = [passed, damaged, hold].every(value => value === "" || /^\d+$/.test(value))
    && quantities.every(qty => Number.isSafeInteger(qty) && qty >= 0);
  const valid = item && validBuckets && Number.isSafeInteger(total) && total > 0 && total <= item.remaining_qty && key.trim().length >= 4;
  async function submit(body: ReceiptPayload) {
    setBusy(true); setError(null);
    try {
      const data = await apiFetch<ReceivePOResponse>(`/api/procurement/purchase-orders/${po.id}/receive`, { method: "POST", body: JSON.stringify(body) });
      setResult(data); setLast(body);
      setCurrent(previous => ({ ...previous, status: data.po_status,
        items: previous.items.map(i => i.id === body.po_item_id ? { ...i, remaining_qty: data.item_remaining_qty, received_qty: i.ordered_qty - data.item_remaining_qty } : i) }));
      onReceived();
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }
  return <Modal title={`质检收货 · ${po.po_no}`} onClose={onClose}>
    <form className="space-y-5" onSubmit={(e: FormEvent) => { e.preventDefault(); if (valid) void submit({ po_item_id: itemId, passed_qty: quantities[0], damaged_qty: quantities[1], hold_qty: quantities[2], request_key: key, note }); }}>
      <div className="flex flex-wrap justify-between gap-2 rounded-lg bg-slate-50 p-3 text-xs text-slate-600"><span>目标仓库：<b className="text-slate-800">{po.warehouse_name}</b></span><Badge tone="indigo">{statusLabels[current.status]}</Badge></div>
      {error && <ErrorBox>{error}</ErrorBox>}
      <fieldset disabled={busy} className="space-y-4 disabled:opacity-60">
        <label className="block space-y-1 text-xs text-slate-600">选择采购明细<select aria-label="收货明细" className={inputClass} value={itemId} onChange={e => { setItemId(e.target.value); setPassed(""); setDamaged(""); setHold(""); setKey(newKey()); }}>
          {current.items.map(i => <option key={i.id} value={i.id}>{i.sku_code} · 订购 {i.ordered_qty} / 已收 {i.received_qty} / 剩余 {i.remaining_qty}</option>)}</select></label>
        <div className="grid gap-3 sm:grid-cols-3">{[
          { label: "良品数", hint: "增加可用库存", value: passed, set: setPassed, color: "border-emerald-200 bg-emerald-50/60" },
          { label: "次品数", hint: "不可售 · 次品隔离", value: damaged, set: setDamaged, color: "border-rose-200 bg-rose-50/60" },
          { label: "待检数", hint: "不可售 · 待检隔离", value: hold, set: setHold, color: "border-amber-200 bg-amber-50/60" },
        ].map(bucket => <label key={bucket.label} className={`rounded-xl border p-4 ${bucket.color}`}><span className="text-sm font-semibold text-slate-800">{bucket.label}</span><span className="mt-1 block text-[11px] text-slate-500">{bucket.hint}</span>
          <input aria-label={bucket.label} type="number" min="0" step="1" placeholder="0" className={`${inputClass} mt-3 font-semibold tabular-nums`} value={bucket.value} onChange={e => bucket.set(e.target.value.replace(/^0+(?=\d)/, ""))} /></label>)}</div>
        <div className={`rounded-lg border p-3 text-sm ${!validBuckets || total <= 0 || total > (item?.remaining_qty || 0) ? "border-rose-200 bg-rose-50 text-rose-700" : "border-emerald-200 bg-emerald-50 text-emerald-800"}`}>
          本次合计 <b>{total}</b> 件 / 剩余未收 <b>{item?.remaining_qty || 0}</b> 件
          <div className="mt-1 text-xs">{!validBuckets ? "良品、次品和待检数量必须为非负整数" : total <= 0 ? "收货数量合计必须大于 0" : total > (item?.remaining_qty || 0) ? "本次合计超出剩余未收量，请调整数量" : "良品入可用库存，次品与待检分别隔离；一次提交完成过账。"}</div></div>
        <label className="block space-y-1 text-xs text-slate-600">防重复提交编号<span className="block text-[11px] font-normal text-slate-400">技术字段：request_key 幂等键，连点不会重复加库存</span><div className="flex gap-2"><input aria-label="防重复提交编号" required minLength={4} className={`${inputClass} font-mono text-xs`} value={key} onChange={e => setKey(e.target.value)} /><Button type="button" variant="outline" aria-label="重新生成防重复提交编号" onClick={() => setKey(newKey())}><RefreshCw className="h-4 w-4" /></Button></div></label>
        <label className="block space-y-1 text-xs text-slate-600">收货备注<input aria-label="收货备注" className={inputClass} value={note} onChange={e => setNote(e.target.value)} placeholder="检验说明或异常记录" /></label>
      </fieldset>
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>关闭</Button><Button type="submit" disabled={!valid || busy}><PackageCheck className="h-4 w-4" />{busy ? "过账中…" : "确认质检并过账"}</Button></div>
      {result && <section aria-live="polite" className="space-y-3 rounded-xl border border-emerald-200 bg-emerald-50 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-semibold text-emerald-900">{result.idempotent_replay ? "已拦截重复提交 · 库存未重复增加" : "收货已过账"}</h3><span title={result.idempotent_replay ? "idempotent_replay = true：相同 request_key 命中幂等保护，未重复入账" : undefined}><Badge tone={result.idempotent_replay ? "amber" : "emerald"}>{result.idempotent_replay ? "已拦截重复提交" : statusLabels[result.po_status]}</Badge></span></div>
        <div className="font-mono text-xs text-emerald-900">收货单 {result.receipt_no}</div>
        <p className="text-xs text-emerald-800">回执保留上次提交结果；继续收货请调整数量并重新生成提交编号，也可测试防重复提交。</p>
        <div className="grid gap-2 text-xs sm:grid-cols-3"><span>最新可用库存 <b>{result.warehouse_available ?? "未导入"}</b></span><span>最新次品库存 <b>{result.warehouse_damaged ?? "未导入"}</b></span><span>最新待检库存 <b>{result.warehouse_inspection_hold ?? "未导入"}</b></span></div>
        <div className="space-y-1 text-xs text-slate-600">库存流水：{result.inventory_txn_nos.map(n => <div key={n} className="break-all font-mono text-emerald-800">{n}</div>)}</div>
        {last && <Button type="button" size="sm" variant="outline" title="用同一个 request_key 重放上次请求，验证幂等拦截不会重复加库存" disabled={busy} onClick={() => submit(last)}><RotateCcw className="h-3.5 w-3.5" />测试防重复提交</Button>}
      </section>}
    </form>
  </Modal>;
}
