import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, ArrowRight, RefreshCw } from "lucide-react";
import { Button, Card, CardContent } from "@/components/ui/primitives";
import { apiFetch } from "@/lib/api";
import { errorText, inputClass } from "./ui";

type Recovery = {original_id:string; original_no:string; replacement_id:string; replacement_no:string;
  version:string; sku_id:string; ordered:number; remaining:number; qty:number; multiple:number; due:string};
type Flag = {kind: string; text: string; priority: number; po_id?: string; eta?: string; chasing?: boolean;
  recovery?: Recovery};
type Arrival = {receipt_id: string; receipt_no: string; po_no: string; sku: string; source: string;
  target: string; passed: number; damaged: number; hold: number; available?: number; need?: number;
  qty: number; reason: string; version: string};
type Report = {history:{sku:string; id:string; po_no:string; end:string; forecast:number; actual:number|null;
    deviation:number|null; ordered:number; passed:number; amount:number; currency:string; follow:string}[];
  can_request:boolean; adjustments:{id:string; title:string; current:Recovery; request:{reason:string}}[];
  day: string; scanned: number; urgent: number; last_run: string | null; arrivals: Arrival[];
  rows: {sku: string; title: string; as_of: string; priority: number; qty: number; flags: Flag[]}[]};

const endpoint = "/api/procurement/risk-center";

export function RiskCenter({canManage, diagnose, refresh, openPO, openTransfers}: {
  canManage: boolean; diagnose: (sku: string) => void; refresh: () => Promise<void>;
  openPO: (po: string) => void; openTransfers: () => void;
}) {
  const [data, setData] = useState<Report>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [filter, setFilter] = useState("");
  const [dates, setDates] = useState<Record<string,string>>({});
  const seq = useRef(0);
  const reload = useCallback(async (updatedPO?: string) => {
    const n = ++seq.current;
    setBusy(true); setError("");
    try {
      const report = await apiFetch<Report>(endpoint);
      if (n === seq.current) {
        setData(report);
        const recovered = updatedPO && report.rows.some(r => r.flags.some(f => f.recovery?.original_id === updatedPO));
        if (recovered) {
          setFilter("超采风险");
          setMessage("已记录新交期并关闭催货待办。原单恢复后有超采风险，请核对下方两张采购单。");
        } else {
          setFilter(old => report.rows.some(r => r.flags.some(f => f.kind === old)) ? old : "");
        }
      }
    } catch(e) { if (n === seq.current) setError(errorText(e)); }
    finally { if (n === seq.current) setBusy(false); }
  }, []);
  useEffect(() => { void reload(); return () => { ++seq.current; }; }, [reload]);

  async function post(path: string, body: object, updatedPO?: string) {
    if (busy || !canManage) return;
    setBusy(true); setMessage(""); setError("");
    try {
      const result = await apiFetch<{message?: string; plan_no?: string; qty?: number}>(endpoint + path,
        {method:"POST", body:JSON.stringify(body)});
      setMessage(result.message ?? `${result.plan_no} · 已生成 ${result.qty} 件调拨草稿，请到库存模块提交审批。尚未锁库。`);
      setDates({});
      await Promise.all([reload(updatedPO), refresh()]);
    } catch(e) { setError(errorText(e)); setBusy(false); }
  }

  const flags = Array.from(new Set(data?.rows.flatMap(row => row.flags.map(f => f.kind))));
  const visible = data?.rows.filter(row => !filter || row.flags.some(f => f.kind === filter));
  return <section aria-label="采购风险中心" className="min-w-0 space-y-4 text-xs leading-5 text-slate-700">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 className="text-base font-semibold text-slate-950">Agent 12 · 采购风险中心</h2>
        <p>演示数据 · 北京时间每日 08:00 后巡检 · {data?.last_run ? "今日已巡检 " + data.last_run.slice(11,16) : "当前按最新数据计算"}</p>
      </div>
      <Button variant="outline" size="sm" disabled={busy} onClick={() => {setMessage(""); void reload();}}>
        <RefreshCw className={busy ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}/>立即巡检</Button>
    </div>
    {error && <p role="alert" className="rounded-md bg-rose-50 p-3 text-rose-800">{error}</p>}
    {message && <p role="status" className="rounded-md bg-emerald-50 p-3 text-emerald-900">{message}</p>}
    {data && <>
      <div className="grid grid-cols-2 gap-3 rounded-xl border border-slate-200 bg-white p-4 sm:grid-cols-4">
        {[["授权商品",data.scanned],["需关注",data.rows.length],["紧急",data.urgent],["到仓待复核",data.arrivals.length]].map(([label,n]) =>
          <div key={label} className="px-2"><span>{label}</span>
            <div className={"mt-1 text-xl font-semibold tabular-nums " + (label === "紧急" && n ? "text-rose-700" : "text-slate-950")}>{n}</div></div>)}
      </div>
      {!!data.history?.length && <details className="rounded-lg border border-slate-200 bg-white p-4">
        <summary className="cursor-pointer font-semibold text-indigo-800">采购复盘 · {data.history.length} 笔</summary>
        <p>按决策次日起 7 天对比。仅当所有相关店铺都有完整观察日时计算实际销量，差异为实际减预测。良品数按当前收货记录累计。</p>
        {data.history.map(h => <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2" key={h.id}>
          <div><strong>{h.sku} · {h.follow}</strong>
            <p>首周截至 {h.end} · 预测 {h.forecast} 件 · 实际 {h.actual ?? "待观察"} · 差异 {h.deviation ?? "—"}</p>
            <p>已订 {h.ordered} 件 · 良品 {h.passed} 件 · 货款 {h.currency} {h.amount.toFixed(2)}</p>
          </div>
          <Button size="sm" variant="outline" onClick={() => openPO(h.id)}>{h.po_no}</Button>
        </div>)}
      </details>}
      {data.adjustments?.map(task => <form key={task.id} className="space-y-2 rounded-lg border border-amber-300 bg-white p-3"
        onSubmit={e => {
          e.preventDefault();
          const approved = (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "yes";
          void post("/adjustments/" + task.id, {approved, note:new FormData(e.currentTarget).get("note")});
        }}>
        <strong>超采变更待审批 · {task.title}</strong>
        <p>原单 {task.current.original_no} · 替代单已订 {task.current.ordered} 件，未收 {task.current.remaining} 件，预计超采 {task.current.qty} 件。申请理由为{task.request.reason}</p>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => openPO(task.current.replacement_id)}>核对替代单</Button>
          <input required name="note" maxLength={200} className={inputClass} aria-label="变更审批意见" placeholder="审批意见"/>
          <Button type="submit" size="sm" disabled={busy} value="yes">复核并批准变更</Button>
          <Button type="submit" size="sm" variant="outline" disabled={busy} value="no">驳回申请</Button>
        </div>
      </form>)}
      <Card><CardContent className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">到仓调拨跟进 · {data.arrivals.length} 批</h3>
          <Button variant="outline" size="sm" onClick={openTransfers}>查看调拨计划 <ArrowRight className="h-3.5 w-3.5"/></Button>
        </div>
        <p className="text-slate-500">按 15 天头程和 30 天覆盖计算，以良品、剩余可调库存及目的仓缺口中的最小值为上限。已安排批次不重复分配。</p>
        {data.arrivals.map(a => <article key={a.receipt_id} className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 py-3">
          <div className="min-w-0 break-words">
            <strong>{a.sku} · {a.po_no}</strong> · {a.receipt_no}
            <p>良品 {a.passed} 件 · 待检 {a.hold} 件 · 次品 {a.damaged} 件</p>
            <p>{a.source} → {a.target || "待核实"} {a.reason || `· 剩余可调 ${a.available} 件 · 目的仓缺口 ${a.need} 件`}</p>
          </div>
          {canManage && a.qty > 0 && <Button size="sm" disabled={busy}
            onClick={() => post("/arrivals/" + a.receipt_id, {version:a.version})}>拟调拨草稿 · {a.qty} 件</Button>}
        </article>)}
        {!data.arrivals.length && <p className="text-slate-500">暂无待复核的国内到仓良品。</p>}
      </CardContent></Card>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{data.day} · 风险清单</h3>
        <select className={inputClass + " max-w-44"} aria-label="筛选采购风险" value={filter} onChange={e => setFilter(e.target.value)}>
          <option value="">全部风险</option>{flags.map(k => <option key={k}>{k}</option>)}
        </select>
      </div>
      {visible?.map(row => <Card key={row.sku}><CardContent className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0 break-words">
            <strong className="text-sm text-slate-950">{row.sku} · {row.title}</strong>
            <div className="text-slate-500">销售截至 {row.as_of} · 覆盖公式试算 {row.qty} 件</div>
          </div>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => diagnose(row.sku)}>查看诊断 <ArrowRight className="h-3.5 w-3.5"/></Button>
        </div>
        {row.flags.map((flag,i) => {
          const id = flag.po_id, recovery = flag.recovery;
          return <div key={i} className="border-t border-slate-100 pt-2">
            <div className="flex flex-wrap items-baseline gap-x-3">
              <span className={flag.priority ? "font-medium text-amber-800" : "font-medium text-rose-700"}>
                <AlertTriangle className="mr-1 inline h-3.5 w-3.5"/>{flag.kind}</span>
              <span className="min-w-0 break-words">{flag.text}</span>
            </div>
            {recovery && <div className="mt-2 flex flex-wrap gap-2">
              <Button size="sm" variant="outline" onClick={() => openPO(recovery.original_id)}>原单 · {recovery.original_no}</Button>
              <Button size="sm" variant="outline" onClick={() => openPO(recovery.replacement_id)}>替代单 · {recovery.replacement_no}</Button>
            </div>}
            {recovery && data.can_request && recovery.remaining > 0 && <details className="mt-2">
              <summary className="cursor-pointer font-medium text-indigo-700">申请减量或延期</summary>
              <p>已订 {recovery.ordered} 件 · 包装倍数 {recovery.multiple} 件 · 当前交期 {recovery.due}。两项选填其一，管理员批准后生效。</p>
              <form className="mt-2 flex flex-wrap items-end gap-2" onSubmit={e => {
                e.preventDefault();
                const form = new FormData(e.currentTarget);
                const {sku_id, version, original_id, replacement_id} = recovery;
                void post("/adjustments", {sku_id, version, original_id, replacement_id, reduce:Number(form.get("qty")) || null,
                  postpone:form.get("eta") || null, reason:form.get("reason")});
              }}>
                <label>减少件数<input className={inputClass + " block max-w-32"} name="qty" type="number" min="1" max={Math.min(recovery.qty,recovery.remaining)}/></label>
                <label>延期至<input className={inputClass + " block max-w-44"} name="eta" type="date" min={recovery.due}/></label>
                <label>申请原因<input className={inputClass + " block max-w-56"} name="reason" required maxLength={200}/></label>
                <Button type="submit" size="sm" disabled={busy}>提交变更申请</Button>
              </form>
            </details>}
            {id && <div className="mt-2 flex flex-wrap items-center gap-2">
              <Button size="sm" variant="outline" onClick={() => openPO(id)}>查看订单</Button>
              {canManage && <>
                <Button size="sm" variant="outline" disabled={busy || flag.chasing}
                  onClick={() => post("/orders/" + id, {previous:flag.eta})}>{flag.chasing ? "已建催货待办" : "创建内部催货待办"}</Button>
                <input type="date" aria-label={row.sku + " 新交期"} min={data.day} className={inputClass + " max-w-44"}
                  value={dates[id] || ""} onChange={e => setDates({...dates,[id]:e.target.value})}/>
                <Button size="sm" disabled={busy || !dates[id] || dates[id] < data.day}
                  onClick={() => post("/orders/" + id, {previous:flag.eta, expected:dates[id]}, id)}>确认更新交期</Button>
              </>}
            </div>}
          </div>;
        })}
      </CardContent></Card>)}
      {!visible?.length && <p>当前筛选下没有待处理风险。</p>}
    </>}
  </section>;
}
