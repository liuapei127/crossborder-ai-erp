import { ChevronDown } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { fmtMoney, fmtNum, fmtPct } from "@/lib/api";
import type { ProfitResp } from "./DashboardPage";

type Metric = { name: string; amount: number | null; color: string; delta?: number; days: number[]; hint: string };
type Point = [number, number];
const indigo = "#5653d9", teal = "#0b9988", amber = "#dc921e", rose = "#db4668", blue = "#7799dd";

// 复用原型的分日权重。按累计分值取整，让七天合计始终等于原币周额。
function allocate(amount: number | null, weights: number[]) {
  if (amount == null) return [];
  let cumulative = 0, previous = 0;
  return weights.map(weight => {
    cumulative += weight;
    const cents = Math.round(Math.round(amount * 100) * cumulative / 100);
    const day = (cents - previous) / 100;
    previous = cents;
    return day;
  });
}

function curve(points: Point[]) {
  return points.map(([x,y], i) => {
    if (!i) return `M${x} ${y}`;
    const [a,b] = points[i-1];
    const mid = (a+x)/2;
    return `C${mid} ${b} ${mid} ${y} ${x} ${y}`;
  }).join(" ");
}

function MetricCard({ metric, currency, dates, onClick }: {
  metric: Metric; currency: string; dates: string[]; onClick: () => void;
}) {
  const { amount, days, name, hint, color, delta } = metric;
  const min = Math.min(...days), max = Math.max(...days);
  const points: Point[] = days.map((v,i) => [2 + i*14, min === max ? 17 : 27 - 22*(v-min)/(max-min)]);
  const previous = amount != null && delta != null ? Math.round((amount - delta) * 100)/100 : null;
  const change = previous != null && previous > 0 && delta != null ? delta / previous * 100 : null;
  const worse = change != null && ([rose,amber].includes(color) ? change > 0 : change < 0);
  const explanation = amount == null ? "岗位已脱敏" : [
    hint, currency + " · 分日演示", ...days.map((value,i) => dates[i] + "  " + fmtNum(value,2)),
  ].join("\n");
  return <button className="bi-kpi" onClick={onClick} title={explanation}>
    <span>{name}<i aria-label={hint}>?</i></span>
    <strong>{amount == null ? "—" : <><span>{currency}</span> {fmtNum(amount,2)}</>}</strong>
    <small>{change == null ? (amount == null ? "岗位已脱敏" : "无可比基期") :
      <><b className={worse ? "worse" : ""}>{change > 0 ? "↑" : change < 0 ? "↓" : "—"} {Math.abs(change).toFixed(1)}%</b> 环比</>}</small>
    {!!days.length && <svg aria-hidden="true" viewBox="0 0 90 34">
      <path d={curve(points) + "L86 33H2Z"} fill={color} opacity=".09"/>
      <path d={curve(points)} stroke={color} strokeWidth="2.2" fill="none"/>
      <circle cx="86" cy={points[6][1]} r="2.8" fill={color}/>
    </svg>}
  </button>;
}

function Trend({ metrics, currency, dates }: { metrics: Metric[]; currency: string; dates: string[] }) {
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(553);
  const [hover, setHover] = useState<number | null>(null);
  const id = useId();
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(208, Math.floor(entry.contentRect.width))));
    observer.observe(container.current!);
    return () => observer.disconnect();
  }, []);
  const series = metrics.filter(m => m.days.length);
  const values = series.flatMap(m => m.days);
  const floor = Math.min(...values, 0);
  const raw = (Math.max(...values,1) - floor)/4;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = ([1,1.25,1.5,2,2.5,3,4,5,6,7.5,8,10].find(k => k * power >= raw) ?? 10)*power;
  const left = width < 370 ? 40 : 51;
  const dx = (width - 14 - left) / 7;
  const x = (i: number) => left + (i+.5)*dx;
  const y = (v: number) => 186 - (v - floor)*40/step;
  return <>
    <div className="bi-legend">{series.map(m => <span key={m.name}><i style={{color:m.color}}/>{m.name}</span>)}</div>
    <div className="bi-plot" ref={container}>
      <svg viewBox={`0 0 ${width} 214`} width="100%" height="214" role="img" aria-label={currency + " 近七天经营趋势"}>
        <text x={left} y="11">{currency}</text>
        {[0,1,2,3,4].map(i => <g key={i}>
          <line x1={left} x2={width-14} y1={186-i*40} y2={186-i*40} stroke="#e2e7f0" strokeDasharray={i ? "4 4" : undefined}/>
          <text x={left-7} y={190-i*40} textAnchor="end">{Number((floor+i*step).toFixed(2)).toLocaleString("en-US")}</text>
        </g>)}
        {series.map(({name,days,color},j) => {
          const path = curve(days.map((v,i) => [x(i),y(v)]));
          return <g key={name}>
            <defs><linearGradient id={id+j} x1="0" x2="0" y1="0" y2="1">
              <stop stopColor={color} stopOpacity=".17"/><stop offset="1" stopColor={color} stopOpacity=".01"/>
            </linearGradient></defs>
            <path fill={`url(#${id+j})`} d={path + `L${x(6)} ${y(0)} H${x(0)}Z`}/>
            <path d={path} stroke={color} strokeWidth="2.5" fill="none"/>
            {days.map((v,i) => <circle key={i} cx={x(i)} cy={y(v)} r="3.6" stroke="white" strokeWidth="1.5" fill={color}/>)}
          </g>;
        })}
        {dates.map((date,i) => <g key={date}>
          {(dx>35 || i%2===0) && <text x={x(i)} y="207" textAnchor="middle">{date}</text>}
          <rect x={left+i*dx} y="21" width={dx} height="170" fill={hover===i ? "#575cd50d" : "transparent"}
            tabIndex={0} aria-label={date+" "+series.map(m => m.name+fmtMoney(m.days[i],currency)).join("，")}
            onFocus={() => setHover(i)} onBlur={() => setHover(null)}
            onPointerEnter={() => setHover(i)} onPointerLeave={() => setHover(null)} />
        </g>)}
      </svg>
      {hover != null && <div className="bi-tip" style={hover > 3 ? {right: "48%"} : {left:"48%"}}>
        <b>{dates[hover]} · {currency}</b>{series.map(m => <div key={m.name}>{m.name}　{fmtNum(m.days[hover],2)}</div>)}
      </div>}
    </div>
  </>;
}

interface OverviewProps {
  profit: ProfitResp | null;
  advertising: { date_range: string; items: {currency:string; total_store_sales:number; spend:number}[] } | null;
  canViewCost: boolean;
  showStats: () => void;
  showProfit: () => void;
}

export function BusinessOverview({profit, advertising, canViewCost, showStats, showProfit}: OverviewProps) {
  const [choice, setChoice] = useState("USD");
  const currencies = canViewCost ? Object.keys(profit?.totals_by_currency ?? {}) :
    Array.from(new Set(advertising?.items.map(x => x.currency)));
  const currency = currencies.includes(choice) ? choice : currencies[0];
  if (!currency) return <p role="status">当前授权范围内暂无经营数据</p>;
  const totals = profit?.totals_by_currency[currency];
  const ad = advertising?.items.find(a => a.currency === currency);
  const sales = totals?.revenue ?? ad?.total_store_sales ?? null;
  const spend = totals?.ad_spend ?? ad?.spend ?? null;
  const refund = totals?.refund ?? null;
  const net = totals?.contribution_profit ?? null;
  const range = profit?.recent_range ?? advertising?.date_range ?? "";
  const start = Date.parse(range.slice(0,10));
  const dates = Array.from({length:7}, (_,i) => Number.isFinite(start)
    ? new Date(start+i*86400000).toISOString().slice(5,10).replace("-", ".") : "第"+(i+1)+"天");
  const delta = (field: "revenue_delta" | "ad_spend_delta" | "refund_delta" | "profit_delta") =>
    profit?.items.filter(r => r.currency === currency).reduce((v,r) => v+r[field],0);
  const metrics: Metric[] = [
    { name:"销售收入", amount:sales, color:indigo, delta:delta("revenue_delta"), days:allocate(sales,[12,14,13,15,15,16,15]), hint:"所选站点近七天的销售收入" },
    { name:"广告花费", amount:spend, color:amber, delta:delta("ad_spend_delta"), days:allocate(spend,[11,14,15,13,14,17,16]), hint:totals ? "财务流水中已入账的广告花费" : "SP 归因窗口内的广告花费" },
    { name:"退款损耗", amount:refund, color:rose, delta:delta("refund_delta"), days:allocate(refund,[9,14,10,16,13,21,17]), hint:"已入账的退款金额，不含审批中的退款" },
    { name:"贡献利润", amount:net, color:teal, delta:delta("profit_delta"), days:allocate(net,[15,12,17,16,12,13,15]), hint:"销售收入减采购成本、平台费、广告花费和退款" },
  ];
  const parts: [string,number,string][] = totals ? [
    ["采购成本", totals.cogs, indigo], ["平台费用",totals.platform_fee,blue], ["广告花费",totals.ad_spend,amber],
    ["退款损耗",totals.refund,rose], ["贡献利润",totals.contribution_profit,teal],
  ] : sales != null && spend != null ? [["其余销售额",sales-spend,indigo],["广告花费",spend,amber]] : [];
  const slices = parts.map(([name,value,color],i) => ({
    name,value,color, angle:sales ? value/sales*360 : 0,
    offset:sales ? parts.slice(0,i).reduce((n,p) => n+p[1],0)/sales*360 : 0,
  }));
  const canDraw = sales != null && sales > 0 && slices.every(s => s.value >= 0);
  return <div className="bi-board">
    <div className="bi-kpis">{metrics.map((m,i) =>
      <MetricCard key={m.name} metric={m} currency={currency} dates={dates} onClick={i === 3 && canViewCost ? showProfit : showStats}/>)}</div>
    <div className="bi-pair">
      <section className="bi-panel">
        <div className="bi-title"><h3>经营趋势</h3>
          <div className="bi-switch">{[...currencies].sort((a,b) => b.localeCompare(a)).map(c =>
            <button key={c} aria-pressed={currency===c} onClick={() => setChoice(c)}>
              {c==="USD" ? "US" : c==="GBP" ? "UK" : c} ({c})
            </button>)}</div>
        </div>
        <div className="bi-sub">{dates[0]} – {dates[6]} · {currency} · 周快照按日模拟分摊</div>
        <Trend metrics={[metrics[0],metrics[3],metrics[1]]} dates={dates} currency={currency}/>
      </section>
      <section className="bi-panel">
        <div className="bi-title"><h3>{totals ? "成本与贡献利润结构" : "销售收入结构"}</h3></div>
        <div className="bi-sub">{totals ? "按销售额拆分 · 采购与平台费取演示账本" : "按授权站点的 SP 广告花费拆分"}</div>
        <div className="bi-donut">
          {canDraw ? <svg viewBox="0 0 202 202" role="img" aria-label={currency+" 销售收入构成"}>
            {slices.filter(s => s.value>0).map(s => <circle key={s.name} cx="101" cy="101" r="80.2" fill="none"
              strokeWidth="28.9" stroke={s.color} transform={`rotate(${s.offset-90} 101 101)`} pathLength="360"
              strokeDasharray={`${s.angle - Math.min(s.angle*.08,1.7)} 360`}>
              <title>{s.name} · {fmtMoney(s.value,currency)} · {fmtPct(s.angle/3.6,2)}</title></circle>)}
            <text x="101" y="95" fontWeight="680" fontSize="21" textAnchor="middle" fill="#17274b">
              {net!=null ? fmtPct(net/sales*100,2) : fmtNum(sales,2)}
            </text>
            <text x="101" y="117" fontSize="13" textAnchor="middle" fill="#64738d">{totals ? "贡献利润率" : "销售收入"}</text>
          </svg> : <p>{sales ? "含负值，按明细展示" : "无有效销售额，无法计算占比"}</p>}
          <div className="bi-key">{slices.map(s => <div key={s.name} title={fmtMoney(s.value,currency)}>
            <i style={{background:s.color}}/>{s.name}<b>{sales && sales>0 ? fmtPct(s.angle/3.6,2) : "—"}</b>
          </div>)}</div>
        </div>
      </section>
    </div>
    <details className="bi-detail bi-review">
      <summary>
        经营数据核对
        <span>{dates[0]} – {dates[6]} · {currency}</span>
        <ChevronDown size={17} aria-hidden="true"/>
      </summary>
      <div className="bi-review-grid">
        <section>
          <h4>每日经营数据 <span>按周额模拟分摊</span></h4>
          <div className="overflow-x-auto">
            <table aria-label={`每日经营数据（${currency}）`}>
              <thead><tr>
                <th scope="col">日期</th>
                {metrics.map(m => <th scope="col" key={m.name}>{m.name}</th>)}
              </tr></thead>
              <tbody>{dates.map((date,i) => <tr key={date}>
                <th scope="row">{date}</th>
                {metrics.map(m => <td key={m.name}>{fmtNum(m.days[i],2)}</td>)}
              </tr>)}</tbody>
              <tfoot><tr>
                <th scope="row">合计</th>
                {metrics.map(m => <td key={m.name}>{fmtNum(m.amount,2)}</td>)}
              </tr></tfoot>
            </table>
          </div>
        </section>
        <section className={totals ? undefined : "self-start"}>
          <h4>收入结构</h4>
          <div className="overflow-x-auto">
            <table aria-label={`收入结构（${currency}）`}>
              <thead><tr><th scope="col">项目</th><th scope="col">金额</th><th scope="col">占销售收入</th></tr></thead>
              <tbody>{slices.map(s => <tr key={s.name}>
                <th scope="row">{s.name}</th>
                <td>{fmtNum(s.value,2)}</td>
                <td>
                  <div className="bi-share">
                    {canDraw && <span aria-hidden="true"><i style={{width: s.angle/3.6 + "%", background:s.color}}/></span>}
                    <span>{sales != null && sales > 0 ? fmtPct(s.angle/3.6,2) : "—"}</span>
                  </div>
                </td>
              </tr>)}</tbody>
              <tfoot><tr>
                <th scope="row">销售收入</th><td>{fmtNum(sales,2)}</td>
                <td>{sales != null && sales > 0 ? fmtPct(100,2) : "—"}</td>
              </tr></tfoot>
            </table>
          </div>
        </section>
      </div>
      <p>环比以同币种上周合计为基准，基准缺失或不大于零时不显示。</p>
    </details>
  </div>;
}
