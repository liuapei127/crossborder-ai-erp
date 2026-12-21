import { useId, useState } from "react";
import { BarChart3, Boxes, CalendarRange, CircleAlert, TrendingUp } from "lucide-react";
import type { ProcurementMeta, ReplenishmentDecision as Decision, ReplenishmentStrategy as Strategy } from "@/lib/api";
import { money } from "./ui";
import "./replenishment-charts.css";

type Forecast = NonNullable<Decision["projection"]>;
const formatAmount = new Intl.NumberFormat("zh-CN", {minimumFractionDigits: 2, maximumFractionDigits: 2});

function StockCurve({ projection: p, qty }: { projection: Forecast; qty: number }) {
  // Prefer the most complete scenario with the actual baseline order quantity.
  const baseline = p.scenarios.reduce((best, s, i) =>
    s.purchase_qty === qty && s.name !== "按日缺口试算" ? i : best, 0);
  const [index, setIndex] = useState(baseline);
  const [focus, setFocus] = useState<number | null>(null);
  const gradient = useId();
  const scenario = p.scenarios[index] ?? p.scenarios[baseline];
  const data = scenario.daily;
  const n = data.length;
  if (!n) return <p>暂无可用的逐日推演数据。</p>;
  const unit = Math.max(1, Math.ceil(Math.max(p.safety_stock, ...data.map(d => d.available)) / 4));
  const peak = unit * 4;
  const x = (i: number) => (i + .5) * 720 / n;
  const y = (amount: number) => 176 - 162 * amount / peak;
  const points = data.map((d, i) => x(i) + "," + y(d.available)).join(" ");
  const at = Math.min(n - 1, focus ?? Math.max(0, (scenario.first_gap ?? p.purchase_day) - 1));
  const sample = data[at];
  const hover = (el: HTMLDivElement, clientX: number) => {
    const rect = el.getBoundingClientRect();
    setFocus(Math.max(0, Math.min(n - 1, Math.floor((clientX - rect.left) / rect.width * n))));
  };
  const description = "第 " + sample.day + " 天，到货 " + sample.incoming + " 件，需求 " + sample.demand
    + " 件，日末可售 " + sample.available + " 件，缺货 " + sample.lost + " 件";
  return <section aria-label="按日库存推演" className="rp-box rp-stock">
    <div className="rp-title">
      <h3><TrendingUp size={17}/>库存走势</h3>
      <select aria-label="库存推演方案" value={index} onChange={e => { setIndex(Number(e.target.value)); setFocus(null); }}>
        {p.scenarios.map((s, i) => <option key={s.name} value={i}>{s.name}</option>)}
      </select>
    </div>
    <p className="rp-caption">{p.warehouse} · 未来 {p.days} 天 · 按日均销量推演至 {p.end_date}</p>
    <div className="rp-legend">
      <span><i className="rp-line"/>日末可售</span>
      <span><i className="rp-safe"/>安全库存 {p.safety_stock} 件</span>
      <span><i className="rp-incoming"/>到货</span>
      <span><i className="rp-short"/>缺货日</span>
    </div>
    <div className="rp-plot">
      <div className="rp-axis" aria-hidden="true">{[4,3,2,1,0].map(v =>
        <span key={v}>{v * unit}</span>)}</div>
      <div className="rp-curve" role="slider" aria-label="查看每天的库存和缺口" tabIndex={0}
        aria-valuemin={1} aria-valuemax={n} aria-valuenow={sample.day} aria-valuetext={description}
        onPointerDown={e => hover(e.currentTarget, e.clientX)}
        onPointerMove={e => hover(e.currentTarget, e.clientX)}
        onKeyDown={e => {
          if (e.key === "ArrowLeft" || e.key === "ArrowDown") setFocus(Math.max(0, at - 1));
          else if (e.key === "ArrowRight" || e.key === "ArrowUp") setFocus(Math.min(n - 1, at + 1));
          else if (e.key === "Home") setFocus(0);
          else if (e.key === "End") setFocus(n - 1);
          else return;
          e.preventDefault();
        }}>
        <svg viewBox="0 0 720 190" preserveAspectRatio="none" aria-hidden="true">
          <defs><linearGradient id={gradient} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#5960e5" stopOpacity=".27"/>
            <stop offset="100%" stopColor="#5960e5" stopOpacity=".03"/>
          </linearGradient></defs>
          {data.map((d, i) => d.lost > 0 && <rect key={d.day} x={i * 720 / n} y="14" width={720 / n + .1} height="162" fill="#ffe4df"/>)}
          {[0,1,2,3,4].map(v => <line key={v} x1={0} x2={720} y1={y(v * unit)} y2={y(v * unit)} stroke="#e0e6f0" strokeDasharray={v ? "3 4" : undefined}/>)}
          <polygon points={x(0) + ",176 " + points + " " + x(n - 1) + ",176"} fill={"url(#" + gradient + ")"}/>
          <line x1="0" x2="720" y1={y(p.safety_stock)} y2={y(p.safety_stock)} stroke="#108880" strokeDasharray="6 4" strokeWidth="1.5"/>
          <polyline points={points} stroke="#494ed3" fill="none" strokeLinejoin="round" strokeWidth="2.5" vectorEffect="non-scaling-stroke"/>
          <line x1={x(at)} x2={x(at)} y1="10" y2="178" stroke="#64748b" strokeDasharray="3 3"/>
        </svg>
        {data.map((d,i) => (d.incoming > 0 || i === at) && <span key={d.day}
          className={i === at ? "rp-dot rp-active" : "rp-dot"}
          style={{left: x(i) / 7.2 + "%", top: y(d.available) / 1.9 + "%"}}/>)}
      </div>
      <div className="rp-days">{Array.from(new Set([1, ...[.25,.5,.75].map(v => Math.ceil(n*v)), n])).map(day =>
        <span key={day}>第 {day} 天</span>)}</div>
    </div>
    <div className="rp-readout" title="在图上移动鼠标、点按或使用方向键查看每天的数据">
      <strong>第 {sample.day} 天</strong><span>到货 {sample.incoming}</span><span>需求 {sample.demand}</span>
      <span>余 {sample.available} 件</span>{sample.lost > 0 && <strong className="rp-danger">缺 {sample.lost} 件</strong>}
    </div>
    <p className="rp-outcome" aria-live="polite">
      <b className={scenario.first_gap ? "rp-danger" : "rp-good"}>{scenario.first_gap ? "第 " + scenario.first_gap + " 天首次缺货" : "预计全期有货"}</b>
      <span>现货调拨 {scenario.transfer_qty} 件</span><span>新采购 {scenario.purchase_qty} 件</span><span>预计少卖 {scenario.lost_qty} 件</span>
    </p>
    <details>
      <summary>对比 {p.scenarios.length} 个调拨与采购方案</summary>
      <div className="rp-scenario-line"><span>切换走势</span><span>缺货天数</span><span>少卖件数</span><span>期末件数</span></div>
      {p.scenarios.map((s, i) => <button key={s.name} className="rp-scenario-line" type="button"
        aria-pressed={i === index} onClick={() => { setIndex(i); setFocus(null); }}>
        <span>{s.name}</span><span>{s.gap_days}</span><span>{s.lost_qty}</span><span>{s.ending}</span>
      </button>)}
      <p className="rp-caption">每天先到货再销售，未满足的需求按少卖估算。转运需另行安排，未计运费和质检时间。切换曲线不会改变拟单量。</p>
      {p.pre_arrival_lost > 0 && <p>若现货和国内到货均转运，新增采购预计第 {p.purchase_day} 天可售，在此之前仍可能少卖 {p.pre_arrival_lost} 件。不追补错失销量并保留安全库存，按日缺口试算需购 {p.shadow_qty} 件。</p>}
    </details>
  </section>;
}

function SalesPace({ d }: { d: Decision }) {
  const samples = Object.entries(d.sales_windows).sort(([a], [b]) => Number(a)-Number(b))
    .map(([window, row]) => ({...row, window, rate: row.days ? row.qty / row.days : null}));
  const max = Math.max(.01, ...samples.map(s => s.rate ?? 0));
  const legs = [
    { label: "工厂交期", days: Math.max(0, d.total_lead_time_days - d.inputs.transit_days), color: "#5159db" },
    { label: "头程运输", days: d.inputs.transit_days, color: "#7fa2f5" },
    { label: "目标覆盖", days: d.inputs.target_cover_days, color: "#1da89a" },
  ];
  return <section className="rp-box rp-pace" aria-label="销量与补货周期">
    <h3><BarChart3 size={17}/>日均销量对比</h3>
    <div className="rp-caption">各窗口按实际样本天数计算 · 件 / 天</div>
    <div className="rp-bars">
      {samples.map(s => <div className="rp-bar" key={s.window} title={s.days ? "样本 " + s.days + " 天，共 " + s.qty + " 件" : "暂无样本"}>
        <span>近 {s.window} 天</span>
        <div><i style={{width: (s.rate ?? 0) / max * 100 + "%", background: Number(s.window) === d.inputs.sales_window_days ? "#5056d6" : "#a5b6ef"}}/></div>
        <b>{s.rate?.toFixed(2) ?? "无样本"}</b>
      </div>)}
    </div>
    <details>
      <summary>查看销量样本</summary>
      {samples.map(s => <p key={s.window}>近 {s.window} 天 · {s.days ? "样本 " + s.days + " 天 · " + s.qty + " 件" : "暂无样本"}</p>)}
    </details>
    <div className="rp-title rp-divider">
      <h3><CalendarRange size={16}/>补货周期</h3>
      <span>提前期 {d.total_lead_time_days} 天</span>
    </div>
    <div className="rp-segments" aria-hidden="true">{legs.map(leg =>
      <i key={leg.label} style={{flex: leg.days, background:leg.color}}/>)}</div>
    <div className="rp-legs">{legs.map(leg => <div key={leg.label}>
      <span><i style={{background:leg.color}}/>{leg.label}</span><b>{leg.days} 天</b>
    </div>)}</div>
  </section>;
}

export function ReplenishmentOverview({ d, meta }: { d: Decision; meta?: ProcurementMeta }) {
  const store = (id: string) => meta?.stores?.find(s => s.id === id)?.name ?? id;
  const warehouse = meta?.warehouses.find(w => w.id === d.inputs.warehouse_id);
  const hasCurve = !!d.projection?.scenarios.length;
  const health = d.supplier ? [
    { name: "准时率", rate: d.supplier.on_time_rate },
    { name: "质检合格率", rate: d.supplier.qc_pass_rate },
  ] : [];
  const warnings = [
    d.pending_review_qty > 0 && "销量含 " + d.pending_review_qty + " 件待核订单",
    d.supplier?.risk_flag === "watch" && "请复核供应商交期",
    d.overdue_qty > 0 && "逾期未收 " + d.overdue_qty + " 件，未抵扣",
    ...Object.entries(d.freshness?.gaps ?? {}).map(([id, days]) => days.length > 0 && store(id) + " 销量缺失 " + days.join("、")),
    ...d.blocks,
  ].filter(Boolean);
  return <>
    <div className="rp-metrics" aria-label="补货概览">
      <div><span>拟单基准</span><b>{d.recommended_qty.toLocaleString()} <small>件</small></b>
        <span>{d.boxes?.cartons != null ? "预计 " + d.boxes.cartons + " 箱" : d.packing?.source ?? "按覆盖公式计算"}</span></div>
      <div><span>基准采购货款</span><b><small>{d.currency}</small> {formatAmount.format(d.estimated_amount)}</b>
        <span>{money(d.unit_cost, d.currency)} / 件</span></div>
      <div><span>海外可售</span><b>{d.overseas_available == null ? "待核" : d.overseas_available + " 件"}</b>
        <span>近 {d.inputs.sales_window_days} 天日均 {d.sales_windows[d.inputs.sales_window_days]?.days === 0 ? "待核" : d.daily_sales + " 件"}</span></div>
      <div><span>预测需求</span><b>{d.strategy?.demand == null ? "待核" : d.strategy.demand + " 件"}</b>
        <span>{d.strategy ? "未来 " + d.strategy.horizon + " 天" : "暂无完整预测"}</span></div>
    </div>
    {warnings.length > 0 && <div className="rp-notices"><CircleAlert size={15}/>{warnings.map((w,i) => <span key={i}>{w}</span>)}</div>}
    <div className="rp-visuals">
      {hasCurve && d.projection ? <StockCurve projection={d.projection} qty={d.recommended_qty}/> :
        <section className="rp-box">
          <h3><Boxes size={17}/>分仓供需</h3>
          <p className="rp-caption">有销量且匹配单一海外仓时可推演每日库存。</p>
          {!!d.strategy?.destinations.length && <div className="rp-legend">
            <span><i className="rp-line"/>现货</span><span><i className="rp-incoming"/>已计到货</span><span><i className="rp-short"/>需求未覆盖</span>
          </div>}
          {d.strategy?.destinations.map(w => <div className="rp-warehouse" key={w.warehouse_id}>
            <b>{w.warehouse}</b><p>可用 {w.available} 件 · 已确认到货 {w.confirmed} 件 · 需求 {w.demand ?? "待核"}</p>
            {w.demand != null && w.demand > 0 && <div className="rp-segments" aria-label="预测需求覆盖比例">
              <i style={{flex: Math.min(w.available,w.demand), background:"#5159db"}}/>
              <i style={{flex:Math.min(w.confirmed,Math.max(0,w.demand-w.available)), background:"#1da89a"}}/>
              <i style={{flex:Math.max(0, w.demand-w.available-w.confirmed), background:"#ffbeb5"}}/>
            </div>}
          </div>)}
          {!d.strategy?.destinations.length && <p className="rp-caption">暂无可展示的分仓记录。</p>}
        </section>}
      <SalesPace d={d}/>
    </div>
    <details className="rp-more">
      <summary>供应商、装箱与供给口径 · {d.supplier_name}</summary>
      <div className="rp-facts">
        <div>
          <b>{warehouse?.name ?? d.inputs.warehouse_id ?? "匹配授权仓"} · {d.inputs.store_id ? store(d.inputs.store_id) : "全部授权店铺"}</b>
          {d.packing && <p>{d.packing.source} · {d.packing.multiple === 1 ? "允许散采" : d.packing.multiple + " 件起整"}</p>}
          {d.boxes?.cartons != null && <p>预计 {d.boxes.cartons} 箱 · 毛重 {d.boxes.gross_kg ?? "待补"} kg · 体积 {d.boxes.cubic_m ?? "待补"} m³</p>}
          {d.shared_supply && <p>共享库存按近 30 天销量分配，指定店铺采购单单独归属。</p>}
        </div>
        <div className="rp-bars">{health.map(item => <div className="rp-bar" key={item.name}>
          <span>{item.name}</span><div><i style={{width: item.rate * 100 + "%", background:"#159387"}}/></div>
          <b>{(item.rate * 100).toFixed(0)}%</b>
        </div>)}</div>
      </div>
    </details>
  </>;
}

export function CostCharts({data, selected, onSelect}: {data: Strategy; selected: number; onSelect: (i:number) => void}) {
  const row = data.cases[selected];
  if (!row) return null;
  const items = [
    { name: "缺货损失", value: row.loss_cost, color: "#ef876a" },
    { name: "头程运费", value: row.freight, color: "#535bd6" },
    { name: "持有成本", value: row.holding, color: "#159c90" },
  ];
  const sum = items.reduce((total, item) => total + (item.value ?? 0), 0);
  const cost = (value: number | null) => value == null ? "待核价" : money(value, data.currency);
  const max = Math.max(1, ...data.cases.map(c => c.total ?? 0));
  const start = (i: number) => items.slice(0, i).reduce((n, item) => n + (item.value ?? 0), 0);
  return <div className="rp-visuals rp-cost">
    <section className="rp-box">
      <div className="rp-title"><h3>方案成本对比</h3><span>{data.currency} · 点击仅切换查看</span></div>
      <div className="rp-options">
        {data.cases.map((c, i) => <button key={i} type="button" aria-pressed={selected === i}
          onClick={() => onSelect(i)}>
          <span>{c.route} · {c.qty} 件{c.delay ? " · 延后 " + c.delay + " 天" : ""}
            {i === data.best && <b className="rp-good"> 优选</b>}</span>
          <strong>{c.total == null ? "待核价" : formatAmount.format(c.total)}</strong>
          {c.total != null && <span className="rp-cost-track"><i style={{width:c.total / max * 100 + "%"}}/></span>}
        </button>)}
      </div>
    </section>
    <section className="rp-box" aria-live="polite">
      <div className="rp-title"><h3>对比成本构成</h3><span>{row.route} · {row.qty} 件</span></div>
      <div className="rp-ring">
        <svg viewBox="0 0 120 120" role="img" aria-label={"对比成本 " + cost(row.total)}>
          <circle cx="60" cy="60" r="48" fill="none" stroke="#edf0f6" strokeWidth="13"/>
          {row.total != null && sum > 0 && items.map((item,i) => item.value != null && item.value > 0 &&
            <circle key={item.name} cx="60" cy="60" r="48" pathLength="100" fill="none" stroke={item.color}
              transform="rotate(-90 60 60)" strokeWidth="13" strokeDasharray={item.value / sum * 100 + " 100"}
              strokeDashoffset={-start(i) / sum * 100}/>)}
        </svg>
        <div><span>{data.currency}</span><b>{row.total == null ? "待核价" : formatAmount.format(row.total)}</b></div>
      </div>
      {items.map(item => <div key={item.name} className="rp-split">
        <span><i style={{background:item.color}}/>{item.name}</span><b>{cost(item.value)}</b>
      </div>)}
      <p className="rp-caption">货款 {cost(row.purchase_amount)} 单列，不计入环图。{row.buffer_gap > 0 && "安全库存差 " + row.buffer_gap + " 件。"}</p>
    </section>
  </div>;
}
