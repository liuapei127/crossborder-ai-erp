import { useAgentStream } from "@/components/ai/AgentStream";
import { useRef, useState } from 'react';
import { DiagnosisReport } from '@/components/ai/DiagnosisReport';
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  ChevronRight,
  Search,
  Package,
} from 'lucide-react';
import { type AIScenarioResponse } from '@/lib/api';
import { Badge, Button } from '@/components/ui/primitives';
import { ProductThumb } from '@/modules/catalog/ProductThumb';
import { SalesSkuInput } from './SalesSkuInput';
import './salesInvestigation.css';

type Review = 'alert' | 'insufficient' | 'normal';
type View = Review | 'all' | 'down' | 'pending';
type Change = {
  sku_code: string | null;
  sku_title?: string | null;
  review_status?: Review;
  priority_review?: boolean;
  daily: (number | null)[];
  previous: number | null;
  current: number | null;
  delta: number | null;
  pct: number | null;
  onset: string | null;
  signal: string;
};
type Report = {
  store_id: string;
  end: string;
  days: number;
  total: Change;
  ranking: Change[];
  missing: string[];
};
type Check = {
  verdict: string;
  observation: string;
  counter: string;
  timing: string;
  gap: string;
  action: string;
};
type Locate = (value: string, store: string) => void;
type Shop = { id: string; store_code: string; store_name?: string };

const STORE_NAMES: Record<string, string> = {
  'store-amz-us': 'Amazon 美国站',
  'store-amz-uk': 'Amazon 英国站',
  'store-amz-de': 'Amazon 德国站',
};

function storeLabel(id: string, stores: Shop[]) {
  const shop = stores.find((s) => s.id === id);
  return STORE_NAMES[id] || shop?.store_name || shop?.store_code || id;
}

const statusRank = { alert: 0, insufficient: 1, normal: 2 };
const viewLabel = {
  all: '检查商品', alert: '异常商品', down: '销量下降', normal: '正常商品',
  insufficient: '数据不足', pending: '待处理订单',
};

function statusOf(row: Change): Review {
  if (row.review_status) return row.review_status;
  // Earlier reports and store totals contain only the original sales signal.
  if (row.previous === null || row.current === null || row.previous < 10) return 'insufficient';
  return ['明显下降', '记录归零', '明显增长'].includes(row.signal) ? 'alert' : 'normal';
}

function monitorRows(reports: Report[]) {
  const bySku = new Map<string, Review>();
  const declining = new Set<string>();
  const entries = reports.flatMap((report) => report.ranking.flatMap((row) => {
    const code = row.sku_code;
    if (!code) return [];
    const status = statusOf(row);
    const known = bySku.get(code);
    if (!known || statusRank[status] < statusRank[known]) bySku.set(code, status);
    if (row.delta != null && row.delta < 0) declining.add(code);
    return [{ report, row, code, status }];
  }));
  entries.sort((a, b) => Number(!!b.row.priority_review) - Number(!!a.row.priority_review)
    || statusRank[a.status] - statusRank[b.status]
    || Number((a.row.delta ?? 0) >= 0) - Number((b.row.delta ?? 0) >= 0)
    || Math.abs(b.row.delta ?? 0) - Math.abs(a.row.delta ?? 0));
  const counts = { all: bySku.size, alert: 0, down: declining.size, normal: 0, insufficient: 0 };
  for (const status of bySku.values()) counts[status]++;
  return { entries, bySku, counts };
}

function deltaText(delta: number | null) {
  if (delta === null) return '待核';
  return `${delta > 0 ? '+' : ''}${delta} 件`;
}

function pctText(pct: number | null) {
  if (pct === null) return '比例不可算';
  return `${pct > 0 ? '+' : ''}${pct}%`;
}

function DailyRow({
  row,
  report,
  shop,
  isTotal = false,
  onOrder,
}: {
  row: Change;
  report: Report;
  shop: string;
  isTotal?: boolean;
  onOrder?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const day = (i: number) =>
    new Date(Date.parse(report.end) - (row.daily.length - 1 - i) * 86400000).toISOString().slice(5, 10);
  const prevSlice = row.daily.slice(0, report.days);
  const currSlice = row.daily.slice(report.days);
  const maxVal = Math.max(
    1,
    ...prevSlice.map((v) => v ?? 0),
    ...currSlice.map((v) => v ?? 0),
  );
  const status = statusOf(row);
  const tone = status === 'insufficient' ? 'amber' : status === 'normal' ? 'slate'
    : (row.delta ?? 0) < 0 ? 'rose' : 'emerald';
  const signal = row.signal === '上期为零，核实新品或恢复' ? '上期为零' : row.signal;

  return (
    <div
      className={`border-t border-slate-100 transition-colors ${
        isTotal ? 'bg-slate-50/75' : 'bg-white hover:bg-slate-50/50'
      }`}
    >
      <div className="sales-monitor-row" data-tone={tone}>
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          aria-label={'逐日趋势 · ' + shop + ' · ' + (row.sku_code || '合计')}
          className="flex min-w-0 items-center gap-1.5 text-left font-medium text-slate-900 hover:text-indigo-700"
        >
          <ChevronRight
            size={14}
            className={`shrink-0 text-slate-400 transition-transform duration-150 ${open ? 'rotate-90 text-indigo-600' : ''}`}
          />
          {!isTotal && <span className="sales-monitor-thumb">
            <Package size={17} aria-hidden />
            {row.sku_title && <ProductThumb code={row.sku_code} size={36} />}
          </span>}
          <span className="min-w-0">
            <span className="block truncate font-semibold" title={row.sku_title || undefined}>
              {isTotal ? shop : row.sku_title || row.sku_code}
            </span>
            {!isTotal && <span className="mt-0.5 block truncate text-[11px] text-slate-500">
              {row.sku_title && <span className="mr-2 font-mono text-slate-700">{row.sku_code}</span>}
              {shop}
            </span>}
          </span>
        </button>

        <div className="tabular-nums text-slate-700">
          <span className="text-slate-500">{row.previous ?? '缺日'}</span>
          <span className="mx-1.5 text-slate-300">→</span>
          <span className="font-semibold text-slate-900">{row.current == null ? '缺日' : row.current + ' 件'}</span>
        </div>

        <div
          className={`tabular-nums font-medium ${
            tone === 'rose'
              ? 'text-rose-700'
              : tone === 'emerald'
                ? 'text-emerald-700'
                : 'text-slate-600'
          }`}
        >
          <span>{deltaText(row.delta)}</span>
          <span className="ml-1.5 text-[11px] opacity-80">({pctText(row.pct)})</span>
        </div>

        <div className="sales-monitor-signal">
          <Badge tone={tone}>{signal}</Badge>
          {row.priority_review && <span className="mt-0.5 block text-[11px] font-semibold text-indigo-700">优先核查</span>}
        </div>

        <div className="flex justify-end">
          {onOrder ? (
            <Button size="sm" variant="outline" onClick={onOrder} className="h-7 px-2.5 text-[11.5px]">
              查订单
              <ArrowUpRight size={12} />
            </Button>
          ) : (
            <span className="text-[11px] text-slate-400">{isTotal ? '合计' : '—'}</span>
          )}
        </div>
      </div>

      {open && (
        <div className="border-t border-slate-100 bg-slate-50/50 px-4 py-3">
          <p className="mb-2 text-xs text-slate-600">
            {row.signal}。{row.onset && '首次同向偏离日为 ' + row.onset + '。'}
            {status === 'insufficient' && (row.delta === null
              ? '有日期缺少订单记录，无法完整比较。' : '上期不足 10 件，不纳入异常判定。')}
          </p>
          <div className="mb-2 flex items-center justify-between text-[11px] text-slate-500">
            <span>相邻两期逐日销量对比（每期 {report.days} 天）</span>
            <div className="flex items-center gap-3">
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-slate-300" />上期
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-indigo-500" />本期
              </span>
            </div>
          </div>
          <ol className="grid gap-1.5 sm:grid-cols-2 lg:grid-cols-4">
            {currSlice.map((qty, i) => {
              const prevQty = prevSlice[i];
              const pPct = prevQty ? Math.max(4, Math.round((prevQty / maxVal) * 100)) : 0;
              const cPct = qty ? Math.max(4, Math.round((qty / maxVal) * 100)) : 0;
              return (
                <li
                  key={i}
                  className="rounded-lg border border-slate-200/80 bg-white px-2.5 py-2 text-[11px] tabular-nums"
                >
                  <div className="flex items-center justify-between text-slate-500">
                    <span>{day(i)} → {day(i + report.days)}</span>
                    <span className="font-semibold text-slate-800">
                      {prevQty ?? '缺'} → {qty ?? '缺'}
                    </span>
                  </div>
                  <div className="mt-1.5 space-y-1">
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
                      <div className="h-full rounded-full bg-slate-300" style={{ width: `${pPct}%` }} />
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
                      <div className="h-full rounded-full bg-indigo-500" style={{ width: `${cPct}%` }} />
                    </div>
                  </div>
                </li>
              );
            })}
          </ol>
        </div>
      )}
    </div>
  );
}

function salesReports(result: AIScenarioResponse) {
  return result.evidence
    .filter(e => e.source_type === 'domain_tool' && e.source_id === 'get_sku_sales_metrics')
    .map(e => e.value as Report);
}

type SalesInvestigationProps = {
  store: string;
  stores: Shop[];
  canReadCatalog: boolean;
  skuCodes: string[];
  onStoreChange: (store: string) => void;
  onOrder: Locate;
};

export function SalesInvestigation({ store, stores, canReadCatalog, skuCodes, onStoreChange, onOrder }: SalesInvestigationProps) {
  const [editing, setEditing] = useState(false);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [sku, setSku] = useState('');
  const [end, setEnd] = useState('2026-12-10');
  const [days, setDays] = useState('7');
  const [question, setQuestion] = useState('');
  const [result, setResult] = useState<AIScenarioResponse>();
  const [error, setError] = useState('');
  const stream = useAgentStream();
  const [busy, setBusy] = useState(false);
  const version = useRef(0);

  function invalidate() {
    version.current++;
    setBusy(false);
    setError('');
    setResult(undefined);
  }

  async function run() {
    invalidate();
    setEditing(false);
    const id = version.current;
    setBusy(true);
    try {
      const answer = await stream.run('sales_anomaly', {
        store_id: store || undefined,
        sku_code: sku.trim() || undefined,
        sales_window_days: Number(days),
        extra: { as_of: end },
        question: question ? `下降${question}%` : undefined,
      });
      if (version.current === id) {
        setResult(answer);
        if (!sku.trim()) setSuggestions(salesReports(answer).flatMap(report =>
          report.ranking.flatMap(row => row.sku_code ? [row.sku_code] : [])));
      }
    } catch (e) {
      if (version.current === id) setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (version.current === id) setBusy(false);
    }
  }

  const inputCls =
    'mt-1 h-9 w-full rounded-lg border border-slate-200 bg-white px-2.5 text-xs text-slate-900 outline-none transition focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100';

  return (
    <section
      aria-label="销量调查"
      data-sales-monitor
      className="relative z-10 min-w-0 rounded-2xl border border-[#DDE2EC] bg-white shadow-[0_2px_10px_rgba(15,23,42,0.04)]"
    >
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-t-2xl border-b border-slate-200/80 bg-slate-50/75 px-5 py-3.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-slate-200 bg-white text-indigo-600 shadow-2xs">
            <Activity size={16} />
          </span>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-slate-900">销售异常监控</h3>
              <Badge tone="amber">演示数据</Badge>
            </div>
            <p className="mt-0.5 text-[11.5px] text-slate-500">
              按店铺对比相邻两期销量，覆盖所选时段的全部有效订单，不受下方列表分页限制。
            </p>
          </div>
        </div>
        {result && (
          <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
            <span className="rounded-md border border-slate-200 bg-white px-2 py-0.5 tabular-nums text-slate-700">
              {result.data_as_of}
            </span>
            {result.limitations.some(text => text.includes('历史窗口已过期')) && <Badge tone="amber">历史数据</Badge>}
            {result.answer_status === 'partial' && <Badge tone="amber">部分数据待核实</Badge>}
          </div>
        )}
      </div>

      {/* Controls */}
      <div className="p-3 sm:p-4">
        {result && <div className="flex flex-wrap items-center gap-3 text-sm">
          <span className="grow">{store ? storeLabel(store,stores) : '全部授权店铺'} · {sku || '全部 SKU'} · 截至 {end} · 每期 {days} 天</span>
          <Button size="sm" variant="outline" onClick={()=>setEditing(!editing)}>{editing ? '收起条件' : '修改条件'}</Button>
          {!editing && <Button size="sm" onClick={()=>void run()}>重新调查</Button>}
        </div>}
        <form
          hidden={!!result && !editing}
          className="sales-monitor-controls"
          onSubmit={(e) => {
            e.preventDefault();
            void run();
          }}
        >
          <label className="text-[11.5px] font-medium text-slate-600">
            店铺
            <select className={inputCls} value={store} onChange={(e) => onStoreChange(e.target.value)}>
              <option value="">全部授权店铺</option>
              {store && !stores.some(s => s.id === store) && <option value={store}>{storeLabel(store, stores)}</option>}
              {stores.map(s => <option key={s.id} value={s.id}>{storeLabel(s.id, stores)}</option>)}
            </select>
          </label>
          <SalesSkuInput
            store={store}
            canReadCatalog={canReadCatalog}
            codes={[...skuCodes, ...suggestions]}
            inputClass={inputCls}
            value={sku}
            onChange={code => { invalidate(); setSku(code); }}
          />
          <label className="text-[11.5px] font-medium text-slate-600">
            截止日
            <input
              className={inputCls}
              type="date"
              required
              value={end}
              onChange={(e) => { invalidate(); setEnd(e.target.value); }}
            />
          </label>
          <label className="text-[11.5px] font-medium text-slate-600">
            每期天数
            <input
              className={inputCls}
              type="number"
              required
              min="1"
              max="30"
              value={days}
              onChange={(e) => { invalidate(); setDays(e.target.value); }}
            />
          </label>
          <label className="text-[11.5px] font-medium text-slate-600">
            待核降幅 (%)
            <input
              className={inputCls}
              type="number"
              min="0"
              max="100"
              step="any"
              placeholder="选填，非阈值"
              value={question}
              onChange={(e) => { invalidate(); setQuestion(e.target.value); }}
            />
          </label>
          <Button type="submit" variant="primary" disabled={busy} className="h-9 px-4 whitespace-nowrap">
            <Search size={14} />
            {busy ? '正在取证…' : '开始调查'}
          </Button>
        </form>

        {busy && (stream.preview ??
          <div className="mt-4 flex items-center gap-2.5 rounded-xl border border-indigo-100 bg-indigo-50/50 px-4 py-3 text-xs text-indigo-900">
            <span className="h-2 w-2 animate-pulse rounded-full bg-indigo-600" />
            <span>正在核对各店铺的 SKU 销量，发现异常后会进一步查证…</span>
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="mt-4 flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800"
          >
            <AlertTriangle size={15} className="mt-0.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {result && (
          <div className="mt-4 space-y-4" data-testid="sales-result">
            <SalesReport key={result.trace_id} result={result} stores={stores} onOrder={onOrder}/>
          </div>
        )}
      </div>
    </section>
  );
}

export function SalesReport({result, stores = [], onOrder}: {
  result: AIScenarioResponse;
  stores?: Shop[];
  onOrder?: Locate;
}) {
  const [view, setView] = useState<View>('all');
  const reports = salesReports(result);
  const { entries, counts, bySku } = monitorRows(reports);
  const visible = entries.filter(({ row, code, status }) => {
    if (view === 'all') return true;
    if (view === 'down') return row.delta != null && row.delta < 0;
    return bySku.get(code) === view && status === view;
  });
  const displayText = (text: string) => {
    for (const id of new Set([...Object.keys(STORE_NAMES), ...stores.map(s => s.id)])) {
      text = text.replaceAll(id, storeLabel(id, stores));
    }
    return text;
  };
  const pendingOrders = result.evidence.filter((e) => e.source_type === 'erp_table');
  const checkEvidences =
    result.evidence.filter((e) => e.source_id !== 'get_sku_sales_metrics' && e.source_type !== 'erp_table');

  return (
    <DiagnosisReport result={result} summary={displayText(result.summary)} detailLabel="销量与趋势"
      overview={open=> reports.length>0 && <>
        <div className="diagnosis-stats">
          {(['all','alert','down','insufficient'] as const).map(k=>
            <div key={k}>{viewLabel[k]}<b>{counts[k]}</b></div>)}
        </div>
        {reports.map(r=><div key={r.store_id} className="border-t py-2">
          <b>{storeLabel(r.store_id,stores)}</b>　上期 {r.total.previous??'—'} 件 → 本期 {r.total.current??'—'} 件
          {!!r.missing.length && <p className="diagnosis-note">缺少 {r.missing.length} 天记录，暂不判断异常。</p>}
        </div>)}
        <button className="v-link" onClick={()=>{setView('pending');open()}}>查看待处理订单（{pendingOrders.length}）</button>
      </>}>
    <div className="space-y-4">
    {reports.length > 0 && (
      <>
        <div className="sales-monitor-counts" role="group" aria-label="调查概览，点击筛选明细">
          {(Object.keys(viewLabel) as View[]).map(key => {
            const amount = key === 'pending' ? pendingOrders.length : counts[key];
            return (
              <button type="button" key={key} aria-pressed={view === key}
                data-kind={amount > 0 ? key : undefined} onClick={() => setView(key)}>
                <span>{viewLabel[key]}</span>
                <strong>{amount}</strong>
                <span>{key === 'pending' ? '单' : '款'}</span>
              </button>
            );
          })}
        </div>
        <div className="space-y-1 text-xs leading-relaxed text-slate-600">
          {reports.map(report => report.missing.length > 0 && (
            <p key={report.store_id} className="text-amber-800">
              {storeLabel(report.store_id, stores)} 缺少订单记录的日期为 {report.missing.join('、')}，暂不判断销量异常。
            </p>
          ))}
        </div>

        {view === 'pending' ? (
          <div className="rounded-xl border border-amber-200 bg-amber-50/40 p-3 text-xs">
            <h4 className="font-semibold text-amber-950">当前待处理订单</h4>
            <p className="my-1 text-slate-600">待办不限日期，不代表本期销量损失。{onOrder && '点击订单查看详情。'}</p>
            {!pendingOrders.length && <p>暂无待处理订单。</p>}
            {pendingOrders.map(e => {
              const order = e.value as { store_id: string; msku_raw?: string };
              return (
                <button key={e.evidence_id || e.source_id} type="button"
                  disabled={!onOrder} onClick={() => onOrder?.(e.source_id, order.store_id)}
                  className="mt-2 flex w-full flex-wrap items-center gap-2 rounded-lg border border-amber-200 bg-white px-3 py-2 text-left hover:border-indigo-400">
                  <Badge tone="amber">{e.metric}</Badge>
                  <span>{storeLabel(order.store_id, stores)}</span>
                  <span className="font-mono text-indigo-700">{e.source_id}</span>
                  {order.msku_raw && <span>MSKU {order.msku_raw}</span>}
                  {onOrder && <ArrowUpRight className="ml-auto" size={14} />}
                </button>
              );
            })}
          </div>
        ) : (
          <div className="overflow-hidden rounded-xl border border-slate-200">
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
              <h4 className="text-[13px] font-semibold text-slate-900" aria-live="polite">
                {view === 'all' ? '商品销量明细' : viewLabel[view]} · {visible.length} 条店铺记录
              </h4>
              <span className="text-[11px] text-slate-500">异常优先，点击商品查看逐日趋势</span>
            </div>
            <div className="sales-monitor-row sales-monitor-head bg-slate-50 text-slate-600">
              <span>商品 / 店铺</span><span>上期 → 本期</span><span>变化量与幅度</span>
              <span>趋势</span><span className="text-right">操作</span>
            </div>
            <div className="sales-monitor-list" key={view}>
              {visible.map(({ row, code, report }) => (
                <DailyRow key={JSON.stringify([report.store_id, code])}
                  row={row} report={report} shop={storeLabel(report.store_id, stores)}
                  onOrder={onOrder ? () => onOrder(code, report.store_id) : undefined} />
              ))}
              {!visible.length && <p className="px-4 py-5 text-center text-xs text-slate-600">
                {!entries.length ? '两期没有可列出的 SKU 记录，请核对店铺和日期。'
                  : view === 'alert' && !counts.normal ? '目前没有可判定的商品，请核对数据不足的记录。'
                  : '当前筛选下没有商品。'}
                {view !== 'all' && <button type="button" className="ml-2 text-indigo-700 underline"
                  onClick={() => setView('all')}>查看全部商品</button>}
              </p>}
            </div>
          </div>
        )}
        <div className="flex flex-wrap gap-x-5 gap-y-2 text-xs text-slate-600">
          <details className="min-w-0 grow open:basis-full">
            <summary className="cursor-pointer font-medium text-indigo-700">店铺合计与逐日趋势</summary>
            {reports.map(report => <DailyRow key={report.store_id} row={report.total} report={report}
              shop={storeLabel(report.store_id, stores)} isTotal />)}
          </details>
          <details className="open:basis-full">
            <summary className="cursor-pointer font-medium text-slate-600">异常判定与计数口径</summary>
            <div className="mt-2 space-y-1 leading-relaxed">
              <p>上期至少 10 件、两期记录完整且销量变化幅度达到 20% 时，标记为异常。待核降幅只用于核对说法。</p>
              <p>商品按内部 SKU 去重。跨店状态按异常、数据不足、正常的顺序归类。销量下降包含任一店铺减少的商品，可与其他分类重叠。</p>
              <p>全部 SKU 列出两期内有有效成交的商品。缺少日期或上期不足 10 件的记录不参与异常判定。</p>
            </div>
          </details>
        </div>
      </>
    )}
    {!reports.length && <p role="status" className="text-sm text-slate-700">{displayText(result.summary)}</p>}

    {/* Deep Investigation Checks */}
    {checkEvidences.length > 0 && (
      <div className="space-y-2">
        <div className="text-xs font-semibold text-slate-700">
          异常原因核查 · {checkEvidences.length} 项证据
        </div>
        <div className="grid gap-2.5 md:grid-cols-2">
          {checkEvidences.map((e) => {
            const key = e.evidence_id || e.source_id;
            const check = e.value as Check;
            return (
              <details
                key={key}
                className="group rounded-xl border border-slate-200/90 bg-white px-4 py-3 text-xs"
              >
                <summary className="flex cursor-pointer list-none items-center justify-between gap-2 font-semibold text-slate-900">
                  <span className="flex items-center gap-1.5">
                    <ChevronRight
                      size={14}
                      className="text-slate-400 transition-transform group-open:rotate-90"
                    />
                    <span>
                      {displayText(e.scope || '')} · {e.metric}
                      <span className="mt-1 block font-normal leading-relaxed text-slate-600">{displayText(check.observation)}</span>
                    </span>
                  </span>
                  <Badge className="shrink-0" tone="indigo">{check.verdict}</Badge>
                </summary>
                <dl className="mt-2.5 grid gap-1.5 border-t border-slate-100 pt-2.5 text-[11.5px] leading-relaxed">
                  <div className="grid grid-cols-[44px_1fr] gap-2">
                    <dt className="font-medium text-slate-400">依据</dt>
                    <dd className="text-slate-700">{key} · {e.time_range}</dd>
                  </div>
                  <div className="grid grid-cols-[44px_1fr] gap-2">
                    <dt className="font-medium text-slate-400">反证</dt>
                    <dd className="text-slate-700">{displayText(check.counter)}</dd>
                  </div>
                  <div className="grid grid-cols-[44px_1fr] gap-2">
                    <dt className="font-medium text-slate-400">时间</dt>
                    <dd className="text-slate-700">{check.timing}</dd>
                  </div>
                  <div className="grid grid-cols-[44px_1fr] gap-2">
                    <dt className="font-medium text-slate-400">缺口</dt>
                    <dd className="text-slate-700">{displayText(check.gap)}</dd>
                  </div>
                  <div className="grid grid-cols-[44px_1fr] gap-2">
                    <dt className="font-medium text-slate-400">复核</dt>
                    <dd className="font-medium text-slate-900">{displayText(check.action)}</dd>
                  </div>
                </dl>
              </details>
            );
          })}
        </div>
      </div>
    )}

    </div>
    </DiagnosisReport>
  );
}
