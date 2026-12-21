import { useState, type FormEvent } from "react";
import { MonthlyBudget } from "./MonthlyBudget";
import { apiFetch, type ProcurementWarehouse } from "@/lib/api";
import { Button } from "@/components/ui/primitives";
import type { ScanParams } from "./ReplenishmentTab";
import { errorText, inputClass, money } from "./ui";

type Allocation = {currency:string; available:number|null; spent:number; remaining:number;
  rows:{sku:string; priority:string; need:number; unfilled:number; issues:string[];
    orders:{name:string; version:number; qty:number; lead_days:number; amount:number}[]}[]};

export function BudgetPlan({params, currencies, warehouses, admin, portfolio = false}: {
  params: ScanParams; currencies:string[]; warehouses:ProcurementWarehouse[]; admin:boolean; portfolio?:boolean;
}) {
  const [warehouse,setWarehouse] = useState(params.warehouse_id || warehouses.find(w=>w.warehouse_type==="local_cn")?.id || warehouses[0]?.id || "");
  const [currency,setCurrency] = useState(currencies.includes("USD") ? "USD" : currencies[0] || "");
  const [result, setResult] = useState<Allocation>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function compare(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setBusy(true); setError(""); setResult(undefined);
    try {
      setResult(await apiFetch<Allocation>("/api/procurement/replenishment/budget", {
        method:"POST", body: JSON.stringify({...params, warehouse_id:params.warehouse_id || null,
          budget_warehouse_id:warehouse || null, currency, amount:data.get("amount")})
      }));
    } catch(err) { setError(errorText(err)); }
    finally {setBusy(false);}
  }
  return <details open={portfolio || undefined} className="rounded-xl border border-slate-200 bg-white p-4 text-xs leading-5 text-slate-700">
    <summary className="cursor-pointer text-sm font-semibold text-indigo-800">{portfolio ? "分币种预算试算" : "采购预算与多供应商分单"}</summary>
    <MonthlyBudget warehouses={warehouses} warehouse={warehouse} currency={currency} currencies={currencies} admin={admin} disabled={busy}
      onChange={(wh,cur)=>{setWarehouse(wh);setCurrency(cur);setResult(undefined);}}/>
    <h4 className="mt-4 text-sm font-semibold">分单试算</h4>
    <p>按上方收货仓和币种核对月度额度，{portfolio ? "按本次诊断范围计算缺口" : "按工作台筛选范围计算缺口"}。先分配紧急、可售天数短的商品，再按同币种低单价、短交期选择供应商。遵守起订量、包装和单批产能。仅试算货款，不含运费，不占用预算或下单。</p>
    <form onSubmit={compare} onChange={() => {setResult(undefined); setError("");}} className="my-3 flex flex-wrap items-end gap-3">
      {!portfolio && <label>预算币种<select name="currency" value={currency} onChange={e=>setCurrency(e.target.value)} className={inputClass + " block"} disabled={busy}>
        {currencies.map(c => <option key={c}>{c}</option>)}
      </select></label>}
      <label>可用货款<input type="number" name="amount" min="0" step="0.01" required disabled={busy} className={inputClass + " block max-w-44"}/></label>
      <Button size="sm" type="submit" disabled={busy || !currencies.length}>{busy ? "试算中…" : "按预算试算"}</Button>
    </form>
    {error && <p role="alert" className="text-rose-800">{error}</p>}
    {result && <div aria-live="polite">
      {result.available!=null && <p>所选仓本月可用 {money(Number(result.available),result.currency)}，按可用额度与输入货款中的较小值试算。</p>}
      <strong>预计货款 {money(result.spent,result.currency)} · 剩余 {money(result.remaining,result.currency)}</strong>
      {portfolio && <div className="portfolio-spend" aria-label="预算使用比例">
        <span style={{width: (result.spent / (result.spent + result.remaining || 1)) * 100 + "%"}}/>
      </div>}
      {!result.rows.length && <p>该币种下暂无缺口。</p>}
      {result.rows.map(row => <div className="mt-2 border-t border-slate-100 pt-2" key={row.sku}>
        <strong>{row.priority} · {row.sku} · 净缺口 {row.need} 件</strong>
        <span className={row.unfilled ? "text-amber-800" : "text-emerald-800"}> · 未覆盖 {row.unfilled} 件</span>
        {row.orders.map((o,i) => <p key={i}>{o.name} V{o.version} · {o.qty} 件 · {o.lead_days} 天 · {money(o.amount,result.currency)}</p>)}
        {!!row.issues.length && <p className="text-amber-800">{row.issues.join(" · ")}</p>}
      </div>)}
    </div>}
  </details>;
}
