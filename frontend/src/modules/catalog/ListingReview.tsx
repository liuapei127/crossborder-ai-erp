import { useAgentStream } from "@/components/ai/AgentStream";
import {useEffect, useState} from 'react';
import {Check, Sparkles, Save, Ruler, Undo2} from 'lucide-react';
import {apiFetch,type AIScenarioResponse} from '@/lib/api';
import {Button, erpSelectClass, erpInputClass} from '@/components/ui/primitives';
import {AgentDialog} from '@/components/ai/AgentDialog';
import {useWorkspace} from '@/components/ui/WorkspaceContext';

export type Row={id:string;sku_code:string;store_id:string;store_code:string;asin:string;msku:string;version_label:string};
type Copy=Record<string,string>;
type Term={term:string;clicks:number;orders:number};
type Revision={id:string;status:string;version?:string;mine:boolean;author:string;reviewer?:string;created:string;
  expired:boolean;can_review:boolean;snapshot:Record<string,unknown>;field_refs?:Record<string,string[]>;original_suggestions?:Copy;reasons?:Copy;risks?:Copy;
  effective?:string;target:{before:Copy;version_label:string};changes:Copy;trace_id:string;refs:string[];
  observation?:{status:string;sales?:{start:string;until_exclusive:string;units:number|null;observed_days:number}[];
  search?:Term[];search_baseline?:Term[];feedback?:{returns:(number|null)[]}}};
export type ListingReport={target:{before:Copy};options:Record<string,string[]>;changes:Copy;reasons:Copy;refs:string[];links:string[];risks:Copy;field_refs:Record<string,string[]>};
const names:Copy={title:'标题',bullet_points:'五点描述',keywords:'后台关键词'};
export const rowLabel=(r:Row)=>[r.store_code,r.asin,r.msku,r.version_label].join(' · ');
export const rowParams=(r:Row)=>({listing_id:r.id,sku_code:r.sku_code,store_id:r.store_id,version_label:r.version_label,asin:r.asin,msku:r.msku});

export function Measurements({sku,reload}:{sku:{id:string;sku_code:string;specs?:{product_cm?:number[]}};reload:()=>Promise<void>}){
  const [dims,setDims]=useState(['','','']);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  async function save(){
    if(!window.confirm(`确认 ${sku.sku_code} 产品实测为 ${dims.join(' × ')} cm？此操作更新商品主档。`))return;
    setBusy(true);setError('');
    try{
      await apiFetch(`/api/catalog/skus/${sku.id}`,{method:'PATCH',body:JSON.stringify({specs:{product_cm:dims.map(Number)}})});
      setDims(['','','']);await reload();
    }catch(e){setError(String(e))}finally{setBusy(false)}
  }
  return <details className="p-3 text-sm"><summary><Ruler className="inline" size={16}/> 产品实测（非包装） · {sku.specs?.product_cm?.join(' × ')||'待补充'} cm</summary>
    <div className="my-2 grid grid-cols-3 gap-2">{['长','宽','高'].map((key,i)=><label key={key}>产品{key} cm
      <input className={erpInputClass+' w-full'} type="number" min="0.1" max="10000" step="0.01" value={dims[i]} onChange={e=>setDims(dims.map((v,j)=>i===j?e.target.value:v))}/>
    </label>)}</div>
    <Button disabled={busy||!dims.every(x=>Number(x)>=0.1&&Number(x)<=10000)} onClick={()=>void save()}><Save size={15}/>确认实测并更新主档</Button>
    {error&&<p role="alert">{error}</p>}
  </details>
}

export function ListingReview({rows,initial,close,reload}:{rows:Row[];initial?:string;close:()=>void;reload:()=>Promise<void>}){
  const [id,setId]=useState(initial || (rows.length===1?rows[0].id:''));
  const [dirty,setDirty]=useState(false);
  const [locked,setLocked]=useState(false);
  const row=rows.find(r=>r.id===id);
  return <AgentDialog title={'Agent 03 · Listing 修订 · '+(row?.sku_code||rows[0]?.sku_code||'暂无映射')} scenario="listing_optimization" dirty={dirty} locked={locked} onClose={close}>
    <select aria-label="选择 Listing" disabled={locked} className={erpSelectClass+' w-full max-w-full'} value={id} onChange={e=>{
      if(!dirty || window.confirm("切换 Listing 将丢弃未保存的修订，确认切换？")){setDirty(false);setId(e.target.value)}
    }}>
      <option value="">请选择店铺与 MSKU</option>
      {rows.map(r=><option value={r.id} key={r.id}>{rowLabel(r)}</option>)}
    </select>
    {row&&<Editor key={row.id+row.version_label} row={row} reload={reload} setDirty={setDirty} setLocked={setLocked}/>}
  </AgentDialog>;
}

function terms(items?:Term[]){return items?.map(r=>`${r.term} ${r.clicks} 点击 / ${r.orders} 单`).join('；')||'无记录'}

function Editor({row,reload,setDirty,setLocked}:{row:Row;reload:()=>Promise<void>;setDirty:(v:boolean)=>void;setLocked:(v:boolean)=>void}){
  const {go,user}=useWorkspace();
  const canEdit=user?.allowed_actions.includes('listing');
  const [history,setHistory]=useState<Revision[]>([]);
  const [refresh,setRefresh]=useState(0);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const stream = useAgentStream();
  const [question,setQuestion]=useState('买家提到尺寸不符，请核对规格、差评、竞品、广告搜索词与销量，优化标题和五点。');
  const [result,setResult]=useState<AIScenarioResponse>();
  const [selected,setSelected]=useState<string[]>([]);
  const [values,setValues]=useState<Copy>({});
  const path=`/api/catalog/listings/${row.id}/revisions`;
  const report=result?.listing_analysis;
  useEffect(()=>{
    let active=true;
    apiFetch<{items:Revision[]}>(path).then(r=>{if(active)setHistory(r.items)}).catch(e=>{if(active)setError(String(e))});
    return ()=>{active=false};
  },[path,refresh]);
  async function act(task:()=>Promise<void>){
    if(task!==analyse)setLocked(true);
    setBusy(true);setError('');
    try{await task()}catch(e){setError(String(e))}finally{setBusy(false);setLocked(false)}
  }
  async function analyse(){
    setResult(undefined);setSelected([]);
    const next=await stream.run('listing_optimization',{...rowParams(row),question});
    if(!next.listing_analysis)throw Error('服务版本不匹配');
    setValues(next.listing_analysis.changes);setResult(next);
  }
  async function save(){
    const changes=Object.fromEntries(selected.map(k=>[k,values[k]]));
    await apiFetch(path,{method:'POST',body:JSON.stringify({trace_id:result?.trace_id,changes})});
    setDirty(false);setSelected([]);setRefresh(x=>x+1);
  }
  async function decide(id:string,action:string){
    if(!window.confirm(action==='confirm'?'确认仅将所列字段写入本地 ERP？不发布到平台。':'确认取消此待审版本？'))return;
    await apiFetch(`${path}/${id}/${action}`,{method:'POST'});
    setRefresh(x=>x+1);if(action==='confirm')await reload();
  }
  return <section aria-label="文案复核" className="min-w-0 space-y-3 py-3 text-sm leading-6 text-slate-700 [overflow-wrap:anywhere]">
    <p>演示数据 · {rowLabel(row)}</p>
    <textarea className={erpInputClass+' w-full min-h-16'} aria-label="调查重点" disabled={busy} value={question} onChange={e=>{setQuestion(e.target.value);setResult(undefined)}}/>
    <Button disabled={busy} onClick={()=>void act(analyse)}><Sparkles size={15}/>{busy?'处理中…':'诊断与改写'}</Button>
    {stream.preview}
    {result&&report&&<>
      <p className="text-xs text-slate-500">{result.model_used} · {result.trace_id}</p>
      {result.findings.map((f,i)=><div key={i}><b className={f.severity==='high'?'text-amber-800':'text-slate-900'}>{f.severity==='high'?'优先核对 · ':''}{f.title}</b> {f.detail} <small>[{f.evidence_ids?.join(', ')}]</small></div>)}
      <p className="text-xs text-slate-500">{result.limitations.join(' · ')}</p>
      <details><summary>业务证据与取证记录</summary>{result.evidence.map(e=><p key={e.metric}>{e.metric} · {JSON.stringify(e.value)}</p>)}{result.graph_trace.map(s=><p key={s.node}>{s.node} · {s.summary}</p>)}</details>
      {report.links.includes('ads')&&<button className="v-link" onClick={()=>go('ads','keywords',`${row.store_id}|${row.sku_code}`)}>查看本站搜索词 ↗</button>}
      {Object.keys(values).map(k=><div key={k} className="border-t pt-3">
        <label className="flex items-center gap-2 font-semibold"><input type="checkbox" disabled={!canEdit||busy} checked={selected.includes(k)} onChange={e=>setSelected(e.target.checked?[...selected,k]:selected.filter(x=>x!==k))}/>{names[k]}</label>
        <p className="text-xs text-slate-600">{report.reasons[k]} [{(report.field_refs?.[k]||report.refs).join(', ')}]</p>
        <p className="text-xs text-amber-800">{report.risks?.[k]}</p>
        {values[k]!==report.changes[k]&&<button className="v-link" onClick={()=>setValues({...values,[k]:report.changes[k]})}><Undo2 size={14}/>恢复建议</button>}
        <div className="grid gap-2 py-2 sm:grid-cols-2">
          <div className="whitespace-pre-line bg-slate-50 p-2">原文 · {report.target.before[k]||'空'}</div>
          <textarea aria-label={'建议'+names[k]} className="w-full rounded border p-2" rows={k==='bullet_points'?8:3} disabled={!canEdit||busy} value={values[k]} onChange={e=>{setDirty(true);setValues({...values,[k]:e.target.value})}}/>
        </div>
        <details><summary>可用表达 · {k==='title'?'任选一条':k==='keywords'?'空格分词':'每行一句，可调整顺序'}</summary>{report.options[k].map(v=><p key={v}>{v}</p>)}</details>
      </div>)}
      {canEdit?<Button disabled={!selected.length||busy||selected.some(k=>values[k]===report.target.before[k])} onClick={()=>void act(save)}><Save size={15}/>保存待复核版本</Button>:<p>当前身份只读</p>}
    </>}
    {error&&<p role="alert" className="text-red-700">{error} <button onClick={()=>void reload()}>刷新商品</button></p>}
    <div className="flex justify-between border-t pt-3"><b>版本与复盘 · {history.length}</b><button className="v-link" onClick={()=>setRefresh(x=>x+1)}>刷新记录</button></div>
    {history.map(r=><details key={r.id} open={r.status==='pending_approval'}>
      <summary>{r.target.version_label} → {r.version||(r.status==='rejected'?'已取消':'待复核')} · {r.author} · {r.created.slice(0,16)}</summary>
      <p>{r.trace_id} · 依据 {r.refs.join(', ')} · {r.reviewer||'待另一位运营复核'}</p>
      <details><summary>保存时证据</summary>{Object.entries(r.snapshot||{}).map(([k,v])=><p key={k}>{k} · {JSON.stringify(v)}</p>)}
        {!r.field_refs&&<p>旧版无逐字段快照</p>}
        {Object.keys(r.changes).map(k=><div key={k}><b>{names[k]}</b> {r.reasons?.[k]} [{r.field_refs?.[k]?.join(', ')}] {r.risks?.[k]}
          {r.original_suggestions?.[k]&&r.original_suggestions[k]!==r.changes[k]&&<p className="whitespace-pre-line">人工改稿前：{r.original_suggestions[k]}</p>}</div>)}
      </details>
      {Object.entries(r.changes).map(([key,value])=><div key={key} className="whitespace-pre-line py-1"><b>{names[key]}</b><p className="text-slate-500">{r.target.before[key]||'空'}</p><p className="text-teal-800">→ {value}</p></div>)}
      {canEdit&&r.status==='pending_approval'&&<div className="flex flex-wrap gap-2">
        {r.expired||!r.can_review?<p>{r.expired?'草稿已过期':'版本、证据权限或协议变化'}，请重新诊断</p>:!r.mine&&<Button disabled={busy} onClick={()=>void act(()=>decide(r.id,'confirm'))}><Check size={15}/>复核并写入 ERP</Button>}
        <Button disabled={busy} variant="outline" onClick={()=>void act(()=>decide(r.id,'cancel'))}>取消版本</Button></div>}
      {r.observation&&<><p>{r.effective} · {r.observation.status} · 仅本地生效，无平台上线或因果证据。按 UTC 排除生效日。</p>
        {r.observation.sales?.map((s,i)=><p key={s.start}>{i?'后':'前'} 7 日 · {s.start} 起 · 销量 {s.units??'未知'}，有单 {s.observed_days} 天，退货申请 {r.observation?.feedback?.returns[i]??'未知'}</p>)}
        {r.observation.search&&<p>搜索词快照（无日期，不作分期）<br/>生效时：{terms(r.observation.search_baseline)}<br/>当前：{terms(r.observation.search)}</p>}</>}
    </details>)}
  </section>
}
