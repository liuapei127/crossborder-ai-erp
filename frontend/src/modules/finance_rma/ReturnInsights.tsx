import { useRef, useState } from "react";
import { ChevronRight, Copy, FileSearch, LoaderCircle, ScanLine } from "lucide-react";
import { runAIScenario, type AIScenarioResponse, type EvidenceItem } from "@/lib/api";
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
type Counts = Record<keyof typeof measures,number|null> & {reasons:Record<string,number>};
const initial = {store:"", sku:"", end:"", days:"7", source:"all", mode:"auto"};

export function ReturnInsights({stores, skus, openSource}:Props) {
  const [filter, setFilter] = useState(initial);
  const [report, setReport] = useState<AIScenarioResponse|null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);
  function change(key:keyof typeof initial, value:string) {
    seq.current++;
    setFilter(old=>({...old,[key]:value}));
    setBusy(false);
    setError("");
    setReport(null);
  }
  async function analyze() {
    const id = ++seq.current;
    setBusy(true);
    setReport(null);
    setError("");
    try {
      const result = await runAIScenario("return_insights",{
        store_id:filter.store || undefined, sku_code:filter.sku.trim() || undefined,
        extra:{as_of:filter.end || undefined, days:Number(filter.days), source:filter.source, mode:filter.mode},
      });
      if (seq.current !== id) return;
      if (result.evidence[0]?.evidence_id!=="P1" || result.evidence[1]?.evidence_id!=="P2")
        throw new Error("服务未返回两期证据，请检查 Agent 09 版本。");
      setReport(result);
    } catch (e) {
      if (seq.current===id) setError(e instanceof Error ? e.message : "查询失败，请重试");
    } finally {
      if (seq.current===id) setBusy(false);
    }
  }
  return <section className="ri09" aria-label="客诉与质量分析">
    <div className="ri-heading"><ScanLine size={18}/><h3>客诉与质量追溯</h3><span>演示数据 · 只读</span></div>
    <form onSubmit={e=>{e.preventDefault();void analyze()}}>
      <label>店铺<select value={filter.store} onChange={e=>change("store",e.target.value)}>
        <option value="">全部授权店铺</option>{stores.map(s=><option key={s}>{s}</option>)}</select></label>
      <label>内部 SKU<input list="ri-skus" placeholder="全部 SKU" value={filter.sku} maxLength={64}
        onChange={e=>change("sku",e.target.value)}/></label>
      <datalist id="ri-skus">{skus.map(s=><option key={s} value={s}/>)}</datalist>
      <label>反馈来源<select value={filter.source} onChange={e=>change("source",e.target.value)}>
        <option value="all">全部来源</option>{Object.entries(sources).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      <label>截止日（默认最新）<input type="date" value={filter.end} min="2001-01-01" max="2099-12-31"
        onChange={e=>change("end",e.target.value)}/></label>
      <label>每期天数<input type="number" min="1" max="90" value={filter.days} required
        onChange={e=>change("days",e.target.value)}/></label>
      <label>分析方式<select value={filter.mode} onChange={e=>change("mode",e.target.value)}>
        <option value="auto">Qwen 自动</option><option value="rules">离线规则</option></select></label>
      <button disabled={busy} className="bi-primary">{busy?<LoaderCircle className="animate-spin" size={15}/>:<FileSearch size={15}/>}
        {busy?"分析中":"分析客诉"}</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {busy && <p role="status">正在核验授权记录、归类问题并查找关联凭证…</p>}
    {!report && !busy && !error && <p>按反馈日期对比相邻两期，每次最多核对 36 条。切换条件后请重新分析。</p>}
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

function QualityReport({data,openSource}:{data:AIScenarioResponse;openSource:Props["openSource"]}) {
  const [period, previous] = data.evidence;
  const now = period.value as Counts, prior = previous.value as Counts;
  const samples = data.evidence.filter(e=>e.metric==="反馈") as Item[];
  const chains = data.evidence.filter(e=>e.metric==="批次追溯");
  const refunds = data.evidence.filter(e=>e.metric==="已退款");
  const reasons = Object.entries(now.reasons).map(([k,v])=>k+" × "+v).join("　");
  return <div className="ri-result">
    <header><strong>{data.summary}</strong><p>{data.model_used}　最近反馈 {data.data_as_of}　{data.trace_id}</p></header>
    {data.missing_items?.map(note=><p className="ri-warn" key={note}>{note}</p>)}
    <p className="ri-dates"><span>本期 {period.time_range}</span><span>上期 {previous.time_range}</span>
      <span>“—” 表示缺失、受限或未选择</span></p>
    <dl>{(Object.keys(measures) as (keyof typeof measures)[]).map(k=><div key={k}>
      <dt>{measures[k]}</dt><dd>{now[k]??"—"}</dd><small>上期 {prior[k]??"—"}</small>
    </div>)}</dl>
    {reasons && <p>本期退货原因　{reasons}</p>}
    <div className="ri-body">
      <section>
        <h4>问题主题与证据</h4>
        <p>同一订单可涉及多个主题。下方原文已遮蔽，中文为主题释义。</p>
        {data.findings.map((f,i)=>{
          const ids = (f as typeof f & {evidence_ids:string[]}).evidence_ids;
          const linked = samples.filter(s=>ids.includes(s.evidence_id));
          const rec = data.recommendations.find(r=>r.rationale.startsWith(f.title+" ·"));
          const skus = [...new Set(linked.filter(s=>s.time_range==="本期")
            .map(s=>s.value.sku).filter((s):s is string=>!!s))];
          return <details key={f.title} open={i===0}>
            <summary><ChevronRight size={15}/><b>{f.title}</b>
              {f.severity==="high" && <em>优先复核</em>}<span>{linked.length} 条证据</span>
            </summary>
            <p>{f.detail}</p>
            {linked.map(e=>{
              const v=e.value;
              return <article key={e.evidence_id}>
                <div><b>{e.evidence_id} · {sources[v.source]}</b>　{e.time_range} · {v.day} · {v.store} · {v.sku||"SKU 待核"}</div>
                <blockquote>{v.text}</blockquote>
                <p>{v.meaning}{v.review?" · 需复核":""}　{v.rating && v.rating+" 星"} {v.reason}</p>
                <p>{v.order||"未关联订单"} {v.source==="return" && " · 申请 "+v.requested+" 件 · 实收次品 "+(v.damaged??"待核")}</p>
                <button className="v-link" onClick={()=>openSource(v.source,e.source_id)}>查看原单 {e.source_id} ↗</button>
              </article>;
            })}
            {rec && <Actions title={f.title} skus={skus} action={rec.action}/>}
          </details>;
        })}
      </section>
      <aside>
        <h4>发货与采购批次</h4>
        {chains.map(e=>{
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
        {!chains.length && <p>{data.limitations.find(l=>l.startsWith("发货与采购")) || "没有可核对的批次凭证。"}</p>}
        <details><summary><ChevronRight size={15}/>关联退款</summary>
          {refunds.map(e=><p key={e.evidence_id}>{e.calculation_note} · {e.source_id}　{String(e.value)} {e.currency}</p>)}
          {!refunds.length && <p>{data.limitations.find(l=>l.startsWith("退款明细"))||"无可用的退款证据。"}</p>}
        </details>
        <details open><summary><ChevronRight size={15}/>口径与限制</summary>
          {data.limitations.map(l=><p key={l}>{l}</p>)}</details>
        <details><summary><ChevronRight size={15}/>取证过程</summary>
          {data.graph_trace.map((s,i)=><p key={i}>{s.node} · {s.summary}</p>)}</details>
      </aside>
    </div>
  </div>;
}
