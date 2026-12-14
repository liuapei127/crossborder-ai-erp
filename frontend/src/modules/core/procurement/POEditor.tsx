import { useState, type FormEvent } from "react";
import { Plus, Trash2 } from "lucide-react";
import { apiFetch, type ProcurementMeta, type PurchaseOrder, type ReplenishmentPlanItem } from "@/lib/api";
import { Button } from "@/components/ui/primitives";
import { Modal, inputClass, money, ErrorBox, errorText } from "./ui";

interface Line { sku_id: string; ordered_qty: string; unit_cost: string }
export interface POEditorSeed { plan?: ReplenishmentPlanItem; recommendationId?: string; po?: PurchaseOrder }
export function POEditor({ meta, seed, plans = [], onClose, onSaved }: {
  meta: ProcurementMeta; seed: POEditorSeed; plans?: ReplenishmentPlanItem[]; onClose: () => void; onSaved: (po: PurchaseOrder) => void;
}) {
  const po = seed.po, plan = seed.plan;
  const [supplier, setSupplier] = useState(po?.supplier_id || plan?.supplier_id || "");
  const [warehouse, setWarehouse] = useState(po?.warehouse_id || plan?.warehouse_id || (meta.warehouses.find(w => w.id === "wh-sz-cn") || meta.warehouses[0])?.id || "");
  const [currency, setCurrency] = useState(po?.currency || plan?.currency || "USD");
  const [expected, setExpected] = useState(po?.expected_date || "");
  const [note, setNote] = useState(po?.note || "");
  const [lines, setLines] = useState<Line[]>(po ? po.items.map(i => ({ sku_id: i.sku_id, ordered_qty: String(i.ordered_qty), unit_cost: String(i.unit_cost) })) :
    plan ? [{ sku_id: plan.sku_id, ordered_qty: String(plan.recommended_qty), unit_cost: String(plan.unit_cost) }] : [{ sku_id: "", ordered_qty: "1", unit_cost: "" }]);
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const fromRec = !!seed.recommendationId;
  const slowMovingSKUs = [...new Set(lines.filter(line =>
    (seed.plan?.sku_id === line.sku_id && seed.plan.slow_moving_alert) || plans.some(p => p.sku_id === line.sku_id && p.slow_moving_alert))
    .map(line => meta.skus.find(s => s.id === line.sku_id)?.sku_code || line.sku_id))];
  const numericLines = lines.map(i => ({ sku_id: i.sku_id, ordered_qty: Number(i.ordered_qty), unit_cost: Number(i.unit_cost) }));
  const total = numericLines.reduce((sum, i) => sum + i.ordered_qty * i.unit_cost, 0);
  const valid = !!supplier && !!warehouse && lines.length > 0 && lines.every((i, index) => i.sku_id && /^\d+$/.test(i.ordered_qty) && Number.isSafeInteger(numericLines[index].ordered_qty) && numericLines[index].ordered_qty > 0 && i.unit_cost.trim() !== "" && Number.isFinite(numericLines[index].unit_cost) && numericLines[index].unit_cost > 0 && meta.skus.find(s => s.id === i.sku_id)?.currency === currency);
  function edit(index: number, patch: Partial<Line>) { setLines(rows => rows.map((r, n) => n === index ? { ...r, ...patch } : r)); }
  function selectSKU(index: number, id: string) {
    const sku = meta.skus.find(s => s.id === id);
    if (!sku) return;
    edit(index, { sku_id: id, unit_cost: String(sku.unit_cost), ordered_qty: String(sku.moq) });
    if (!supplier) setSupplier(sku.default_supplier_id || "");
  }
  async function save(autoSubmit: boolean) {
    if (!valid) { setError("请完整填写采购明细：数量须为正整数，单价须大于 0"); return; }
    setBusy(true); setError(null);
    try {
      const path = po ? `/api/procurement/purchase-orders/${po.id}` : fromRec ? `/api/procurement/replenishment/recommendations/${seed.recommendationId}/to-po` : "/api/procurement/purchase-orders";
      const body = fromRec ? { supplier_id: supplier, warehouse_id: warehouse, ordered_qty: numericLines[0].ordered_qty, unit_cost: numericLines[0].unit_cost, note } : {
        supplier_id: supplier, warehouse_id: warehouse, note, expected_date: expected || null, items: numericLines,
        ...(!po ? { currency, auto_submit: autoSubmit } : {}),
      };
      const saved = await apiFetch<PurchaseOrder>(path, { method: po ? "PUT" : "POST", body: JSON.stringify(body) });
      onSaved(saved);
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }
  return <Modal title={po ? `编辑采购单 · ${po.po_no}` : fromRec ? "补货建议 → 采购草稿单" : "新建采购单"} onClose={onClose}>
    <form className="space-y-5" onSubmit={(event: FormEvent) => { event.preventDefault(); if (valid) void save(false); }}>
      {error && <ErrorBox>{error}</ErrorBox>}
      {slowMovingSKUs.length > 0 && <div role="note" className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900"><b>高库龄/滞销提醒：{slowMovingSKUs.join("、")}</b><p className="mt-1 text-xs">该商品库龄较长，请确认是否仍需下采购单，避免积压与长期仓储费。此提醒不阻止人工采购。</p></div>}
      <fieldset disabled={busy} className="space-y-5 disabled:opacity-60">
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="space-y-1 text-xs text-slate-600">供应商 *<select required aria-label="采购单供应商" className={inputClass} value={supplier} onChange={e => setSupplier(e.target.value)}><option value="">请选择供应商</option>{meta.suppliers.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
          <label className="space-y-1 text-xs text-slate-600">目标仓库 *<select required aria-label="采购单目标仓库" className={inputClass} value={warehouse} onChange={e => setWarehouse(e.target.value)}><option value="">请选择仓库</option>{meta.warehouses.map(w => <option key={w.id} value={w.id}>{w.code} · {w.name}</option>)}</select></label>
          <label className="space-y-1 text-xs text-slate-600">整单币种<select aria-label="采购单币种" disabled={!!po || fromRec} className={inputClass} value={currency} onChange={e => { setCurrency(e.target.value); setLines([{ sku_id: "", ordered_qty: "1", unit_cost: "" }]); }}>
            {[...new Set(meta.skus.map(s => s.currency))].map(c => <option key={c}>{c}</option>)}</select></label>
          {!fromRec && <label className="space-y-1 text-xs text-slate-600">预计到货日<input aria-label="预计到货日" type="date" className={inputClass} value={expected} onChange={e => setExpected(e.target.value)} /></label>}
        </div>
        <div className="rounded-xl border border-slate-200">
          <div className="flex items-center justify-between border-b border-slate-100 bg-slate-50 px-4 py-3"><span className="text-sm font-semibold">采购明细 <span className="text-xs font-normal text-slate-500">· 仅显示 {currency} SKU</span></span>
            {!fromRec && <Button size="sm" variant="outline" type="button" onClick={() => setLines([...lines, { sku_id: "", ordered_qty: "1", unit_cost: "" }])}><Plus className="h-3.5 w-3.5" />添加明细</Button>}</div>
          <div className="space-y-3 p-4">{lines.map((line, index) => <div key={index} className="grid items-start gap-2 rounded-lg border border-slate-100 p-3 sm:grid-cols-[minmax(0,1fr)_90px_100px_32px]">
            <label className="space-y-1 text-xs text-slate-600">SKU<select aria-label={`第 ${index + 1} 行 SKU`} disabled={fromRec} required className={inputClass} value={line.sku_id} onChange={e => selectSKU(index, e.target.value)}><option value="">请选择 SKU</option>{meta.skus.filter(s => s.currency === currency).map(s => <option key={s.id} value={s.id}>{s.sku_code} · {s.title}</option>)}</select>
              <span className="block text-[11px] text-slate-400">起订量参考：{meta.skus.find(s => s.id === line.sku_id)?.moq || "—"} 件</span></label>
            <label className="space-y-1 text-xs text-slate-600">数量<input required type="number" min="1" step="1" placeholder="0" aria-label={`第 ${index + 1} 行采购数量`} className={inputClass} value={line.ordered_qty} onChange={e => edit(index, { ordered_qty: e.target.value.replace(/^0+(?=\d)/, "") })} /></label>
            <label className="space-y-1 text-xs text-slate-600">单价 · {currency}<input required type="number" min="0.01" step="0.01" placeholder="0" aria-label={`第 ${index + 1} 行单价`} className={inputClass} value={line.unit_cost} onChange={e => edit(index, { unit_cost: e.target.value.replace(/^0+(?=\d)/, "") })} /></label>
            {!fromRec && <Button type="button" variant="ghost" size="sm" className="mt-5 px-1" aria-label={`删除第 ${index + 1} 行`} disabled={lines.length <= 1} onClick={() => setLines(lines.filter((_, n) => n !== index))}><Trash2 className="h-4 w-4" /></Button>}
          </div>)}</div>
        </div>
        <label className="block space-y-1 text-xs text-slate-600">采购备注<textarea aria-label="采购备注" className={`${inputClass} h-20 py-2`} value={note} onChange={e => setNote(e.target.value)} placeholder="采购依据、交付要求或调整原因" /></label>
      </fieldset>
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-200 pt-4"><div><div className="text-xs text-slate-500">整单金额 · 币种独立核算</div><div className="mt-1 text-lg font-semibold tabular-nums">{money(Number.isFinite(total) ? total : 0, currency)}</div></div>
        <div className="flex gap-2"><Button variant="outline" type="button" onClick={onClose} disabled={busy}>返回</Button><Button type="submit" disabled={!valid || busy}>{busy ? "保存中…" : po ? "保存修改" : "保存为草稿"}</Button>
          {!po && !fromRec && <Button variant="secondary" type="button" disabled={!valid || busy} onClick={() => save(true)}>保存并提交审批</Button>}</div></div>
    </form>
  </Modal>;
}
