import { SalesFeed } from "./SalesFeed";
import { BudgetPlan } from "./BudgetPlan";
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { Bars, Overview } from "@/components/ui/Workspace";
import { Fragment, useState } from "react";
import { ChevronDown, FilePlus2, RefreshCw, ScanLine } from "lucide-react";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import type { ProcurementMeta, ReplenishmentPlanItem, ReplenishmentRecommendationItem, ReplenishmentScanResp } from "@/lib/api";
import { Empty, inputClass, money, recLabels } from "./ui";

const thClass = "px-3 py-2.5 text-[11px] leading-4 font-medium text-slate-500";
const tdClass = "break-words px-3 py-3 align-top text-xs leading-5 text-slate-700";

export interface ScanParams { store_id?: string; target_cover_days: number; sales_window_days: number; warehouse_id: string; transit_days: number }
export function ReplenishmentTab({ meta, scan, recommendations, params, setParams, loading, canManage, canGenerate,
  aiBusy, highlightSku, onPick, onRefresh, onGenerate, onAI, onSupplierAI, onManual, onDismiss, onOpenPO }: {
  meta: ProcurementMeta; scan: ReplenishmentScanResp | null; recommendations: ReplenishmentRecommendationItem[];
  params: ScanParams; setParams: (p: ScanParams) => void; loading: boolean; canManage: boolean; canGenerate: boolean; aiBusy: boolean;
  highlightSku?: string | null; onPick:(sku:string)=>void;
  onRefresh: () => void; onGenerate: () => void;
  onAI: (p: ReplenishmentPlanItem, rec?: ReplenishmentRecommendationItem) => void;
  onSupplierAI?: (p: ReplenishmentPlanItem) => void;
  onManual: (p: ReplenishmentPlanItem, rec?: ReplenishmentRecommendationItem) => void;
  onDismiss: (rec: ReplenishmentRecommendationItem) => void; onOpenPO: (id: string) => void;
}) {
  const [expanded, setExpanded] = useState<string | null>(null), [recStatus, setRecStatus] = useState("");
  const [coverDaysText, setCoverDaysText] = useState(String(params.target_cover_days));
  const [transitDaysText, setTransitDaysText] = useState(String(params.transit_days));
  const summary = scan?.summary;
  const recs = recommendations.filter(r => (!recStatus || r.status === recStatus) &&
    (!params.store_id || r.snapshot.store_id === params.store_id));
  const market = meta.stores?.find(s => s.id === params.store_id)?.market;
  const validCover = /^\d+$/.test(coverDaysText) && Number.isSafeInteger(params.target_cover_days) && params.target_cover_days >= 1 && params.target_cover_days <= 180;
  const validTransit = /^\d+$/.test(transitDaysText) && Number.isSafeInteger(params.transit_days) && params.transit_days >= 0 && params.transit_days <= 90;
  const valid = validCover && validTransit;
  const {go,user}=useWorkspace();
  const plans=scan?.items??[];
  const active=plans.find(p=>p.sku_code===highlightSku)??plans[0];
  const cover=(p:ReplenishmentPlanItem)=>{
    const days=p.has_overseas_scope?p.overseas_cover_days:p.cover_days;
    return days!=null && days<999?days:null;
  };
  return <div className="space-y-4">
    <Overview title="可售天数与总提前期对比">
      <Bars title="SKU 可售天数与总提前期" sub="天 · 按平台可售计算，未计入在途" labels={["可售天数","总提前期"]} alert="低于交期"
        rows={[...plans].sort((a,b)=>a.sku_code.localeCompare(b.sku_code)).map(p=>({name:p.sku_code.replace("SKU-",""),v:[cover(p),p.total_lead_time_days]}))}/>
    </Overview>
    {user?.role==="admin" && !!meta.stores?.length &&
      <SalesFeed key={params.store_id} stores={meta.stores} initial={params.store_id} refresh={onRefresh}/>}
    {canManage && valid && <BudgetPlan key={JSON.stringify(params)} params={params} warehouses={meta.warehouses} admin={user?.role==="admin"}
      currencies={[...new Set((meta.skus ?? []).map(s => s.currency))].sort()}/>}
    <div className="replenishment-queue grid gap-3 sm:grid-cols-2 lg:grid-cols-5">{plans.map(p=>{
      const d=cover(p),risk=d!=null && d<p.total_lead_time_days;
      return <button key={p.sku_id} aria-pressed={p===active} className="rounded-xl border border-slate-200 bg-white p-3.5 text-left aria-pressed:border-indigo-400 aria-pressed:bg-indigo-50" onClick={()=>onPick(p.sku_code)}>
        <div className="flex items-center justify-between"><b>{p.sku_code.replace("SKU-","")}</b>
          <Badge tone={risk?"rose":d==null||d>60?"amber":"emerald"}>{risk?d+" 天高危":d==null?"待确认":d>60?"库存偏高":"健康"}</Badge></div>
        <div className="my-1.5 truncate" title={p.sku_title}>{p.sku_title}</div>
        <div className="text-xs text-slate-500">{p.currency==="GBP"?"UK":"US"} · 可用 {p.has_overseas_scope?p.overseas_available:p.total_available} 件</div>
      </button>
    })}</div>
    {active&&<Card>
      <CardHeader className="flex flex-wrap items-center justify-between gap-2">
        <div>{active.sku_code} · {active.sku_title}<p className="text-xs">{active.currency}　{active.supplier_name}</p></div>
        <div className="flex flex-wrap gap-2">
          {user?.allowed_modules.includes("inventory")&&<Button variant="outline" onClick={()=>go("inventory","balances",active.sku_code)}>查看库存</Button>}
          {user?.allowed_modules.includes("logistics")&&<Button variant="outline" onClick={()=>go("logistics","overview",active.sku_code)}>查看物流</Button>}
          <Button variant="outline" onClick={()=>onAI(active)} disabled={aiBusy}>单品深度诊断</Button>
          {onSupplierAI && <Button variant="outline" onClick={()=>onSupplierAI(active)} disabled={aiBusy}>供应商比选 (Agent 02)</Button>}
        </div>
      </CardHeader>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">{[["海外仓可售",active.overseas_available+" 件"],["还能卖",cover(active)==null?"—":cover(active)+" 天"],["国内仓现货",active.domestic_available+" 件"],["有效在途",active.effective_inbound+" 件"],["已锁待发",(active.locked_transfer_qty ?? 0)+" 件"],["下一批海外到货",active.earliest_overseas_inbound_days==null?"待确认":active.earliest_overseas_inbound_days+" 天"]].map(([key,val])=><div key={key} className="border-l border-slate-200 pl-3 text-xs text-slate-500">{key}<b className="mt-1 block text-lg text-slate-900">{val}</b></div>)}</div>
    </Card>}
    {active?.freshness && <div className={"rounded-md px-3 py-2 text-xs leading-5 " +
      (active.freshness.status === "fresh" ? "bg-slate-50 text-slate-700" : "bg-amber-50 text-amber-900")}>
      <b>{active.sku_code} · {meta.stores?.find(s => s.id === active.store_id)?.name ?? "全部授权店铺"}</b>
      {" · "}销量截至 {active.freshness.through ?? "待核实"} · {active.freshness.days_left == null || active.freshness.days_left < 0 ?
        "请更新销量，已暂停智能拟单" : `有效至 ${active.freshness.expires}（剩余 ${active.freshness.days_left} 天）`} · 每分钟自动刷新试算
      {Object.entries(active.freshness.sync_alerts ?? {}).map(([id,reason])=><p key={id}>同步异常 · {id} · {reason}</p>)}
      {Object.entries(active.freshness.gaps ?? {}).map(([id,days])=>
        <p className="text-amber-900" key={id}>{meta.stores?.find(s=>s.id===id)?.name || id} 缺少 {days.join("、")} 的销量记录，补齐后可拟单。</p>)}
      {Object.entries(active.freshness.confirmed_zero_days ?? {}).map(([id,days])=><details key={id}>
        <summary>{meta.stores?.find(s=>s.id===id)?.name || id} · 本商品已核实零销量 {days.length} 天</summary>{days.join("、")}</details>)}
      {active.shared_supply && <div>共享现货和未指定站点的采购批次按近 30 天销量分配，无销量时均分。</div>}
    </div>}
    <Card><CardContent className="flex flex-wrap items-end gap-3">
      <label className="min-w-0 space-y-1.5 text-xs text-slate-500">销售店铺
        <select aria-label="销售店铺" className={inputClass + " max-w-56"} value={params.store_id ?? ""}
          onChange={e => setParams({...params, store_id:e.target.value || undefined, warehouse_id:""})}>
          <option value="">全部授权店铺</option>
          {meta.stores?.map(s => <option key={s.id} value={s.id}>{s.market} · {s.name}</option>)}
        </select>
      </label>
      <label className="space-y-1.5 text-xs text-slate-500">销量窗口<select aria-label="销量窗口" className={`${inputClass} min-w-28`} value={params.sales_window_days} onChange={e => setParams({ ...params, sales_window_days: Number(e.target.value) })}>{[7, 14, 30].map(d => <option value={d} key={d}>{d} 天</option>)}</select></label>
      <label className="space-y-1.5 text-xs text-slate-500">目标覆盖天数<input aria-label="目标覆盖天数" className={`${inputClass} max-w-36`} type="number" min="1" max="180" step="1" placeholder="30" value={coverDaysText} onChange={e => { const value = e.target.value.replace(/^0+(?=\d)/, ""); setCoverDaysText(value); setParams({ ...params, target_cover_days: Number(value) }); }} /></label>
      <div className="space-y-1.5"><label className="block space-y-1.5 text-xs text-slate-500">国内→海外头程天数<input aria-label="国内→海外头程天数" className={inputClass} type="number" min="0" max="90" step="1" placeholder="15" value={transitDaysText} onChange={e => { const value = e.target.value.replace(/^0+(?=\d)/, ""); setTransitDaysText(value); setParams({ ...params, transit_days: Number(value) }); }} /></label>
        <div className="flex flex-wrap gap-1">{[[0, "直发 0天"], [10, "空运 10天"], [15, "快船 15天"], [30, "普船 30天"]].map(([days, label]) => <button key={days} type="button" aria-pressed={transitDaysText === String(days)} className={`cursor-pointer rounded border px-1.5 py-1 text-[10px] transition ${transitDaysText === String(days) ? "border-indigo-200 bg-indigo-50 text-indigo-700" : "border-slate-200 bg-white text-slate-500 hover:border-indigo-300"}`} onClick={() => { setTransitDaysText(String(days)); setParams({ ...params, transit_days: Number(days) }); }}>{label}</button>)}</div>
      </div>
      <label className="min-w-44 flex-1 space-y-1.5 text-xs text-slate-500">仓库范围<select aria-label="仓库范围" className={inputClass} value={params.warehouse_id} onChange={e => setParams({ ...params, warehouse_id: e.target.value })}><option value="">全仓汇总 · 按账号权限</option>{meta.warehouses.filter(w => !market || w.warehouse_type === "local_cn" || w.warehouse_type === "fba_" + market.toLowerCase()).map(w => <option key={w.id} value={w.id}>{w.code} · {w.name}</option>)}</select></label>
      <Button variant="outline" disabled={loading || !valid} onClick={onRefresh}><RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />刷新试算</Button>
      <Button title="将当前计算结果保存为补货建议单（REP 快照），留存计算依据" disabled={loading || !valid || !canGenerate} onClick={onGenerate}><FilePlus2 className="h-4 w-4" />保存补货建议</Button>
      {!validCover && <p className="w-full text-xs text-rose-700">目标覆盖天数请输入 1～180 之间的整数。</p>}
      {!validTransit && <p className="w-full text-xs text-rose-700">头程天数请输入 0～90 之间的整数。</p>}
    </CardContent></Card>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <Card className="border-rose-200"><CardContent className="py-4"><div className="text-xs font-medium text-rose-700">P0 · 总提前期内断货风险</div><div className="mt-2 text-3xl font-semibold tabular-nums text-rose-600">{summary?.p0_count ?? "—"}<span className="ml-2 text-xs font-normal text-slate-400">SKU</span></div><p className="mt-2 text-[11px] text-slate-500">优先按海外可售天数，对比工厂＋头程提前期</p></CardContent></Card>
      <Card><CardContent className="py-4"><div className="text-xs text-slate-500">需补货 / 扫描 SKU</div><div className="mt-2 text-3xl font-semibold tabular-nums text-slate-900">{summary?.need_replenish_count ?? "—"}<span className="ml-2 text-lg font-normal text-slate-400">/ {summary?.total_skus ?? "—"}</span></div><p className="mt-2 text-[11px] text-slate-500">覆盖当前账号可见的活跃 SKU</p></CardContent></Card>
      <Card><CardContent className="py-4"><div className="text-xs text-slate-500">已下单待到货</div><div className="mt-2 text-3xl font-semibold tabular-nums text-indigo-700">{summary?.total_open_po_qty ?? "—"}<span className="ml-2 text-xs font-normal text-slate-400">件</span></div><p className="mt-2 text-[11px] text-slate-500">Open PO 剩余未收量 · 已从缺口扣减防重买</p></CardContent></Card>
      <Card><CardContent className="py-4"><div className="text-xs text-slate-500">预估采购金额 · 分币种</div><div className="mt-2 space-y-1 text-lg font-semibold tabular-nums text-slate-900">{summary ? Object.entries(summary.estimated_amount_by_currency).map(([c, a]) => <div key={c}>{money(a, c)}</div>) : "—"}</div><p className="mt-2 text-[11px] text-slate-500">各币种独立核算，不作跨币种合计</p></CardContent></Card>
    </div>

    <Card><CardHeader className="flex flex-wrap items-center justify-between gap-2"><div className="flex items-center gap-2"><ScanLine className="h-4 w-4 text-indigo-600" /><h2 className="text-sm font-semibold">实时补货试算</h2><Badge>{scan?.items.length || 0} SKU</Badge></div><span className="text-[11px] text-slate-400">现有库存、在途和已下单数量，均会从采购缺口扣减</span></CardHeader>
      <CardContent className="overflow-x-auto p-0"><ResponsiveTable data-procurement-table="replenishment" className="w-full min-w-[840px] table-fixed text-left"><colgroup>{[7, 13, 9, 12, 13, 19, 12, 15].map((width, index) => <col key={index} style={{ width: `${width}%` }} />)}</colgroup><thead className="bg-slate-50"><tr>{["优先级", "SKU / 币种", "日均销量", "可用库存", "在途 / 待到货", "可售天数 / 断货日", "建议量 / 金额", "操作"].map(t => <th className={thClass} key={t} title={t === "在途 / 待到货" ? "头程有效在途 + 已提交/已审批未收完的采购单（Open PO）" : undefined}>{t}</th>)}</tr></thead><tbody className="divide-y divide-slate-100">
        {scan?.items.map(p => <Fragment key={p.sku_id}><tr className={`transition hover:bg-slate-50/70 ${highlightSku && p.sku_code.includes(highlightSku) ? "border-l-[3px] border-l-indigo-600 bg-indigo-50/60" : ""}`}><td className={tdClass}><Badge tone={p.priority === "P0" ? "rose" : p.priority === "P1" ? "amber" : "slate"}>{p.priority}</Badge></td>
          <td className={tdClass}><div className="font-semibold text-slate-900">{p.sku_code} <span className="ml-1 text-[10px] font-normal text-slate-400">{p.currency}</span></div><div className="mt-1 text-[11px] text-slate-500">{p.sku_title}</div>{p.slow_moving_alert && <div className="mt-2" title={p.slow_moving_note || ""}><Badge tone="amber" className="max-w-full whitespace-normal px-1.5 text-[10px] leading-4">滞销 · 库龄 {p.max_inventory_age_days} 天</Badge></div>}</td>
          <td className={tdClass}><b className="tabular-nums">{p.daily_sales}</b> 件<div className="mt-1 text-[11px] text-slate-400">{p.sales_window_days} 天窗 · 样本 {p.actual_sample_days} 天</div>{!!p.data_limitations.length && <span className="mt-1 inline-block text-[10px] text-amber-700">⚠ 存在口径提示</span>}</td>
          <td className={tdClass}><button className="flex cursor-pointer items-center gap-1 text-left font-semibold text-indigo-700 hover:underline" aria-expanded={expanded === p.sku_id} onClick={() => setExpanded(expanded === p.sku_id ? null : p.sku_id)}>{p.has_overseas_scope ? `海外可售 ${p.overseas_available} 件` : `国内仓可用 ${p.total_available} 件`}<ChevronDown className={`h-3.5 w-3.5 shrink-0 transition ${expanded === p.sku_id ? "rotate-180" : ""}`} /></button>{p.has_overseas_scope && <span className="mt-1 block text-[11px] text-slate-500">国内中转 {p.domestic_available} 件</span>}<span className="mt-1 block text-[10px] text-slate-400">查看分仓明细</span></td>
          <td className={tdClass}><div>有效在途 <b>{p.effective_inbound}</b></div>{!!p.locked_transfer_qty && <div>已锁待发 <b>{p.locked_transfer_qty}</b></div>}<details className="mt-1"><summary title="Open PO 剩余未收数量" className="cursor-pointer text-indigo-700">已下单待到货 <b>{p.open_po_qty}</b> 件</summary><div className="mt-2 space-y-2">{p.open_po_details.length ? p.open_po_details.map((d, idx) => <div key={`${d.po_id}:${idx}`}><button title="查看采购单详情（PO）" className="cursor-pointer break-all text-[11px] text-indigo-700 underline" onClick={() => onOpenPO(d.po_id)}>{d.po_no}</button><p className="text-[10px] text-slate-500">未收 {d.remaining_qty} · {d.expected_date || "到货日未指定"}</p></div>) : <span className="text-slate-400">暂无待到货采购单</span>}</div></details></td>
          <td className={tdClass}><b className={p.risk_level === "high" ? "block leading-4 text-rose-600" : "block leading-4 text-slate-800"}>{p.has_overseas_scope ? (p.overseas_cover_days === 999 ? "海外暂无销量预测" : `海外约 ${p.overseas_cover_days} 天卖完`) : (p.cover_days >= 999 ? "暂无销量预测" : `国内库存约 ${p.cover_days} 天覆盖`)}</b><p className="mt-1 text-[11px] text-slate-500">{p.has_overseas_scope ? `断货日 ${p.overseas_stockout_date || "暂无预测"}` : "国内中转范围，未包含海外库存"}</p><p className="mt-1 text-[10px] leading-4 text-slate-400">{p.has_overseas_scope ? `含国内仓 ${p.cover_days} 天 · ` : ""}总提前期 {p.total_lead_time_days} 天（工厂{p.lead_time_days}+头程{p.transit_days}）</p>{p.transfer_alert && <div className="mt-2"><Badge tone="sky" className="max-w-full whitespace-normal px-1.5 text-[10px] leading-4">{(p.overseas_cover_days ?? 0) < p.transit_days ? "常规头程赶不上首次断货" : "国内有现货，可评估调拨"}</Badge></div>}{!!p.stockout_gap_days && <div className="mt-2" title={p.stockout_gap_note || undefined}><Badge tone="rose" className="max-w-full whitespace-normal px-1.5 text-[10px] leading-4">在途晚到 · 空窗约 {p.stockout_gap_days} 天</Badge></div>}</td>
          <td className={tdClass}><div className="font-semibold tabular-nums text-slate-900">{p.recommended_qty} 件</div><div className="mt-1 text-[11px] text-slate-500">{money(p.estimated_amount, p.currency)}</div></td>
          <td className={tdClass}><div className="flex flex-col gap-1.5"><Button size="sm" className="w-full min-w-0 whitespace-normal px-2 text-[11px]" title="先查看补货依据，确认后再建草稿" disabled={aiBusy || !canGenerate} onClick={() => onAI(p)}>诊断与拟单</Button><Button size="sm" variant="outline" className="w-full min-w-0 whitespace-normal px-2 text-[11px]" title="手动填写采购单草稿" disabled={!canManage} onClick={() => onManual(p)}>{p.recommended_qty ? "手动建草稿单" : "人工备货"}</Button></div></td>
        </tr>{expanded === p.sku_id && <tr><td colSpan={8} className="bg-slate-50/80 p-4"><div className="space-y-3">
          {p.stockout_gap_note && <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">{p.stockout_gap_note}</div>}
          {p.slow_moving_note && <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">{p.slow_moving_note}</div>}
          {!!p.data_limitations.length && <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">{p.data_limitations.join("；")}</div>}
          <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white"><ResponsiveTable className="w-full text-left"><thead className="text-slate-400"><tr>{["仓库 / 类型", "现有", "锁定", "待检", "次品", "可用", "在途", "预计到达", "库龄（天）"].map(t => <th key={t} className={thClass}>{t}</th>)}</tr></thead><tbody>{p.warehouse_breakdown.map(w => <tr key={w.warehouse_id}>
            <td className={tdClass}>{w.warehouse_code} <span className="text-[10px] text-slate-400">{w.warehouse_type}</span></td>
            {[w.on_hand, w.reserved, w.inspection_hold, w.damaged, w.available, w.inbound, w.inbound_eta || "—"].map((v, idx) => <td className={tdClass} key={idx}>{v}</td>)}
            <td className={`${tdClass} ${(w.avg_age_days ?? 0) >= 90 ? "font-semibold text-amber-700" : ""}`}>{w.avg_age_days ?? "未记录"}</td>
          </tr>)}</tbody></ResponsiveTable></div>
          <p className="text-xs leading-relaxed text-slate-500">{p.formula}</p></div></td></tr>}</Fragment>)}
      </tbody></ResponsiveTable>{!scan?.items.length && <Empty>{loading ? "正在扫描当前账号可见 SKU…" : "暂无可见的活跃 SKU"}</Empty>}</CardContent>
    </Card>
    <Card><CardHeader className="flex flex-wrap items-center justify-between gap-2"><div className="text-sm font-semibold">已保存的补货单 <span className="ml-2 text-xs font-normal text-slate-400">REP 快照 · 留存计算依据</span></div><select aria-label="补货建议状态" className={`${inputClass} max-w-44 text-xs`} value={recStatus} onChange={e => setRecStatus(e.target.value)}><option value="">全部状态</option>{Object.entries(recLabels).map(([s, l]) => <option key={s} value={s}>{l}</option>)}</select></CardHeader>
      <CardContent className="overflow-x-auto p-0"><ResponsiveTable className="w-full min-w-[820px] text-left"><thead className="bg-slate-50"><tr>{["建议单 / SKU", "建议采购", "状态", "关联单据", "操作"].map(t => <th key={t} className={thClass}>{t}</th>)}</tr></thead><tbody className="divide-y divide-slate-100">{recs.map(r => <tr key={r.id}>
        <td className={tdClass}><div className="font-mono font-semibold">{r.rec_no}</div><div className="mt-1">{r.sku_code} · {meta.stores?.find(s => s.id === r.snapshot.store_id)?.name ?? "全部店铺"} · {r.target_warehouse_id ? meta.warehouses.find(w => w.id === r.target_warehouse_id)?.code || r.target_warehouse_id : "全仓建议"}</div><p className="mt-1 text-[11px] text-slate-400">头程 {r.transit_days ?? 0} 天</p></td>
        <td className={tdClass}>{r.recommended_qty} 件<div className="mt-1 text-slate-400">{money(r.estimated_amount, r.currency)}</div></td>
        <td className={tdClass}><Badge tone={r.status === "open" ? "amber" : r.status === "converted_to_po" ? "emerald" : "slate"}>{recLabels[r.status]}</Badge>{r.dismiss_reason && <p className="mt-1 max-w-40 text-slate-400">{r.dismiss_reason}</p>}</td>
        <td className={tdClass}>{r.linked_po_id ? <button className="cursor-pointer font-mono text-indigo-700 hover:underline" onClick={() => onOpenPO(r.linked_po_id!)}>{r.linked_po_no}</button> : <span className="break-all text-slate-400">{r.linked_draft_id || "—"}</span>}</td>
        <td className={tdClass}>{r.status === "open" ? <div className="flex flex-wrap gap-1.5"><Button size="sm" title="按建议单参数复算，确认后再建草稿" disabled={aiBusy || !canGenerate || !r.recommended_qty} onClick={() => onAI(r.snapshot, r)}>复核与拟单</Button><Button size="sm" variant="outline" title="将该补货单转为人工采购草稿单（PO Draft）" disabled={!canManage} onClick={() => onManual(r.snapshot, r)}>{r.recommended_qty ? "转采购草稿单" : "人工备货"}</Button><Button size="sm" variant="ghost" disabled={!canGenerate} onClick={() => onDismiss(r)}>忽略</Button></div> : <span className="text-slate-400">{r.status === "draft_created" ? "请前往待审批草稿队列处理" : "已保留处理记录"}</span>}</td>
      </tr>)}</tbody></ResponsiveTable>{!recs.length && <Empty>暂无已保存的补货单，可点击「保存补货建议」留存当前试算。</Empty>}</CardContent>
    </Card>
  </div>;
}
