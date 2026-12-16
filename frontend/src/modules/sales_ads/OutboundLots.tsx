import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { erpInputClass } from "@/components/ui/primitives";

type Batch = { batch_no:string; received_date:string; remaining:number; resale_available?:number };
type Stock = { available:number; unbatched_available:number; items:Batch[] };

export function useOutboundLots(order:string|undefined, line:string, warehouse:string, qty:number, userVersion:number) {
  const [refresh,setRefresh] = useState(0);
  const [loaded,setLoaded] = useState<{scope:string; stock?:Stock; error?:string}>();
  const [counts,setCounts] = useState<Record<string,string>>({});
  const [resales,setResales] = useState<Record<string,string>>({});
  const [scans,setScans] = useState<Record<string,string>>({});
  const [loose,setLoose] = useState("");
  const [filter,setFilter] = useState("");
  const query = new URLSearchParams({order_item_id:line,warehouse_id:warehouse});
  const url = order && line && warehouse ? "/api/sales-ads/orders/"+encodeURIComponent(order)+"/outbound-lots?"+query : "";
  const scope = JSON.stringify([url,userVersion,refresh]);
  useEffect(()=>{
    setLoaded(undefined);
    setCounts({});
    setScans({});
    setResales({});
    setLoose("");
    setFilter("");
    if (!url) return;
    const abort = new AbortController();
    apiFetch<Stock>(url,{signal:abort.signal}).then(stock=>{
      if (!abort.signal.aborted) setLoaded({scope,stock});
    }).catch(e=>{
      if (!abort.signal.aborted) setLoaded({scope,error:e.message || "批次查询失败"});
    });
    return ()=>abort.abort();
  },[scope,url]);

  const current = loaded?.scope===scope ? loaded : undefined;
  const stock = current?.stock;
  const batches = stock?.items ?? [];
  const picks = batches.map(b=>{
    const resale_qty = Number(resales[b.batch_no]||0);
    return {batch_no:b.batch_no, qty:Number(counts[b.batch_no]||0)+resale_qty, resale_qty};
  });
  const unbatched = batches.length ? Number(loose || 0) : qty;
  const selected = picks.filter(p=>p.qty>0).map(p=>({...p,
    serial_numbers:(scans[p.batch_no]||"").split(/\s+/).filter(Boolean)}));
  const serials = selected.flatMap(p=>p.serial_numbers);
  const validSerials = serials.length<=200 && new Set(serials).size===serials.length &&
    serials.every(s=>/^[A-Za-z0-9][A-Za-z0-9._:/-]{3,63}$/.test(s)) &&
    selected.every(p=>(!p.resale_qty&&!p.serial_numbers.length)||p.serial_numbers.length===p.qty);
  const total = picks.reduce((n,p)=>n+p.qty,unbatched);
  const valid = validSerials && !!stock && Number.isInteger(qty) && qty>0 && qty<=stock.available &&
    picks.every((p,i)=>Number.isInteger(p.resale_qty) && p.resale_qty>=0 && p.resale_qty<=(batches[i].resale_available??0)
      && Number.isInteger(p.qty) && p.qty>=p.resale_qty && p.qty-p.resale_qty<=batches[i].remaining) &&
    selected.length<=32 && Number.isInteger(unbatched) && unbatched>=0 &&
    unbatched<=stock.unbatched_available && total===qty;
  return {stock, scans, validSerials, setScan:(key:string,value:string)=>setScans(s=>({...s,[key]:value})),
    filter, setFilter, error:current?.error, url, reload:()=>setRefresh(n=>n+1), counts, loose,
    resales, setLoose, total, valid, qty,
    setCount:(key:string,value:string,returned=false)=>{
      (returned?setResales:setCounts)(c=>({...c,[key]:value}));
      setScans(s=>({...s,[key]:""}));
    },
    payload:{batch_allocations:selected,unbatched_qty:unbatched}};
}

export function OutboundLots({lots,busy}:{lots:ReturnType<typeof useOutboundLots>;busy:boolean}) {
  const {stock, qty} = lots;
  const rows = stock?.items.filter(b=>b.batch_no.toLowerCase().includes(lots.filter.trim().toLowerCase())) ?? [];
  const picks = lots.payload.batch_allocations;
  const hasResale = picks.some(p=>p.resale_qty>0);
  const split = {display:"grid", gridTemplateColumns:"minmax(0,1fr) 5rem"};
  if (!lots.url) return <p>选择仓库后核对批次。</p>;
  return <fieldset disabled={busy} className="min-w-0 rounded-lg border border-slate-200 bg-slate-50 p-3">
    <div className="flex flex-wrap items-center gap-2">
      <strong>实物出库批次</strong>
      {stock && <span>可用 {stock.available} 件</span>}
      <button type="button" className="v-link ml-auto" onClick={lots.reload}>刷新批次</button>
    </div>
    {lots.error ? <p role="alert" className="mt-2 text-rose-700">{lots.error}</p> :
     !stock ? <p role="status">正在查询当前商品和仓库…</p> :
     !stock.items.length ? <p className="mt-2 text-slate-600">无可选采购批次，按无批号库存出库。无法确认供应商。</p> : <>
      <p className="my-2 text-slate-600">按拣货标签填写各批件数，未使用的批次留空。可拆批，最多选 32 批。</p>
      {stock.items.length>5 && <input type="search" aria-label="查找采购批号" placeholder="输入批号定位，已填件数保留"
        value={lots.filter} onChange={e=>lots.setFilter(e.target.value)}/>}
      <div className="max-h-48 overflow-y-auto p-1">
        {!rows.length && <p role="status">本仓没有匹配的批号。</p>}
        {rows.map(batch=><div key={batch.batch_no}
          style={split} className="items-center gap-2 border-t border-slate-200 py-2">
          <span className="min-w-0 break-all"><b>{batch.batch_no}</b><br/>{batch.received_date} 入库 · 采购余 {batch.remaining} 件</span>
          <input className={erpInputClass+" w-20 shrink-0"} type="number" aria-label={batch.batch_no+" 出库件数"}
            disabled={!batch.remaining} min={0} max={batch.remaining} placeholder="0" value={lots.counts[batch.batch_no]??""}
            onChange={e=>lots.setCount(batch.batch_no,e.target.value)}/>
          {!!batch.resale_available && <>
            <span className="text-emerald-800"><b>原序列号复售</b><br/>退回良品可选 {batch.resale_available} 件</span>
            <input className={erpInputClass} type="number" aria-label={batch.batch_no+" 复售件数"}
              min={0} max={batch.resale_available} placeholder="0" value={lots.resales[batch.batch_no]??""}
              onChange={e=>lots.setCount(batch.batch_no,e.target.value,true)}/>
          </>}
        </div>)}
      </div>
      {stock.unbatched_available>0 && <div style={split} className="items-center gap-2 border-t border-slate-200 py-2">
        <span>无批号库存 · 可选 {stock.unbatched_available} 件<br/>这部分无法确认供应商</span>
        <input className={erpInputClass+" w-20 shrink-0"} type="number" min={0} max={stock.unbatched_available}
          aria-label="无批号出库件数" placeholder="0" value={lots.loose} onChange={e=>lots.setLoose(e.target.value)}/>
      </div>}
      {picks.length>0 && <p className="my-1 break-all text-slate-600">
        已选 {picks.map(p=>p.batch_no+" × "+p.qty+(p.resale_qty?"（含复售 "+p.resale_qty+" 件）":"")).join("、")}
        {lots.payload.unbatched_qty>0 && "、无批号 × "+lots.payload.unbatched_qty}
      </p>}
      {picks.length>0 && <details key={String(hasResale)} open={hasResale} className="my-2">
        <summary className="cursor-pointer font-medium">{hasResale?"核对复售原序列号":"登记出库序列号（可选）"}</summary>
        <p>{hasResale?"含复售的批次须逐件扫描原序列号。采购件与复售件分开计数，每行一件，改数量后须重扫。":"按批次逐件扫描，每行一件。留空的批次无法按序列号核对退件。"}</p>
        <div className="max-h-52 overflow-y-auto p-1">
          {picks.map(p=><label key={p.batch_no}>{p.batch_no} · {p.serial_numbers.length} / {p.qty} 件
            <textarea rows={2} aria-label={p.batch_no+" 序列号"} autoComplete="off" spellCheck={false}
              value={lots.scans[p.batch_no]||""} onChange={e=>lots.setScan(p.batch_no,e.target.value)}/>
          </label>)}
        </div>
      </details>}
      {!lots.validSerials && <p role="alert" className="text-rose-700">登记批次须每件一个序列号，区分大小写，4–64 位，不可重复。单次最多 200 件。</p>}
      <p role="status" className={lots.valid?"text-emerald-700":"text-amber-800"}>
        已分配 {lots.total} / {qty} 件{!lots.valid && " · 请核对分配总数和各批余量"}</p>
    </>}
    {stock && qty>stock.available && <p role="alert" className="text-rose-700">本仓可用库存不足。</p>}
  </fieldset>;
}
