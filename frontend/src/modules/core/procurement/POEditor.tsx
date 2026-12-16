import { useId, useState, type FormEvent } from "react";
import { Plus, Trash2 } from "lucide-react";
import { apiFetch, validPurchaseUnitCost, type ProcurementMeta, type PurchaseOrder, type ReplenishmentPlanItem } from "@/lib/api";
import { Button } from "@/components/ui/primitives";
import { Modal, inputClass, money, ErrorBox, errorText } from "./ui";

interface Line { sku_id: string; ordered_qty: string; unit_cost: string }
const emptyLine = (): Line => ({ sku_id: "", ordered_qty: "1", unit_cost: "" });
export interface POEditorSeed { costUnverified?: boolean; plan?: Pick<ReplenishmentPlanItem,
  "sku_id" | "supplier_id" | "warehouse_id" | "receiving_ids" | "recommended_qty" | "unit_cost" | "currency" | "slow_moving_alert">; recommendationId?: string; po?: PurchaseOrder }
export function POEditor({ meta, seed, plans = [], onClose, onSaved }: {
  meta: ProcurementMeta; seed: POEditorSeed; plans?: ReplenishmentPlanItem[]; onClose: () => void; onSaved: (po: PurchaseOrder) => void;
}) {
  const po = seed.po, plan = seed.plan;
  const activeSupplier = (id?: string | null) => meta.suppliers.find(s => s.id === id)?.id || "";
  const [supplier, setSupplier] = useState(() => activeSupplier(po?.supplier_id || plan?.supplier_id));
  const warehouses = meta.warehouses.filter(w => !plan?.receiving_ids || plan.receiving_ids.includes(w.id));
  const [warehouse, setWarehouse] = useState(po?.warehouse_id || plan?.warehouse_id || (warehouses.find(w => w.id === "wh-sz-cn") || warehouses[0])?.id || "");
  const [currency, setCurrency] = useState(po?.currency || plan?.currency || "USD");
  const [expected, setExpected] = useState(po?.expected_date || "");
  const [note, setNote] = useState(po?.note || "");
  const formId = useId();
  // Currency changes never convert prices. Keep each set of rows only for this editor.
  const [drafts, setDrafts] = useState<Record<string, Line[]>>(() => ({
    [currency]: po ? po.items.map(i => ({ sku_id: i.sku_id, ordered_qty: String(i.ordered_qty), unit_cost: String(i.unit_cost) })) :
    plan ? [{ sku_id: plan.sku_id, ordered_qty: String(plan.recommended_qty || ""), unit_cost: String(plan.unit_cost) }] : [emptyLine()],
  }));
  const lines = drafts[currency];
  const hasEntries = (rows: Line[]) =>
    rows.length > 1 || rows.some(row => row.sku_id || row.unit_cost || row.ordered_qty !== "1");
  const parked = Object.entries(drafts).filter(([code, rows]) => code !== currency && hasEntries(rows));
  function setLines(rows: Line[]) {
    setDrafts(prev => ({ ...prev, [currency]: rows }));
  }
  function changeCurrency(code: string) {
    setDrafts(prev => prev[code] ? prev : { ...prev, [code]: [emptyLine()] });
    setCurrency(code);
    setError(null);
  }
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const fromRec = !!seed.recommendationId;
  const unverified = !!seed.costUnverified;
  const manualStock = unverified || plan?.recommended_qty === 0 || !!po?.manual_stock;
  const slowMovingSKUs = [...new Set(lines.filter(line =>
    (seed.plan?.sku_id === line.sku_id && seed.plan.slow_moving_alert) || plans.some(p => p.sku_id === line.sku_id && p.slow_moving_alert))
    .map(line => meta.skus.find(s => s.id === line.sku_id)?.sku_code || line.sku_id))];
  const numericLines = lines.map(i => ({ sku_id: i.sku_id, ordered_qty: Number(i.ordered_qty), unit_cost: Number(i.unit_cost) }));
  const total = numericLines.reduce((sum, i) => sum + i.ordered_qty * i.unit_cost, 0);
  const invalidCost = lines.some(line => line.unit_cost !== "" && !validPurchaseUnitCost(line.unit_cost));
  const valid = (!manualStock || !!note.trim()) && !!activeSupplier(supplier) && !!warehouse && lines.length > 0 && lines.every((i, index) =>
    i.sku_id && /^\d+$/.test(i.ordered_qty) && Number.isSafeInteger(numericLines[index].ordered_qty) &&
    numericLines[index].ordered_qty > 0 && validPurchaseUnitCost(i.unit_cost) &&
    meta.skus.find(s => s.id === i.sku_id)?.currency === currency);
  function edit(index: number, patch: Partial<Line>) { setLines(lines.map((r, n) => n === index ? { ...r, ...patch } : r)); }
  function selectSKU(index: number, id: string) {
    const sku = meta.skus.find(s => s.id === id);
    if (!sku) { edit(index, emptyLine()); return; }
    edit(index, { sku_id: id, unit_cost: String(sku.unit_cost), ordered_qty: String(sku.moq) });
    if (!activeSupplier(supplier)) setSupplier(activeSupplier(sku.default_supplier_id));
  }
  async function save(autoSubmit: boolean) {
    if (!valid) { setError("请检查采购数量和单价，单价最低 0.01，最多两位小数"); return; }
    setBusy(true); setError(null);
    try {
      const path = po ? `/api/procurement/purchase-orders/${po.id}` : fromRec ? `/api/procurement/replenishment/recommendations/${seed.recommendationId}/to-po` : "/api/procurement/purchase-orders";
      const body = fromRec ? { supplier_id: supplier, warehouse_id: warehouse, ordered_qty: numericLines[0].ordered_qty, unit_cost: numericLines[0].unit_cost, note } : {
        supplier_id: supplier, warehouse_id: warehouse, note, expected_date: expected || null, items: numericLines,
        ...(!po ? { currency, auto_submit: autoSubmit, manual_stock: manualStock && !unverified, cost_unverified: unverified } : {}),
      };
      const saved = await apiFetch<PurchaseOrder>(path, { method: po ? "PUT" : "POST", body: JSON.stringify(body) });
      onSaved(saved);
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const button = (event.nativeEvent as SubmitEvent).submitter;
    if (valid && !busy) void save(button?.getAttribute("value") === "submit");
  }
  const noteField = <label className="block space-y-1 text-xs text-slate-600">{unverified ? "成本未核实原因（必填）" : manualStock ? "人工备货原因（必填）" : "采购备注"}<textarea required={manualStock} aria-label={unverified ? "成本未核实原因" : manualStock ? "人工备货原因" : "采购备注"} className={`${inputClass} h-20 py-2`} value={note} onChange={e => setNote(e.target.value)} placeholder="采购依据、交付要求或调整原因" /></label>;
  const actions = (
    <div className="po-actions">
      {error && <div className="w-full"><ErrorBox>{error}</ErrorBox></div>}
      {invalidCost && <p className="w-full text-sm text-rose-700" role="alert">单价最低 0.01，整数最多 10 位，小数最多 2 位。</p>}
      <div className="po-total" aria-live="polite">
        <span>整单金额 · {lines.filter(line => line.sku_id).length} 项</span>
        <strong>{invalidCost || !Number.isFinite(total) ? "—" : money(total, currency)}</strong>
      </div>
      <div className="po-buttons">
        <Button variant="outline" type="button" onClick={onClose} disabled={busy}>返回</Button>
        <Button form={formId} type="submit" value="draft" disabled={!valid || busy}>{busy ? "保存中…" : po ? "保存修改" : "保存为草稿"}</Button>
        {!po && !fromRec && <Button variant="secondary" form={formId} type="submit" value="submit" disabled={!valid || busy}>保存并提交审批</Button>}
      </div>
    </div>
  );
  return <Modal footer={actions} title={po ? `编辑采购单 · ${po.po_no}` : manualStock ? "人工备货 · 采购草稿" : fromRec ? "补货建议 → 采购草稿单" : "新建采购单"} onClose={() => { if (!busy) onClose(); }}>
    <form id={formId} className="space-y-5" onSubmit={submit}>
      {unverified && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">本次未采用成本方案。请核实采购单价、在途和逾期订单，说明尚未核实的成本及采购理由。保存后仍需审批。</p>}
      {manualStock && !unverified && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">建议补货量为 0。请填写实际采购数量和备货原因，保存后仍需审批。</p>}
      {manualStock && noteField}
      {slowMovingSKUs.length > 0 && <div role="note" className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900"><b>高库龄/滞销提醒：{slowMovingSKUs.join("、")}</b><p className="mt-1 text-xs">该商品库龄较长，请确认是否仍需下采购单，避免积压与长期仓储费。此提醒不阻止人工采购。</p></div>}
      <fieldset disabled={busy} className="space-y-5 disabled:opacity-60">
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="space-y-1 text-xs text-slate-600">供应商 *<select required aria-label="采购单供应商" className={inputClass} value={activeSupplier(supplier)} onChange={e => setSupplier(e.target.value)}><option value="">请选择供应商</option>{meta.suppliers.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
          <label className="space-y-1 text-xs text-slate-600">目标仓库 *<select required aria-label="采购单目标仓库" className={inputClass} value={warehouse} onChange={e => setWarehouse(e.target.value)}><option value="">请选择仓库</option>{warehouses.map(w => <option key={w.id} value={w.id}>{w.code} · {w.name}</option>)}</select></label>
          <label className="space-y-1 text-xs text-slate-600">整单币种<select aria-label="采购单币种" disabled={!!po || fromRec || manualStock} className={inputClass} value={currency} onChange={e => changeCurrency(e.target.value)}>
            {[...new Set(meta.skus.map(s => s.currency))].map(c => <option key={c}>{c}</option>)}</select></label>
          {!fromRec && <label className="space-y-1 text-xs text-slate-600">预计到货日<input aria-label="预计到货日" type="date" className={inputClass} value={expected} onChange={e => setExpected(e.target.value)} /></label>}
        </div>
        {!po && !fromRec && !manualStock && hasEntries(lines) && !parked.length && <p className="po-hint">
          切换币种会暂存当前 {lines.length} 行，切回 {currency} 可恢复原数量和单价。
        </p>}
        {parked.length > 0 && <div className="po-parked" role="status">
          <span>仅保存 {currency} 明细。关闭窗口前可切回其他币种，恢复暂存的数量和单价。</span>
          {parked.map(([code, rows]) => <button type="button" key={code} onClick={() => changeCurrency(code)}>切回 {code}（{rows.length} 行）</button>)}
        </div>}
        <div className="rounded-xl border border-slate-200">
          <div className="flex items-center justify-between border-b border-slate-100 bg-slate-50 px-4 py-3"><span className="text-sm font-semibold">采购明细 <span className="text-xs font-normal text-slate-500">· 仅显示 {currency} SKU</span></span>
            {!fromRec && !manualStock && <Button size="sm" variant="outline" type="button" onClick={() => setLines([...lines, emptyLine()])}><Plus className="h-3.5 w-3.5" />添加明细</Button>}</div>
          <div className="space-y-3 p-4">{lines.map((line, index) => <div key={index} className="po-line grid items-start gap-2 rounded-lg border border-slate-100 p-3 sm:grid-cols-[minmax(0,1fr)_90px_100px_32px]">
            <label className="space-y-1 text-xs text-slate-600">SKU<select aria-label={`第 ${index + 1} 行 SKU`} disabled={fromRec || manualStock} required className={inputClass} value={line.sku_id} onChange={e => selectSKU(index, e.target.value)}><option value="">请选择 SKU</option>{meta.skus.filter(s => s.currency === currency).map(s => <option key={s.id} value={s.id}>{s.sku_code} · {s.title}</option>)}</select>
              <span className="block text-xs text-slate-500">起订量参考 · {meta.skus.find(s => s.id === line.sku_id)?.moq || "—"} 件</span></label>
            <label className="space-y-1 text-xs text-slate-600">数量<input required type="number" min="1" step="1" placeholder="0" aria-label={`第 ${index + 1} 行采购数量`} className={inputClass} value={line.ordered_qty} onChange={e => edit(index, { ordered_qty: e.target.value.replace(/^0+(?=\d)/, "") })} /></label>
            <label className="space-y-1 text-xs text-slate-600">单价 · {currency}<input required type="number" min="0.01" step="0.01" placeholder="0" aria-label={`第 ${index + 1} 行单价`} className={inputClass} value={line.unit_cost} onChange={e => edit(index, { unit_cost: e.target.value.replace(/^0+(?=\d)/, "") })} /></label>
            {!fromRec && !manualStock && <Button type="button" variant="ghost" size="sm" className="mt-5 px-1" aria-label={`删除第 ${index + 1} 行`} disabled={lines.length <= 1} onClick={() => setLines(lines.filter((_, n) => n !== index))}><Trash2 className="h-4 w-4" /></Button>}
          </div>)}</div>
        </div>
        {!manualStock && noteField}
      </fieldset>
    </form>
  </Modal>;
}
