import { useState } from "react";
import { apiFetch } from "@/lib/api";
import { AccessibleModal, Button, erpInputClass } from "@/components/ui/primitives";

type ReturnRef = { id:string; return_no:string };
type Scan = { serial_no:string; batch_no:string };
const buckets = ["sellable","damaged","hold"];
const names = ["良品","次品","待检"];

export function LabelRegistration({row, close, saved}:{
  row: ReturnRef; close:()=>void; saved:(text:string)=>void;
}) {
  const [carrier,setCarrier] = useState("");
  const [tracking,setTracking] = useState("");
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  async function save() {
    setBusy(true);
    setError("");
    try {
      await apiFetch("/api/finance-rma/returns/"+row.id+"/tracking",{
        method:"POST",body:JSON.stringify({carrier:carrier.trim(),tracking_no:tracking.trim()})
      });
      saved(row.return_no+" 已登记退件标签，收货时请独立扫描面单。");
    } catch (e) {
      setError(e instanceof Error ? e.message : "登记失败");
    } finally { setBusy(false); }
  }
  return <AccessibleModal title={"登记退件标签 · "+row.return_no} onClose={()=>{if (!busy) close();}}
    maxWidth="max-w-md" subtitle="一单多包时，逐包登记并质检。更换当前面单不会改写此前的收货凭证。"
    footer={<><Button variant="outline" disabled={busy} onClick={close}>取消</Button>
      <Button disabled={busy||!carrier.trim()||!tracking.trim()} onClick={()=>void save()}>保存退件标签</Button></>}>
    <label>退件承运商<input className={erpInputClass} maxLength={64} value={carrier}
      onChange={e=>setCarrier(e.target.value)}/></label>
    <label className="mt-3">退件面单号<input className={erpInputClass} autoComplete="off" maxLength={80}
      value={tracking} onChange={e=>setTracking(e.target.value)}/></label>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </AccessibleModal>;
}

export function useReturnScan(counts:number[]) {
  const [on,setOn] = useState(false);
  const [tracking,setTracking] = useState("");
  const [scans,setScans] = useState<Record<string, Scan>>({});
  const total = counts.reduce((sum,c)=>sum+c,0);
  const rows = on && total<=100 && counts.every(c=>Number.isInteger(c)&&c>=0)
    ? counts.flatMap((count,i)=>Array.from({length:count},(_,j)=>{
      const key = i+"-"+j;
      return {key,name:names[i]+" "+(j+1),bucket:buckets[i],serial_no:scans[key]?.serial_no??"",
        batch_no:scans[key]?.batch_no??""};
    })) : [];
  const items = rows.map(r=>({bucket:r.bucket,serial_no:r.serial_no.trim()||null,batch_no:r.batch_no.trim()||null}));
  const serials = items.flatMap(i=>i.serial_no?[i.serial_no]:[]);
  const valid = !on || (!!tracking.trim() && total>0 && total<=100 && items.every(i=>i.serial_no||i.batch_no)
    && serials.every(s=>/^[A-Za-z0-9][A-Za-z0-9._:/-]{3,63}$/.test(s)) && new Set(serials).size===serials.length);
  return {on,setOn,valid,tracking,setTracking,rows,total,
    clear:()=>setScans({}), set:(key:string,v:Scan)=>setScans(old=>({...old,[key]:v})),
    payload:on?{return_scan:{tracking_no:tracking.trim(),items}}:{}};
}

export function ReturnScanFields({scan,busy}:{scan:ReturnType<typeof useReturnScan>;busy:boolean}) {
  return <fieldset disabled={busy} className="my-3 min-w-0 rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm">
    <label><input type="checkbox" checked={scan.on} onChange={e=>scan.setOn(e.target.checked)}/> 核对退件标签和序列号</label>
    {!scan.on ? <p className="mt-1 text-xs text-slate-600">未核验时仅登记质检数量，无法确认退件批次。</p> : <>
      <p className="my-2 text-xs text-slate-600">先在售后登记面单，再按实物逐件扫描。只有批号时保留为候选。修改数量将清空逐件记录。</p>
      <label>实收面单号<input className={erpInputClass} value={scan.tracking} autoComplete="off"
        maxLength={80} onChange={e=>scan.setTracking(e.target.value)}/></label>
      <div className="max-h-60 overflow-y-auto p-1">
        {scan.rows.map(r=><div key={r.key} className="my-2 border-t border-slate-200 pt-2">
          <strong>{r.name}</strong>
          <label>商品序列号<input className={erpInputClass} aria-label={r.name+" 序列号"} autoComplete="off"
            maxLength={64} value={r.serial_no} onChange={e=>scan.set(r.key,{serial_no:e.target.value,batch_no:r.batch_no})}/></label>
          <label>实物批号<input className={erpInputClass} aria-label={r.name+" 实物批号"} autoComplete="off"
            maxLength={64} value={r.batch_no} onChange={e=>scan.set(r.key,{serial_no:r.serial_no,batch_no:e.target.value})}/></label>
        </div>)}
      </div>
      {!scan.valid && <p role="status" className="text-xs text-amber-800">{scan.total>100?"每次最多核验 100 件，请分次入库。":
        "请填写面单，每件至少一项标识。序列号区分大小写，4–64 位且不能重复。"}</p>}
    </>}
  </fieldset>;
}
