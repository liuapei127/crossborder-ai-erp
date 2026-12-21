import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/primitives";
import { apiFetch, type ProcurementMeta, type ReplenishmentStrategy, type SupplierCase } from "@/lib/api";
import { errorText, inputClass, money } from "./ui";

type Props = {
  data: ReplenishmentStrategy; meta?: ProcurementMeta; sku: string; disabled: boolean;
  choice: string; onChoose?: (id: string) => void; refresh: () => Promise<void>;
};

function NewQuote({data, meta, sku, disabled, refresh}: Props) {
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");
  const item = meta?.skus.find(s => s.sku_code === sku);
  if (!item || !meta) return null;
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || saved || disabled) return;
    const form = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    try {
      await apiFetch("/api/catalog/quotes", {method: "POST", body: JSON.stringify({
        sku_id: item?.id, supplier_id: form.get("supplier"), currency: data.currency,
        unit_cost: Number(form.get("price")), moq: Number(form.get("moq")), lead_time_days: Number(form.get("lead")),
      })});
      setSaved(true);
      await refresh();
    } catch (e) { setError(errorText(e)); }
    finally { setSaving(false); }
  }
  return <details>
    <summary className="cursor-pointer font-medium text-indigo-700">补录供应商报价</summary>
    <form onSubmit={save} className="mt-2 space-y-2">
      <p>保存会为 {sku} 新增一版报价并重新比价，默认供应商和商品成本保持不变。</p>
      <fieldset disabled={saving || saved || disabled} className="grid min-w-0 grid-cols-2 gap-2 lg:grid-cols-5 lg:items-end">
        <label className="col-span-2 min-w-0">报价供应商<select required name="supplier" className={inputClass + " block w-full"} defaultValue="">
          <option value="" disabled>请选择供应商</option>
          {meta.suppliers.map(s => <option value={s.id} key={s.id}>{s.name}</option>)}
        </select></label>
        <label className="min-w-0">报价单价 · {data.currency}<input name="price" type="number" min="0.01" step="0.01" required className={inputClass + " w-full"}/></label>
        <label className="min-w-0">起订件数<input name="moq" type="number" min="1" required className={inputClass + " w-full"}/></label>
        <label className="min-w-0">工厂交期（天）<input name="lead" type="number" min="1" required className={inputClass + " w-full"}/></label>
        <Button type="submit" variant="outline" size="sm" className="col-span-2 justify-self-start">{saving ? "保存中…" : "保存报价并重新比价"}</Button>
      </fieldset>
      {saved && <p role="status">报价已保存。如未刷新，请重新诊断。</p>}
      {error && <p className="text-rose-700" role="alert">{error}</p>}
    </form>
  </details>;
}

function PackingForm({offer, props}: {offer: ReplenishmentStrategy["offers"][number]; props: Props}) {
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const item = props.meta?.skus.find(s => s.sku_code === props.sku);
  const rule = offer.packing;
  if (!item || !rule) return null;
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    setSaving(true); setError("");
    try {
      await apiFetch("/api/procurement/packing", {method:"PUT", body:JSON.stringify({
        sku_id:item?.id, supplier_id:offer.supplier_id, previous:rule.multiple, previous_capacity:rule.capacity,
        multiple:Number(form.get("multiple")) || null, capacity:Number(form.get("capacity")) || null,
      })});
      await props.refresh();
    } catch (err) {setError(errorText(err));}
    finally {setSaving(false);}
  }
  return <details className="mt-1">
    <summary className="cursor-pointer text-indigo-700">设置采购包装与单批产能</summary>
    <form className="mt-2 space-y-2" onSubmit={save}>
      <p>仅调整本商品与该供应商。倍数 1 允许散采，留空沿用装箱数或默认 10 件。产能留空不限。</p>
      <div className="grid grid-cols-2 gap-2">
        <label className="min-w-0">采购倍数<input type="number" name="multiple" min="1" max="100000" className={inputClass + " w-full"}
          defaultValue={rule.source === "供应商约定" ? rule.multiple : ""}/></label>
        <label className="min-w-0">单批最多件数<input type="number" name="capacity" min="1" max="10000000" className={inputClass + " w-full"}
          defaultValue={rule.capacity ?? ""}/></label>
      </div>
      <Button size="sm" variant="outline" type="submit" disabled={saving || props.disabled}>保存规则并复算</Button>
      {error && <p role="alert" className="text-rose-700">{error}</p>}
    </form>
  </details>;
}

export function SupplierChoices(props: Props) {
  const {data: d, choice, onChoose, disabled} = props;
  const label = (c: SupplierCase) => `${c.qty} 件 · ${c.route} ${c.transit} 天 · ${c.order_date}${c.buffer_gap ? " · 安全库存差 " + c.buffer_gap + " 件" : ""}`;
  return <section aria-label="供应商比价" className="min-w-0 space-y-2 border-b border-slate-100 pb-4 text-xs leading-5 text-slate-700">
    <div className="flex flex-wrap items-baseline justify-between gap-1">
      <h3 className="text-sm font-semibold text-slate-900">供应商比价 · {d.currency}</h3>
      <span className="text-slate-500">{d.offers.length === 1 ? "仅 1 家有效报价，暂无法横向比价" : `${d.offers.length} 家有效报价`}</span>
    </div>
    {d.offers.map((o, i) => {
      const active = o.cases.find(c => c.choice_id === choice);
      const best = o.best == null ? undefined : o.cases[o.best];
      const show = active ?? best ?? o.cases[0];
      return <div key={o.supplier_id} className={`grid min-w-0 gap-2 rounded-md border p-3 tabular-nums lg:grid-cols-2 ${active ? "border-indigo-400 bg-indigo-50" : "border-slate-200"}`}>
        <div>
          <strong>{o.name} · V{o.version}</strong>
          {d.offers.length > 1 && o.score != null && <span className="ml-2 font-medium text-emerald-800">{i === 0 && "推荐 · "}{o.score.toFixed(2)} 分</span>}
          <p>单价 {money(o.unit_cost,d.currency)} · 起订 {o.moq} 件 · 工厂交期 {o.lead_time_days} 天</p>
          {o.packing && <p>采购倍数 {o.packing.multiple} 件 · 单批上限 {o.packing.capacity ?? "未设"}{show?.boxes?.cartons != null && ` · 预计 ${show.boxes.cartons} 箱`}</p>}
          {onChoose && <PackingForm offer={o} props={props}/>}
          <p>准时率 {o.on_time_pct}% · 质检合格率 {o.qc_pct}%</p>
          {show && <p>货款 {money(show.purchase_amount,d.currency)} · 对比成本 {show.comparison == null ? "待核价" : money(show.comparison,d.currency)}</p>}
        </div>
        {show ? <div className="min-w-0 space-y-1">
          {onChoose ? <>
            <select aria-label={o.name + " 采购方案"} disabled={disabled || !d.cost_complete} value={active?.choice_id ?? ""}
              className={inputClass + " block w-full max-w-full"} onChange={e => onChoose(e.target.value)}>
              <option value="">选择数量、头程与计划日期</option>
              {o.cases.map(c => <option disabled={!c.cost_complete || c.comparison == null} key={c.choice_id} value={c.choice_id}>{label(c)}</option>)}
            </select>
            {active ? <Button size="sm" variant="outline" disabled={disabled} onClick={() => onChoose("")}>已选 {active.qty} 件 · 恢复基准</Button>
              : best?.cost_complete && best.comparison != null && <Button size="sm" variant="outline" disabled={disabled} onClick={() => onChoose(best.choice_id)}>采用 {best.qty} 件 · {best.route} · {best.order_date}</Button>}
          </> : <p>{label(show)}</p>}
          {!best && <p className="text-amber-800">暂无成本完整且满足安全库存的组合。</p>}
        </div> : <p>当前交期或起订量下无可执行方案。</p>}
      </div>;
    })}
    <details>
      <summary className="cursor-pointer font-medium text-indigo-700">报价口径与评分权重</summary>
      <p className="mt-2 text-slate-500">每家只取最新同币种有效报价。对比成本为缺货损失、运费、持有成本加本次采购相对商品成本的价差，降价收益只计入能弥补缺货和安全库存缺口的件数。综合评分按相对成本 70%、准时率 20%、质检合格率 10% 计算。</p>
    </details>
    {onChoose && <NewQuote {...props}/>}
  </section>;
}
