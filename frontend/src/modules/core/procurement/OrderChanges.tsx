import { useEffect, useState, type FormEvent } from "react";
import { apiFetch, type PurchaseOrder } from "@/lib/api";
import { Button } from "@/components/ui/primitives";
import { errorText, inputClass, money } from "./ui";

interface Change {
  id:string; mine:boolean; title:string; sku:string; old_qty:number; qty:number; old_cost:string;
  cost:string; delta:string; currency:string; request:{reason:string; expected_date?:string; note?:string};
}
const endpoint="/api/procurement/order-change-requests";

export function OrderChanges({orders, manage, approve, refresh}:{
  orders:PurchaseOrder[]; manage:boolean; approve:boolean; refresh:()=>Promise<void>;
}) {
  const eligible=orders.filter(po=>["approved","partially_received"].includes(po.status));
  const [poId,setPoId]=useState("");
  const po=eligible.find(p=>p.id===poId) ?? eligible[0];
  const [pending,setPending]=useState<Change[]>([]);
  const [version,setVersion]=useState(0);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  const [error,setError]=useState("");
  useEffect(()=>{
    let active=true;
    apiFetch<Change[]>(endpoint).then(rows=>{if(active)setPending(rows);}).catch(e=>{if(active)setError(errorText(e));});
    return ()=>{active=false;};
  },[version, orders]);
  async function send(path:string, data:object, success:string) {
    setBusy(true);setError("");setMessage("");
    try {
      await apiFetch(path,{method:"POST",body:JSON.stringify(data)});
      setMessage(success);setVersion(v=>v+1);await refresh();
    } catch(e) {setError(errorText(e));}
    finally {setBusy(false);}
  }
  function propose(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if(!po) return;
    const data=new FormData(e.currentTarget);
    void send("/api/procurement/purchase-orders/"+po.id+"/changes",{
      po_item_id:data.get("line"),new_ordered_qty:data.get("qty")?Number(data.get("qty")):null,
      new_unit_cost:data.get("cost")||null,reason:data.get("reason")
    },"变更申请已提交，请另一位审批人复核。");
  }
  return <details className="mb-3 rounded-lg border bg-white p-3 text-sm">
    <summary className="cursor-pointer font-semibold">采购变更申请与复核（{pending.length} 项待审）</summary>
    {manage && po && <form key={po.id} className="mt-3 grid gap-2 sm:grid-cols-3" onSubmit={propose}>
      <label>已批准采购单<select className={inputClass} value={po.id} onChange={e=>setPoId(e.target.value)}>
        {eligible.map(p=><option key={p.id} value={p.id}>{p.po_no}</option>)}</select></label>
      <label>变更明细<select className={inputClass} name="line">{po.items.map(i=><option key={i.id} value={i.id}>
        {i.sku_code} · {i.ordered_qty} 件 × {money(i.unit_cost,po.currency)}</option>)}</select></label>
      <label>新采购数量<input className={inputClass} name="qty" type="number" min="1" placeholder="沿用原数量"/></label>
      <label>新单价（{po.currency}）<input className={inputClass} name="cost" type="number" min="0.01" step="0.01" placeholder="沿用原单价"/></label>
      <label>申请原因<input name="reason" className={inputClass} maxLength={255} required/></label>
      <Button disabled={busy} type="submit">提交变更申请</Button>
    </form>}
    {pending.map(row=><div key={row.id} className="mt-3 border-t pt-2">
      <strong>{row.title}</strong><p>{row.sku} · 数量 {row.old_qty} → {row.qty} · 单价 {row.old_cost} → {row.cost} · 货款变动 {money(Number(row.delta),row.currency)}</p>
      <p>{row.request.reason} {row.request.expected_date && " · 新交期 "+row.request.expected_date} {row.request.note}</p>
      {approve && !row.mine && <form className="mt-2 flex flex-wrap gap-2" onSubmit={e=>{
        e.preventDefault(); const data=new FormData(e.currentTarget);
        const approved=((e.nativeEvent as SubmitEvent).submitter as HTMLButtonElement)?.value==="yes";
        void send(endpoint+"/"+row.id,{approved,note:data.get("note")},approved?"已批准并更新采购单":"已驳回申请");
      }}><input aria-label="复核意见" name="note" required maxLength={200} className={inputClass+" max-w-xs"}/>
        <Button disabled={busy} type="submit" value="yes">批准变更</Button>
        <Button disabled={busy} type="submit" value="no" variant="outline">驳回变更</Button></form>}
    </div>)}
    {message && <p role="status">{message}</p>}{error && <p role="alert" className="text-rose-800">{error}</p>}
  </details>;
}
