import { useAgentStream } from "@/components/ai/AgentStream";
import { useRef, useState } from "react";
import { ChevronRight, Copy, FileSearch, LoaderCircle, SlidersHorizontal, Sparkles } from "lucide-react";
import { type AIScenarioResponse, type EvidenceItem } from "@/lib/api";
import "./return-insights.css";

type Props = { stores: string[]; skus: string[]; openSource: (source: string, number: string) => void };
type Sample = {
  source: "return" | "review" | "ticket"; sku?: string; store: string; day: string;
  text: string; meaning: string; order?: string; reason?: string; rating?: number;
  requested?: number; damaged?: number; review: boolean;
};
type Returned = {ref:string; return_no:string; status:"候选"|"已确认"; quantity:number; initial_qc:string; qc_txn:string};
type Chain = {resale_qty?:number; resale_receipts?:string[]; returned?:Returned[];status:string; refs:string[]; detail:string; next_step:string; batch_no?:string;
  quantity?:number; supplier?:string; shipment?:string; outbound?:string; purchase_order?:string};
type Item = EvidenceItem & { evidence_id:string; value:Sample };
const sources = { return:"退货", review:"评价", ticket:"工单" };
const measures = {
  orders:"独立订单", unlinked:"未关联记录", returns:"退货单", requested:"申请件数", damaged:"实收次品",
  pending:"质检未核单", reviews:"商品评价", negative:"1–2 星评价", tickets:"客服工单",
};
type Counts = Record<keyof typeof measures,number|null> & {reasons:Record<string,number>;total?:number;unanalyzed?:number};
const reasons: Record<string,string> = {
  size_mismatch:"尺寸不符", quality_defect:"质量缺陷", packaging_damaged:"包装破损",
  not_as_described:"与描述不符", buyer_remorse:"买家反悔", unclassified:"未分类",
};
const storeName = (id:string) => ({"store-amz-us":"亚马逊美国站","store-amz-uk":"亚马逊英国站"} as Record<string,string>)[id] || id;
const tabs = ["诊断概览","问题商品","改善建议","证据追溯","执行过程"] as const;
type Tab = typeof tabs[number];
const initial = {store:"", sku:"", end:"", days:"7", source:"all", mode:"auto"};

export function hasReturnPeriods(data: AIScenarioResponse) {
  const [current, previous] = data.evidence;
  return current?.evidence_id === "P1" && current.value != null
    && previous?.evidence_id === "P2" && previous.value != null;
}

export function ReturnInsights({stores, skus, openSource}:Props) {
  const [filter, setFilter] = useState(initial);
  const [report, setReport] = useState<AIScenarioResponse|null>(null);
  const [error, setError] = useState("");
  const stream = useAgentStream();
  const [busy, setBusy] = useState(false);
  const [editing,setEditing] = useState(true);
  const root = useRef<HTMLElement>(null);
  function top() {
    root.current?.closest(".v-dialog-body")?.scrollTo(0,0);
  }
  const seq = useRef(0);
  function change(key:keyof typeof initial, value:string) {
    seq.current++;
    setFilter(old=>({...old,[key]:value}));
    setBusy(false);
    setEditing(true);
    setError("");
    setReport(null);
  }
  async function analyze() {
    if (busy) return;
    const id = ++seq.current;
    setBusy(true);
    setReport(null);
    setError("");
    try {
      const result = await stream.run("return_insights",{
        store_id:filter.store || undefined, sku_code:filter.sku.trim() || undefined,
        extra:{as_of:filter.end || undefined, days:Number(filter.days), source:filter.source, mode:filter.mode},
      });
      if (seq.current !== id) return;
      if (!hasReturnPeriods(result))
        throw new Error("服务未返回两期证据，请检查 Agent 09 版本。");
      setReport(result);
      setEditing(false);
      top();
    } catch (e) {
      if (seq.current===id) setError(e instanceof Error ? e.message : "查询失败，请重试");
    } finally {
      if (seq.current===id) setBusy(false);
    }
  }
  const compact = report && !editing;
  return <section className="ri09" ref={root} aria-label="客诉与质量分析">
    {compact ? <div className="ri-scope">
      <span>{storeName(filter.store) || "全部授权店铺"}　/　{filter.sku.trim() || "全部 SKU"}　/　{sources[filter.source as keyof typeof sources] || "全部来源"}　/　{report.evidence[0].time_range}</span>
      <button onClick={()=>{setEditing(true);top()}}><SlidersHorizontal size={14}/>修改条件</button>
      <button className="ri-primary" onClick={()=>{setEditing(true);void analyze()}}>重新分析</button>
    </div> : <>
    <h3>哪些售后问题值得优先处理？</h3>
    <p>对比相邻两期的退货、评价和客服工单。最多抽取 36 条反馈核查主题与批次，不修改业务数据。</p>
    <form onSubmit={e=>{e.preventDefault();void analyze()}}>
      <label>店铺<select value={filter.store} onChange={e=>change("store",e.target.value)}>
        <option value="">全部授权店铺</option>{stores.map(s=><option key={s} value={s}>{storeName(s)}</option>)}</select></label>
      <label>内部 SKU<input list="ri-skus" placeholder="全部 SKU" value={filter.sku} maxLength={64}
        onChange={e=>change("sku",e.target.value)}/></label>
      <datalist id="ri-skus">{skus.map(s=><option key={s} value={s}/>)}</datalist>
      <label>反馈来源<select value={filter.source} onChange={e=>change("source",e.target.value)}>
        <option value="all">全部来源</option>{Object.entries(sources).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      <div className="ri-period"><span>每期天数</span>{["7","14","30"].map(n=>
        <button type="button" key={n} aria-pressed={filter.days===n} onClick={()=>change("days",n)}>{n} 天</button>)}
        <input aria-label="每期天数" type="number" min="1" max="90" value={filter.days} required
          onChange={e=>change("days",e.target.value)}/></div>
      <label>截止日（默认最新）<input type="date" value={filter.end} min="2001-01-01" max="2099-12-31"
        onChange={e=>change("end",e.target.value)}/></label>
      <label>分析方式<select value={filter.mode} onChange={e=>change("mode",e.target.value)}>
        <option value="auto">Qwen 自动</option><option value="rules">离线规则</option></select></label>
      {report && <button type="button" onClick={()=>setEditing(false)}>收起条件</button>}
      <button disabled={busy} className="ri-primary">{busy?<LoaderCircle className="animate-spin" size={15}/>:<FileSearch size={15}/>}
        {busy?"分析中":"分析客诉"}</button>
    </form>
    </>}
    {error && <p role="alert">{error}</p>}
    {busy && (stream.preview ?? <p role="status">正在核验授权记录、归类问题并查找关联凭证…</p>)}
    {report && <QualityReport data={report} openSource={openSource}/>}
  </section>;
}

function CopyText({title, text}:{title:string; text:string}) {
  const [state,setState] = useState("");
  return <div className="ri-copy">
    <button type="button" onClick={async()=>{
      try {await navigator.clipboard.writeText(text); setState("已复制")}
      catch {setState("请手动复制下方文字")}
    }}><Copy size={13}/>{title}</button>
    <span role="status">{state}</span><p>{text}</p>
  </div>;
}

function Actions({skus,title,action}:{skus:string[];title:string;action:string}) {
  const [sku,setSku] = useState(skus[0] || "待核商品");
  const qc = sku+" · "+title+"。"+action+"。请记录复测条件与结论。";
  const draft = "您好，近期收到关于"+sku+"的「"+title+
    "」反馈，来源和原因尚待核实。请协助提供相关批号、留样及出厂质检记录，并"+action+"。谢谢。";
  return <div className="ri-actions">
    {skus.length>1 && <label>选择复核商品<select value={sku} onChange={e=>setSku(e.target.value)}>
      {skus.map(s=><option key={s}>{s}</option>)}
    </select></label>}
    <CopyText key={"qc-"+sku} title="复制质检复核建议" text={qc}/>
    <CopyText key={"draft-"+sku} title="复制供应商沟通草案" text={draft}/>
    <p>仅供人工复核。请先确认涉事商品、批次与收件方，系统不会发送或创建业务草稿。</p>
  </div>;
}

function Distribution({title, entries}:{title:string;entries:[string,number][]}) {
  const sum = entries.reduce((acc,[,n])=>acc+n,0);
  return <section><h4>{title}</h4>
    {!sum ? <p>当前范围无可展示的分布数据。</p> : entries.slice().sort((a,b)=>b[1]-a[1]).map(([label,n],i)=>
      <div className="ri-bar" key={i}><span>{label}</span>
        <div><i style={{width:`${100*n/sum}%`}}/></div><b>{n}</b><span>{(100*n/sum).toFixed(1)}%</span>
      </div>)}
  </section>;
}

export function QualityReport({data,openSource}:{data:AIScenarioResponse;openSource?:Props["openSource"]}) {
  const root = useRef<HTMLDivElement>(null);
  const [tab,setTab] = useState<Tab>("诊断概览");
  const [focus,setFocus] = useState<{label:string;items:Item[]}>();
  function navigate(next:Tab, selection?:typeof focus) {
    setFocus(selection);
    setTab(next);
    root.current?.closest(".v-dialog-body")?.scrollTo(0,0);
  }
  const [period, previous] = data.evidence;
  const now = period.value as Counts, prior = previous.value as Counts;
  const samples = data.evidence.filter(e=>e.metric==="反馈") as Item[];
  const chains = data.evidence.filter(e=>e.metric==="批次追溯");
  const refunds = data.evidence.filter(e=>e.metric==="已退款");
  const current = samples.filter(e=>e.time_range==="本期");
  const total = now.total ?? current.length;
  const topics = data.findings.map(f=>{
    const linked = samples.filter(e=>f.evidence_ids?.includes(e.evidence_id));
    return {...f,linked,items:linked.filter(e=>e.time_range==="本期"),
      rec:data.recommendations.find(r=>r.rationale.startsWith(f.title+" ·"))};
  });
  const active = topics.filter(t=>t.items.length);
  const first = active[0];
  const orderCount = (items:Item[]) => items.some(e=>e.value.order?.includes("受限")) ? null :
    new Set(items.filter(e=>e.value.order).map(e=>JSON.stringify([e.value.store,e.value.order]))).size;
  const confirmed = first && orderCount(first.items);
  const visibleChains = chains.filter(e=>!focus || focus.items.some(item=>(e.value as Chain).refs.includes(item.evidence_id)));
  const groups = new Map<string,Item[]>();
  for (const item of current) {
    const key = item.value.sku || "SKU 待核";
    if (!groups.has(key)) groups.set(key,[]);
    groups.get(key)!.push(item);
  }
  const unlinked = current.filter(e=>!e.value.order);
  const displayed = focus?.items ?? samples;
  const hasPrior = prior.orders != null;
  const keys = Object.keys(measures) as (keyof typeof measures)[];
  const main = keys.filter(k=>now[k]!=null && !["requested","unlinked"].includes(k)).slice(0,4);
  const metric = (k:keyof typeof measures) => <div key={k}><dt>{measures[k]}</dt><dd>{now[k]??"—"}</dd>
    {prior[k]!=null && <small>上期 {prior[k]}</small>}</div>;
  const evidenceButton = (label:string,items:Item[]) =>
    <button onClick={()=>navigate("证据追溯",{label,items})}>查看 {items.length} 条证据 <ChevronRight size={14}/></button>;
  const audit = data.model_audit;
  return <div className="ri-result" ref={root}>
    <div className="ri-tabs" role="group" aria-label="报告视图">{tabs.map(t=>
      <button key={t} aria-pressed={tab===t} onClick={()=>navigate(t)}>{t}</button>)}</div>
    {data.missing_items?.map(note=><p className="ri-warn" key={note}>{note}</p>)}
    {tab==="诊断概览" && <>
      <section className="ri-lead">
        <div className="ri-line"><Sparkles size={16}/>核心结论{first?.severity==="high" && <em>优先复核</em>}</div>
        <h3>{first ? `优先核查「${first.title}」` : total ? "暂未识别出明确主题" : "本期无可用反馈"}</h3>
        {first && <p>本期{now.unanalyzed ? "抽样" : ""}反馈中有 {first.items.length} 条涉及该主题{confirmed!=null && `，确认 ${confirmed} 笔独立订单`}。
          {confirmed!=null && confirmed<3 ? "不足 3 笔独立订单，需人工复核，不能据此认定批量缺陷。" : "请结合原单与质检记录复核。"}</p>}
        {first?.rec && <strong>建议：{first.rec.action}</strong>}
        {first && <div className="ri-line"><button className="ri-primary" onClick={()=>navigate("改善建议")}>查看改善建议</button>
          {evidenceButton(first.title,first.items)}</div>}
      </section>
      <dl className="ri-stats"><div><dt>本期反馈</dt><dd>{total || "—"}</dd></div>{main.map(metric)}</dl>
      <div className="ri-line ri-meta"><span>{now.orders!=null ? `确认 ${now.orders} 笔独立订单` : `本期 ${period.time_range}`}</span>
        <span>{hasPrior ? `上期 ${previous.time_range}` : "上期无可用样本，不展示环比"}</span>
        {now.unlinked!=null && <span>{now.unlinked} 条未关联原单</span>}</div>
      <details><summary><ChevronRight size={14}/>查看全部指标</summary>
        <dl className="ri-stats">{keys.map(metric)}</dl><p>“—” 表示缺失、受限或未选择。独立订单按店铺和原单去重。</p>
      </details>
      <div className="ri-charts">
        {now.returns!=null && <Distribution title="退货原因分布 · 单" entries={Object.entries(now.reasons).map(([key,n])=>[reasons[key] || "其他原因",n])}/>}
        <Distribution title="反馈来源 · 条" entries={([["退货单",now.returns],["商品评价",now.reviews],["客服工单",now.tickets]] as [string,number|null][]).filter((x):x is [string,number]=>x[1]!=null)}/>
      </div>
      {!!topics.length && <><h4>问题主题</h4><p>一笔订单可涉及多个主题，反馈数量不等于独立订单数。</p>
        {topics.map(t=><div className="ri-row" key={t.title}><div><b>{t.title}</b><p>{t.detail}</p></div>{evidenceButton(t.title,t.linked)}</div>)}</>}
    </>}
    {tab==="问题商品" && <>
      <h4>按本期反馈条数排序</h4><p>按内部 SKU 汇总已核查的反馈，不代表商品退货率。未关联记录不计作独立订单。</p>
      {!groups.size && <p>本期没有可核查的商品反馈。</p>}
      {[...groups].sort((a,b)=>b[1].length-a[1].length).map(([sku,items])=>{
        const linked = items.filter(e=>e.value.order);
        const orders = orderCount(items);
        return <section className="ri-row" key={sku}><div><b>{sku}　{items.length} 条反馈</b>
          <p>{[...new Set(items.map(e=>storeName(e.value.store)))].join("、")} · {orders==null ? "原单受限，不按商品去重" : `${orders} 笔独立订单`} · {items.length-linked.length} 条未关联</p>
          <p>{active.filter(t=>t.items.some(e=>items.includes(e))).map(t=>t.title).join("、")}</p></div>
          {evidenceButton(sku,items)}</section>;
      })}
    </>}
    {tab==="改善建议" && <>
      <h4>按核查优先级处理</h4><p>反馈是核查线索，不代表已确认商品缺陷或供应商责任。</p>
      {!active.length && <p>本期缺少可支持改善建议的反馈。</p>}
      {active.map(t=><section key={t.title} className="ri-action">
        <div className="ri-line"><h4>{t.title}</h4><em>{t.severity==="high" ? "优先复核" : "建议核查"}</em>{evidenceButton(t.title,t.items)}</div>
        <p>{t.detail}</p>
        {t.rec && <><strong>{t.rec.action}</strong>
          <Actions title={t.title} skus={[...new Set(t.items.map(e=>e.value.sku).filter((s):s is string=>!!s))]} action={t.rec.action}/></>}
      </section>)}
      {!!unlinked.length && <section className="ri-action"><h4>补齐订单关联</h4><p>核对同店原单和 SKU，无法确认的评价保留为未关联。</p>{evidenceButton("未关联反馈",unlinked)}</section>}
    </>}
    {tab==="证据追溯" && <>
      <div className="ri-line"><h4>{focus?.label || "两期反馈"} · {displayed.length} 条</h4>
        {focus && <button onClick={()=>setFocus(undefined)}>显示全部证据</button>}</div>
      <p>原文已遮蔽，中文为主题释义。批次和退款仅在有可核验关联时展示。</p>
      <div className="ri-body">
      <section>
            {displayed.map(e=>{
              const v=e.value;
              return <article key={e.evidence_id}>
                <div><b>{e.evidence_id} · {sources[v.source]}</b>　{e.time_range} · {v.day} · {storeName(v.store)} · {v.sku||"SKU 待核"}</div>
                <blockquote>{v.text}</blockquote>
                <p>{v.meaning}{v.review?" · 需复核":""}　{v.rating && v.rating+" 星"} {v.reason && (reasons[v.reason] || "其他原因")}</p>
                <p>{v.order||"未关联订单"} {v.source==="return" && " · 申请 "+v.requested+" 件 · 实收次品 "+(v.damaged??"待核")}</p>
                {openSource ? <button className="v-link" onClick={()=>openSource(v.source,e.source_id)}>查看原单 {e.source_id} ↗</button> : <span>{e.source_id}</span>}
              </article>;
            })}
      </section>
      <aside>
        <h4>发货与采购批次</h4>
        {visibleChains.map(e=>{
          const chain=e.value as Chain;
          return <article key={e.evidence_id}>
            <b>{e.evidence_id} · 发货来源 · {chain.status}</b>　{chain.refs.join(" / ")}
            {chain.batch_no && <div className="mt-2">
              <strong>发货批次 {chain.batch_no} · {chain.quantity} 件</strong>
              <p>{chain.supplier} · {chain.purchase_order}</p>
              {chain.resale_qty && <div className="my-2 rounded-md bg-emerald-50 p-2 text-emerald-900">
                <strong>其中原序列号复售 {chain.resale_qty} 件</strong>
                <p>历次入库与复检凭证 · {chain.resale_receipts?.join("、")}</p>
                <p>已核对历次发货和退回记录，复售件未重复扣减采购批次。</p>
              </div>}
            </div>}
            {chain.batch_no ? <details><summary><ChevronRight size={15}/>核对运单与质检流水</summary>
              <p>{chain.detail}</p></details> : <p>{chain.detail}{chain.quantity ? " · "+chain.quantity+" 件" : ""}</p>}
            {chain.returned?.map(item=><div key={item.ref+item.qc_txn+item.status}
              className="my-2 rounded-md border border-slate-200 bg-white p-2">
              <strong className={item.status==="已确认"?"text-emerald-800":"text-amber-800"}>
                退件批次{item.status} · {item.quantity} 件</strong>
              <p>{item.ref} · {item.return_no}</p>
              <p>{item.status==="已确认"?"面单与出库序列号一致":"面单与实物批号一致，序列号缺失"}</p>
              <p>初检{item.initial_qc} · {item.qc_txn}</p>
            </div>)}
            <p>{chain.next_step}</p>
          </article>;
        })}
        {!visibleChains.length && <p>{data.limitations.find(l=>l.startsWith("发货与采购")) || "没有可核对的批次凭证。"}</p>}
        <details><summary><ChevronRight size={15}/>本期全部关联退款</summary>
          {refunds.map(e=><p key={e.evidence_id}>{e.calculation_note} · {e.source_id}　{String(e.value)} {e.currency}</p>)}
          {!refunds.length && <p>{data.limitations.find(l=>l.startsWith("退款明细"))||"无可用的退款证据。"}</p>}
        </details>
      </aside>
      </div>
    </>}
    {tab==="执行过程" && <>
      <h4>执行信息</h4>
      <p>{data.model_used}　最近反馈 {data.data_as_of}　请求编号 {data.trace_id}</p>
      {audit && <p>模型调用 {audit.calls} 次，失败 {audit.failures} 次{audit.elapsed_ms!=null && `，总耗时 ${audit.elapsed_ms} ms`}</p>}
      {audit?.steps?.map(s=><p key={s.step}>{s.stage} · {s.model} · {s.ms} ms · 输入 / 输出 Token：{s.input_tokens??"—"} / {s.output_tokens??"—"}</p>)}
      <h4>取证过程</h4>
      {data.graph_trace.map((s,i)=><div className="ri-row" key={i}><b>{i+1}. {s.summary}</b><code>{s.node}</code></div>)}
      <h4>口径与限制</h4>{data.limitations.map(l=><p key={l}>{l}</p>)}
    </>}
  </div>;
}
