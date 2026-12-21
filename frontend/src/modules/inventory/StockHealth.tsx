import { useAgentStream } from "@/components/ai/AgentStream";
import { type AIScenarioResponse, type UserProfile } from '@/lib/api';
import { useState } from 'react';
import { DiagnosisReport } from '@/components/ai/DiagnosisReport';
import { ArrowRight, ClipboardCheck, Truck, PackageSearch } from 'lucide-react';

type Move = {source:string; code:string; qty:number; eta:string; late:boolean; bridge:number; residual:number};
type Row = {
  id:string; sku_code:string; sku_id:string; warehouse_id:string; warehouse_code:string; stock_pool:string;
  on_hand:number; available:number; reserved:number; inspection_hold:number; damaged:number; inbound:number;
  cover:number|null; daily:number|null; risk_date:string|null; priority:string; reason:string; review:string;
  samples:{store:string; through:string|null; status:string; missing:string[]}[];
  sales:Record<string,number>; days:Record<string,number>; safety:number; target:number[]|null; gap:number|null;
  issues:string[]; unknown:number; loose:number|null; resale:number|null; aged:number;
  batches:{no:string; received:string; band:string; qty:number}[];
  events:{ref:string; qty:number; eta:string|null; reason:string}[]; moves:Move[];
  options:[string,number,number|null,string][]; capital?:Record<string,string>; priced?:number; unpriced?:number;
};
export type StockResult = {stock_health?:{rows:Row[]; window:number}};

function CrossCheck({row,profile,windowDays,asOf}:{row:Row;profile?:UserProfile|null;windowDays:number;asOf:string}) {
  const stream = useAgentStream();
  const [busy,setBusy] = useState(false);
  const [text,setText] = useState('');
  async function check(scenario:'logistics_eta_risk'|'smart_replenishment') {
    setBusy(true);
    setText('');
    try {
      const response = await stream.run(scenario, {sku_code:row.sku_code,warehouse_id:row.warehouse_id,
        sales_window_days:windowDays,
        ...(scenario==='smart_replenishment' ? {mode:'diagnose'} : {extra:{as_of:asOf}})});
      setText(`${response.summary} · ${response.trace_id}`);
    } catch (error) {
      setText(error instanceof Error ? error.message : '联查失败，请重试');
    } finally {setBusy(false)}
  }
  return <div className="flex flex-wrap gap-3 text-indigo-700">
    {profile?.allowed_modules.includes('logistics') && <button disabled={busy} onClick={()=>check('logistics_eta_risk')}><Truck className="inline" size={15}/> 07 物流复核</button>}
    {profile?.can_view_cost && profile.can_view_money && profile.allowed_modules.includes('procurement') &&
      <button disabled={busy} onClick={()=>check('smart_replenishment')}><PackageSearch className="inline" size={15}/> 12 补货诊断</button>}
    {busy && stream.preview ? stream.preview : <span role="status">{busy?'正在联查…':text}</span>}
  </div>;
}

export function StockHealth({result, qc, plan, profile, windowDays}:{result:AIScenarioResponse & StockResult;
  profile?:UserProfile|null; windowDays:number;
  qc?:(r:Row)=>void; plan?:(r:Row,m:Move)=>void}) {
  const [sku,setSku] = useState('');
  const rows = result.stock_health?.rows ?? [];
  return <DiagnosisReport result={result} detailLabel="分仓风险排行" overview={()=> <>
    <div className="diagnosis-stats">
      <div>商品种类<b>{new Set(rows.map(r=>r.sku_code)).size}</b></div>
      <div>商品仓位组合<b>{rows.length}</b></div>
      <div>存在缺口<b>{rows.filter(r=>r.gap!=null && r.gap>0).length}</b></div>
      <div>缺口待核<b>{rows.filter(r=>r.gap==null).length}</b></div>
    </div>
    {rows.slice(0,3).map(r=><p key={r.id}>{r.priority} · {r.sku_code} / {r.warehouse_code}　{r.reason} · 可售 {r.available} 件</p>)}
  </>}>
  <section aria-label="分仓风险排行" className="min-w-0 bg-white p-4 text-sm leading-6 [overflow-wrap:anywhere]">
    <h3 className="font-semibold">分仓风险排行 · {result.data_as_of}</h3>
    <label>同款对比 <select aria-label="同款对比" value={sku} onChange={e=>setSku(e.target.value)}>
      <option value="">全部 SKU</option>{[...new Set(rows.map(r=>r.sku_code))].map(s=><option key={s}>{s}</option>)}
    </select></label>
    {rows.map((r,i)=>sku && sku!==r.sku_code ? null : <details className="border-b border-gray-200 py-2" key={r.id}>
      <summary className="cursor-pointer"><b>E{i+1} · {r.priority}　{r.sku_code} / {r.warehouse_code}</b>　{r.reason}　可售 {r.available}　覆盖 {r.cover??'—'} 天　缺口 {r.gap??'—'}</summary>
      <div className="py-2">
        <p>{r.stock_pool}　在库 {r.on_hand} − 锁定 {r.reserved} − 次品 {r.damaged} − 待检 {r.inspection_hold} ＝ {r.available} 件 · 在途 {r.inbound}</p>
        <p className="text-amber-800">{r.issues.join('；')}</p>
        {r.samples.map(s=><p key={s.store}>{s.store} 截至 {s.through??'未知'} · {s.status} {s.missing.length ? `缺日 ${s.missing.join('、')}` : ''}</p>)}
        <p>{[7,14,30].map(n=>`${n}天：${r.days[n]?r.sales[n]:'—'} 件（样本 ${r.days[n]??0} 天）`).join(' / ')}</p>
        <p>日均 {r.daily??'—'} · 现货风险日 {r.risk_date??'—'} · 安全量 {r.safety} · 目标 {r.target?.join(' 至 ')??'—'} 件</p>
        {r.events.map((e,j)=><p key={j}>07 供给 · {e.ref} {e.qty} 件 · {e.eta??'未定'} · {e.reason}</p>)}
        <h4 className="font-semibold mt-2">批次余量与退件</h4>
        <p>超过 90 天 {r.aged} · 库龄未知 {r.unknown}（含无批号 {r.loose??'待核'}、09 复售 {r.resale??'待核'}）</p>
        {r.batches.map(b=><p key={b.no}>{b.no} · {b.received} 入库 · {b.band} 天 · 余 {b.qty} 件</p>)}
        {r.capital && <p>含运费成本占用 {Object.entries(r.capital).map(([c,v])=>`${c} ${v}`).join(' / ')||'待核价'} · 已核 {r.priced} 件，未计 {r.unpriced} 件</p>}
        <h4 className="font-semibold mt-2">处置试算 · {r.review} 复查</h4>
        {r.options.map(([name,qty,gap,note])=><p key={name}>{name} {qty} 件 · 余缺 {gap??'—'} · {note}</p>)}
        {r.moves.map(m=><p key={m.source}>{m.code} 调入 {m.qty} 件，预计 {m.eta}，{m.late?'晚于现货耗尽，':''}到货前缺 {m.bridge}，到货后目标余缺 {m.residual}。
          {plan && <button className="text-indigo-700" onClick={()=>plan(r,m)}>调拨复核 <ArrowRight className="inline" size={14}/></button>}</p>)}
        {qc && r.inspection_hold>0 && <button className="text-indigo-700" onClick={()=>qc(r)}><ClipboardCheck className="inline" size={14}/> 查看质检</button>}
        <CrossCheck row={r} profile={profile} windowDays={windowDays} asOf={result.data_as_of}/>
      </div>
    </details>)}
  </section></DiagnosisReport>;
}
