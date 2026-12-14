import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { AccessibleModal, Button } from "@/components/ui/primitives";

type Balance = {
  sku_id: string; sku_code: string; warehouse_id: string; warehouse_name: string;
  warehouse_code: string; stock_pool: string; available: number;
};

export function ShipmentPlanDialog({close,saved}:{close:()=>void;saved:(no:string)=>void}) {
  const [rows,setRows]=useState<Balance[]>([]);
  const [sku,selectSku]=useState("");
  const [destination,setDestination]=useState("");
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
  const options=rows.filter(r=>r.stock_pool==="B_FBA"&&["wh-fba-us","wh-fba-uk"].includes(r.warehouse_id));
  const codes=Array.from(new Map(options.map(r=>[r.sku_id,r.sku_code])));
  const id=sku||codes[0]?.[0];
  const destinations=options.filter(r=>r.sku_id===id);
  const target=destinations.find(r=>r.warehouse_id===destination)??destinations[0];
  const source=rows.find(r=>r.sku_id===id&&r.warehouse_id==="wh-sz-cn");
  const site=target?.warehouse_id==="wh-fba-uk"?"uk":"us";
  const valid=source&&target&&Number.isSafeInteger(Number(qty))&&Number(qty)>0&&Number(qty)<=source.available&&carrier.trim()&&eta;
  async function save(){
    if(!valid||busy)return;
    setBusy(true);
    try {
      const result=await apiFetch<{plan_no:string}>("/api/inventory/fba-plans",{
        method:"POST",body:JSON.stringify({
          from_warehouse_id:source.warehouse_id,to_warehouse_id:target.warehouse_id,store_id:"store-amz-"+site,
          carrier:carrier.trim(),channel_code:"SEA-"+site.toUpperCase(),planned_eta:eta,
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
      <label><span>SKU</span><select value={id||""} onChange={e=>{selectSku(e.target.value);setDestination("")}}>
        {codes.map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
      <label><span>计划发运件数</span><input type="number" min="1" value={qty} onChange={e=>setQty(e.target.value)}/></label>
      <label><span>起点仓</span><input disabled value={source?.warehouse_name||"无授权来源库存"}/></label>
      <label><span>目的仓</span><select value={target?.warehouse_id||""} onChange={e=>setDestination(e.target.value)}>
        {destinations.map(r=><option value={r.warehouse_id} key={r.warehouse_id}>{r.warehouse_name}</option>)}</select></label>
      <label className="sm:col-span-2"><span>物流渠道（同站点头程）</span><input disabled value={"SEA-"+site.toUpperCase()}/></label>
      <label><span>承运商</span><input value={carrier} onChange={e=>setCarrier(e.target.value)}/></label>
      <label><span>计划到货日期</span><input type="date" value={eta} onChange={e=>setEta(e.target.value)}/></label>
    </div>
    <div className="d-stats"><div>源仓可调<strong>{source?.available??0} 件</strong></div>
      <div>目的仓可用<strong>{target?.available??0} 件</strong></div><div>计划数量<strong>{qty||"—"} 件</strong></div></div>
    <p className="d-note">当前仅保存国内仓至 FBA 仓的调拨草稿。审核通过后锁库，实际发运后才计入在途。</p>
    {error&&<p role="alert">{error}</p>}
  </AccessibleModal>
}

export type TrackEvent={status:string;eta:string;note:string;exception:string};
export function TrackDialog({shipment,close,preview}:{
  shipment:string;close:()=>void;preview:(item:TrackEvent)=>void;
}){
  const [entry,update]=useState<TrackEvent>({status:"已揽收",eta:"",note:"",exception:""});
  return <AccessibleModal title={"录入头程轨迹节点 · "+shipment} onClose={close} footer={<>
    <Button variant="outline" onClick={close}>取消</Button>
    <Button disabled={!entry.note.trim()} onClick={()=>preview(entry)}>保存本页预览</Button>
  </>}>
    <div className="grid gap-4">
      <div className="d-note">{shipment} · 当前仅在本页预览轨迹，不更改仓库在途数量或后台 ETA，退出模块后清除。</div>
      <label><span>节点状态</span><select value={entry.status} onChange={e=>update({...entry,status:e.target.value})}>
        {["已揽收","干线起运","目的港清关","查验延误","预约派送","已到达目的仓"].map(x=><option key={x}>{x}</option>)}
      </select></label>
      <label><span>更新后头程 ETA（可选）</span><input type="date" value={entry.eta} onChange={e=>update({...entry,eta:e.target.value})}/></label>
      <label><span>地点 / 承运说明（必填）</span><textarea value={entry.note} onChange={e=>update({...entry,note:e.target.value})}/></label>
      <label><span>异常原因标记</span><input value={entry.exception} onChange={e=>update({...entry,exception:e.target.value})}/></label>
    </div>
  </AccessibleModal>
}
