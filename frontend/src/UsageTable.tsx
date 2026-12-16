import { useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { apiFetch } from './lib/api';

const fields = {day:'日期 UTC',agent:'场景',channel:'来源',model:'模型',requests:'请求数',calls:'调用',
  retries:'重试',errors:'异常',inp:'输入',out:'输出',cached:'缓存',amount:'参考价',currency:'币种',tariff:'价目版',ms:'毫秒'};
type Report = {channel: string; items: Record<string, string | number | null>[]};

export function UsageTable() {
  const [data, setData] = useState<Report>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function load(query = '') {
    setBusy(true);
    setError('');
    setData(undefined);
    try { setData(await apiFetch<Report>('/api/ai/usage?' + query)); }
    catch { setError('读取失败，请重新查询'); }
    finally { setBusy(false); }
  }
  return <details id="model-usage" className="mb-3 min-w-0 scroll-mt-28 rounded-xl border border-slate-200 bg-white p-4 text-sm" onToggle={e => {
    if (e.currentTarget.open && !data && !busy) void load();
  }}>
    <summary className="cursor-pointer font-semibold">模型用量与参考费用</summary>
    <form className="my-2 flex flex-wrap gap-2" onSubmit={e => {
      e.preventDefault();
      const params = new URLSearchParams();
      new FormData(e.currentTarget).forEach((v,k) => params.set(k, String(v).trim()));
      void load(params.toString());
    }}>
      <input className="border p-1" type="date" aria-label="日期" name="day" />
      <input className="border p-1" name="agent" aria-label="场景" placeholder="场景标识" />
      <input className="border p-1" name="model" aria-label="模型" placeholder="模型名称" />
      <button className="flex items-center gap-1 text-blue-800" disabled={busy}><RefreshCw size={14}/>查询</button>
    </form>
    <div role="status" className="text-slate-600">{busy ? '查询中…' : error || data?.channel}</div>
    {data && (data.items.length ? <div className="max-h-72 overflow-auto">
      <table className="w-full whitespace-nowrap text-right text-xs tabular-nums">
        <caption className="py-2 text-left">请求与尝试分列，按组去重。参考价非账单，未知不作零处理。</caption>
        <thead className="sticky top-0 bg-slate-100"><tr>{Object.values(fields).map(v => <th className="p-2" key={v}>{v}</th>)}</tr></thead>
        <tbody>{data.items.map((row,i) => <tr className="border-b" key={i}>{Object.keys(fields).map(k =>
          <td className="p-2" key={k}>{row[k] === 'request' ? '业务请求' : row[k] ?? '未知'}</td>)}</tr>)}</tbody>
      </table></div> : <p>暂无记录</p>)}
  </details>;
}
