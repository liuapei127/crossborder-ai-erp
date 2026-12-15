import { useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ScopePopover } from "./primitives";
import { renderPlot, type PlotSpec } from "./plot.js";
import { fmtNum, fmtPct, type UserProfile } from "@/lib/api";

export function actor(user?:UserProfile|null) {
  return user ? user.display_name.split("·")[0].trim()+" · "+user.job_title+" / "+user.username : "";
}
export function Head({title,sub,info,children,more}: {
  title:string; sub?:ReactNode; info?:ReactNode; children?:ReactNode; more?:ReactNode;
}) {
  return <header className="bi-head">
    <div><div className="bi-heading"><h1>{title}</h1>
      {info && <ScopePopover title={title+" · 口径说明"}>{info}</ScopePopover>}
    </div>{sub && <p>{sub}</p>}</div>
    {Boolean(children||more) && <div className="bi-actions">
      {children}
      {more && <details className="bi-more" onBlur={e=>{
        if(!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open=false;
      }} onKeyDown={e=>{if(e.key==="Escape"){e.currentTarget.open=false; e.currentTarget.querySelector("summary")?.focus()}}}>
        <summary>更多操作 <span>⌄</span></summary>
        <div onClick={e=>{if((e.target as Element).closest("button"))e.currentTarget.closest("details")?.removeAttribute("open")}}>{more}</div>
      </details>}
    </div>}
  </header>;
}

/** Do not confuse a pending or failed request with an empty dataset. */
export function DataState({ title, loading, error, retry }: {
  title: string; loading: boolean; error: string | null; retry: () => void;
}) {
  return <div className="v214">
    <Head title={title} />
    {loading ? <div className="data-pending" aria-busy="true">
      <p role="status">正在加载{title}数据…</p>
      <div aria-hidden="true"><i/><i/><i/><i/></div>
    </div> : <div className="data-error" role="alert">
      <span>{title}暂时无法加载。{error}</span><button type="button" onClick={retry}>重新加载</button>
    </div>}
  </div>;
}

/** Keep the work queue on the first screen and charts one disclosure away. */
export function Overview({ title, children }: { title: string; children: ReactNode }) {
  return <details className="ops-overview">
    <summary>{title}</summary>
    <div className="vzBoard">{children}</div>
  </details>;
}

export const ink=["#5653d9","#0b9988","#dc921e","#db4668","#7799dd","#8e66c6"];
export function ChartCard({title,sub,actions,children}:{title:ReactNode;sub?:ReactNode;actions?:ReactNode;children:ReactNode}) {
  return <section className="vzCard"><div className="vzTitle"><h3>{title}</h3>{actions}</div>
    {sub && <div className="vzSub">{sub}</div>}{children}</section>
}
export function Plot(spec:PlotSpec){
  const el=useRef<HTMLDivElement>(null);
  const [width,setWidth]=useState(0);
  const [tip,show]=useState<{text:string;x:number;y:number}|null>(null);
  const uid=useId().replace(/[^a-zA-Z0-9]/g,"");
  useLayoutEffect(()=>{
    const box=el.current!;
    const resize=()=>setWidth(Math.max(208, Math.floor(box.getBoundingClientRect().width)));
    const observer=new ResizeObserver(resize);
    resize();observer.observe(box);
    return ()=>observer.disconnect();
  },[]);
  function point(node:EventTarget,x?:number,y?:number){
    const target=(node as Element).closest("[data-vtip]");
    if(!target)return show(null);
    const box=target.getBoundingClientRect();
    show({text:target.getAttribute("data-vtip")!,x:Math.max(8,Math.min(window.innerWidth-245,(x??box.x)+14)),y:Math.max(8,Math.min(window.innerHeight-168,(y??box.y)+16))});
  }
  // Retain the focused SVG node when opening or moving a tooltip.
  const markup=useMemo(()=>width?renderPlot(spec,width,uid):"",[spec,width,uid]);
  const html=useMemo(()=>({__html:markup}),[markup]);
  // Only plot.js creates markup. User and API labels go through its XML escaping function.
  return <>
    <div className="vzPlot" ref={el} onPointerMove={e=>point(e.target,e.clientX,e.clientY)} onPointerLeave={()=>show(null)}
      onFocus={e=>point(e.target)} onBlur={()=>show(null)} onKeyDown={e=>{if(e.key==="Escape") show(null)}}
      dangerouslySetInnerHTML={html}/>
    {tip && createPortal(<div className="vzHint" style={{left:tip.x,top:tip.y}}>{tip.text}</div>,document.body)}
  </>
}
export function Ring({items,center,caption}:{items:{label:string;value:number;color?:number}[];center:string;caption:string}){
  const total=items.reduce((sum,r)=>sum+r.value,0);
  if(!total||items.some(x=>x.value<0))return <div className="vzEmpty">暂无可拆分数据</div>
  let start=0;
  return <div className="vzDonut"><div className="vzPlot"><svg viewBox="0 0 202 202" width="100%" role="img" aria-label={caption+" "+center}>
    {items.map((d,i)=>{
      const a=d.value/total*360, offset=start;
      start+=a;
      return d.value>0 && <circle key={i} cx={101} cy={101} r={80.2} pathLength={360} transform={"rotate("+(offset-90)+" 101 101)"}
        stroke={ink[d.color??i%ink.length]} strokeWidth={28.9} fill="none" tabIndex={0}
        strokeDasharray={Math.max(.01,a-Math.min(a*.08,1.7))+" 360"}><title>{d.label+" · "+fmtNum(d.value,2)+" · "+fmtPct(a/3.6,2)}</title></circle>
    })}
    <text x="101" y="95" textAnchor="middle" fontSize={Math.min(22,185/center.length)} fontWeight="680" fill="#17274b">{center}</text>
    <text x="101" y="117" textAnchor="middle" fontSize="13" fill="#64738d">{caption}</text>
  </svg></div><div className="vzKey">{items.map((d,i)=><div key={i} title={d.label+" · "+fmtNum(d.value,2)}>
    <i style={{background:ink[d.color??i%ink.length]}}/><span>{d.label}</span><b>{fmtPct(d.value/total*100,2)}</b>
  </div>)}</div></div>
}
export function Switch({value,options,onChange}:{value:string;options:string[];onChange:(value:string)=>void}){
  return <div className="vzSwitch">{options.map(v=><button key={v} aria-pressed={value===v} onClick={()=>onChange(v)}>
    {v==="USD"?"US (USD)":v==="GBP"?"UK (GBP)":v}</button>)}</div>
}
export function Delta({value,bad=false}:{value?:number|null;bad?:boolean}){
  if(value==null||!Number.isFinite(value))return <>无可比基期</>;
  return <><span className={"vzDelta "+((value>0)===bad?"worse":"")}>{value>0?"↑":value<0?"↓":"—"} {Math.abs(value).toFixed(1)}%</span> 环比</>
}
export function Metrics({items,plain=false}:{items:{label:string;value:string;sub:ReactNode;data?:number[];color?:number;hint?:string;onClick?:()=>void}[];plain?:boolean}){
  return <div className={"vzKpis"+(plain?" vzPlain":"")}>
    {items.map(({label,value,sub,data=[],color,hint,onClick},i)=>{
      const min=Math.min(...data),max=Math.max(...data),c=ink[color??i];
      const points=data.map((n,j)=>[2+84*j/Math.max(1,data.length-1),max===min?17:27-22*(n-min)/(max-min)]);
      const path=points.map(([x,y],j)=>{
        if(!j)return "M"+x+" "+y;
        const [a,b]=points[j-1],mid=(a+x)/2;
        return "C"+mid+" "+b+" "+mid+" "+y+" "+x+" "+y;
      }).join(" ");
      const help=hint||label+" · "+(typeof sub==="string"?sub:value);
      const split=value.match(/^(USD|GBP|CNY) (.*)$/);
      return <article className="vzKpi" key={label} title={help} onClick={onClick}
        role={onClick?"button":undefined} tabIndex={onClick?0:undefined} onKeyDown={e=>{if(onClick && (e.key==="Enter" || e.key===" ")){e.preventDefault();onClick()}}}>
        <div>{label} {!plain&&<span className="vzHelp" aria-label={help}>?</span>}</div>
        <strong>{split?<><span className="vzIso">{split[1]}</span> {split[2]}</>:value}</strong>
        <small>{sub}</small>
        {points.length>0 && Number.isFinite(max) && <svg className="vzSpark" viewBox="0 0 90 34" aria-hidden="true">
          <title>{data.map(v=>Number(v.toFixed(2))).join(" · ")}</title>
          <path d={path+"L86 33H2Z"} fill={c} opacity=".09"/><path d={path} stroke={c} strokeWidth={2.2} fill="none"/>
          <circle cx={points.at(-1)![0]} cy={points.at(-1)![1]} r={2.8} fill={c}/>
        </svg>}
      </article>
    })}
  </div>
}
export function Bars({title,sub,labels,rows,alert,red=false}:{
  title:string;sub:string;labels:string[];rows:PlotSpec["rows"];alert:string;red?:boolean;
}){
  const warnings=rows.filter(d=>red?Number(d.v[1])>0:d.v[0]!=null&&d.v[1]!=null&&d.v[0]<d.v[1]);
  return <ChartCard title={title} sub={sub}>
    <div className="vzCompare"><Plot kind="group" labels={labels} unit="天" palette={[0,red?3:1]} rows={rows}/>
      <aside><b>{alert} · {warnings.length} 项</b>
        {warnings.map((r,i)=><div key={i}>{r.name}<strong>{!red&&Number(r.v[0]).toFixed(1)+" 天 < "}{Number(r.v[1]).toFixed(red?1:0)} 天</strong></div>)}
      </aside>
    </div>
  </ChartCard>
}
