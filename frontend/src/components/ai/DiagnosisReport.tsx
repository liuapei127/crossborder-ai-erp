import { useRef, useState, type ReactNode } from "react";
import { ArrowRight, Sparkles } from "lucide-react";
import type { AIScenarioResponse } from "@/lib/api";
import { AIMarkdownReport } from "./AIMarkdownReport";
import "./diagnosis-report.css";

export function Conclusion({children}: {children:ReactNode}) {
  return <section className="diagnosis-lead">
    <div><Sparkles size={16}/>核心结论</div>
    {children}
  </section>;
}

type Props = {
  result: AIScenarioResponse;
  detailLabel: string;
  children: ReactNode;
  overview?: (open:()=>void)=>ReactNode;
  summary?: string;
  notices?: ReactNode;
  lead?: (open:()=>void)=>ReactNode;
};

export function DiagnosisReport({result,detailLabel,children,overview,summary,notices,lead}:Props) {
  const [view,setView] = useState("诊断概览");
  const root = useRef<HTMLDivElement>(null);
  const tabs = ["诊断概览",detailLabel,"改善建议","证据追溯","执行过程"];
  function open(next:string) {
    setView(next);
    root.current?.closest(".v-dialog-body")?.scrollTo(0,0);
    root.current?.querySelectorAll<HTMLButtonElement>(".diagnosis-tabs button")[tabs.indexOf(next)]?.focus({preventScroll:true});
  }
  const detail = ()=>open(detailLabel);
  const text = (summary ?? result.summary).replace(/^【演示数据】/,"").trim();
  const audit = result.model_audit;
  const profit = result.profit_analysis;
  const actions = [...result.recommendations].sort((a,b)=>a.priority.localeCompare(b.priority));
  return <div ref={root} className="diagnosis-report">
    <div className="diagnosis-tabs" role="group" aria-label="报告视图">
      {tabs.map(t=><button key={t} type="button" aria-pressed={view===t} onClick={()=>open(t)}>{t}</button>)}
    </div>
    {notices}
    {!result.success && <p className="diagnosis-note">本次未命中完整结果，请核对条件及数据权限。</p>}
    {result.missing_items?.map((item,i)=><p className="diagnosis-note" key={i}>{item}</p>)}
    {view==="诊断概览" && <>
      {lead ? lead(detail) : <Conclusion>
        <div role="status">{text.length>260 ? <details><summary>{text.split("\n")[0].slice(0,120)}… 展开全文</summary><AIMarkdownReport content={text}/></details> :
          <AIMarkdownReport content={text || "暂无可核实的结论，请检查数据范围。"}/>}</div>
        {actions.length>0 && <p>建议：{actions[0].action}</p>}
        <div className="diagnosis-links"><button type="button" onClick={detail}>{detailLabel}<ArrowRight size={14}/></button>
          <button type="button" onClick={()=>open("改善建议")}>查看改善建议</button>
          <button type="button" onClick={()=>open("证据追溯")}>查看 {result.evidence.length} 条证据</button>
        </div>
      </Conclusion>}
      {overview?.(detail)}
      {!!result.findings.length && <details className="diagnosis-limits">
        <summary>详细发现（{result.findings.length}）</summary>
        {result.findings.map((f,i)=><div key={i}>
          <strong>{f.severity==="high" ? "优先核查 · " : ""}{f.title}</strong><p>{f.detail}</p>
        </div>)}
      </details>}
    </>}
    {/* Keep draft selections, chart controls and drill-downs alive across views. */}
    <div hidden={view!==detailLabel}>{children}</div>
    {view==="改善建议" && <section className="diagnosis-list">
      {profit?.synthesis && <section className="diagnosis-lead">
        <div><Sparkles size={16}/>综合建议</div><p>{profit.synthesis}</p>
      </section>}
      {actions.map((r,i)=>{
        const evidence = profit ? result.evidence.filter(e => e.evidence_id && r.evidence_ids?.includes(e.evidence_id)) : [];
        const reviewed = evidence.some(e => e.evidence_id && profit?.citations?.includes(e.evidence_id));
        return <div key={i}><strong>{r.priority} · {r.action}</strong>
          {r.requires_approval && <span className="diagnosis-note">需人工审批</span>}<p>{r.rationale}</p>
          {!!evidence.length && <details className="text-xs text-slate-600">
            <summary>{reviewed ? "模型已复核" : "依据已核验数据"} · 查看 {evidence.length} 条依据</summary>
            {evidence.map(e=><p key={e.evidence_id}>[{e.evidence_id}] {e.metric}　{String(e.value)} {e.currency}　{e.time_range}</p>)}
          </details>}
        </div>;
      })}
      {profit && profit.groups.filter(g=>!g.comparable).map(g=><p key={g.target_id} className="diagnosis-note">
        {g.store_name} · {g.sku_code} · {g.currency}　{g.issues.join("；")}。请先核对两期入账凭证，再分析变化。
      </p>)}
      {!actions.length && (profit?.stop_reason === "changed"
        ? <p>取证期间数据发生变化，已撤回原建议。请重新运行分析。</p>
        : profit && !profit.groups.length ? <p>所选范围没有入账记录，请调整商品、店铺或截止日。</p>
        : !profit || profit.groups.some(g=>g.comparable) ? <p>本次未返回独立的改善建议，请结合业务明细复核。</p> : null)}
      <div className="diagnosis-links"><button type="button" onClick={detail}>{detailLabel}<ArrowRight size={14}/></button>
        <button type="button" onClick={()=>open("证据追溯")}>核对证据</button></div>
    </section>}
    {view==="证据追溯" && <section className="diagnosis-list">
      <h4>证据编号 / 来源</h4>
      {!result.evidence.length && <p>未返回可展示的证据。</p>}
      {result.evidence.map((e,i)=><details key={i}>
        <summary>{[e.evidence_id,e.metric,e.source_id].filter(Boolean).join(" · ")}</summary>
        <p>{e.time_range}　{e.calculation_note}　{e.document_status}</p>
        <pre>{e.value==null ? "—" : typeof e.value==="object" ? JSON.stringify(e.value,null,2) : String(e.value)} {e.currency || e.unit}</pre>
      </details>)}
    </section>}
    {view==="执行过程" && <section className="diagnosis-list">
      <h4>执行记录</h4><p>{result.model_used}　数据截至 {result.data_as_of || "待核"}　执行编号 {result.trace_id}</p>
      {audit && <p>模型调用 {audit.calls} 次，失败 {audit.failures} 次{audit.elapsed_ms!=null && ` · ${audit.elapsed_ms} ms`}</p>}
      {result.graph_trace.map((s,i)=><div key={i}><strong>{i+1}. {s.summary}</strong><p>{s.node} · {s.status}</p></div>)}
      {!result.graph_trace.length && <p>本次未返回分步记录。</p>}
    </section>}
    {!!result.limitations.length && <details className="diagnosis-limits"><summary>数据口径与限制（{result.limitations.length}）</summary>
      {result.limitations.map((item,i)=><p key={i}>{item}</p>)}</details>}
  </div>;
}
