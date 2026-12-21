import { useEffect, useState } from "react";
import { Conclusion } from "@/components/ai/DiagnosisReport";
import { ArrowUpRight, ChartNoAxesColumn, RefreshCw, Search, Wallet } from "lucide-react";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { Badge, Button, Card } from "@/components/ui/primitives";
import { ProductThumb } from "@/modules/catalog/ProductThumb";
import { apiFetch, type ProcurementMeta, type ReplenishmentPlanItem as Plan, type ReplenishmentScanResp } from "@/lib/api";
import { BudgetPlan } from "./BudgetPlan";
import type { ScanParams } from "./ReplenishmentTab";
import { errorText, inputClass, money } from "./ui";
import "./replenishment-portfolio.css";

type Props = {
  meta: ProcurementMeta;
  applied: ScanParams;
  onDetail: (plan: Plan) => void;
};

function coverDays(plan: Plan) {
  const days = plan.has_overseas_scope ? plan.overseas_cover_days : plan.cover_days;
  return days != null && days < 999 ? days : null;
}

function RiskRow({ plan, rank, allowCost, onDetail }: {
  plan: Plan; rank: number; allowCost: boolean; onDetail: Props["onDetail"];
}) {
  const days = coverDays(plan);
  const lead = plan.total_lead_time_days;
  const short = days != null && days < lead;
  const stale = plan.freshness?.status === "expired" || plan.freshness?.status === "missing"
    || Object.values(plan.freshness?.gaps ?? {}).some(gaps => gaps.length);
  const priority = plan.priority;
  const status = priority === "P0" ? "紧急" : priority === "P1" ? "需补货"
    : days == null ? "待核实" : short ? "关注到货" : plan.slow_moving_alert ? "库存偏高" : "暂不补";
  return <li className="portfolio-row" data-sku={plan.sku_code}>
    <div className="portfolio-product">
      <span>{rank}</span>
      <ProductThumb code={plan.sku_code} size={38}/>
      <div>{allowCost ? <button className="portfolio-link" type="button" onClick={()=>onDetail(plan)}
        aria-label={"查看 " + plan.sku_code + " 的补货依据"}>
        <strong>{plan.sku_code}</strong><span title={plan.sku_title}>{plan.sku_title}</span>
      </button> : <><strong>{plan.sku_code}</strong><p title={plan.sku_title}>{plan.sku_title}</p></>}</div>
    </div>
    <div className="portfolio-level">
      <Badge tone={priority === "P0" ? "rose" : priority === "P1" || short || days == null ? "amber" : "slate"}>
        {priority} · {status}
      </Badge>
      {stale && <small>销量待更新</small>}
    </div>
    <div className="portfolio-days">
      <span>{days == null ? "待核" : days + " 天"} / {lead} 天</span>
      {days != null && lead > 0 && <div title="现货可售天数占总提前期的比例，满条表示已覆盖">
        <i style={{width: Math.min(100, Math.max(0, days / lead * 100)) + "%",
          background: short ? "#e67962" : "#199a87"}}/>
      </div>}
    </div>
    <div className="portfolio-qty">
      <strong>{plan.recommended_qty} 件</strong>
      <p>{plan.has_overseas_scope ? "海外可售" : "现货可用"} {plan.has_overseas_scope ? plan.overseas_available ?? "待核" : plan.total_available} 件</p>
    </div>
    <div className="portfolio-amount">{allowCost ? money(plan.estimated_amount, plan.currency) : "—"}</div>
    {allowCost ? <Button type="button" size="sm" variant="outline" aria-label={plan.sku_code + " 单品深度诊断"}
      onClick={() => onDetail(plan)}>深度诊断 <ArrowUpRight size={14}/></Button> : <span className="text-xs text-slate-500">仅查看</span>}
  </li>;
}

export function ReplenishmentPortfolio({meta, applied, onDetail}: Props) {
  const { user } = useWorkspace();
  const allowCost = !!user && user.can_view_cost && user.can_view_money &&
    user.allowed_modules.includes("procurement") && ["admin","buyer","approver"].includes(user.role);
  const [scan, setScan] = useState<ReplenishmentScanResp>();
  const [error, setError] = useState("");
  const [version, setVersion] = useState(0);
  const [budget, setBudget] = useState(false);
  const [filter, setFilter] = useState("all");
  const [search, setSearch] = useState("");
  // Retain the applied time assumptions, never the workbench's store, warehouse or active SKU.
  const [params, setParams] = useState<ScanParams>({...applied, store_id: undefined, warehouse_id: ""});
  const [editing, setEditing] = useState(true);
  const [store, setStore] = useState("");
  const market = meta.stores?.find(s => s.id === store)?.market;
  const { target_cover_days, sales_window_days, transit_days, store_id, warehouse_id } = params;
  useEffect(() => {
    if (editing) return;
    let current = true;
    const query = new URLSearchParams({
      target_cover_days: String(target_cover_days), sales_window_days: String(sales_window_days),
      transit_days: String(transit_days),
    });
    if (store_id) query.set("store_id", store_id);
    if (warehouse_id) query.set("warehouse_id", warehouse_id);
    setError("");
    setScan(undefined);
    apiFetch<ReplenishmentScanResp>("/api/procurement/replenishment/scan?" + query)
      .then(data => { if (current) setScan(data); })
      .catch(err => { if (current) setError(errorText(err)); });
    return () => { current = false; };
  }, [editing, store_id, warehouse_id, target_cover_days, sales_window_days, transit_days, version]);

  if (editing) return <form className="space-y-5 rounded-xl bg-white p-5" onSubmit={e => {
    e.preventDefault();
    const fields = new FormData(e.currentTarget);
    const goal = fields.get("goal");
    setParams({store_id:store || undefined, warehouse_id:String(fields.get("warehouse") || ""),
      target_cover_days:Number(fields.get("cover")), sales_window_days:Number(fields.get("days")), transit_days:Number(fields.get("transit"))});
    setBudget(goal === "budget");
    setFilter(goal === "urgent" ? "P0" : "all");
    setSearch("");
    setScan(undefined);
    setError("");
    setEditing(false);
  }}>
    <div><h2 className="font-semibold">哪些商品需要优先补货？</h2>
      <p className="mt-2 text-sm text-slate-600">根据销量、可用库存、在途和未收采购量估算缺口。默认扫描全部授权店仓，不改变工作台筛选。</p></div>
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      <label>诊断目标<select name="goal" className={inputClass} defaultValue={budget ? "budget" : filter==="P0" ? "urgent" : "all"}>
        <option value="all">综合补货诊断</option><option value="urgent">优先查看 P0 紧急商品</option>
        {allowCost && <option value="budget">采购预算分配</option>}
      </select></label>
      <label>诊断店铺<select className={inputClass} value={store} onChange={e=>setStore(e.target.value)}>
        <option value="">全部授权店铺</option>{meta.stores?.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}
      </select></label>
      <label>诊断仓库<select key={store} className={inputClass} name="warehouse" defaultValue={store=== (store_id || "") ? warehouse_id : ""}>
        <option value="">全部授权仓库</option>{meta.warehouses.filter(w=>!market || w.warehouse_type==="local_cn" || w.warehouse_type==="fba_"+market.toLowerCase()).map(w=><option key={w.id} value={w.id}>{w.name}</option>)}
      </select></label>
      <label>销量窗口<select name="days" className={inputClass} defaultValue={sales_window_days}>{[7,14,30].map(n=><option key={n} value={n}>近 {n} 天</option>)}</select></label>
      <label>目标覆盖（天）<input name="cover" required type="number" min={1} max={180} className={inputClass} defaultValue={target_cover_days}/></label>
      <label>头程运输（天）<input name="transit" required type="number" min={0} max={90} className={inputClass} defaultValue={transit_days}/></label>
    </div>
    <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-slate-600">
      {allowCost ? "扫描后可选中商品，深入核对补货量和供应商方案。" : "扫描后可查看授权范围内的缺货风险。"}
      <Button type="submit">开始诊断</Button>
    </div>
  </form>;

  const rows = scan?.items ?? [];
  const summary = scan?.summary;
  const funding = Object.entries(summary?.estimated_amount_by_currency ?? {}).sort(([a],[b]) => a.localeCompare(b));
  const term = search.trim().toLowerCase();
  const dates = [...new Set(rows.map(p => p.data_as_of).filter(Boolean))].sort();
  const totalQty = rows.reduce((n, p) => n + p.recommended_qty, 0);
  const visible = rows.map((plan, i) => ({plan, rank:i+1})).filter(({plan}) =>
    (filter === "all" || (filter === "needed" ? plan.recommended_qty > 0 : plan.priority === filter))
    && (plan.sku_code + " " + plan.sku_title).toLowerCase().includes(term));
  return <Card className="rp-portfolio" role="region" aria-label="全部商品补货诊断">
    <div className="portfolio-header">
      <div>
        <h2>补货诊断结果 <Badge tone="amber">演示数据</Badge></h2>
        <p>{meta.stores?.find(s=>s.id===store_id)?.name || store_id || "全部授权店铺"} · {meta.warehouses.find(w=>w.id===warehouse_id)?.name || warehouse_id || "全部授权仓库"} · 近 {sales_window_days} 天销量 · 目标覆盖 {target_cover_days} 天 · 头程 {transit_days} 天
          {dates.length > 0 && " · 销售截至 " + (dates.length > 1 ? dates[0] + " 至 " : "") + dates[dates.length - 1]}</p>
      </div>
      <div className="flex gap-1">
        <Button size="sm" variant="outline" disabled={!scan && !error} onClick={() => setVersion(v => v+1)}>
          <RefreshCw size={14}/>重新扫描
        </Button>
        <Button size="sm" variant="outline" onClick={() => setEditing(true)}>调整范围</Button>
      </div>
    </div>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
    {!error && !scan && <p role="status">正在核对全部授权商品的销量、可用库存和到货记录…</p>}
    {scan && summary && <>
      <Conclusion>
        <strong role="status">扫描 {summary.total_skus} 款，建议补货 {summary.need_replenish_count} 款，其中 P0 紧急 {summary.p0_count} 款。</strong>
        {summary.p0_count>0 && <p>优先核查 {rows.filter(r=>r.priority==="P0").slice(0,3).map(r=>r.sku_code).join("、")} 的到货时间与缺口，再按币种核对采购预算。</p>}
        {budget && !funding.length && <p>当前没有可分配的采购金额，已显示风险排名。</p>}
      </Conclusion>
      <div className="portfolio-stats" data-currencies={allowCost ? funding.length : 0}>
        <div><span>扫描商品</span><strong>{summary.total_skus} <small>款</small></strong></div>
        <div><span>建议补货</span><strong>{summary.need_replenish_count} <small>款</small></strong></div>
        <div><span>P0 紧急</span><strong className="text-rose-700">{summary.p0_count} <small>款</small></strong></div>
        <div><span>建议采购总量</span><strong>{totalQty.toLocaleString()} <small>件</small></strong></div>
        {allowCost && funding.map(([currency, amount]) => <div key={currency} className="portfolio-fund">
          <span>预计货款 · {currency}</span><strong>{money(amount,currency)}</strong>
        </div>)}
      </div>
      <div className="portfolio-tools">
        <div className="portfolio-switch" role="group" aria-label="诊断视图">
          <button type="button" aria-pressed={!budget} onClick={() => setBudget(false)}><ChartNoAxesColumn size={15}/>缺货风险排名</button>
          {allowCost && !!funding.length && <button type="button" aria-pressed={budget} onClick={() => setBudget(true)}><Wallet size={15}/>预算分配</button>}
        </div>
        {!budget && <div className="portfolio-filters">
          <label><Search size={14}/><input type="search" aria-label="搜索诊断商品" placeholder="搜索 SKU 或商品名" value={search} onChange={e=>setSearch(e.target.value)}/></label>
          <select aria-label="筛选补货优先级" value={filter} onChange={e=>setFilter(e.target.value)}>
            <option value="all">全部商品</option><option value="needed">建议补货</option>
            <option value="P0">P0 紧急</option><option value="P1">P1 需补货</option><option value="P2">P2 其他</option>
          </select>
        </div>}
      </div>
      {budget && allowCost && !!funding.length ? (
        <BudgetPlan params={params} currencies={funding.map(([c])=>c)} warehouses={meta.warehouses} admin={false} portfolio/>
      ) : <>
        <div className="portfolio-table">
          <div className="portfolio-row portfolio-columns">
            <span>排名 / 商品</span><span>优先级</span><span>可售天数 / 提前期</span>
            <span>建议补货量</span><span>预计货款</span><span>操作</span>
          </div>
          <ol>{visible.map(({plan,rank}) => <RiskRow key={plan.sku_id} plan={plan} rank={rank} allowCost={allowCost} onDetail={onDetail}/>)}</ol>
          {!visible.length && <p role="status" className="py-8 text-center">{rows.length ? "没有符合筛选的商品" : "当前没有可扫描的在售商品"}</p>}
        </div>
        <p className="portfolio-note">按补货优先级排序，同级优先显示可售天数短的商品。条形表示现货对提前期的覆盖程度，未计在途。筛选仅影响列表，预计货款按原币分列，不含运费。</p>
      </>}
    </>}
  </Card>;
}
