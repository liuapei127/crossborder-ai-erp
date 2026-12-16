import { useEffect, useState } from "react";
import { Button } from "@/components/ui/primitives";
import { apiFetch, type ProcurementMeta } from "@/lib/api";
import { errorText, inputClass } from "./ui";

type Summary = { added:number; units:number; duplicates:number; skipped:number; through:string|null; confirmed:boolean; coverage_end?:string };
type Status = { enabled:boolean; state:"done"|"failed"|"retry"|"pending"|null; error?:string; attempts:number; updated:string|null; last:Summary|null };
const endpoint = "/api/procurement/sales-feed";
const states = {retry:"等待自动重试", done:"同步完成", failed:"同步失败，请检查渠道授权和店铺商品映射", pending:"等待平台生成报告"};

export function SalesFeed({stores, initial, refresh}:{
  stores: NonNullable<ProcurementMeta["stores"]>; initial?:string; refresh:()=>void;
}) {
  const [store,setStore] = useState(initial || stores[0]?.id || "");
  const [info,setInfo] = useState<Status>();
  const [tsv,setTsv] = useState("");
  const [result,setResult] = useState<Summary>();
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const [start,setStart] = useState("");
  const [end,setEnd] = useState("");
  async function retry() {
    setBusy(true); setError("");
    try {
      setInfo(await apiFetch<Status>(endpoint+"/retry?store_id="+encodeURIComponent(store),{method:"POST"}));
      refresh();
    } catch(e) {setError(errorText(e));}
    finally {setBusy(false);}
  }
  const [version,setVersion] = useState(0);
  useEffect(() => {
    if (!store) return;
    let current = true;
    apiFetch<Status>(endpoint+"?store_id="+encodeURIComponent(store))
      .then(data=>{ if(current) setInfo(data); })
      .catch(e=>{ if(current) setError(errorText(e)); });
    return ()=>{current=false;};
  },[store,version]);

  async function send(confirm:boolean) {
    setBusy(true); setError("");
    try {
      const data = await apiFetch<Summary>(endpoint, {method:"POST",body:JSON.stringify({store_id:store,tsv,confirm,coverage_start:start||null,coverage_end:end||null})});
      setResult(data);
      if(confirm) { setVersion(v=>v+1); refresh(); }
    } catch(e) { setResult(undefined); setError(errorText(e)); }
    finally { setBusy(false); }
  }
  async function read(file?:File) {
    setResult(undefined); setError(""); setTsv("");
    if(!file) return;
    setBusy(true);
    try {
      if(file.size>8*1024*1024) throw new Error("报告不能超过 8 MiB");
      setTsv(new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer()));
    } catch(e) { setError(errorText(e)); }
    finally { setBusy(false); }
  }
  return <details className="rounded-xl border border-slate-200 bg-white p-4 text-xs leading-5 text-slate-700">
    <summary className="cursor-pointer text-sm font-semibold text-indigo-800">Amazon 销量同步与导入</summary>
    <div className="mt-3 flex flex-wrap items-end gap-3">
      <label className="min-w-0">导入店铺<select className={inputClass+" block"} value={store} disabled={busy}
        onChange={e=>{setStore(e.target.value); setStart(""); setEnd(""); setTsv(""); setResult(undefined); setInfo(undefined); setError("");}}>
        {stores.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}
      </select></label>
      <Button size="sm" variant="outline" disabled={busy || !store} onClick={()=>{setError("");setVersion(v=>v+1);}}>刷新同步状态</Button>
    </div>
    {info && <div className="mt-2 rounded-lg bg-slate-50 p-3">
      <strong>{info.enabled ? "SP-API 已配置 · 每 6 小时请求近 30 天报告" : "本店未配置自动同步，可手动导入"}</strong>
      {info.state && <p>{states[info.state]} · {info.updated?.slice(0,19).replace("T"," ")} UTC</p>}
      {info.error && <p role="alert">{info.error} · 本轮失败 {info.attempts} 次</p>}
      {info.enabled && <Button size="sm" variant="outline" disabled={busy} onClick={retry}>补同步</Button>}
      {info.last && <p>上次导入新增 {info.last.added} 单 · 已发货样本截至 {info.last.through || "无有效日期"}</p>}
    </div>}
    <p className="my-2">选择 UTF-8 制表符分隔的全部订单报告，最多 8 MiB。只记录已发货明细，保留下单日期。已有订单核对一致后跳过。完整导出可填写覆盖期间，确认后按店铺记录已结束日期的零销量。筛选过的文件请留空。</p>
    <div className="flex flex-wrap items-center gap-3">
      <label>完整报告起日<input type="date" className={inputClass} value={start} disabled={busy}
        onChange={e=>{setStart(e.target.value);setResult(undefined);}}/></label>
      <label>完整报告止日<input type="date" className={inputClass} value={end} disabled={busy}
        onChange={e=>{setEnd(e.target.value);setResult(undefined);}}/></label>
      <input key={store} aria-label="Amazon 订单报告" className="w-full max-w-72" type="file" accept=".tsv,.txt" disabled={busy}
        onChange={e=>read(e.target.files?.[0])}/>
      <Button size="sm" variant="outline" disabled={!store||!tsv||busy} onClick={()=>send(false)}>预览报告</Button>
    </div>
    {error && <p role="alert" className="mt-2 text-rose-800">{error}</p>}
    {result && <div role="status" className="mt-3 space-y-2">
      <p>{result.confirmed?"已导入":"预计新增"} {result.added} 单 · {result.units} 件 · 重复 {result.duplicates} 单 · 跳过 {result.skipped} 行 · 样本截至 {result.through || "无有效日期"}</p>
      {!result.confirmed && (result.added>0 || result.coverage_end) && <Button size="sm" disabled={busy} onClick={()=>send(true)}>{result.coverage_end ? "确认订单及完整期间" : "确认写入销售订单"}</Button>}
    </div>}
  </details>;
}
