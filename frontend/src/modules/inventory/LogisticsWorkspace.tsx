import { useAgentStream } from "@/components/ai/AgentStream";
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { FreightDialog, ShipmentPlanDialog } from "./LogisticsDialogs";
import { Tracking } from "./Tracking";
import { DataState, Overview, Head, actor, Metrics, Bars } from "@/components/ui/Workspace";
import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, RefreshCw, Truck } from "lucide-react";
import { TransferActions } from "./TransferActions";
import type { LogisticsRerunParams } from "./LogisticsRiskPanel";
import {
  apiFetch,
  fmtMoney,
  type AIScenarioResponse,
  type DeepLinkTarget,
  type UserProfile,
} from "@/lib/api";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CopyCode,
  CsvExportButton,
  SubTabs,
} from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";
import { AgentDialog, DiagnosisStart } from "@/components/ai/AgentDialog";

export function LogisticsWorkspace({
  userVersion,
  profile,
  deepLink,
}: {
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  const canViewMoney = profile ? profile.can_view_money : true;
  const canConfirmFreight = !profile || ["admin", "finance"].includes(profile.role);
  const canStock = !profile || profile.role === "admin" || profile.allowed_actions.includes("stock");

  const [overview, setOverview] = useState<any | null>(null);
  const [bills, setBills] = useState<any[]>([]);
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const stream = useAgentStream();
  const [loadingAi, setLoadingAi] = useState(false);
  const [etaOpen, setEtaOpen] = useState(false);
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const aiSeqRef = useRef(0);

  const clearAiState = useCallback(() => {
    setEtaOpen(false);
    aiSeqRef.current += 1;
    setAiResult(null);
    setLoadingAi(false);
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const tasks: Promise<any>[] = [apiFetch<any>("/api/inventory/logistics-overview")];
      if (canViewMoney) {
        tasks.push(apiFetch<{ items: any[] }>("/api/inventory/freight-bills").catch(() => ({ items: [] })));
      }
      const [ovRes, billRes] = await Promise.all(tasks);
      setOverview(ovRes);
      setBills(billRes?.items || []);
      setReady(true);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [canViewMoney]);

  useEffect(() => {
    clearAiState();
    void loadAll();
    return () => {
      aiSeqRef.current += 1;
    };
  }, [clearAiState, loadAll, userVersion]);

  async function runEtaAgent(override?: LogisticsRerunParams) {
    setEtaOpen(true);
    const seq = ++aiSeqRef.current;
    setLoadingAi(true);
    setErr(null);
    try {
      const payload: Record<string, unknown> = {};
      if (override) {
        if (override.sales_window_days) payload.sales_window_days = override.sales_window_days;
        if (override.sku_code) payload.sku_code = override.sku_code;
        if (override.warehouse_id) payload.warehouse_id = override.warehouse_id;
        if (override.store_id) payload.store_id = override.store_id;
        if (override.extra && Object.keys(override.extra).length > 0) payload.extra = override.extra;
      } else {
        const extra: Record<string, unknown> = {};
        if (focusRow) {
          payload.sku_code = focusRow.sku_code;
          payload.warehouse_id = focusRow.warehouse_id;
          extra.shipment_id = focusRow.id;
        } else {
          if (sku) payload.sku_code = sku;
          if (warehouseId) payload.warehouse_id = warehouseId;
          if (carrier) extra.carrier = carrier;
        }
        if (Object.keys(extra).length > 0) payload.extra = extra;
      }
      const res = await stream.run("logistics_eta_risk", payload);
      if (seq !== aiSeqRef.current) return;
      setAiResult(res);
    } catch (e) {
      if (seq !== aiSeqRef.current) return;
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      if (seq === aiSeqRef.current) setLoadingAi(false);
    }
  }

  async function handleConfirmBill(billId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/inventory/freight-bills/${billId}/confirm`, { method: "POST" });
      setNotice(`承运商账单 ${res.bill_no} 已确认入账（头程费用独立归集，不回溯篡改历史贡献利润快照）`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }


  const shipments: any[] = overview?.shipments || [];
  const pendingPlans: any[] = overview?.pending_plans || [];
  const pendingParcels: any[] = overview?.pending_rma_parcels || [];
  const etaChart: any[] = overview?.eta_vs_stockout_chart || [];

  const [tab,setTab]=useState("overview");
  const [carrier,setCarrier]=useState("");
  const [sku,setSku]=useState("");
  const [warehouseId,setWarehouseId]=useState("");
  const [query,setQuery]=useState("");
  const [units,setUnits]=useState(1);
  const [billTarget, setBillTarget] = useState<string | null>(null);
  const [planOpen,showPlan]=useState(false);
  const canDraft=profile?.allowed_modules.includes("inventory")&&(canStock||profile.allowed_actions.includes("purchase"));
  const [shipmentId,pickShipment]=useState("");
  const focusRow = tab === "tracking" && shipmentId ? shipments.find(s => s.id === shipmentId && s.shipment_type === "fba_inbound") : null;
  const [rateSku,pickRateSku]=useState("");
  const rateCodes=Array.from(new Set(bills.map(b=>b.sku_code)));
  const rateRows=bills.filter(b=>b.sku_code===(rateSku||rateCodes[0]));
  useEffect(()=>{
    if(deepLink?.refId?.startsWith("SKU-")){setSku(deepLink.refId);clearAiState();}
    if(deepLink?.tab==="overview") setTab("overview");
    if(deepLink?.tab==="tracking"){
      setQuery("");setSku("");setCarrier("");setWarehouseId("");
      setTab("tracking");if(deepLink.refId)pickShipment(deepLink.refId);
    }
    if((deepLink?.tab==="bills" || deepLink?.refId?.startsWith("FRT-")) && canViewMoney)setTab("bills");
  },[deepLink,canViewMoney,clearAiState]);
  const warehouses = Array.from(new Map(shipments.map(s=>[s.warehouse_id, s.warehouse_code])).entries());
  const filtered=shipments.filter(x=>(!carrier||x.carrier===carrier)&&(!sku||x.sku_code===sku)&&(!warehouseId||x.warehouse_id===warehouseId)&&
    [x.sku_code,x.shipment_no,x.carrier,x.tracking_no,x.warehouse_code].join(" ").toLowerCase().includes(query.toLowerCase().trim()));
  const chart=etaChart.filter(x=>filtered.some(r=>r.id===x.id));
  const worst=[...chart].sort((a,b)=>(b.stockout_gap_days??-1)-(a.stockout_gap_days??-1))[0];
  const transit=filtered.filter(s=>s.shipment_type==="fba_inbound"&&!["received","delivered"].includes(s.status));
  const late=transit.filter(s=>s.delay_days>0 || s.eta_pending || (s.nodes?.[0] && s.nodes[0].exception!=="无异常"));
  // 缺少 ETA 的在途头程仍参与异常计数，趋势图只绘制已知天数。
  const delayDays = transit.map(s => s.delay_days).filter(Number.isFinite);
  const firstLate = late[0];
  const delayLabel = Number.isFinite(firstLate?.delay_days) ? `${firstLate.delay_days}天` : "待确认";
  const carriers=Array.from(new Set(shipments.map(s=>s.carrier).filter(Boolean)));
  const tabs=[{key:"overview",label:"头程与履约总览"},{key:"plans",label:"发货计划与路线"},{key:"tracking",label:"轨迹跟踪与异常"},
    ...(canViewMoney?[{key:"rates",label:"运费试算与渠道"},{key:"carriers",label:"承运商与时效"},{key:"bills",label:"物流费用与对账"}]:[])];
  if (!ready) return <DataState title="物流履约" loading={loading} error={err} retry={loadAll}/>;
  return (
    <div className="v214 logistics">
      {loading && <div className="workspace-refresh" role="status">正在更新物流履约…</div>}
      <Head title="物流履约" sub={(canViewMoney?"四段单据分列、渠道试算、发货计划、轨迹异常、承运商画像与物流费用对账":"发货计划、轨迹异常与待收退货包裹")+" · 演示数据 · "+actor(profile)}
        info={<>
              <p>1. 调拨计划、头程货件、尾程发货与退货包裹四段单据严格分列追溯。</p>
              <p>2. 含期初 FBA 头程与库存调拨发出的货件（例如 SKU-A300 美西仓在途可由两笔 40 件分段货件构成）。</p>
              <p>3. 缺失预计到达日期时显式标记为「待确认 ETA」，绝不静默当作准时到达。</p>
        </>} more={<>
          <CsvExportButton
            filename="logistics_shipments.csv"
            headers={["货件号", "类型", "SKU", "仓库", "数量", "承运商", "计划ETA", "预计ETA", "状态"]}
            rows={shipments.map((s) => [
              s.shipment_no,
              s.shipment_type,
              s.sku_code,
              s.warehouse_code,
              s.qty,
              s.carrier,
              s.planned_eta,
              s.estimated_eta,
              s.status,
            ])}
          />
          <Button size="sm" variant="outline" onClick={() => void loadAll()} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            刷新
          </Button>
        </>}>
        <button onClick={()=>{clearAiState();setTab(canViewMoney?"rates":"plans");}}>{canViewMoney?"运费试算与渠道":"发货计划与路线"}</button>
        <button className="bi-primary" onClick={()=>setEtaOpen(true)} disabled={loadingAi}>✦ Agent 07 ETA 诊断</button>
      </Head>
      <Metrics plain items={[
        {label:"在途头程票数",value:transit.length+" 票",sub:"在途 "+transit.reduce((n,x)=>n+x.qty-(x.received_qty??0),0)+" 件 · 不含采购工厂待收",data:transit.map(x=>x.qty)},
        {label:"延误 / 异常票数",value:late.length+" 票",sub:firstLate ? `${firstLate.shipment_no} (${delayLabel})` : "暂无延误",data:delayDays},
        {label:"最大断货空窗",value:worst?.stockout_gap_days==null?"待确认":worst.stockout_gap_days.toFixed(1)+" 天",sub:worst?worst.sku_code+" · "+worst.shipment_no+"（可售覆盖 "+(worst.cover_days??"—")+" 天）":"当前无可计算样本"},
        canViewMoney?{label:"待核物流账单数",value:bills.filter(b=>!b.booked_at).length+" 票",sub:"已登记总账单 "+bills.length+" 票",data:bills.map(b=>b.total_amount)}:
          {label:"待收包裹",value:pendingParcels.length+" 票",sub:"仅授权仓库"}
      ]}/>
      <SubTabs active={tab} onChange={(next)=>{clearAiState();setTab(next);}} tabs={tabs} ariaLabel="物流履约子页签"/>
      {etaOpen && <AgentDialog title="Agent 07 · 物流到货风险" scenario="logistics_eta_risk" busy={loadingAi} onClose={clearAiState}>
        <div className="v214 logistics">
        {err && <p role="alert">{err}</p>}
        {!aiResult && !loadingAi ? <DiagnosisStart goal="核对预计到货时间、运输延误及断货空窗"
          scope={focusRow ? `${focusRow.shipment_no} · ${focusRow.sku_code}` : [sku, warehouseId, carrier].filter(Boolean).join(" · ") || "全部授权头程物流"}
          onStart={()=>void runEtaAgent()}/> : loadingAi && stream.preview ? stream.preview : <AIPanel
          businessReport title="Agent 07 · 头程物流延误与断货空窗风控"
          result={aiResult}
          loading={loadingAi}
          error={null}
          logisticsBusy={loadingAi}
          onRerunLogistics={(params) => void runEtaAgent(params)}
          onOpenShipment={(id) => {
            clearAiState();
            pickShipment(id);
            setTab("tracking");
          }}
        />}
        </div>
      </AgentDialog>}

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}


      {tab==="overview" && <>
        <Overview title="头程履约与断货空窗对比">
          <Bars title="头程货件履约与断货空窗" sub="天 · 按在途货件的预计抵达日与现有库存计算" labels={["预计抵达天数","断货空窗"]} alert="存在空窗" red
            rows={chart.map(d=>({name:d.sku_code?.replace("SKU-","")||d.shipment_no,v:[d.eta_days,d.stockout_gap_days],hint:d.shipment_no+" · "+(d.eta_days==null?"ETA 待确认":"预计 "+d.eta_days+" 天到达 · 空窗 "+(d.stockout_gap_days??"待确认")+" 天")}))}/>
        </Overview>
        <div className="v-filters">
          <select aria-label="选择单据" value={tab} onChange={e=>setTab(e.target.value)}><option value="overview">全部四段单据</option><option value="plans">发货计划 / 退货包裹</option><option value="tracking">运输货件</option></select>
          <select aria-label="选择目的仓" value={warehouseId} onChange={e=>{setWarehouseId(e.target.value);clearAiState();}}><option value="">全部仓库</option>{warehouses.map(([id,code])=><option key={id} value={id}>{code}</option>)}</select>
          <select aria-label="承运商" value={carrier} onChange={e=>{setCarrier(e.target.value);clearAiState();}}><option value="">全部承运商</option>{carriers.map(c=><option key={c}>{c}</option>)}</select>
          <select aria-label="选择物流 SKU" value={sku} onChange={e=>{setSku(e.target.value);clearAiState();}}><option value="">全部 SKU</option>{Array.from(new Set(shipments.map(x=>x.sku_code))).map(c=><option key={c}>{c}</option>)}</select>
          <input aria-label="搜索单号、SKU 或承运商" placeholder="搜索单号 / SKU / 承运商" value={query} onChange={e=>setQuery(e.target.value)}/>
          <button onClick={()=>{setSku("");setWarehouseId("");setCarrier("");setQuery("");clearAiState();}}>清空筛选</button>
        </div>
        {worst?.stockout_gap_days>0&&<Card className="flex flex-wrap items-center justify-between gap-2">
          <div><b className="text-[15px]">高危断货空窗预警 · {worst.shipment_no} （{worst.sku_code} → {worst.warehouse_code}）</b>
            <p className="text-xs text-slate-500">延误 {worst.delay_days??"—"} 天，预计 {worst.eta_days??"待确认"} 天到货，空窗 {worst.stockout_gap_days} 天</p></div>
          <Button onClick={()=>{pickShipment(worst.id);setTab("tracking")}}>进入轨迹与异常详情</Button>
        </Card>}
      </>}
      {tab==="rates"&&canViewMoney&&<Card>
        <div className="d-head"><div><h3>计费重与同币种运费试算</h3><p>按渠道历史报价与件数等比例估算，不含查验等附加费。报价仅供演示。</p></div></div>
        <div className="d-chips">{rateCodes.map(c=><button key={c} aria-pressed={(rateSku||rateCodes[0])===c} onClick={()=>pickRateSku(c)}>{c}</button>)}</div>
        <div className="v-filters"><label>试算件数 <input type="number" value={units} min="1" onChange={e=>setUnits(Math.max(1,Math.floor(Number(e.target.value))))}/></label></div>
        <div className="d-grid mt-4">{rateRows.map(b=><div key={b.id}>历史报价 · {b.channel_code}<strong>{fmtMoney(b.quote_amount,b.currency)}</strong><small>{b.carrier} · {b.qty} 件</small></div>)}</div>
        <ResponsiveTable><thead><tr><th>承运商</th><th>渠道</th><th>试算件数</th><th>试算运费</th></tr></thead><tbody>{rateRows.map(b=><tr key={b.id}><td>{b.carrier}</td><td>{b.channel_code}</td><td>{units}</td><td>{b.qty>0?fmtMoney(b.quote_amount*units/b.qty,b.currency):"待核对"}</td></tr>)}</tbody></ResponsiveTable>
        {!bills.length&&"暂无历史报价"}
      </Card>}
      {tab==="carriers"&&canViewMoney&&<Card><div className="d-head"><div><h3>承运商履约画像（演示）</h3><p>按授权货件统计承运商样本、延误与 ETA 待确认票数。</p></div></div>
        <ResponsiveTable><thead><tr><th>承运商 / 样本口径</th><th>货件数</th><th>延误</th><th>ETA 待确认</th><th>操作</th></tr></thead><tbody>
        {carriers.map(c=>{
          const list=shipments.filter(x=>x.carrier===c);
          return <tr key={c}><td><b>{c}</b></td><td>{list.length} 票</td><td>{list.filter(x=>x.delay_days>0).length} 票</td><td>{list.filter(x=>x.eta_pending).length} 票</td><td><button className="v-link" onClick={()=>{setSku("");setQuery("");setCarrier(c);setTab("overview")}}>下钻关联货件</button></td></tr>
        })}</tbody></ResponsiveTable>{!carriers.length&&"暂无承运记录"}</Card>}
      {canDraft&&planOpen&&<ShipmentPlanDialog profile={profile} close={()=>showPlan(false)} saved={no=>{showPlan(false);setNotice("已保存发货计划草稿 "+no);void loadAll()}}/>}
      {tab==="tracking" && <Tracking shipments={shipments} selected={shipmentId} pick={pickShipment}
        risks={etaChart} canBill={canConfirmFreight}
        bills={setBillTarget} saved={async () => {
          clearAiState();
          await loadAll();
          const currentRow = shipments.find((s) => s.id === shipmentId && s.shipment_type === "fba_inbound");
          await runEtaAgent(
            currentRow
              ? { sku_code: currentRow.sku_code, warehouse_id: currentRow.warehouse_id, extra: { shipment_id: currentRow.id } }
              : undefined,
          );
        }} />}
      {canConfirmFreight && billTarget !== null && <FreightDialog shipments={shipments} bills={bills}
        preset={billTarget} close={()=>setBillTarget(null)} saved={bill=>{
          setBillTarget(null);
          setNotice(bill.bill_no + " 已登记，等待财务复核");
          setTab("bills");
          void loadAll();
        }} />}
      {canViewMoney&&tab==="bills"&&<div className="d-grid">
        {Array.from(new Set(bills.map(b=>b.currency))).sort().reverse().map(c=>{
          const rows=bills.filter(b=>b.currency===c);
          return <div key={c}>{c} 物流费用汇总<strong>{fmtMoney(rows.reduce((n,b)=>n+(b.status==="booked"?b.total_amount:0),0),c)}</strong>
          <small>已入账 · 待对账 {rows.filter(b=>b.status!=="booked").length} 票</small></div>
        })}</div>}
      {(tab==="plans"||(!canViewMoney&&tab==="overview"))&&(


        <div className="grid gap-4">
        <Card>
          <CardHeader className="flex items-center justify-between">
            <div>发货计划与路线规划<p className="text-xs">待打包发运调拨计划（{pendingPlans.length}）</p></div>
            {canDraft?<Button onClick={()=>showPlan(true)}>起草发货计划</Button>:<Badge tone="indigo">实时联动库存调拨发运</Badge>}
          </CardHeader>
          <CardContent className="space-y-2.5 text-xs">
            {pendingPlans.length === 0 ? (
              <div className="py-6 text-center text-[#64748B]">当前无待发运调拨计划</div>
            ) : (
              pendingPlans.map((p) => (
                <div key={p.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <CopyCode text={p.plan_no} />
                      <Badge tone={p.status === "approved" ? "indigo" : "amber"}>{p.status}</Badge>
                    </div>
                    <div className="mt-1 text-[#64748B] tabular-nums">
                      {p.route_type === "overseas" ? "海外仓调拨" : "国内头程"} · {p.from_warehouse_id} → {p.to_warehouse_id} ·{" "}
                      {p.items.map((i: any) => `${i.sku_code} × ${i.planned_qty} 件${i.shortage_qty > 0 ? "（缺 "+i.shortage_qty+" 件）" : ""}`).join(", ")}
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <TransferActions plan={p} saved={msg=>{setNotice(msg);void loadAll();}}/>
                  </div>
                </div>
              ))
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">逆向退货包裹待收提醒 ({pendingParcels.length})</span>
            <Badge tone="sky">到仓后请前往仓储质检台清点</Badge>
          </CardHeader>
          <CardContent className="space-y-2.5 text-xs">
            {pendingParcels.length === 0 ? (
              <div className="py-6 text-center text-[#64748B]">当前无待收授权退货包裹</div>
            ) : (
              pendingParcels.map((r) => (
                <div key={r.id} className="flex items-center justify-between gap-2 rounded-xl border border-slate-200 p-3">
                  <div>
                    <CopyCode text={r.return_no} />
                    <span className="ml-2 font-mono font-semibold text-indigo-700">{r.sku_code}</span>
                    <div className="mt-1 text-[#64748B]">
                      目标仓 {r.warehouse_id} · 待收 {r.remaining_qty} 件 · 原因 {r.reason_category}
                    </div>
                  </div>
                  <Badge tone="amber">待收包裹</Badge>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      </div>
      )}
      {/* Carrier Freight Bills Reconciliation (Strictly hidden when !canViewMoney) */}
      {canViewMoney && tab==="bills" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div>物流账单对账、分摊与入账</div>
              <div className="text-xs text-[#64748B]">核对报价与海关查验附加费差异；财务确认入账不污染历史 SKU 贡献利润快照</div>
            </div>
            {canConfirmFreight && transit.length>0 && <Button onClick={()=>setBillTarget("")}>登记承运商账单</Button>}
            <Badge tone="amber">美线 USD / 英线 GBP 分币种核算</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[820px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">账单号 / 关联头程单</th>
                  <th className="px-4 py-2.5">站点 / 承运渠道</th>
                  <th className="px-4 py-2.5">SKU × 数量</th>
                  <th className="px-4 py-2.5 text-right">合同报价</th>
                  <th className="px-4 py-2.5 text-right">查验附加费</th>
                  <th className="px-4 py-2.5 text-right">账单应付总额</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {bills.map((b) => (
                  <tr
                    key={b.id}
                    className={`hover:bg-slate-50/70 ${
                      deepLink?.refId === b.bill_no ? "border-l-[3px] border-l-indigo-600 bg-indigo-50/60" : ""
                    }`}
                  >
                    <td className="px-4 py-3">
                      <CopyCode text={b.bill_no} />
                      <div className="mt-0.5 font-mono text-[11px] text-[#64748B]">{b.shipment_ref}</div>
                    </td>
                    <td className="px-4 py-3">
                      <span className="font-semibold text-[#171826]">{b.marketplace}</span> · {b.carrier} ({b.channel_code})
                    </td>
                    <td className="px-4 py-3 tabular-nums">
                      <span className="font-mono font-semibold">{b.sku_code}</span> × {b.qty} 件
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums">{fmtMoney(b.quote_amount, b.currency)}</td>
                    <td className="px-4 py-3 text-right tabular-nums text-amber-700">
                      {fmtMoney(b.inspection_fee, b.currency)}
                    </td>
                    <td className="px-4 py-3 text-right font-bold text-[#171826] tabular-nums">
                      {fmtMoney(b.total_amount, b.currency)}
                    </td>
                    <td className="px-4 py-3">
                      <Badge tone={b.status === "booked" ? "emerald" : "amber"}>{b.status}</Badge>
                      {b.note && <div className="mt-0.5 text-[11px] text-[#64748B]">{b.note}</div>}
                    </td>
                    <td className="px-4 py-3 text-right">
                      {b.status !== "booked" && canConfirmFreight && (
                        <Button size="sm" onClick={() => void handleConfirmBill(b.id)}>
                          确认入账
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {/* Shipments Table */}
      {tab==="overview"&&<Card>
        <CardHeader className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Truck className="h-4 w-4 text-indigo-600" />
            <span className="text-sm font-semibold text-[#171826]">头程与尾程货件追踪明细</span>
          </div>
          <span className="text-xs text-[#64748B]">含期初 FBA 头程与调拨发出的货件</span>
        </CardHeader>
        <CardContent className="overflow-x-auto p-0">
          <ResponsiveTable className="w-full min-w-[780px] text-left text-xs">
            <thead className="bg-slate-50 text-[#64748B]">
              <tr>
                <th className="px-4 py-2.5">货件号 / 类型</th>
                <th className="px-4 py-2.5">SKU → 目标仓</th>
                <th className="px-4 py-2.5 text-right">件数</th>
                <th className="px-4 py-2.5">承运商 / 追踪号</th>
                <th className="px-4 py-2.5">计划 ETA → 预计 ETA</th>
                <th className="px-4 py-2.5">状态</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
                {filtered.map((s) => (
                <tr key={s.id} className="hover:bg-slate-50/70">
                  <td className="px-4 py-3">
                    <CopyCode text={s.shipment_no} />
                    <div className="mt-0.5 text-[11px] text-[#64748B]">{s.shipment_type}</div>
                  </td>
                  <td className="px-4 py-3 font-mono">
                    {s.sku_code} → {s.warehouse_code}
                  </td>
                  <td className="px-4 py-3 text-right font-semibold tabular-nums">{s.qty}</td>
                  <td className="px-4 py-3">
                    {s.carrier} / <span className="font-mono text-[#64748B]">{s.tracking_no}</span>
                  </td>
                  <td className="px-4 py-3 tabular-nums">
                    {s.planned_eta || "—"} →{" "}
                    <b className={s.eta_pending ? "text-amber-700" : ""}>{s.estimated_eta || "待确认"}</b>
                  </td>
                  <td className="px-4 py-3">
                    <Badge tone={s.status === "delayed" ? "rose" : s.eta_pending ? "amber" : "emerald"}>
                      {s.eta_pending ? "ETA待确认" : s.status}
                    </Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </ResponsiveTable>
        </CardContent>
      </Card>}
    </div>
  );
}
