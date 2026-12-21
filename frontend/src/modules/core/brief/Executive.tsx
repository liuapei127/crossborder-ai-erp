import { useState, type ReactNode } from 'react';
import {
  ArrowUpRight, Bot, ChevronDown, Clock, FileSearch, RefreshCw, Send, SlidersHorizontal, Sunrise,
} from 'lucide-react';
import { Button, erpInputClass } from '@/components/ui/primitives';
import { AgentDialog } from '@/components/ai/AgentDialog';
import { fmtMoney, type BriefIssue, type BriefFact, type NavModuleKey, type UserProfile } from '@/lib/api';
import { storeName } from './Snapshot';
import { useBrief } from './useBrief';
import './brief.css';

const destinations:Record<string,NavModuleKey> = {
  stock:'inventory',eta:'logistics',sales:'sales',quality:'rma',profit:'finance',ads:'ads'
};
const statuses = {
  disabled:'当前账号未启用定时生成',invalid:'定时时间配置错误',waiting:'等待生成',
  pending:'待生成',running:'正在生成',retry:'生成失败，等待重试',done:'今日已归档',unavailable:'今日归档不可见'
};
const stamp = (value:string) => value.slice(0,16).replace('T',' ');
type Props = {
  profile:UserProfile; ask?:(prompt:string)=>void;
  go?:(m:NavModuleKey,tab?:string,ref?:string)=>void;
  snapshot?:(showDelay:boolean)=>ReactNode;
  todos?:number|null; openTodos?:()=>void;
};

function metric(i:BriefIssue) {
  if(i.severity==null) return i.text;
  if(i.source==='profit' && i.currency) return '减少 '+fmtMoney(i.severity,i.currency);
  if(i.source==='eta') return '预计缺货 '+i.severity+' 天';
  if(i.source==='stock') return '可售约 '+(-i.severity)+' 天';
  if(i.source==='ads' && i.unit==='%') return 'ACOS '+i.severity+'%';
  if(i.source==='sales') return '少售 '+i.severity+' 件';
  return i.text+' '+i.currency;
}

function headline(issues:BriefIssue[]) {
  const first = issues[0];
  if(!first) return '暂无可排序的风险';
  if(first.stale) return first.sku+' 数据已过期，先更新凭证';
  const same = issues.filter(i=>i.source===first.source && !i.stale);
  const count = new Set(same.map(i=>i.sku)).size;
  if(first.source==='eta') return count+' 个 SKU 可能在到货前断货，先核对到仓时间';
  if(first.source==='stock') return count+' 个 SKU 库存不足一周，先确认补货进度';
  if(first.source==='profit') return count+' 个 SKU 贡献利润下降，先核对收入和费用';
  return first.sku+' '+first.risk+'，'+first.action;
}

const sourceNames:Record<string,string> = {
  stock:'库存', eta:'到货', sales:'销量', quality:'售后', profit:'利润', ads:'广告',
  supply:'补货', terms:'搜索词', ledger:'账本', orders:'订单', progress:'协同',
};

function fact(r:BriefFact) {
  const reference = r.object === r.source || r.object === 'ledger' ? '' : r.object;
  return <div key={r.id} className="mb-fact">
    <b>{sourceNames[r.source] ?? r.source}</b>
    <div>
      <div className="mb-origin">{r.date || '日期未知'} · {storeName(r.store)} {r.sku}{reference && ' · '+reference}
        {r.stale && <strong> 已过期</strong>}{r.missing && <strong> 数据不全</strong>}
        <small>#{r.id}</small>
      </div>
      <p>{r.text} {r.currency}</p>
    </div>
  </div>;
}

export function Executive({profile,ask,go,snapshot,todos,openTodos}:Props) {
  const {reports,report,schedule,scheduleError,daily,filters,busy,message,change,show,load,preview} = useBrief();
  const [panel,setPanel] = useState<'history'|'filter'|'report'>();
  const [collapsed,setCollapsed] = useState(false);
  const [showDelay,setShowDelay] = useState(true);
  const issues = [...(report?.issues ?? [])];
  const factsById = new Map(report?.rows.map(row=>[row.id,row]));
  // Compare magnitude only within the same risk and unit. Retain the backend priority order.
  const groups = new Map<string,BriefIssue[]>();
  const groupKey = (i:BriefIssue)=>[i.priority,i.risk,i.unit,i.currency,i.stale].join('/');
  for(const i of issues) {
    const key = groupKey(i);
    if(!groups.has(key)) groups.set(key,[]);
    groups.get(key)!.push(i);
  }
  for(const group of groups.values()) group.sort((a,b)=>(a.severity??0)-(b.severity??0));
  const ranked = issues.map(i=>groups.get(groupKey(i))!.pop()!);
  const urgent = issues.filter(i=>i.priority==='P0').length;
  const missing = report?.rows.filter(r=>r.stale||r.missing).length ?? 0;
  const limited = report?.log.some(l=>l.summary.includes('权限受限'));
  const gaps = report?.log.some(l=>l.summary.includes('无样本'));
  const status = scheduleError ? '定时状态读取失败' : schedule ? statuses[schedule.state] : '读取定时状态…';
  function toggle(which:'history'|'filter') {
    setPanel(which);
  }

  function item(i:BriefIssue) {
    const dest = destinations[i.source];
    return <details key={i.id} className="mb-issue">
      <summary>
        <span className="mb-priority" data-level={i.priority}>{i.priority}</span>
        <span className="mb-identity"><strong>{i.sku}</strong> · {storeName(i.store)}</span>
        <span className="mb-decision">
          <strong>{i.risk}</strong>　<b>{metric(i)}</b>
          <span>{i.owner} · {i.stale ? '来源过期，先刷新数据' : i.action}</span>
        </span>
        <span className="mb-trend">{i.trend}</span><ChevronDown size={15}/>
      </summary>
      <div className="mb-evidence">
        <p><b>判断依据</b>　{i.reason}</p>
        <p><b>复核条件</b>　{i.review}　·　首次发现 {i.first}</p>
        {i.refs.map(id=>factsById.get(id)).filter((r):r is BriefFact=>r!==undefined).map(fact)}
        <div className="mb-actions">
          {ask && <Button variant="outline" size="sm" onClick={()=>ask('晨报 '+i.store+' '+i.sku+' 近'+report?.days+'天，请重新查询最新数据，核实'+i.risk+'，有哪些反证？')}><Bot size={14}/>追问最新证据</Button>}
          {go && profile.allowed_modules.includes(dest) && <Button variant="outline" size="sm" onClick={()=>go(dest,undefined,i.sku)}><ArrowUpRight size={14}/>打开业务页</Button>}
          {profile.role==='pm' && profile.allowed_actions.includes('coordinate') && !i.stale && !report?.filters.as_of &&
            <Button size="sm" disabled={busy} onClick={()=>{
              if(window.confirm('确认发起 '+i.store+' '+i.sku+' 整改，交运营和采购复核？')) void load('confirm',i);
            }}><Send size={14}/>确认交办</Button>}
        </div>
      </div>
    </details>;
  }

  return <section id="executive-brief" className="morning-brief" aria-label="经营晨报">
    <div className="mb-head">
      <div className="mb-title">
        <Sunrise size={23} aria-hidden="true"/><h2>经营晨报</h2><span>演示数据</span>
        <button className="mb-schedule" onClick={()=>toggle('history')} data-done={schedule?.state==='done'}>
          <Clock size={14}/>{schedule?.enabled && '每天 '+schedule.at+' · '}{status}
        </button>
      </div>
      <div className="mb-tools">
        <button onClick={()=>setPanel('report')}>完整晨报</button>
        <button onClick={()=>toggle('history')}><Clock size={14}/>定时与历史</button>
        <button onClick={()=>toggle('filter')}><SlidersHorizontal size={14}/>筛选与诊断</button>
        <button aria-expanded={!collapsed} onClick={()=>setCollapsed(!collapsed)}>{collapsed?'展开晨报':'收起'}<ChevronDown size={14}/></button>
      </div>
    </div>
    <div hidden={collapsed}>
      <div className="mb-layout">
        <div className="mb-main">
          <h3>{report ? headline(ranked) : busy ? "正在读取晨报…" : "暂无晨报归档"}</h3>
          {report && <div className="mb-meta">{stamp(report.generated)} · {report.filters.store_id ? storeName(report.filters.store_id) : "全部授权店铺"} · {issues.length} 项关注，{urgent} 项紧急 · {report.status}{limited && " · 部分权限受限"}{missing > 0 && ` · ${missing} 条缺失或过期`}</div>}
          {ranked.slice(0,3).map(item)}
          {message && <p role="status">{message}</p>}
        </div>
        {snapshot?.(showDelay)}
      </div>
    </div>
    {panel && <AgentDialog title="Agent 11 · 经营晨报" busy={busy} onClose={()=>setPanel(undefined)}>
    <div className="morning-brief">
      <div className="mb-tools">
        <button onClick={()=>setPanel('report')}>完整晨报</button>
        <button onClick={()=>toggle('history')}>定时与历史</button>
        <button onClick={()=>toggle('filter')}>筛选与诊断</button>
      </div>
      {panel==='history' && <div className="mb-controls">
        <p>{schedule?.enabled ? '北京时间每天 '+schedule.at+' 自动生成 · 下次计划 '+stamp(schedule.next_at!)+' · 后端需运行，当天错过会补生成' : status}</p>
        <select aria-label="历史晨报" className={erpInputClass} value={report?.id||''} onChange={e=>show(reports.find(r=>r.id===e.target.value))}>
          <option value="">{reports.length?'选择归档':'暂无历史'}</option>
          {reports.map(r=><option key={r.id} value={r.id}>{stamp(r.generated)} · {r.scheduled_for?'定时':'手动'} · {r.filters.store_id||'授权范围'} {r.filters.sku_code} · {r.days}天 {r.filters.as_of}</option>)}
        </select>
        <Button size="sm" variant="outline" disabled={busy} onClick={()=>void load('history')}><RefreshCw size={13}/>刷新归档</Button>
        {snapshot && <label><input type="checkbox" checked={showDelay} onChange={e=>setShowDelay(e.target.checked)}/> 显示结算延迟提醒</label>}
      </div>}
      {panel==='filter' && <form className="mb-controls" onSubmit={e=>{e.preventDefault();void load('generate')}}>
        <input aria-label="晨报店铺" className={erpInputClass} placeholder="店铺 ID · 全部授权" value={filters.store} onChange={e=>change({store:e.target.value})}/>
        <input aria-label="晨报商品" className={erpInputClass} placeholder="内部 SKU" value={filters.sku} onChange={e=>change({sku:e.target.value})}/>
        <select className={erpInputClass} aria-label="等长窗口" value={filters.days} onChange={e=>change({days:Number(e.target.value)})}>{[7,14,30].map(d=><option key={d} value={d}>{d} 天</option>)}</select>
        <label>业务截止日 <input className={erpInputClass} aria-label="业务截止日" type="date" value={filters.end} onChange={e=>change({end:e.target.value})}/></label>
        <Button type="submit" disabled={busy}><RefreshCw size={14}/>{busy?'查询中…':'生成晨报'}</Button>
        {filters.end && <p>历史截止日仅查询销量与利润。</p>}
      </form>}
      {busy && preview}
      {message && <div role="status" className="mb-controls">{message}<button onClick={()=>void load('history')}>重新读取</button></div>}
      <div>
        <div className="mb-main">
          {daily && report!==daily && <button className="mb-link" onClick={()=>show(daily)}>返回今日定时版</button>}
          {report ? <div key={report.id}>
            <div className="mb-meta">
              {report.scheduled_for?'定时版':'手动版'} · {stamp(report.generated)} 生成　/　{report.filters.store_id?storeName(report.filters.store_id):'全部授权店铺'} {report.filters.sku_code} · {report.days} 天　/　{report.filters.as_of?'指定截止日':'最新业务日'} {report.cutoff||'未知'}
            </div>
            <h3>{headline(ranked)}</h3>
            <div className="mb-meta">
              共 {issues.length} 项关注　{urgent>0 && <b>{urgent} 项紧急　</b>}
              {report.status}{limited && ' · 部分模块权限受限'}{gaps && ' · 部分商品无样本'}{missing>0 && ' · '+missing+' 条数据缺失或过期'}
            </div>
            {!issues.length && <p>{report.status==='完成'?'未发现异常':'证据不足，暂不能排除异常'}</p>}
            {ranked.map(item)}
            {report.review.map((r,n)=><p key={n}>{storeName(r.store)} {r.sku} · {r.risk} · {r.result}</p>)}
          </div> : busy ? <p role="status">正在读取晨报…</p> :
            <div><h3>{reports.length?'按筛选条件生成晨报':'暂无晨报归档'}</h3>
              {panel!=='filter' && <Button onClick={()=>toggle('filter')}>筛选并生成晨报</Button>}</div>}
        </div>
      </div>
      <div className="mb-foot">
        {report && <details className="mb-audit" key={report.id}>
          <summary><FileSearch size={15}/>全部凭证与调查记录 · {report.rows.length}<ChevronDown size={14}/></summary>
          <div className="mb-evidence">
            <p>北京时间 · {report.model==='deterministic-fallback'?'规则分析':report.model} · 各数据源独立截止</p>
            {report.rows.map(fact)}
            {report.log.map((l,n)=><p key={n}>{l.node} · {l.status} · {l.summary}</p>)}
          </div>
        </details>}
        <div className="mb-actions">
          {ask && <Button size="sm" variant="outline" onClick={()=>ask('请重新查询最新经营数据，核实晨报中的'+(ranked.slice(0,3).map(i=>storeName(i.store)+i.sku+' '+i.risk).join('、')||'库存、利润和广告风险')+'，列出凭证和处理建议。')}><Bot size={15}/>向 AI 追问晨报</Button>}
          {openTodos && <Button size="sm" onClick={openTodos}>查看待办 ({todos ?? '—'})</Button>}
        </div>
      </div>
      <div className="mb-note">贡献利润 = 销售净收入 − 商品成本 − 平台费用 − 广告费用 − 退款，未扣头程、仓储和人工管理费。各币种独立核算。</div>
    </div></AgentDialog>}
  </section>;
}
