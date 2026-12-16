import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/primitives";
import { apiFetch, type ProcurementWarehouse } from "@/lib/api";
import { errorText, inputClass, money } from "./ui";

type Balance = {month:string; revision:number; amount:number|null; reserved:number; spent:number; available:number|null};
const endpoint = "/api/procurement/monthly-budget";

export function MonthlyBudget({warehouses, warehouse, currency, currencies, admin, onChange, disabled}:{
  warehouses:ProcurementWarehouse[]; warehouse:string; currency:string; currencies:string[]; admin:boolean;
  disabled:boolean; onChange:(warehouse:string,currency:string)=>void;
}) {
  const [version,setVersion] = useState(0);
  const [balance,setBalance] = useState<Balance>();
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [saved,setSaved] = useState(false);
  useEffect(()=>{
    if(!warehouse || !currency) return;
    let current=true;
    setError(""); setSaved(false); setBalance(undefined);
    apiFetch<Balance>(endpoint+"?"+new URLSearchParams({warehouse_id:warehouse,currency}))
      .then(data=>{if(current) setBalance(data);})
      .catch(e=>{if(current) setError(errorText(e));});
    return ()=>{current=false;};
  },[warehouse,currency,version]);

  async function save(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if(!balance) return;
    const data=new FormData(e.currentTarget);
    setError(""); setSaved(false); setBusy(true);
    try {
      const next=await apiFetch<Balance>(endpoint,{method:"PUT",body:JSON.stringify({
        amount:data.get("amount"), reason:data.get("reason"), warehouse_id:warehouse,currency,revision:balance.revision
      })});
      setBalance(next); setSaved(true); onChange(warehouse,currency);
    } catch(e) { setError(errorText(e)); }
    finally {setBusy(false);}
  }

  return <section className="mt-3 rounded-lg border border-slate-200 bg-slate-50 p-3" aria-label="月度采购额度">
    <div className="flex flex-wrap items-end gap-3">
      <label className="min-w-0">额度收货仓<select className={inputClass+" block"} disabled={busy || disabled} value={warehouse}
        onChange={e=>onChange(e.target.value,currency)}>
        {warehouses.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}
      </select></label>
      <label>额度币种<select className={inputClass+" block"} disabled={busy || disabled} value={currency} onChange={e=>onChange(warehouse,e.target.value)}>
        {currencies.map(c=><option key={c}>{c}</option>)}
      </select></label>
      <Button variant="outline" size="sm" disabled={busy || disabled} onClick={()=>{onChange(warehouse,currency);setVersion(v=>v+1);}}>刷新额度</Button>
    </div>
    {balance && <>
      <dl className="my-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        {([ [balance.month+" 月上限",balance.amount],["待审及未收货款",balance.reserved],["已收货款",balance.spent],["剩余额度",balance.available] ] as const)
          .map(([title,n])=><div className="rounded-md bg-white p-2.5" key={title}><dt>{title}</dt>
            <dd className="break-words text-base font-semibold tabular-nums text-slate-900">{n==null ? "未设上限" : money(Number(n),currency)}</dd></div>)}
      </dl>
      <p>按提交月份归属，额度逐月沿用、余额不结转。人工单提交或 AI 草稿获批时占用，驳回、取消、减量或关单释放未收部分。仅计货款。</p>
      {admin && <form key={balance.revision} onSubmit={save} className="mt-3 flex flex-wrap items-end gap-3">
        <label>月度上限<input type="number" name="amount" min="0" step="0.01" required className={inputClass+" block max-w-44"}
          defaultValue={balance.amount??""} disabled={busy || disabled}/></label>
        <label className="min-w-0 basis-full sm:flex-1">调整原因<input name="reason" required maxLength={200} disabled={busy || disabled} className={inputClass+" block"}/></label>
        <Button type="submit" size="sm" disabled={busy || disabled}>保存月度上限</Button>
      </form>}
    </>}
    {saved && <p role="status" className="mt-2 text-emerald-800">额度已生效</p>}
    {error && <p role="alert" className="mt-2 text-rose-800">{error}</p>}
  </section>;
}
