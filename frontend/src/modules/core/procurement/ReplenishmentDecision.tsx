import { useAgentStream } from "@/components/ai/AgentStream";
import { useState } from "react";
import { DiagnosisReport } from "@/components/ai/DiagnosisReport";
import { X } from "lucide-react";
import { ProductThumb } from "@/modules/catalog/ProductThumb";
import { ReplenishmentOverview } from "./ReplenishmentCharts";
import { Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { apiFetch, runAIScenario, type AIScenarioResponse, type ProcurementMeta, type StrategyOptions, type ReplenishmentDecision as Decision } from "@/lib/api";
import { SupplierChoices } from "./SupplierChoices";
import { StrategyPanel } from "./StrategyPanel";
import { errorText, inputClass } from "./ui";

type Investigation = NonNullable<Decision["investigation"]>;

function Checks({ report, evidence }: { report: Investigation; evidence: AIScenarioResponse["evidence"] }) {
  const citations = evidence.filter(e => e.source_type === "rag_document");
  const latest = report.steps[report.steps.length - 1];
  return <section aria-label="补货核查" className="min-w-0 space-y-3 text-xs leading-5">
    <div className="flex flex-wrap items-baseline justify-between gap-1">
      <h3 className="text-sm font-semibold text-slate-900">补货核查 · 按原销量窗口和拟单量</h3>
      <span className="text-slate-500">{report.rounds} 轮 · {report.steps.length} 项 · {report.reason}</span>
    </div>
    {latest && <p className="border-l-2 border-indigo-400 pl-3 text-slate-700">
      <strong className="mr-2 text-slate-900">{latest.title}</strong>{latest.summary}
    </p>}
    <details className="rp-more">
    <summary>查看逐轮核查与缺货时段</summary>
    <ol className="space-y-2">
      {report.steps.map((s,i) => <li key={i} className="border-l-2 border-indigo-200 pl-3">
        <span className="mr-2 font-medium text-indigo-800">第 {s.round} 轮 · {s.source === "model" ? "模型选查" : s.source === "rules" ? "规则核查" : "方案对比"} · {s.title}</span>{s.summary}
        {!!s.gaps?.length && <div className="text-rose-700">缺货时段 · {s.gaps.map(g =>
          g.start === g.end ? `第 ${g.start} 天` : `第 ${g.start}–${g.end} 天`).join("、")}</div>}
        {!!s.events?.length && <details className="mt-1">
          <summary className="cursor-pointer text-indigo-700">查看各批预计可售日</summary>
          {s.events.map((e,j) => <div className="break-all text-slate-600" key={j}>
            {e.kind === "po" ? "采购单" : e.kind === "transfer" ? "已锁待发" : "货件"} · {e.ref} · {e.domestic ? "国内" : "海外"} · {e.qty} 件 ·
            {e.available_on ? ` 预计 ${e.available_on} 可售` : ` ${e.reason}，未抵扣`}
          </div>)}
          <p className="text-slate-500">按当前头程估算国内到货转运时间，未计质检时长。</p>
        </details>}
      </li>)}
    </ol>
    </details>
    <details className="rounded-lg bg-slate-50 px-3 py-2">
      <summary className="cursor-pointer font-medium text-slate-800">采购 SOP · {citations.length ? `${citations.length} 条流程参考` : "暂无可引用条款"}</summary>
      <p className="mt-2 text-amber-900">{report.references.note}</p>
      {citations.map(e => <div className="mt-2 break-words border-t border-slate-200 pt-2 [overflow-wrap:anywhere]" key={e.source_id}>
        <strong>{e.metric} · {e.document_status}</strong>
        <p className="my-1">{String(e.value)}</p>
        <p className="text-slate-500">{e.calculation_note} · {e.heading} · {e.source_id}</p>
      </div>)}
    </details>
  </section>;
}

type DecisionProps = {
  onSubmitting?: (saving: boolean) => void;
  evidence: AIScenarioResponse["evidence"]; onChecked: (result: AIScenarioResponse) => void;
  decision: Decision; asOf: string; meta?: ProcurementMeta; busy?: boolean;
  onCreated?: (result: AIScenarioResponse) => void; onReview?: () => void; onManual?: () => void; onClose?: () => void;
};

export function ReplenishmentReport({result, decision, ...controls}:
  Omit<DecisionProps, "asOf" | "evidence"> & {result: AIScenarioResponse}) {
  return <DiagnosisReport result={result} detailLabel="补货方案"
    overview={()=><div className="diagnosis-stats">
      <div>内部 SKU<b>{decision.inputs.sku_code}</b></div>
      <div>建议采购（件）<b>{decision.recommended_qty}</b></div>
      <div>头程（天）<b>{decision.inputs.transit_days ?? "—"}</b></div>
      <div>决策日<b>{decision.decision_date}</b></div>
    </div>}>
    <ReplenishmentDecision key={result.trace_id} decision={decision} asOf={result.data_as_of}
      evidence={result.evidence} {...controls}/>
  </DiagnosisReport>;
}

export function ReplenishmentDecision({ decision: d, asOf, meta, onCreated, onReview, busy, evidence, onChecked, onManual, onClose, onSubmitting }: DecisionProps) {
  const [warehouse, setWarehouse] = useState(d.inputs.warehouse_id ?? "");
  const [key, setKey] = useState(() => crypto.randomUUID());
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [question, setQuestion] = useState("");
  const stream = useAgentStream();
  const [checking, setChecking] = useState(false);
  const [choice, setChoice] = useState("");
  const [transfer, setTransfer] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const vendor = d.strategy?.offers?.find(o => o.cases.some(c => c.choice_id === choice));
  const selected = vendor?.cases.find(c => c.choice_id === choice);
  const moves = selected ? d.strategy?.routes[selected.route] ?? [] : [];
  const ready = moves.filter(m => m.ref === "国内现货" && !m.ready);
  const available = ready.reduce((qty, m) => qty + m.qty, 0);
  const canTransfer = available > 0 && ready.every(m => m.store_id);
  const disabled = !!busy || submitting || checking;
  const [overdue, acceptOverdue] = useState(false);
  const needsReview = d.overdue_qty > 0 && !overdue;
  const choose = onCreated && !d.historical ? (id: string) => {
    if (id && !d.strategy?.offers.some(o => o.cases.some(c => c.choice_id === id && c.cost_complete && c.comparison != null))) return;
    setError(""); setKey(crypto.randomUUID());
    setChoice(id); setTransfer(false); setAccepted(false);
    if (id && !d.strategy?.receiving.includes(warehouse)) setWarehouse("");
    if (id) requestAnimationFrame(() => document.getElementById("purchase-confirmation")?.scrollIntoView({block: "center"}));
  } : undefined;
  async function ask(options?: StrategyOptions, historical = d.historical) {
    if (busy || checking || submitting || (!options && !question.trim())) return;
    setChecking(true);
    setError("");
    try {
      const result = await stream.run("smart_replenishment", {
        ...d.inputs, recommendation_id: d.recommendation_id, mode: "diagnose",
        question: options ? undefined : question.trim(), strategy: options ?? d.strategy?.options, historical,
      });
      onChecked(result);
    } catch (e) { setError(errorText(e)); }
    finally { setChecking(false); }
  }
  async function quote() {
    if (disabled || !d.strategy) return;
    setChecking(true);
    try {
      const {rate_id} = await apiFetch<{rate_id: string}>("/api/procurement/freight-quote", {
        method: "POST", body: JSON.stringify({...d.inputs, plan_hash: d.plan_hash})});
      await ask({...d.strategy.options, standard_rate:undefined, rate_id});
    } catch(e) { setError(errorText(e)); }
    finally { setChecking(false); }
  }
  async function submit() {
    if (!warehouse || disabled || !onCreated || d.historical || needsReview || (selected?.buffer_gap && !accepted)) return;
    setSubmitting(true);
    onSubmitting?.(true);
    setError("");
    try {
      const response = await runAIScenario("smart_replenishment", {
        ...d.inputs, mode: "create_draft", plan_hash: d.plan_hash, request_key: key,
        recommendation_id: d.recommendation_id, receiving_warehouse_id: warehouse,
        accept_overdue: overdue,
        adoption: selected ? {choice_id: selected.choice_id, options: d.strategy?.options,
          accept_gap: accepted, include_transfer: transfer} : undefined,
      });
      onCreated(response);
    } catch (e) { setError(errorText(e)); }
    finally { setSubmitting(false); onSubmitting?.(false); }
  }
  const product = meta?.skus.find(item => item.sku_code === d.inputs.sku_code);
  return <Card className="rp-decision mb-4 min-w-0">
    <CardHeader className="flex items-center justify-between gap-3">
      <div className="flex min-w-0 flex-1 items-center gap-3">
        <ProductThumb code={d.inputs.sku_code} size={44}/>
        <div className="min-w-0">
          <h2 className="text-sm font-semibold">{onClose && "Agent 12 · "}{d.inputs.sku_code} · 补货诊断</h2>
          {product && <div className="text-xs font-medium text-slate-700">{product.title}</div>}
          <div className="text-xs text-slate-500">演示数据 · 销售截至 {asOf} · {d.historical ? "历史推演" : "决策日"} {d.decision_date}</div>
        </div>
      </div>
      {onClose && <Button size="sm" variant="ghost" aria-label="关闭诊断" title="关闭诊断" disabled={submitting} onClick={onClose}>
        <X className="h-4 w-4" />
      </Button>}
    </CardHeader>
    <CardContent className="space-y-4">
      <ReplenishmentOverview d={d} meta={meta}/>
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs leading-5 text-slate-600">
        <span>{d.historical ? "历史推演使用当前库存和销售截至日，不能拟单。" : "逾期未收不抵扣。"}
          {d.freshness?.expires && <> 销量有效至 {d.freshness.expires}，到期后需更新销量再拟单。</>}
        </span>
        <Button size="sm" variant="outline" disabled={disabled} onClick={() => ask(d.strategy?.options ?? {promo_pct:0,promo_days:7,annual_pct:20}, !d.historical)}>
          {d.historical ? "回到今日决策" : "按销售截至日推演"}</Button>
      </div>
      {d.overdue_qty > 0 && <section aria-label="逾期供给试算" className="space-y-2 rounded-lg bg-amber-50 p-3 text-xs leading-5 text-amber-950">
        <strong>逾期未收 {d.overdue_qty} 件 · 已从供给中排除</strong>
        {d.supply_events.filter(e => e.reason === "已逾期").map(e => <p key={e.ref}>{e.ref} · 原定 {e.eta} · {e.qty} 件</p>)}
        <div className="rp-overdue">
          {d.overdue_scenarios.map(s => <div className="min-w-0 rounded bg-white/80 p-2" key={s.name}>
            <div>{s.name}</div><strong className="text-sm">购 {s.qty} 件</strong>
            <div className="rp-cost-track"><i style={{width:s.qty / Math.max(1,...d.overdue_scenarios.map(item => item.qty)) * 100 + "%"}}/></div>
            {s.lost_before_purchase != null && <p>到新货前少卖 {s.lost_before_purchase} 件</p>}
          </div>)}
        </div>
        <p>以上按日均销量试算。请到风险中心催货或更新交期，防止重复采购。</p>
      </section>}
      {!!d.locked_transfer_qty && <p className="text-xs text-indigo-800">已锁待发 {d.locked_transfer_qty} 件已计入目标仓补给，发货后转入在途。</p>}
      {onCreated && !d.historical && d.strategy?.live_enabled &&
        <Button size="sm" disabled={disabled || d.strategy.destinations.length !== 1 || d.strategy.forecasts.length !== 1}
          onClick={quote}>向已配置渠道询价并重新比较</Button>}
      {d.strategy && <StrategyPanel data={d.strategy} transit={d.inputs.transit_days}
        disabled={disabled} checking={checking} onApply={ask} onChoose={choose}/>}
      {onCreated && onManual && !d.historical && d.strategy?.cost_complete === false &&
        <Button size="sm" variant="outline" disabled={disabled} onClick={onManual}>转人工采购 · 须说明成本未核实原因</Button>}
      {d.strategy?.offers && <SupplierChoices data={d.strategy} meta={meta} sku={d.inputs.sku_code}
        disabled={disabled} choice={choice} onChoose={choose} refresh={() => ask(d.strategy?.options)}/>}
      {d.investigation && <Checks report={d.investigation} evidence={evidence}/>}
      {d.investigation && <form className="flex flex-wrap items-end gap-2" onSubmit={e => { e.preventDefault(); void ask(); }}>
        <label className="min-w-0 flex-1 basis-52 text-xs text-slate-600">追问当前 SKU · 重新核查，不更改拟单参数
          <input className={inputClass + " mt-1 block w-full"} placeholder="改成 10 天头程还会断货吗？"
            disabled={checking || submitting || busy} maxLength={240} value={question} onChange={e => setQuestion(e.target.value)}/>
        </label>
        <Button type="submit" variant="outline" disabled={!question.trim() || checking || submitting || busy}>
          {checking ? "核查中…" : "只读追问"}
        </Button>
      </form>}
      {stream.preview}

      <details className="text-xs">
        <summary className="cursor-pointer font-medium text-indigo-700">到货明细与抵扣依据 · {d.supply_events.length} 笔</summary>
        {d.supply_events.map((e, i) => <div key={i} className="flex flex-wrap justify-between gap-2 border-b border-slate-100 py-2">
          <span>{e.kind === "transfer" && "已锁待发 · "}{e.ref} · {e.domestic ? "国内" : "海外"} · {e.warehouse_id}</span>
          <span>{e.eta || "待确认"} · {e.qty} 件 · {e.included ? "计入采购抵扣" : e.reason + "，未抵扣"}</span>
        </div>)}
      </details>

      {selected && vendor && <section id="purchase-confirmation" aria-label="待确认采购方案" className="space-y-2 rounded-lg bg-indigo-50 p-3 text-xs leading-5 text-indigo-950">
        <h3 className="text-sm font-semibold">{vendor.name} · V{vendor.version} · 采购 {selected.qty} 件 · {d.currency} {selected.purchase_amount.toFixed(2)}</h3>
        <p>计划 {selected.order_date} 起算 · 工厂 {vendor.lead_time_days} 天 · {selected.route}头程 {selected.transit} 天。
          批准时即生成采购单，预计到仓从计划日和批准日中较晚的一天起算。</p>
        <p>{selected.route === "加急" ? "加急运费 · 人工填报" : d.strategy?.rate_source} · 运费 {d.currency} {selected.freight?.toFixed(2)} · 对比成本 {d.currency} {selected.comparison?.toFixed(2)}</p>
        <p>预计少卖 {selected.lost} 件，期末余 {selected.ending} 件。试算含转运 {selected.transfer} 件，其中 {selected.transfer - available} 件须到仓后另行安排。</p>
        {ready.map(m => <div key={m.source + m.target}>{meta?.warehouses.find(w => w.id === m.source)?.name ?? m.source} → {meta?.warehouses.find(w => w.id === m.target)?.name ?? m.target} · 现货 {m.qty} 件</div>)}
        {canTransfer ? <label className="flex items-start gap-2">
          <input type="checkbox" className="mt-1" disabled={disabled} checked={transfer}
            onChange={e => { setTransfer(e.target.checked); setKey(crypto.randomUUID()); }}/>
          同时拟调拨草稿 · {available} 件现货。采购通过后须单独提交调拨审批，批准调拨才锁库。
        </label> : <p>暂无可直接关联的现货调拨，请核对来源仓、目的仓和店铺。</p>}
        {selected.buffer_gap > 0 && <label className="flex items-start gap-2 font-medium text-amber-900">
          <input type="checkbox" className="mt-1" disabled={disabled} checked={accepted}
            onChange={e => { setAccepted(e.target.checked); setKey(crypto.randomUUID()); }}/>
          我已确认期末安全库存差 {selected.buffer_gap} 件，仍采用此方案
        </label>}
      </section>}
      {onCreated && !d.historical && d.overdue_qty > 0 && (!d.blocks.length || selected) && <label className="flex items-start gap-2 text-xs leading-5 text-amber-900">
        <input type="checkbox" checked={overdue} disabled={disabled} className="mt-1"
          onChange={e => {acceptOverdue(e.target.checked); setKey(crypto.randomUUID());}}/>
        我已核实逾期 {d.overdue_qty} 件暂不抵扣，并确认重复采购风险
      </label>}
      {onCreated && !d.historical && meta && (!d.blocks.length || selected) && <div className="flex flex-wrap items-end gap-3 border-t border-slate-100 pt-4">
        <label className="min-w-0 text-xs text-slate-600">采购收货仓
          <select className={inputClass + " mt-1 block max-w-full"} value={warehouse} disabled={submitting} onChange={e=>{
            setWarehouse(e.target.value); setKey(crypto.randomUUID()); setError("");
          }}><option value="">请选择收货仓</option>{meta.warehouses.filter(w => selected ? d.strategy?.receiving.includes(w.id) : d.receiving_ids.includes(w.id)).map(w=><option key={w.id} value={w.id}>{w.code} · {w.name}</option>)}</select>
        </label>
        <Button disabled={!warehouse || disabled || needsReview || (!!selected?.buffer_gap && !accepted)} onClick={submit}>{submitting ? "正在复核…" : `确认拟单 · ${selected?.qty ?? d.recommended_qty} 件`}</Button>
        <span className="text-xs text-slate-500">{selected ? transfer ? "创建采购和现货调拨两份待处理单据，不锁库。" : "仅按所选方案拟采购草稿，转运需另行安排。" : "按基准量创建待审批采购草稿，不执行调拨。"}</span>
      </div>}
      {error && <div className="flex flex-wrap items-center gap-2 text-xs text-rose-700" role="alert">{error}
        {onReview && <Button variant="outline" size="sm" onClick={onReview}>查看草稿与审批</Button>}</div>}
    </CardContent>
  </Card>;
}
