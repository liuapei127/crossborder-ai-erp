import { useState } from "react";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { Plot } from "@/components/ui/Workspace";
import { fmtMoney } from "@/lib/api";
import "./profit-analysis.css";

const factors = {
  revenue: "收入", cogs: "成本", platform_fee: "平台费", ad_spend: "广告", refund: "退款",
};
type Effects = Record<keyof typeof factors, string>;
type Group = {
  target_id: string; store_id: string; store_name: string; sku_code: string; currency: string;
  current: string; previous: string; delta: string; effects: Effects; comparable: boolean;
  issues: string[]; prev_range: string; recent_range: string;
  periods: {previous: Effects; current: Effects};
  links?: {module:"ads"|"rma"|"sales"; label:string; evidence_id:string}[];
};
export type ProfitAnalysis = {
  synthesis?: string;
  stop_reason?: string;
  citations?: string[];
  groups: Group[]; run_mode: "rules"|"model"|"partial"; model_calls: number; rounds:number;
  details: {target_id:string; id:string; title:string; note:string; refs:string[]; gaps:string[]}[];
};
export const initialProfitFilters = {store:"", currency:"", days:7, date:"", question:"", mode:"auto"};
export type ProfitFilters = typeof initialProfitFilters;
export function profitPayload(f:ProfitFilters) {
  return {
    ...(f.store && {store_id:f.store}), sales_window_days:f.days, question:f.question.trim(),
    extra:{analysis_mode:f.mode, ...(f.currency && {currency:f.currency}), ...(f.date && {as_of:f.date})},
  };
}

export function ProfitControls({value, change, stores, currencies}:{
  value:ProfitFilters; change:(value:ProfitFilters)=>void;
  stores:{id:string; name:string}[]; currencies?:string[];
}) {
  const update=(p:Partial<ProfitFilters>)=>change({...value,...p});
  return <div className="profit-controls">
    <label>店铺<select value={value.store} onChange={e=>update({store:e.target.value})}>
      <option value="">授权店铺</option>
      {stores.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}
    </select></label>
    {currencies && <label>币种<select value={value.currency} onChange={e=>update({currency:e.target.value})}>
      <option value="">按原币</option>{currencies.map(c=><option key={c}>{c}</option>)}
    </select></label>}
    <label>每期天数<select value={value.days} onChange={e=>update({days:Number(e.target.value)})}>
      {Array.from({length:30},(_,i)=><option key={i} value={i+1}>{i+1} 天</option>)}
    </select></label>
    <label>截止日<input type="date" min="1900-01-01" value={value.date} onChange={e=>update({date:e.target.value})}/></label>
    <label>分析方式<select value={value.mode} onChange={e=>update({mode:e.target.value})}>
      <option value="auto">自主取证</option><option value="quick">快速核算</option>
    </select></label>
    <label className="profit-question">想核查什么<input value={value.question} maxLength={500}
      onChange={e=>update({question:e.target.value})} placeholder="例如，广告效率变差了吗？"/></label>
  </div>;
}

export function ProfitBridge({group:g}:{group:Group}) {
  const [selected, pick] = useState<keyof Effects>("ad_spend");
  if (!g.effects || !g.periods) return <p>当前服务尚未加载五项利润桥，暂时只能查看原有账本。</p>;
  if (!g.comparable) return <p className="p-3 text-sm text-amber-800">{g.issues.join(" · ")}，仅显示已入账小计。</p>;
  const keys = Object.keys(factors) as (keyof Effects)[];
  const labels = ["上期", ...keys.map(k=>factors[k]), "本期"];
  const values = [Number(g.previous), ...keys.map(k=>Number(g.effects[k])), Number(g.current)];
  return <div className="profit-bridge">
    <div className="profit-waterfall">
      <Plot kind="bridge" labels={["增利","减利","贡献利润"]} palette={[1,3,0]}
        rows={values.map((v,i)=>({name:labels[i],v:[v],color:i===0||i===6?0:v<0?3:1,hint:labels[i]+" · "+fmtMoney(v,g.currency)}))}/>
    </div>
    <div className="profit-numbers">
      {keys.map(key=><button key={key} type="button" aria-pressed={selected===key} onClick={()=>pick(key)}>
        {factors[key]}<strong data-negative={Number(g.effects[key])<0}>{Number(g.effects[key])>0?"+":""}{g.effects[key]}</strong>
      </button>)}
    </div>
    <p>{factors[selected]}原值　{g.periods.previous[selected]} → {g.periods.current[selected]} {g.currency}　·　对利润影响 {g.effects[selected]} {g.currency}</p>
  </div>;
}

export function ProfitAnalysisPanel({data}:{data:ProfitAnalysis}) {
  const {go,user}=useWorkspace();
  return <section className="profit-report">
    <header>贡献利润核对 <span>{{rules:"规则核算",partial:"部分降级",model:"模型取证"}[data.run_mode]} · {data.rounds} 轮调查 · {data.model_calls} 次模型调用</span></header>
    {data.groups.map(g=><details key={[g.store_id,g.currency,g.sku_code].join(":")} open={data.groups.length===1}>
      <summary>{g.store_name} · {g.sku_code}　{g.comparable ? g.previous+" → "+g.current : "待核"} {g.currency}</summary>
      <p>{g.prev_range}　对比　{g.recent_range}</p>
      <ProfitBridge group={g}/>
      {data.details.filter(d=>d.target_id===g.target_id).map(d=><details key={d.id}>
        <summary>[{d.id}] {d.title} · 查看来源</summary>
        <p>{d.note}</p>
        {d.gaps.map(gap=><p key={gap}>{gap}</p>)}
        {d.refs.length>0 && <p>关联凭证（最多 30 条）　{d.refs.map((ref,i)=>{
          const mod=ref.startsWith("RF-")||ref.startsWith("RMA-")?"rma":ref.startsWith("SO-")?"sales":null;
          return <span key={ref}>{i>0?" · ":""}{mod && user?.allowed_modules.includes(mod)
            ? <button className="v-link" onClick={()=>go(mod,undefined,ref)}>{ref}</button>:ref}</span>;
        })}</p>}
        {g.links?.filter(l=>l.evidence_id===d.id && user?.allowed_modules.includes(l.module)).map(l=>
          <button key={l.label} className="v-link" onClick={()=>l.module==="ads"?go("ads","keywords",g.store_id+"|"+g.sku_code):go(l.module,undefined,l.module==="rma"?d.refs.find(ref=>ref.startsWith("RF-")):g.sku_code)}>{l.label} ↗</button>)}
      </details>)}
    </details>)}
  </section>;
}
