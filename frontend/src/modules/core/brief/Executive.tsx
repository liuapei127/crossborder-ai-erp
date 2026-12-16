import {useEffect,useRef,useState} from 'react';
import {ArrowUpRight,MessageCircle,RefreshCw,Send} from 'lucide-react';
import {Button,erpInputClass} from '@/components/ui/primitives';
import {apiFetch,type AIScenarioResponse,type BriefIssue,type ExecutiveBrief,type NavModuleKey,type UserProfile} from '@/lib/api';

const destinations:Record<string,NavModuleKey>={stock:'inventory',eta:'logistics',sales:'sales',quality:'rma',profit:'finance',ads:'ads'};
type Props={profile:UserProfile;ask?:(prompt:string)=>void;go?:(m:NavModuleKey,tab?:string,ref?:string)=>void};

export function Executive({profile,ask,go}:Props){
  const [reports,setReports]=useState<ExecutiveBrief[]>([]);
  const [report,setReport]=useState<ExecutiveBrief>();
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState('');
  const [filters,setFilters]=useState({store:'',sku:'',days:7,end:''});
  const request=useRef<AbortController|null>(null);
  function cancel(){ request.current?.abort(); setBusy(false); setMessage(''); }
  function change(patch:Partial<typeof filters>){cancel();setFilters({...filters,...patch});setReport(undefined)}
  function show(r?:ExecutiveBrief){
    setReport(r);
    if(r)setFilters({sku:r.filters.sku_code||'',store:r.filters.store_id||'',days:r.days,end:r.filters.as_of||''});
  }
  async function load(refresh=false,issue?:BriefIssue){
    cancel();
    const controller=new AbortController(); request.current=controller;
    const signal=controller.signal;
    setBusy(true);
    try{
      if(issue&&report){
        await apiFetch('/api/ai/briefs/'+report.id+'/'+issue.id+'/confirm',{method:'POST',signal});
        if(!signal.aborted)setMessage('已创建整改单，刷新晨报可查看进度');
      }else if(refresh){
        const response=await apiFetch<AIScenarioResponse>('/api/ai/scenarios/morning_brief',{method:'POST',signal,body:JSON.stringify({store_id:filters.store.trim()||undefined,sku_code:filters.sku.trim()||undefined,sales_window_days:filters.days,extra:{as_of:filters.end||undefined}})});
        const r=response.executive_brief;
        if(!r)throw Error('未取得晨报');
        if(!signal.aborted){show(r);setReports(old=>[r,...old.filter(x=>x.id!==r.id)])}
      }else{
        const history=await apiFetch<ExecutiveBrief[]>('/api/ai/briefs',{signal});
        if(!signal.aborted){setReports(history);show(history[0])}
      }
    }catch(e){if(!signal.aborted)setMessage(e instanceof Error?e.message:'晨报加载失败')}
    finally{if(!signal.aborted)setBusy(false)}
  }
  useEffect(()=>{void load();return ()=>request.current?.abort()},[]);
  function item(i:BriefIssue){
    const dest=destinations[i.source];
    return <details key={i.id} className="border-t border-slate-200 py-2">
      <summary className="cursor-pointer"><b>{i.priority} · {i.risk}</b>　{i.store} / {i.sku}　{i.trend} · {i.owner}
        <p className="mt-1 font-medium">{i.action}　<span className="font-normal text-slate-600">{i.reason}</span></p>
        <p>{i.text} {i.currency}</p>
      </summary>
      <p className="my-2">首次 {i.first} · 复核：{i.review}</p>
      {report?.rows.filter(r=>i.refs.includes(r.id)).map(row)}
      <div className="mt-2 flex flex-wrap gap-2">
        {ask&&<Button variant="outline" size="sm" onClick={()=>ask('晨报 '+i.store+' '+i.sku+' 近'+report?.days+'天：请重新查询最新数据，核实'+i.risk+'，有哪些反证？')}><MessageCircle size={14}/>追问最新证据</Button>}
        {go&&profile.allowed_modules.includes(dest)&&<Button variant="outline" size="sm" onClick={()=>go(dest,undefined,i.sku)}><ArrowUpRight size={14}/>打开业务页</Button>}
        {profile.role==='pm'&&profile.allowed_actions.includes('coordinate')&&!i.stale&&!report?.filters.as_of&&<Button size="sm" disabled={busy} onClick={()=>{if(window.confirm('确认发起 '+i.store+' '+i.sku+' 整改，交运营和采购复核？'))void load(false,i)}}><Send size={14}/>确认交办</Button>}
      </div>
    </details>
  }
  function row(r:ExecutiveBrief['rows'][number]){return <p key={r.id} className="py-1 tabular-nums">{r.date||'日期未知'} {r.stale?'· 已过期':''} · {r.store} {r.sku} · {r.object} · {r.text} {r.currency} <small>#{r.id}</small></p>}
  return <section id="executive-brief" aria-label="经营晨报" className="mb-4 min-w-0 scroll-mt-28 rounded-xl border border-slate-200 bg-white p-4 text-xs leading-5 text-slate-800 [overflow-wrap:anywhere]">
    <div className="mb-3 flex flex-wrap items-center gap-2"><h2 className="mr-auto text-base font-semibold">经营晨报 · 演示数据</h2>
      <select aria-label="历史晨报" className={erpInputClass+' max-w-full sm:max-w-80'} value={report?.id||''} onChange={e=>{cancel();show(reports.find(r=>r.id===e.target.value))}}>
        <option value="">{reports.length?'选择归档':'暂无历史'}</option>
        {reports.map(r=><option key={r.id} value={r.id}>{r.generated.slice(0,19).replace('T',' ')} · {r.filters.store_id||'授权范围'} {r.filters.sku_code} · {r.days}天</option>)}
      </select>
    </div>
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <input aria-label="晨报店铺" className={erpInputClass+' max-w-40'} placeholder="店铺 ID · 全部授权" value={filters.store} onChange={e=>change({store:e.target.value})}/>
      <input aria-label="晨报商品" className={erpInputClass+' max-w-40'} placeholder="内部 SKU" value={filters.sku} onChange={e=>change({sku:e.target.value})}/>
      <select className={erpInputClass+' max-w-24'} aria-label="等长窗口" value={filters.days} onChange={e=>change({days:Number(e.target.value)})}>{[7,14,30].map(d=><option key={d} value={d}>{d} 天</option>)}</select>
      <input className={erpInputClass+' max-w-40'} aria-label="业务截止日" type="date" value={filters.end} onChange={e=>change({end:e.target.value})}/>
      <Button disabled={busy} onClick={()=>void load(true)}><RefreshCw size={14}/>{busy?'查询中…':'生成晨报'}</Button>
    </div>
    {message&&<p role="status">{message}</p>}
    {report&&<><p className="mb-2 text-slate-600">{report.status} · 最新业务日 {report.cutoff||'未知'} · {report.zone} · {report.model} · 贡献利润未扣头程、仓储和管理费用</p>
      {!report.issues.length&&<p>{report.status==='完成'?'未发现异常':'证据不足，暂不能排除异常'}</p>}
      {report.issues.slice(0,3).map(item)}
      {report.issues.length>3&&<details><summary className="cursor-pointer">另有 {report.issues.length-3} 项关注</summary>{report.issues.slice(3).map(item)}</details>}
      {report.review.map((r,n)=><p key={n}>{r.store} {r.sku} · {r.risk} · {r.result}</p>)}
      {report.rows.filter(r=>r.source==='progress').map(row)}
      <details className="border-t border-slate-200 pt-2"><summary className="cursor-pointer">全部凭证与调查记录 · {report.rows.length}</summary>{report.rows.map(row)}{report.log.map((l,n)=><p key={n}>{l.node} · {l.status} · {l.summary}</p>)}</details>
    </>}
  </section>
}
