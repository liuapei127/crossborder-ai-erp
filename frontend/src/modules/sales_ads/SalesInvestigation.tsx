import { useRef, useState } from 'react';
import { Search } from 'lucide-react';
import { runAIScenario, type AIScenarioResponse } from '@/lib/api';

type Change = {
  sku_code: string | null; daily: (number | null)[]; previous: number | null;
  current: number | null; delta: number | null; pct: number | null; onset: string | null; signal: string;
};
type Report = { store_id: string; end: string; days: number; total: Change; ranking: Change[]; missing: string[] };
type Check = { verdict: string; observation: string; counter: string; timing: string; gap: string; action: string };
type Locate = (value: string, store: string) => void;

function Daily({ row, report }: { row: Change; report: Report }) {
  const day = (i: number) => new Date(Date.parse(report.end) - (row.daily.length - 1 - i) * 86400000)
    .toISOString().slice(0, 10);
  return <details className="py-1">
    <summary className="cursor-pointer">{row.sku_code || '范围合计'} · {row.previous ?? '缺日'} → {row.current ?? '缺日'} 件
      {' · '}{row.delta === null ? '待核' : `${row.delta > 0 ? '+' : ''}${row.delta} 件`}
      {' · '}{row.pct === null ? '比例不可算' : `${row.pct}%`} · {row.signal} {row.onset && `· ${row.onset} 起`}</summary>
    <ol className="pl-4 tabular-nums">
      {row.daily.slice(report.days).map((qty, i) => <li key={i}>
        {day(i)}：{row.daily[i] ?? '缺'} → {day(i + report.days)}：{qty ?? '缺'}
      </li>)}
    </ol>
  </details>;
}

export function SalesInvestigation({ store, onOrder }: { store: string; onOrder: Locate }) {
  const [sku, setSku] = useState('');
  const [end, setEnd] = useState('2026-12-10');
  const [days, setDays] = useState('7');
  const [question, setQuestion] = useState('');
  const [result, setResult] = useState<AIScenarioResponse>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const version = useRef(0);
  function invalidate() {
    version.current++;
    setBusy(false); setError(''); setResult(undefined);
  }
  async function run() {
    invalidate();
    const id = version.current;
    setBusy(true);
    try {
      const answer = await runAIScenario('sales_anomaly', {
        store_id: store || undefined, sku_code: sku.trim() || undefined, sales_window_days: Number(days),
        extra: { as_of: end }, question: question ? `下降${question}%` : undefined,
      });
      if (version.current === id) setResult(answer);
    } catch (e) {
      if (version.current === id) setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (version.current === id) setBusy(false);
    }
  }
  const field = 'ml-1 rounded border border-slate-300 px-2 py-1 max-w-full';
  return <section aria-label="销量调查" className="min-w-0 bg-white p-4 text-xs leading-6 break-words">
    <strong>销售异常调查 · {store || '全部授权店铺'} · 演示数据</strong>
    <p>范围跟随店铺，不限下方订单队列或前 100 单。</p>
    <form className="flex flex-wrap items-end gap-3 my-2" onChange={invalidate} onSubmit={e=>{e.preventDefault(); void run();}}>
      <label>SKU<input className={field} placeholder="全部 SKU" value={sku} onChange={e=>setSku(e.target.value)}/></label>
      <label>截止日<input className={field} type="date" required value={end} onChange={e=>setEnd(e.target.value)}/></label>
      <label>每期天数<input className={field + ' w-16'} type="number" required min="1" max="30" value={days} onChange={e=>setDays(e.target.value)}/></label>
      <label>待核降幅 (%)<input className={field + ' w-20'} type="number" min="0" max="100" step="any" value={question} onChange={e=>setQuestion(e.target.value)}/></label>
      <button className="bi-primary flex items-center gap-1" disabled={busy}><Search size={14}/>{busy ? '正在取证…' : '开始调查'}</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {result && <div className="space-y-2" data-testid="sales-result">
      <p role="status" className="font-semibold">{result.summary}</p>
      <p>{result.data_as_of} · {result.model_used} · {result.graph_trace.map(s=>s.node).join(' → ')}</p>
      {result.recommendations.map((r,i)=><p key={i}>{r.priority} · {r.action}：{r.rationale}</p>)}
      {result.evidence.map(e=>{
        const key = e.evidence_id || e.source_id;
        if (e.source_id === 'get_sku_sales_metrics') {
          const report = e.value as Report;
          return <details key={key} open className="border-t border-slate-200 pt-2">
            <summary className="cursor-pointer font-semibold">{report.store_id} · SKU 变化排行与日趋势</summary>
            {!!report.missing.length && <p>无订单记录：{report.missing.join('、')}</p>}
            <Daily row={report.total} report={report}/>
            {report.ranking.map(row=><div key={row.sku_code} className="flex flex-wrap items-start justify-between gap-1">
              <Daily row={row} report={report}/>
              <button className="text-blue-700" onClick={()=>onOrder(row.sku_code!, report.store_id)}>查订单</button>
            </div>)}
          </details>;
        }
        if (e.source_type === 'erp_table') {
          const order = e.value as { store_id: string; msku_raw?: string };
          return <p key={key}>当前待办 · {e.metric} · {order.msku_raw} <button className="text-blue-700" onClick={()=>onOrder(e.source_id, order.store_id)}>{e.source_id}</button></p>;
        }
        const check = e.value as Check;
        return <details key={key} className="border-t border-slate-200 pt-2">
          <summary className="cursor-pointer font-semibold">证据 {key} · {e.scope} · {e.metric} · {check.verdict}</summary>
          <p>记录：{check.observation}</p><p>反证：{check.counter}</p><p>时间：{check.timing}</p>
          <p>缺口：{check.gap}</p><p>复核：{check.action}</p>
        </details>;
      })}
      {result.limitations.map((text,i)=><p className="text-slate-600" key={i}>{text}</p>)}
    </div>}
  </section>;
}
