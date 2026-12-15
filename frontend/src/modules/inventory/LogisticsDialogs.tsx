import { useEffect, useState } from "react";
import { apiFetch, type UserProfile } from "@/lib/api";
import { transferRoutes, validPlanQuantity } from "./transferRoutes";
import { AccessibleModal, Button } from "@/components/ui/primitives";

type Balance = {
  sku_id: string; sku_code: string; warehouse_id: string; warehouse_name: string;
  warehouse_code: string; stock_pool: string; available: number;
};

export function ShipmentPlanDialog({close,saved,profile}:{close:()=>void;saved:(no:string)=>void;profile?:UserProfile|null}) {
  const [rows,setRows]=useState<Balance[]>([]);
  const [sku,selectSku]=useState("");
  const routes=transferRoutes(profile);
  const [routeIndex,setRouteIndex]=useState(0);
  const route=routes[routeIndex];
  const [qty,setQty]=useState("1");
  const [eta,setEta]=useState("");
  const [carrier,setCarrier]=useState("Matson-Sea-Demo");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  useEffect(()=>{
    let active=true;
    apiFetch<{items:Balance[]}>("/api/inventory/balances").then(res=>{
      if(active)setRows(res.items);
    }).catch(e=>{if(active)setError(e.message)});
    return ()=>{active=false};
  },[]);
  const codes=Array.from(new Map(rows.map(r=>[r.sku_id,r.sku_code])));
  const id=sku||rows.find(r=>r.warehouse_id===route?.from_warehouse_id && r.available>0)?.sku_id||codes[0]?.[0];
  const source=rows.find(r=>r.sku_id===id&&r.warehouse_id===route?.from_warehouse_id);
  const target=rows.find(r=>r.sku_id===id&&r.warehouse_id===route?.to_warehouse_id);
  const shortage=Number(qty)-(source?.available??0);
  const valid=id&&route&&validPlanQuantity(qty)&&carrier.trim()&&eta;
  async function save(){
    if(!valid||busy)return;
    setBusy(true);
    try {
      const result=await apiFetch<{plan_no:string}>("/api/inventory/fba-plans",{
        method:"POST",body:JSON.stringify({
          from_warehouse_id:route.from_warehouse_id,to_warehouse_id:route.to_warehouse_id,store_id:route.store_id,
          carrier:carrier.trim(),channel_code:route.channel_code,planned_eta:eta,
          items:[{sku_id:id,planned_qty:Number(qty)}],
        }),
      });
      saved(result.plan_no);
    } catch(e){setError(e instanceof Error?e.message:String(e))}
    finally {setBusy(false)}
  }
  return <AccessibleModal title="起草发货计划 · 演示" onClose={close} footer={<>
    <Button variant="outline" onClick={close}>取消</Button>
    <Button disabled={busy||!valid} onClick={()=>void save()}>保存计划草稿</Button>
  </>}>
    <div className="d-fields">
      <label><span>SKU</span><select value={id||""} onChange={e=>selectSku(e.target.value)}>
        {codes.map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
      <label><span>计划发运件数</span><input type="number" min="1" value={qty} onChange={e=>setQty(e.target.value)}/></label>
      <label className="sm:col-span-2"><span>调拨路线</span>
        <select value={routeIndex} onChange={e=>setRouteIndex(Number(e.target.value))}>
          {routes.map((r,i)=><option key={r.label} value={i}>{r.label}</option>)}
        </select></label>
      <label className="sm:col-span-2"><span>物流渠道</span><input disabled value={route?.channel_code??""}/></label>
      <label><span>承运商</span><input value={carrier} onChange={e=>setCarrier(e.target.value)}/></label>
      <label><span>计划到货日期</span><input type="date" value={eta} onChange={e=>setEta(e.target.value)}/></label>
    </div>
    <div className="d-stats"><div>源仓可调<strong>{source?.available??0} 件</strong></div>
      <div>目的仓可用<strong>{target ? target.available+" 件" : "—"}</strong></div><div>计划数量<strong>{qty||"—"} 件</strong></div></div>
    {route && shortage>0 && <p role="status" className="my-2 text-sm text-amber-800">源仓还缺 {shortage} 件，可先存草稿，补足后才能锁库。</p>}
    <p className="d-note">{route ? "审批时按最新可用库存锁库，发运后才计入在途。" : "当前账号没有可用调拨路线"}</p>
    {error&&<p role="alert">{error}</p>}
  </AccessibleModal>
}


type Inbound = {
  id: string; shipment_no: string; sku_code: string; qty: number;
  warehouse_id: string; carrier: string; shipment_type: string;
};
type Bill = {shipment_ref: string; quote_amount: number; channel_code: string; currency: string; bill_no: string};

export function FreightDialog({shipments, bills, preset, close, saved}: {
  shipments: Inbound[]; bills: Bill[]; preset: string; close: ()=>void; saved: (bill: Bill)=>void;
}) {
  const inbound = shipments.filter(s=>s.shipment_type==="fba_inbound");
  const [id, pick] = useState(preset);
  const [requestKey] = useState(()=>crypto.randomUUID());
  const [error, report] = useState("");
  const [busy, pending] = useState(false);
  const selected = inbound.find(s=>s.id===id) ?? inbound[0];
  const ref = bills.find(b=>b.shipment_ref===selected?.shipment_no);
  const currency = ref?.currency ?? (selected?.warehouse_id==="wh-fba-uk" ? "GBP" : "USD");
  const [totals, setTotals] = useState<{total: number; quote: number} | null>(null);
  const total = totals?.total ?? ref?.quote_amount;
  const quote = totals?.quote ?? ref?.quote_amount;
  const delta = total != null && quote != null ? Math.round((total - quote)*100)/100 : null;
  function fee(key: string, text: string) {
    return <label><span>{text}</span><input type="number" name={key} step=".01" min="0" required
      defaultValue={key==="base" ? ref?.quote_amount.toFixed(2) : "0.00"} /></label>;
  }
  function preview(form: HTMLFormElement) {
    const fields = new FormData(form);
    const cents = (key: string) => Math.round(Number(fields.get(key))*100);
    setTotals({ total:(cents("base")+cents("fuel")+cents("other")+cents("inspection"))/100, quote:cents("quote")/100 });
  }
  return <AccessibleModal title="登记承运商账单（演示）" onClose={close} footer={<>
    <Button variant="outline" onClick={close}>取消</Button>
    <Button type="submit" form="freight-bill" disabled={busy || !selected}>提交财务审批草稿</Button>
  </>}>
    <form className="record-form" id="freight-bill" onChange={e=>{if(e.target instanceof HTMLInputElement) preview(e.currentTarget)}}
      onSubmit={async e=>{
        e.preventDefault();
        if (busy) return;
        pending(true);
        report("");
        try {
          const body = Object.fromEntries(new FormData(e.currentTarget));
          saved(await apiFetch<Bill>("/api/inventory/freight-bills",{method:"POST",body:JSON.stringify(body)}));
        } catch (err) { report(err instanceof Error ? err.message : String(err)); }
        finally { pending(false); }
      }}>
      <div className="d-note">自动对照货件关联渠道报价。无历史报价时需人工核价。重复账单号或 request_key 将被拦截，提交后等待财务复核。</div>
      <div className="d-fields">
        <label><span>关联货件</span><select name="shipment_id" value={selected?.id} onChange={e=>{pick(e.target.value);setTotals(null);}}>
          {inbound.map(s=><option key={s.id} value={s.id}>{s.shipment_no} · {s.sku_code} × {s.qty}</option>)}</select></label>
        <label><span>对照渠道与报价</span><input readOnly value={ref ? ref.channel_code+" · "+currency+" "+ref.quote_amount.toFixed(2) : selected?.carrier || "待核对"}/></label>
        <label><span>账单号（全局唯一）</span><input name="bill_no" maxLength={64} defaultValue={"BILL-LOG-"+requestKey.slice(0,8).toUpperCase()} required /></label>
        <label><span>request_key（幂等键）</span><input name="request_key" maxLength={80} defaultValue={requestKey} required /></label>
      </div>
      <div className="d-fields invoice-costs" key={selected?.id}>
        <label><span>原币种</span><input name="currency" readOnly value={currency}/></label>
        <label><span>账单计费重 (kg)</span><input name="weight" type="number" min=".01" step=".01" required/></label>
        {fee("base","基础运费")}
        {fee("fuel","燃油 / 清关附加费")}
        {fee("inspection","查验附加费")}
        {fee("other","其他附加费（偏远/滞港等）")}
        {ref ? <input type="hidden" name="quote" value={ref.quote_amount}/> :
          <label><span>合同报价（人工核实）</span><input name="quote" type="number" min=".01" step=".01" required /></label>}
      </div>
      <label><span>附加费说明 / 账单备注</span><input name="note" maxLength={255}/></label>
      {delta != null && total != null && quote != null && <div className="d-note">
        报价估算　<b>{currency} {quote.toFixed(2)}</b>　 |　 账单申报　<b>{currency} {total.toFixed(2)}</b>　 |　 差额　
        <b className={delta > 0 ? "text-rose-700" : "text-emerald-700"}>{delta>=0?"+":""}{currency} {delta.toFixed(2)}</b>
        <p>分摊后单位头程费　<b>{currency} {(total/selected.qty).toFixed(2)} / 件</b>（按本票 {selected.qty} 件分摊，不改写历史财务快照）</p>
      </div>}
      {error && <p role="alert">{error}</p>}
    </form>
  </AccessibleModal>;
}
