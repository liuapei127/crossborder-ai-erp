import { transferRoutes, validPlanQuantity } from "./transferRoutes";
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { Head, actor, DataState, Metrics, ChartCard, Overview, Plot } from "@/components/ui/Workspace";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  ClipboardCheck,
  Lock,
  PackageCheck,
  Plus,
  QrCode,
  RefreshCw,
  Send,
} from "lucide-react";
import {
  apiFetch,
  runAIScenario,
  type AIScenarioResponse,
  type DeepLinkTarget,
  type UserProfile,
} from "@/lib/api";
import {
  AccessibleModal,
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CopyCode,
  CsvExportButton,
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

type InvTab = "balances" | "age" | "qc" | "transfers" | "stocktakes" | "txns" | "warehouses";

export function InventoryWorkspace({
  userVersion,
  profile,
  deepLink,
}: {
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  const canStock = !profile || profile.role === "admin" || profile.allowed_actions.includes("stock");
  const canPlan =
    !profile ||
    profile.role === "admin" ||
    profile.allowed_actions.includes("stock") ||
    profile.allowed_actions.includes("purchase");

  const [tab, setTab] = useState<InvTab>("balances");
  const [balances, setBalances] = useState<any[]>([]);
  const [ageRows, setAgeRows] = useState<any[]>([]);
  const [qcData, setQcData] = useState<{ pending_pos: any[]; pending_returns: any[]; holds: any[] }>({
    pending_pos: [],
    pending_returns: [],
    holds: [],
  });
  const [plans, setPlans] = useState<any[]>([]);
  const [stocktakes, setStocktakes] = useState<any[]>([]);
  const [txns, setTxns] = useState<any[]>([]);
  const [warehouses, setWarehouses] = useState<any[]>([]);

  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [loading, setLoading] = useState(true);
  const [ready, setReady] = useState(false);
  const loadVersion = useRef(0);
  const targetRow = useRef<HTMLTableRowElement>(null);
  const [filters, setFilters] = useState(["", "", "", ""]);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [qcReturnModal, setQcReturnModal] = useState<any | null>(null);
  const [qcForm, setQcForm] = useState({ sellable_qty: "1", damaged_qty: "0", hold_qty: "0", request_key: "", note: "" });

  const [holdModal, setHoldModal] = useState<any | null>(null);
  const [holdForm, setHoldForm] = useState({ to_sellable_qty: "1", to_damaged_qty: "0", request_key: "", note: "复检合格转良品" });

  const [poReceiveModal, setPoReceiveModal] = useState<any | null>(null);
  const [poRecForm, setPoRecForm] = useState({ po_item_id: "", passed_qty: "10", damaged_qty: "0", hold_qty: "0", request_key: "" });

  const [scanOpen, setScanOpen] = useState(false);
  const [scanForm, setScanForm] = useState({ sku_id: "sku-a100", warehouse_id: "wh-sz-cn", qty: "1", request_key: "" });

  const [newPlanOpen, setNewPlanOpen] = useState(false);
  const [planBusy,setPlanBusy] = useState(false);
  const [planError,setPlanError] = useState("");
  const [planDraft, setPlanForm] = useState({
    from_warehouse_id: "wh-sz-cn",
    to_warehouse_id: "wh-fba-us",
    store_id: "store-amz-us",
    sku_id: "sku-a100",
    planned_qty: "10",
    carrier: "Matson-Sea-Demo",
    channel_code: "SEA-US",
    planned_eta: "2026-12-28",
  });

  const [receivePlanModal, setReceivePlanModal] = useState<any | null>(null);
  const [planRecForm, setPlanRecForm] = useState({ sku_id: "", receive_qty: "5", request_key: "" });

  const [countWarehouse, setCountWarehouse] = useState<string | null>(null);
  const [creatingCount, setCreatingCount] = useState(false);
  const [countError, setCountError] = useState("");
  const [countingSnap, setCountingSnap] = useState<any | null>(null);
  const [countValues, setCountValues] = useState<Record<string, string>>({});
  const [savingCount, setSavingCount] = useState(false);

  const loadAll = useCallback(async () => {
    const version = ++loadVersion.current;
    setLoading(true);
    setErr(null);
    try {
      const [bRes, aRes, qRes, pRes, sRes, tRes, wRes] = await Promise.all([
        apiFetch<{ items: any[] }>("/api/inventory/balances"),
        apiFetch<{ items: any[] }>("/api/inventory/age-analysis"),
        apiFetch<{ pending_pos: any[]; pending_returns: any[]; holds: any[] }>("/api/inventory/qc-workbench"),
        apiFetch<{ items: any[] }>("/api/inventory/fba-plans"),
        apiFetch<{ items: any[] }>("/api/inventory/stocktakes"),
        apiFetch<{ items: any[] }>("/api/inventory/transactions?limit=60"),
        apiFetch<{ items: any[] }>("/api/inventory/warehouses"),
      ]);
      if (version !== loadVersion.current) return;
      setBalances(bRes.items || []);
      setAgeRows(aRes.items || []);
      setQcData(qRes);
      setPlans(pRes.items || []);
      setStocktakes(sRes.items || []);
      setTxns(tRes.items || []);
      setWarehouses(wRes.items || []);
      setReady(true);
    } catch (e) {
      if (version === loadVersion.current) setErr(e instanceof Error ? e.message : String(e));
    } finally {
      if (version === loadVersion.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    setAiResult(null);
    void loadAll();
    return () => { loadVersion.current++; };
  }, [loadAll, userVersion]);

  useEffect(() => {
    if (!deepLink || deepLink.module !== "inventory") return;
    if (deepLink.tab === "balances" && deepLink.refId) {
      setTab("balances");
      setFilters(["", deepLink.refId, "", ""]);
    }
    if((deepLink.tab==="plan" || deepLink.tab==="plan-uk") && canPlan){
      setTab("transfers");
      const uk = deepLink.tab==="plan-uk";
      setPlanForm(f=>({...f, from_warehouse_id:"wh-sz-cn", sku_id:deepLink.refId || f.sku_id,
        to_warehouse_id:uk?"wh-fba-uk":"wh-fba-us", store_id:uk?"store-amz-uk":"store-amz-us",
        channel_code:uk?"SEA-UK":"SEA-US"}));
      setNewPlanOpen(true);
    }
    if (deepLink.refId?.startsWith("RMA-")) {
      setTab("qc");
    } else if (deepLink.refId?.startsWith("TRF-")) {
      setTab("transfers");
    }
  }, [deepLink]);

  async function runInvAgent() {
    setLoadingAi(true);
    setErr(null);
    try {
      setAiResult(await runAIScenario("inventory_health"));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  async function submitReturnQc() {
    if (!qcReturnModal) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/inventory/rma/${qcReturnModal.id}/qc-receive`, {
        method: "POST",
        body: JSON.stringify({
          sellable_qty: Number(qcForm.sellable_qty),
          damaged_qty: Number(qcForm.damaged_qty),
          hold_qty: Number(qcForm.hold_qty),
          request_key: qcForm.request_key.trim(),
          note: qcForm.note,
        }),
      });
      setQcReturnModal(null);
      setNotice(
        res.idempotent_replay
          ? `退货质检幂等重放命中：返回原流水 ${res.txn_nos.join(", ")}`
          : `已完成退货质检入库！流水 ${res.txn_nos.join(", ")} · 当前可用 ${res.balance.available} 件`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function submitHoldRelease() {
    if (!holdModal) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/inventory/hold-release", {
        method: "POST",
        body: JSON.stringify({
          sku_id: holdModal.sku_id,
          warehouse_id: holdModal.warehouse_id,
          to_sellable_qty: Number(holdForm.to_sellable_qty),
          to_damaged_qty: Number(holdForm.to_damaged_qty),
          request_key: holdForm.request_key.trim(),
          note: holdForm.note,
        }),
      });
      setHoldModal(null);
      setNotice(`待检复检完成！流水 ${res.txn_no} · 仓库最新可用库存 ${res.balance.available} 件`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function submitPoReceive() {
    if (!poReceiveModal) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/procurement/purchase-orders/${poReceiveModal.id}/receive`, {
        method: "POST",
        body: JSON.stringify({
          po_item_id: poRecForm.po_item_id,
          passed_qty: Number(poRecForm.passed_qty),
          damaged_qty: Number(poRecForm.damaged_qty),
          hold_qty: Number(poRecForm.hold_qty),
          request_key: poRecForm.request_key.trim(),
          note: "仓库质检收货入库",
        }),
      });
      setPoReceiveModal(null);
      setNotice(`采购单 ${res.po_no} 收货过账成功（收货单 ${res.receipt_no}），良品 ${res.passed_qty} 件已入可用库存`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function submitScanOutbound() {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/inventory/scan-outbound", {
        method: "POST",
        body: JSON.stringify({
          sku_id: scanForm.sku_id,
          warehouse_id: scanForm.warehouse_id,
          qty: Number(scanForm.qty),
          request_key: scanForm.request_key.trim(),
          note: "PDA 扫码出库作业",
        }),
      });
      setScanOpen(false);
      setNotice(`扫码出库完成（流水 ${res.txn.txn_no}），最新可用库存 ${res.balance.available} 件`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handlePlanAction(planId: string, action: "approve-lock" | "ship" | "cancel") {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/inventory/fba-plans/${planId}/${action}`, { method: "POST" });
      const labels = {
        "approve-lock": "已审批并锁定国内仓现货 (reserved)",
        ship: `已装柜发运出库（头程单号 ${res.shipment_no || "—"}），目的仓在途已同步增加`,
        cancel: "已取消计划并释放锁库库存",
      };
      setNotice(`${res.plan_no} ${labels[action]}`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  const routes = transferRoutes(profile);
  const selectedRoute = routes.find(r => r.from_warehouse_id === planDraft.from_warehouse_id &&
    r.to_warehouse_id === planDraft.to_warehouse_id);
  const route = selectedRoute ?? routes[0];
  const balanceSkus = Array.from(new Map(balances.map(b => [b.sku_id, b])).values());
  const selectedSku = balanceSkus.find(b => b.sku_id === planDraft.sku_id) ?? balanceSkus[0];
  const planForm = { ...planDraft, from_warehouse_id: route?.from_warehouse_id, to_warehouse_id: route?.to_warehouse_id,
    store_id: route?.store_id, sku_id: selectedSku?.sku_id ?? "",
    channel_code: selectedRoute ? planDraft.channel_code : route?.channel_code ?? "" };
  const targetRows = balances.filter(b => b.warehouse_id === planForm.to_warehouse_id);
  const planRows = selectedSku ? [
    targetRows.find(b => b.sku_id === selectedSku.sku_id) ?? {
      id: selectedSku.sku_id, sku_id: selectedSku.sku_id, sku_code: selectedSku.sku_code,
      available: "—", inbound: "—", cover_days: null,
    }, ...targetRows.filter(b => b.sku_id !== selectedSku.sku_id),
  ] : targetRows;
  const planAvailable = balances.find(b => b.sku_id === planForm.sku_id &&
    b.warehouse_id === planForm.from_warehouse_id)?.available ?? 0;
  const planShortage = Number(planForm.planned_qty) - planAvailable;
  const planValid = !!route && validPlanQuantity(planForm.planned_qty) && !!planForm.carrier.trim()
    && !!planForm.channel_code.trim() && balances.some(b=>b.sku_id===planForm.sku_id);

  async function handleCreatePlan() {
    if (!planValid || planBusy) return;
    setPlanBusy(true);
    setPlanError("");
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/inventory/fba-plans", {
        method: "POST",
        body: JSON.stringify({
          from_warehouse_id: planForm.from_warehouse_id,
          to_warehouse_id: planForm.to_warehouse_id,
          store_id: planForm.store_id,
          carrier: planForm.carrier,
          channel_code: planForm.channel_code,
          planned_eta: planForm.planned_eta || null,
          items: [{ sku_id: planForm.sku_id, planned_qty: Number(planForm.planned_qty) }],
        }),
      });
      setNewPlanOpen(false);
      setNotice(`已新建${res.route_type === "overseas" ? "海外调拨" : "头程"}草稿 ${res.plan_no}（审批前不锁库）`);
      await loadAll();
    } catch (e) {
      setPlanError(e instanceof Error ? e.message : String(e));
    } finally { setPlanBusy(false); }
  }

  async function handleReceivePlan() {
    if (!receivePlanModal) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/inventory/fba-plans/${receivePlanModal.id}/receive`, {
        method: "POST",
        body: JSON.stringify({
          sku_id: planRecForm.sku_id,
          receive_qty: Number(planRecForm.receive_qty),
          request_key: planRecForm.request_key.trim(),
        }),
      });
      setReceivePlanModal(null);
      setNotice(
        res.idempotent_replay
          ? `目的仓签收幂等重放命中：未重复入库，流水 ${res.txn_no}`
          : `目的仓签收成功！流水 ${res.txn_no} · 计划状态 ${res.plan_status} · 剩余在途 ${res.item_remaining_qty} 件`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  function openStocktake() {
    setCountError("");
    setCountWarehouse(warehouses.find(w=>w.code===filters[0])?.id ?? (warehouses.length===1?warehouses[0].id:""));
  }

  async function handleCreateStocktake() {
    const whId = countWarehouse;
    if (!whId || creatingCount || !canStock) return;
    setCreatingCount(true);
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/inventory/stocktakes", {
        method: "POST",
        body: JSON.stringify({ warehouse_id: whId, note: "仓库周期实物盲盘" }),
      });
      setCountWarehouse(null);
      setTab("stocktakes");
      setNotice(`已生成独立库存盘点快照 ${res.stocktake_no}`);
      await loadAll();
    } catch (e) {
      setCountError(e instanceof Error ? e.message : String(e));
    } finally {
      setCreatingCount(false);
    }
  }

  const countLines: { sku_id: string; counted_on_hand: number | null }[] = countingSnap?.items ?? [];
  const filledLines = countLines.filter(line => countValues[line.sku_id]?.trim());
  const hasInvalidCount = filledLines.some(line => {
    const value = Number(countValues[line.sku_id]);
    return !Number.isSafeInteger(value) || value < 0;
  });
  const clearedCount = countLines.some(line => line.counted_on_hand != null && !countValues[line.sku_id]?.trim());
  const countChanges = filledLines.filter(line => Number(countValues[line.sku_id]) !== line.counted_on_hand);
  const canSaveCount = !savingCount && !hasInvalidCount && !clearedCount && countChanges.length > 0;

  async function handleSubmitCount() {
    if (!countingSnap || !canSaveCount) return;
    setSavingCount(true);
    setCountError("");
    setNotice(null);
    try {
      const items = countChanges.map(i => ({
        sku_id: i.sku_id,
        counted_on_hand: Number(countValues[i.sku_id]),
      }));
      const res = await apiFetch<any>(`/api/inventory/stocktakes/${countingSnap.id}/count`, {
        method: "POST",
        body: JSON.stringify({ items }),
      });
      setCountingSnap(null);
      const remaining = res.items.filter((line: { counted_on_hand: number | null }) => line.counted_on_hand == null).length;
      setNotice(remaining ? `盘点单 ${res.stocktake_no} 已暂存，还有 ${remaining} 项未盘，补齐后才能过账`
        : `盘点单 ${res.stocktake_no} 已全部录入，核对差异后可过账`);
      await loadAll();
    } catch (e) {
      setCountError(e instanceof Error ? e.message : String(e));
    } finally {
      setSavingCount(false);
    }
  }

  async function handlePostStocktake(snapId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/inventory/stocktakes/${snapId}/post`, { method: "POST" });
      setNotice(`盘点单 ${res.stocktake_no} 已审批过账，差异已生成正式库存调账流水`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  const qcPendingTotal = qcData.pending_pos.length + qcData.pending_returns.length + qcData.holds.length;

  useEffect(() => {
    if (ready && deepLink?.tab === "balances" && filters[1] === deepLink.refId) {
      targetRow.current?.scrollIntoView({ block: "nearest" });
    }
  }, [deepLink, ready, filters[1]]);

  if (!ready) return <DataState title="库存仓储" loading={loading} error={err} retry={loadAll}/>;

  const warehouseName = (w: any) => (w.code === "SZ-CN" ? "深圳仓" : w.name.replace("（演示）", "")) + " · " + w.code;
  const scope = warehouses.length === 1 ? warehouseName(warehouses[0]) : `已授权 ${warehouses.length} 个仓库`;
  const isFbaWarehouse = (w: any) => w.warehouse_type?.startsWith("fba");
  const hasFba = warehouses.some(isFbaWarehouse);
  const fba = (b: any) => b.stock_pool === "B_FBA";
  const market = (b: any) => fba(b) ? b.warehouse_code.split("-")[1] : "CN";
  const low = (b: any) => fba(b) && b.cover_days != null && b.cover_days < 7;
  const risks = {
    "缺货风险": low,
    "高库龄": (b: any) => b.avg_age_days >= 90,
    "待检": (b: any) => b.inspection_hold > 0,
    "次品隔离": (b: any) => b.damaged > 0,
  };
  const conditions: Record<string, (b: any) => boolean> = {
    ...risks,
    "正常": b => b.on_hand > 0 && !Object.values(risks).some(check => check(b)),
    "暂无现存": b => b.on_hand === 0,
  };
  const choices = [
    warehouses.map(w => w.code), [...new Set(balances.map(b => b.sku_code))],
    [...new Set(balances.map(market))], Object.keys(conditions).filter(label => hasFba || label !== "缺货风险"),
  ];
  const visible = balances.filter(b =>
    (!filters[0] || filters[0] === b.warehouse_code) && (!filters[1] || filters[1] === b.sku_code)
    && (!filters[2] || filters[2] === market(b)) && (!filters[3] || conditions[filters[3]]?.(b)));
  const showFba = hasFba && visible.some(fba);
  const showLocal = visible.some(b => !fba(b));
  const groups=Array.from(new Set(visible.map(b=>b.sku_code))).sort().map(code=>{
    const rows=visible.filter(b=>b.sku_code===code);
    return {name:code.replace("SKU-",""),v:rows.reduce((acc:number[],b)=>[
      acc[0]+(fba(b)?0:b.available),acc[1]+(fba(b)?b.available:0),acc[2]+b.reserved,
      acc[3]+b.inbound,acc[4]+b.damaged+b.inspection_hold,Math.max(acc[5],Number(low(b)))],[0,0,0,0,0,0])};
  });
  const clearFilters = () => setFilters(["", "", "", ""]);
  const stockFilters = <div className="v-filters stock-filters">
    {["全部授权仓库", "全部 SKU", "全部站点", "全部风险"].map((name, i) => {
      if (i === 0 && warehouses.length <= 1) return <strong key={name}>{scope}</strong>;
      if (i === 2 && choices[i].length < 2 && !filters[i]) return null;
      return <select key={name} value={filters[i]} aria-label={name} onChange={e =>
        setFilters(filters.map((v, j) => j === i ? e.target.value : v))}>
        <option value="">{name}</option>
        {filters[i] && !choices[i].includes(filters[i]) && <option value={filters[i]}>{filters[i]}</option>}
        {choices[i].map((v, j) => <option key={v} value={v}>{i === 0 ? warehouseName(warehouses[j]) : v}</option>)}
      </select>;
    })}
    {filters.some(Boolean) && <button onClick={clearFilters}>清空筛选</button>}
  </div>;
  const matchesBalance=(r:any)=>visible.some(b=>b.sku_code===r.sku_code&&b.warehouse_code===r.warehouse_code);
  return (
    <div className="v214 inventory">
      <Head title="库存仓储" sub={scope + (hasFba ? "" : " · 本岗位未覆盖 FBA 仓") + " · " + actor(profile)} info={<>
              <p>1. 全局唯一可用库存公式：`available = on_hand - reserved - damaged - inspection_hold`。</p>
              <p>2. 严禁直接修改余额表，一切出入库、退货质检、调拨锁库与盘点差异均生成带 `request_key` 的不可删流水。</p>
              <p>3. 数据只含当前账号的授权仓库。低于安全线指 FBA 可售库存覆盖不足 7 天的商品。</p>
      </>}>
        {loading && <span role="status">正在更新库存…</span>}
        <button className="bi-ai" onClick={()=>void runInvAgent()} disabled={loadingAi}>✦ 库存健康</button>
        {canStock&&<button onClick={openStocktake}>新建盘点</button>}
        {canPlan&&<button className="bi-primary" onClick={()=>setNewPlanOpen(true)}>新建调拨计划</button>}
      </Head>
      {(aiResult || loadingAi) && (
        <AIPanel title="Agent 06 · 库存断货与滞销双向健康扫描" result={aiResult} loading={loadingAi} error={null} />
      )}

      {tab!=="balances"&&<div className="d-grid inv-metrics">
        <button onClick={()=>setTab("warehouses")}>授权仓库<strong>{warehouses.length}</strong><small>仓库主档</small></button>
        {hasFba && <button onClick={()=>{setFilters(["","","","缺货风险"]);setTab("balances")}}>缺货风险 SKU<strong>{new Set(balances.filter(low).map(b=>b.sku_code)).size}</strong><small>可售覆盖不足 7 天</small></button>}
        <button onClick={()=>setTab("transfers")}>在途件数<strong>{balances.reduce((n,b)=>n+b.inbound,0)}</strong><small>独立于可用库存</small></button>
        <button onClick={()=>setTab("qc")}>待检件数<strong>{balances.reduce((n,b)=>n+b.inspection_hold,0)}</strong><small>待仓管复检</small></button>
        <button onClick={()=>setTab("stocktakes")}>待审批单据<strong>{plans.filter(p=>p.status==="draft").length+stocktakes.filter(t=>t.status==="counted").length}</strong><small>调拨与盘点差异</small></button>
      </div>}
      <SubTabs
        active={tab}
        onChange={setTab}
        ariaLabel="库存仓储 7 页签"
        tabs={[
          { key: "balances", label: "分仓库存余额", badge: balances.length },
          { key: "age", label: "批次与库龄" },
          { key: "qc", label: "出入库与质检", badge: qcPendingTotal || undefined, alert: qcPendingTotal > 0 },
          { key: "transfers", label: "调拨与发仓", badge: plans.length },
          { key: "stocktakes", label: "盘点与差异调整", badge: stocktakes.length },
          { key: "txns", label: "库存事务流水", badge: txns.length },
          { key: "warehouses", label: "仓库主档", badge: warehouses.length },
        ]}
      />

      {err && <div className="data-error" role="alert">{err}<button onClick={loadAll}>重新加载</button></div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {tab === "balances" && (
        <>
          {stockFilters}
          {visible.length > 0 && <div className="stock-summary">
            <Metrics plain items={[
              { label: "本地可用", col: 0, show: showLocal },
              { label: "FBA 可售", col: 1, show: showFba },
              { label: "在途库存", col: 3, show: true },
              { label: "低于安全线", col: 5, show: showFba },
            ].filter(item => item.show).map(({ label, col }) => ({
              label, value: groups.reduce((sum, g) => sum + g.v[col], 0) + (col === 5 ? " 款" : " 件"),
              sub: col === 5 ? "FBA 覆盖不足 7 天" : "当前筛选合计",
            }))}/>
            <Overview title={showFba ? "可售天数与库存结构" : "分仓库存结构"}>
              <div className={showFba ? "vzPair half" : ""}>
                {showFba && <ChartCard title="SKU 可售天数" sub="FBA · 天 · 平方根刻度兼顾缺货与高库存">
                  <Plot kind="doc" unit="天" labels={["正常","不足 7 天","7 天警戒线"]} palette={[0,3,3]}
                    rows={visible.filter(fba).map(b=>({name:b.sku_code.replace("SKU-",""),v:[b.cover_days],color:low(b)?3:0,hint:b.sku_code+" · "+(b.cover_days==null?"暂无销量":b.cover_days+" 天")}))}/>
                </ChartCard>}
                <ChartCard title="分仓库存结构" sub="件 · 按 SKU 汇总当前筛选，含在途">
                  <Plot kind="stack" unit=" 件"
                    labels={[...(showLocal ? ["本地可用"] : []), ...(showFba ? ["FBA 可售"] : []), "锁定","在途","次品 / 待检"]}
                    palette={[...(showLocal ? [1] : []), ...(showFba ? [0] : []), 2,4,3]}
                    rows={groups.map(g => ({ name: g.name, v: [...(showLocal ? [g.v[0]] : []), ...(showFba ? [g.v[1]] : []), ...g.v.slice(2,5)] }))}/>
                </ChartCard>
              </div>
              <details className="vzDetail"><summary>核对分仓汇总</summary>
                {groups.map(g=><p key={g.name}>{g.name}{showLocal && ` · 本地 ${g.v[0]} 件`}{showFba && ` · FBA ${g.v[1]} 件`} · 锁定 {g.v[2]} 件 · 在途 {g.v[3]} 件 · 隔离 {g.v[4]} 件</p>)}
              </details>
            </Overview>
          </div>}
          <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">分仓库存余额 · {visible.length} 条</span>
              <div className="flex flex-wrap gap-2">
          <CsvExportButton
            filename="inventory_balances.csv"
            headers={["SKU", "仓库", "现存on_hand", "锁定reserved", "待检hold", "次品damaged", "在途inbound", "可用available", "库龄(天)"]}
            rows={visible.map((b) => [
              b.sku_code,
              b.warehouse_code,
              b.on_hand,
              b.reserved,
              b.inspection_hold,
              b.damaged,
              b.inbound,
              b.available,
              b.avg_age_days,
            ])}
          />
          {canStock && visible.length > 0 && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                setScanForm({
                  sku_id: visible[0].sku_id,
                  warehouse_id: visible[0].warehouse_id,
                  qty: "1",
                  request_key: `scan-${Date.now().toString().slice(-6)}`,
                });
                setScanOpen(true);
              }}
            >
              <QrCode className="h-3.5 w-3.5" />
              扫码出库
            </Button>
          )}
            <Button size="sm" variant="outline" onClick={() => void loadAll()} disabled={loading}>
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              刷新
            </Button>
              </div>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[780px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">内部 SKU</th>
                  <th className="px-4 py-2.5">仓库 / 库存池</th>
                  <th className="px-4 py-2.5 text-right">现存</th>
                  <th className="px-4 py-2.5 text-right">锁定</th>
                  <th className="px-4 py-2.5 text-right">待检</th>
                  <th className="px-4 py-2.5 text-right">次品</th>
                  <th className="px-4 py-2.5 text-right">在途</th>
                  <th className="px-4 py-2.5 text-right">可用</th>
                  <th className="px-4 py-2.5 text-right">可售覆盖 / 库龄</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {visible.length === 0 && <tr><td colSpan={9}><div className="list-empty" role="status">
                  {filters.some(Boolean) ? <>没有符合筛选条件的库存记录<button onClick={clearFilters}>清除筛选</button></> :
                    warehouses.length ? "当前授权仓库暂无库存记录" : "当前账号没有可查看的仓库"}
                </div></td></tr>}
                {visible.map((b, index) => (
                  <tr key={b.id} ref={index === 0 ? targetRow : undefined}
                    className={filters[1] === b.sku_code ? "bg-indigo-50" : "hover:bg-slate-50/70"}>
                    <td className="px-4 py-3">
                      <CopyCode text={b.sku_code} />
                      <div className="mt-0.5 text-[11px] text-[#64748B]">{b.sku_title}</div>
                    </td>
                    <td className="px-4 py-3">
                      <span className="font-medium text-[#171826]">{b.warehouse_code}</span>
                      <Badge tone="slate" className="ml-1.5">
                        {fba(b) ? "FBA" : "本地仓"}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums">{b.on_hand}</td>
                    <td className="px-4 py-3 text-right tabular-nums text-amber-700">{b.reserved}</td>
                    <td className="px-4 py-3 text-right tabular-nums">{b.inspection_hold}</td>
                    <td className="px-4 py-3 text-right tabular-nums text-rose-600">{b.damaged}</td>
                    <td className="px-4 py-3 text-right tabular-nums">{b.inbound}</td>
                    <td className="px-4 py-3 text-right font-bold text-indigo-700 tabular-nums">{b.available}</td>
                    <td className="px-4 py-3 text-right tabular-nums">
                      {b.cover_days !== null ? `${b.cover_days} 天` : "—"} ·{" "}
                      <Badge tone={b.avg_age_days >= 90 ? "rose" : "slate"}>{b.avg_age_days == null ? "待确认" : b.avg_age_days + " 天"}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
          </Card>
        </>
      )}

      {tab === "age" && (
        <Card>
          <div className="d-head"><div><h3>批次与库龄</h3><p>按仓库与 SKU 展示账本平均库龄。缺少原始日期的批次不推算库龄。</p></div>
            <Button variant="outline" onClick={()=>void runInvAgent()} disabled={loadingAi}>✦ 运行 06</Button></div>
          {stockFilters}
          <div className="d-note mb-4">✦ Agent 06 · 库龄预警　{ageRows.filter(r=>matchesBalance(r)&&r.age_risk==="high_90d").length} 个库存项达到 90 天预警线。</div>
          <div className="overflow-auto"><ResponsiveTable><thead><tr><th>仓库</th><th>SKU</th><th>现存</th><th>加权库龄</th><th>库龄段</th><th>风险</th><th>追溯</th></tr></thead>
          <tbody>{ageRows.filter(matchesBalance).map(r=><tr key={r.id}><td>{r.warehouse_code}</td><td>{r.sku_code}</td><td>{r.on_hand} 件</td><td>{r.avg_age_days??"—"} 天</td><td>{r.age_bucket}</td><td>
          <Badge tone={r.age_risk==="high_90d"?"rose":r.age_risk==="watch_60d"?"amber":"emerald"}>{r.age_risk==="high_90d"?"高库龄":r.age_risk==="watch_60d"?"关注":"正常"}</Badge></td>
          <td><button className="v-link" onClick={()=>{setFilters([r.warehouse_code,r.sku_code,"",""]);setTab("txns")}}>查看流水</button></td></tr>)}</tbody></ResponsiveTable></div>
        </Card>
      )}

      {tab === "qc" && (
        <div className="space-y-4">
          <div className="grid gap-4 lg:grid-cols-2">
            {/* Pending RMA Returns for QC */}
            <Card>
              <CardHeader className="flex items-center justify-between">
            <div>入库核验与待检复检<p className="text-xs">待清点质检退货包裹（{qcData.pending_returns.length}） · 退货、采购到货和复检分别入账</p></div>
                <Badge tone="amber">次品严格入 damaged，不入可用库存</Badge>
              </CardHeader>
              <CardContent className="space-y-2.5 text-xs">
                {qcData.pending_returns.length === 0 ? (
                  <div className="py-6 text-center text-[#64748B]">当前授权仓库暂无待收退货包裹</div>
                ) : (
                  qcData.pending_returns.map((r) => (
                    <div key={r.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3">
                      <div>
                        <div className="flex items-center gap-2">
                          <CopyCode text={r.return_no} />
                          <span className="font-mono font-semibold text-indigo-700">{r.sku_code}</span>
                          <Badge tone="sky">{r.status}</Badge>
                        </div>
                        <div className="mt-1 text-[#64748B] tabular-nums">
                          申请 {r.requested_qty} 件 · 已收 {r.received_qty} 件 · 待收 {r.remaining_qty} 件 · 待检 {r.hold_qty} 件
                        </div>
                      </div>
                      {canStock && r.remaining_qty > 0 && (
                        <Button
                          size="sm"
                          onClick={() => {
                            setQcReturnModal(r);
                            setQcForm({
                              sellable_qty: String(r.remaining_qty),
                              damaged_qty: "0",
                              hold_qty: "0",
                              request_key: `rma-qc-${r.return_no}-${Date.now().toString().slice(-5)}`,
                              note: "仓库开箱质检入库",
                            });
                          }}
                        >
                          <ClipboardCheck className="h-3.5 w-3.5" />
                          清点质检过账
                        </Button>
                      )}
                    </div>
                  ))
                )}
              </CardContent>
            </Card>

            {/* Inspection Holds for Re-inspection */}
            <Card>
              <CardHeader className="flex items-center justify-between">
                <span className="text-sm font-semibold text-[#171826]">待检隔离区复检放行 ({qcData.holds.length})</span>
                <Badge tone="indigo">待检转良品或次品</Badge>
              </CardHeader>
              <CardContent className="space-y-2.5 text-xs">
                {qcData.holds.length === 0 ? (
                  <div className="py-6 text-center text-[#64748B]">当前待检隔离区数量为 0</div>
                ) : (
                  qcData.holds.map((h) => (
                    <div key={h.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50/40 p-3">
                      <div>
                        <div className="font-semibold text-[#171826]">
                          {h.sku_code} @ {h.warehouse_code}
                        </div>
                        <div className="mt-1 text-amber-900 tabular-nums">
                          当前待检冻结：<b>{h.inspection_hold} 件</b>（现存 {h.on_hand} · 可用 {h.available}）
                        </div>
                      </div>
                      {canStock && (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setHoldModal(h);
                            setHoldForm({
                              to_sellable_qty: String(h.inspection_hold),
                              to_damaged_qty: "0",
                              request_key: `hold-rel-${h.sku_code}-${Date.now().toString().slice(-5)}`,
                              note: "复检合格转入可售库存",
                            });
                          }}
                        >
                          复检放行
                        </Button>
                      )}
                    </div>
                  ))
                )}
              </CardContent>
            </Card>
          </div>

          {/* Pending Purchase Orders Receiving */}
          <Card>
            <CardHeader className="flex items-center justify-between">
              <span className="text-sm font-semibold text-[#171826]">采购单待到货清点收货 ({qcData.pending_pos.length})</span>
              <Badge tone="emerald">支持分批到货质检</Badge>
            </CardHeader>
            <CardContent className="space-y-2.5 text-xs">
              {qcData.pending_pos.length === 0 ? (
                <div className="py-6 text-center text-[#64748B]">当前授权仓库暂无待收货采购单</div>
              ) : (
                qcData.pending_pos.map((po) => (
                  <div key={po.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 p-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <CopyCode text={po.po_no} />
                        <Badge tone="indigo">{po.status}</Badge>
                        <span className="text-[#64748B]">预计到货: {po.expected_date || "未指定"}</span>
                      </div>
                      <div className="mt-1 text-slate-700 tabular-nums">
                        {po.items.map((i: any) => `${i.sku_code} 待收 ${i.remaining_qty}/${i.ordered_qty} 件`).join(" · ")}
                      </div>
                    </div>
                    {canStock && (
                      <Button
                        size="sm"
                        onClick={() => {
                          const first = po.items[0];
                          setPoReceiveModal(po);
                          setPoRecForm({
                            po_item_id: first.po_item_id,
                            passed_qty: String(first.remaining_qty),
                            damaged_qty: "0",
                            hold_qty: "0",
                            request_key: `po-rec-${po.po_no}-${Date.now().toString().slice(-5)}`,
                          });
                        }}
                      >
                        <PackageCheck className="h-3.5 w-3.5" />
                        到货质检入库
                      </Button>
                    )}
                  </div>
                ))
              )}
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "transfers" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold">调拨与发仓计划</div>
              <div className="text-xs text-[#64748B]">锁库阶段占用国内仓 reserved；发运扣减国内现存并增加目的仓 inbound</div>
            </div>
            {canPlan && (
              <Button size="sm" onClick={() => setNewPlanOpen(true)}>
                <Plus className="h-3.5 w-3.5" />
                新建头程调拨计划
              </Button>
            )}
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[820px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">调拨计划号 / 货件号</th>
                  <th className="px-4 py-2.5">发出仓 → 目的仓</th>
                  <th className="px-4 py-2.5">商品与进度 (已签/已发/计划)</th>
                  <th className="px-4 py-2.5">渠道 / 计划 ETA</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5 text-right">作业操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {plans.map((p) => (
                  <tr key={p.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <CopyCode text={p.plan_no} />
                      {p.shipment_no && <div className="mt-0.5 font-mono text-[11px] text-[#64748B]">{p.shipment_no}</div>}
                    </td>
                    <td className="px-4 py-3 font-mono">
                      <div>{p.route_type === "overseas" ? "海外仓调拨" : "国内头程"}</div>{p.from_warehouse_id} → {p.to_warehouse_id}
                    </td>
                    <td className="px-4 py-3 tabular-nums">
                      {p.items.map((i: any) => (
                        <div key={i.id}>
                          <span className="font-mono font-semibold text-indigo-700">{i.sku_code}</span>：{i.received_qty} /{" "}
                          {i.shipped_qty} / <b>{i.planned_qty} 件</b>
                          {i.shortage_qty > 0 && <div className="text-xs text-amber-800">源仓缺 {i.shortage_qty} 件</div>}
                        </div>
                      ))}
                    </td>
                    <td className="px-4 py-3">
                      <div>{p.carrier}</div>
                      <div className="text-[11px] text-[#64748B]">ETA: {p.planned_eta || "待定"}</div>
                    </td>
                    <td className="px-4 py-3">
                      <Badge
                        tone={
                          p.status === "received"
                            ? "emerald"
                            : p.status === "shipped" || p.status === "partially_received"
                              ? "sky"
                              : p.status === "approved"
                                ? "indigo"
                                : "amber"
                        }
                      >
                        {p.status}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex flex-wrap justify-end gap-1.5">
                        {p.status === "draft" && canPlan && (
                          <Button size="sm" variant="outline" onClick={() => void handlePlanAction(p.id, "approve-lock")}>
                            <Lock className="h-3.5 w-3.5" />
                            审批锁库
                          </Button>
                        )}
                        {p.status === "approved" && canStock && (
                          <Button size="sm" onClick={() => void handlePlanAction(p.id, "ship")}>
                            <Send className="h-3.5 w-3.5" />
                            装柜发运
                          </Button>
                        )}
                        {(p.status === "shipped" || p.status === "partially_received") &&
                          canStock &&
                          warehouses.some((w) => w.id === p.to_warehouse_id) && (
                            <Button
                              size="sm"
                              onClick={() => {
                                const first = p.items[0];
                                setReceivePlanModal(p);
                                setPlanRecForm({
                                  sku_id: first.sku_id,
                                  receive_qty: String(Math.max(1, first.shipped_qty - first.received_qty)),
                                  request_key: `fba-rec-${p.plan_no}-${Date.now().toString().slice(-5)}`,
                                });
                              }}
                            >
                              目的仓签收
                            </Button>
                          )}
                        {(p.status === "draft" || p.status === "approved") && canPlan && (
                          <Button size="sm" variant="ghost" onClick={() => void handlePlanAction(p.id, "cancel")}>
                            取消
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {tab === "stocktakes" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold">盘点与差异调整</div>
              <div className="text-xs text-[#64748B]">冻结账面快照 → 录入实盘数 → 差异自动生成 adjustment 流水</div>
            </div>
            {canStock && (
              <Button size="sm" onClick={openStocktake}>
                <Plus className="h-3.5 w-3.5" />
                新建盘点快照
              </Button>
            )}
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            {stocktakes.length === 0 ? (
              <div className="py-8 text-center text-[#64748B]">暂无盘点快照，点击右上角「新建盘点快照」开始盲盘</div>
            ) : (
              stocktakes.map((s) => (
                <div key={s.id} className="rounded-xl border border-slate-200 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <CopyCode text={s.stocktake_no} />
                      <Badge tone="slate">{s.warehouse_id}</Badge>
                      <Badge tone={s.status === "posted" ? "emerald" : s.status === "counted" ? "indigo" : "amber"}>
                        {s.status}
                      </Badge>
                    </div>
                    {canStock && s.status !== "posted" && (
                      <div className="flex items-center gap-2">
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            const init: Record<string, string> = {};
                            s.items.forEach((i: any) => {
                              init[i.sku_id] = String(i.counted_on_hand ?? "");
                            });
                            setCountError("");
                            setCountValues(init);
                            setCountingSnap(s);
                          }}
                        >
                          录入实盘数
                        </Button>
                        {s.status === "counted" && s.items.length > 0 && s.items.every((i: any) => i.counted_on_hand != null) && (
                          <Button size="sm" onClick={() => void handlePostStocktake(s.id)}>
                            审批过账调账
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                  <div className="mt-3 grid gap-2 sm:grid-cols-3">
                    {s.items.map((i: any) => (
                      <div key={i.id} className="rounded-lg bg-slate-50 p-2.5 tabular-nums">
                        <span className="font-mono font-semibold text-indigo-700">{i.sku_code}</span>：账面 {i.book_on_hand} · 实盘{" "}
                        {i.counted_on_hand ?? "未盘"} · 差异{" "}
                        <b className={i.variance_qty < 0 ? "text-rose-600" : i.variance_qty > 0 ? "text-emerald-600" : ""}>
                          {i.counted_on_hand == null ? "—" : i.variance_qty > 0 ? `+${i.variance_qty}` : i.variance_qty}
                        </b>
                        {i.adjustment_txn_no && <div className="mt-0.5 font-mono text-[10px] text-[#64748B]">{i.adjustment_txn_no}</div>}
                      </div>
                    ))}
                  </div>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {tab === "txns" && (
        <><Card>
          <div className="d-head"><div><h3>账实复算</h3><p>现存 − 预留 − 次品 − 待检 = 可用库存。在途独立核算。</p></div></div>
          {stockFilters}
          <div className="grid gap-3 md:grid-cols-2">{visible.map(b=><div key={b.id} className="rounded-xl border border-slate-200 p-3"><b>{b.warehouse_code} · {b.sku_code}</b>
          <p>{b.on_hand} − {b.reserved} − {b.damaged} − {b.inspection_hold} = {b.available} 件</p></div>)}</div>
        </Card><Card className="mt-4">
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">不可篡改库存事务流水（含操作人岗位与幂等键 request_key）</span>
            <Badge tone="sky">最近 {txns.length} 条</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[860px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">流水号</th>
                  <th className="px-4 py-2.5">事务类型</th>
                  <th className="px-4 py-2.5">SKU @ 仓库</th>
                  <th className="px-4 py-2.5 text-right">数量变动</th>
                  <th className="px-4 py-2.5">关联来源单据</th>
                  <th className="px-4 py-2.5">经办操作人</th>
                  <th className="px-4 py-2.5">幂等键 request_key</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {txns.filter(t=>(!filters[0]||filters[0]===t.warehouse_code)&&(!filters[1]||filters[1]===t.sku_code)).map((t) => (
                  <tr key={t.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-2.5">
                      <CopyCode text={t.txn_no} />
                    </td>
                    <td className="px-4 py-2.5">
                      <Badge tone="indigo">{t.txn_type}</Badge>
                    </td>
                    <td className="px-4 py-2.5 font-mono">
                      {t.sku_code} @ {t.warehouse_code}
                    </td>
                    <td
                      className={`px-4 py-2.5 text-right font-bold tabular-nums ${
                        t.qty_delta > 0 ? "text-emerald-700" : "text-rose-600"
                      }`}
                    >
                      {t.qty_delta > 0 ? `+${t.qty_delta}` : t.qty_delta}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-slate-700">
                      {t.ref_type}:{t.ref_id}
                    </td>
                    <td className="px-4 py-2.5">
                      <span className="font-medium text-[#171826]">{t.operator_name}</span>
                      <span className="ml-1 text-[11px] text-[#64748B]">({t.operator_role})</span>
                    </td>
                    <td className="px-4 py-2.5 font-mono text-[11px] text-[#64748B]">{t.request_key}</td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card></>
      )}

      {tab === "warehouses" && (
        <Card>
          <div className="d-head"><div><h3>仓库主档</h3><p>演示配置 · 仅展示当前岗位授权仓库。</p></div></div>
          <div className="overflow-auto"><ResponsiveTable><thead><tr><th>仓库 / 编码</th><th>类型</th><th>现存</th><th>可用</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>{warehouses.map(w=>{
              const rows=balances.filter(b=>b.warehouse_code===w.code);
              return <tr key={w.id}><td><b>{w.name}</b><br/>{w.code}</td><td>{isFbaWarehouse(w) ? "FBA" : "本地仓"}</td>
              <td>{rows.reduce((n,b)=>n+b.on_hand,0)}</td><td>{rows.reduce((n,b)=>n+b.available,0)}</td>
              <td><Badge tone="emerald">{w.status}</Badge></td><td><button className="v-link" onClick={()=>{setFilters([w.code,"","",""]);setTab("balances")}}>看库存</button></td></tr>
            })}</tbody></ResponsiveTable></div>
        </Card>
      )}

      {/* Modals */}
      {qcReturnModal && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setQcReturnModal(null)}>
                取消
              </Button>
              <Button onClick={() => void submitReturnQc()}>确认质检入库</Button>
          </>}
          title={`退货包裹质检过账 · ${qcReturnModal.return_no}`}
          subtitle={`SKU: ${qcReturnModal.sku_code} · 待收上限 ${qcReturnModal.remaining_qty} 件（实收合计须大于 0）`}
          onClose={() => setQcReturnModal(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <div className="grid grid-cols-3 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-emerald-700">良品入可用</span>
                <input
                  type="number"
                  min="0"
                  value={qcForm.sellable_qty}
                  onChange={(e) => setQcForm({ ...qcForm, sellable_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-rose-700">次品隔离</span>
                <input
                  type="number"
                  min="0"
                  value={qcForm.damaged_qty}
                  onChange={(e) => setQcForm({ ...qcForm, damaged_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-amber-700">暂存待检</span>
                <input
                  type="number"
                  min="0"
                  value={qcForm.hold_qty}
                  onChange={(e) => setQcForm({ ...qcForm, hold_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">幂等键 request_key *</span>
              <input
                value={qcForm.request_key}
                onChange={(e) => setQcForm({ ...qcForm, request_key: e.target.value })}
                className={`${erpInputClass} font-mono`}
              />
            </label>
            </div>
        </AccessibleModal>
      )}

      {holdModal && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setHoldModal(null)}>
                取消
              </Button>
              <Button onClick={() => void submitHoldRelease()}>确认放行</Button>
          </>}
          title={`待检品复检放行 · ${holdModal.sku_code}`}
          subtitle={`当前仓库待检冻结数：${holdModal.inspection_hold} 件`}
          onClose={() => setHoldModal(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="font-medium text-emerald-700">复检转良品可售</span>
                <input
                  type="number"
                  min="0"
                  value={holdForm.to_sellable_qty}
                  onChange={(e) => setHoldForm({ ...holdForm, to_sellable_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-rose-700">复检转次品隔离</span>
                <input
                  type="number"
                  min="0"
                  value={holdForm.to_damaged_qty}
                  onChange={(e) => setHoldForm({ ...holdForm, to_damaged_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">幂等键 request_key *</span>
              <input
                value={holdForm.request_key}
                onChange={(e) => setHoldForm({ ...holdForm, request_key: e.target.value })}
                className={`${erpInputClass} font-mono`}
              />
            </label>
            </div>
        </AccessibleModal>
      )}

      {poReceiveModal && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setPoReceiveModal(null)}>
                取消
              </Button>
              <Button onClick={() => void submitPoReceive()}>确认收货入库</Button>
          </>}
          title={`采购到货质检入库 · ${poReceiveModal.po_no}`}
          onClose={() => setPoReceiveModal(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">采购明细行</span>
              <select
                value={poRecForm.po_item_id}
                onChange={(e) => setPoRecForm({ ...poRecForm, po_item_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {poReceiveModal.items.map((i: any) => (
                  <option key={i.po_item_id} value={i.po_item_id}>
                    {i.sku_code}（待收 {i.remaining_qty} 件）
                  </option>
                ))}
              </select>
            </label>
            <div className="grid grid-cols-3 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-emerald-700">良品数</span>
                <input
                  type="number"
                  min="0"
                  value={poRecForm.passed_qty}
                  onChange={(e) => setPoRecForm({ ...poRecForm, passed_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-rose-700">次品数</span>
                <input
                  type="number"
                  min="0"
                  value={poRecForm.damaged_qty}
                  onChange={(e) => setPoRecForm({ ...poRecForm, damaged_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-amber-700">待检数</span>
                <input
                  type="number"
                  min="0"
                  value={poRecForm.hold_qty}
                  onChange={(e) => setPoRecForm({ ...poRecForm, hold_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">幂等键 request_key *</span>
              <input
                value={poRecForm.request_key}
                onChange={(e) => setPoRecForm({ ...poRecForm, request_key: e.target.value })}
                className={`${erpInputClass} font-mono`}
              />
            </label>
            </div>
        </AccessibleModal>
      )}

      {countWarehouse !== null && canStock && (
        <AccessibleModal title="新建独立盘点快照" onClose={()=>{if(!creatingCount)setCountWarehouse(null)}}
          footer={<><Button variant="outline" disabled={creatingCount} onClick={()=>setCountWarehouse(null)}>取消</Button>
            <Button disabled={!countWarehouse || creatingCount} onClick={()=>void handleCreateStocktake()}>生成盘点快照</Button></>}>
          <label className="mt-4"><span>盘点仓库</span>
            <select className={erpSelectClass} value={countWarehouse} disabled={creatingCount}
              onChange={e=>setCountWarehouse(e.target.value)}>
              <option value="">请选择仓库</option>
              {warehouses.map(w=><option key={w.id} value={w.id}>{w.code} · {w.name}</option>)}
            </select>
          </label>
          <p className="d-note mt-4">按建单瞬间的库存生成独立快照。请逐行核对同一时点的实盘数量，审批过账后才会调整库存。盘点期间仍可查看库存流水和出入库单据。</p>
          {countError && <p role="alert">{countError}</p>}
        </AccessibleModal>
      )}
      {scanOpen && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setScanOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void submitScanOutbound()}>确认扫码出库</Button>
          </>} title="PDA 扫码快捷出库" onClose={() => setScanOpen(false)} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">出库仓库</span>
              <select
                value={scanForm.warehouse_id}
                onChange={(e) => setScanForm({ ...scanForm, warehouse_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {warehouses.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.code} · {w.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">商品 SKU</span>
              <select
                value={scanForm.sku_id}
                onChange={(e) => setScanForm({ ...scanForm, sku_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {balanceSkus.map((b) => (
                  <option key={b.sku_id} value={b.sku_id}>
                    {b.sku_code} · {b.sku_title}
                  </option>
                ))}
              </select>
            </label>
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">出库数量 *</span>
                <input
                  type="number"
                  min="1"
                  value={scanForm.qty}
                  onChange={(e) => setScanForm({ ...scanForm, qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">request_key *</span>
                <input
                  value={scanForm.request_key}
                  onChange={(e) => setScanForm({ ...scanForm, request_key: e.target.value })}
                  className={`${erpInputClass} font-mono`}
                />
              </label>
            </div>
            </div>
        </AccessibleModal>
      )}

      {newPlanOpen && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => { setPlanError(""); setNewPlanOpen(false); }}>
                取消
              </Button>
              <Button disabled={!planValid || planBusy} onClick={() => void handleCreatePlan()}>保存计划草稿</Button>
          </>} title="新建调拨计划 · 演示" onClose={() => { setPlanError(""); setNewPlanOpen(false); }} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">调拨路线</span>
              <select className={`${erpSelectClass} w-full`} value={routes.indexOf(route)}
                onChange={e=>setPlanForm({...planDraft,...routes[Number(e.target.value)]})}>
                {routes.map((r,i)=><option key={r.label} value={i}>{r.label}</option>)}
              </select>
            </label>
            {!route && <p role="alert">当前账号没有可用调拨路线</p>}
            {planError && <p role="alert" className="text-rose-700">{planError}</p>}
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">调拨 SKU</span>
                <select
                  value={planForm.sku_id}
                  onChange={(e) => setPlanForm({ ...planForm, sku_id: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  {balanceSkus.map((b) => (
                    <option key={b.sku_id} value={b.sku_id}>
                      {b.sku_code}
                    </option>
                  ))}
                </select>
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">计划数量 *</span>
                <input
                  type="number"
                  min="1"
                  value={planForm.planned_qty}
                  onChange={(e) => setPlanForm({ ...planForm, planned_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
            </div>

            <p role="status" className={planShortage > 0 ? "text-amber-800" : "text-slate-600"}>
              源仓可调 {planAvailable} 件{planShortage > 0 ? `，还缺 ${planShortage} 件，可先存草稿，补足后才能锁库。` : "，审批时复核最新库存。"}
            </p>
            <div className="overflow-auto my-3">
              <ResponsiveTable><thead><tr><th>SKU</th><th>源仓可调</th><th>目的仓可用 / 在途</th><th>覆盖</th><th>计划数量</th></tr></thead>
              <tbody>{planRows.map(b=>{
                const from=balances.find(r=>r.sku_id===b.sku_id&&r.warehouse_id===planForm.from_warehouse_id);
                return <tr key={b.id}><td><button className="text-indigo-700 font-semibold" onClick={()=>setPlanForm({...planForm,sku_id:b.sku_id})}>{b.sku_code}</button></td>
                  <td>{from?.available??0}</td><td>{b.available} / {b.inbound}</td><td>{b.cover_days == null ? "—" : `${b.cover_days} 天`}</td>
                  <td>{planForm.sku_id===b.sku_id?planForm.planned_qty:"—"}</td></tr>
              })}</tbody></ResponsiveTable>
            </div>
            <div className="d-note">保存草稿不锁库，实际发运后才计入目的仓在途。</div>
            <div className="d-fields mt-3">
              <label><span>承运商</span><input value={planForm.carrier} onChange={e=>setPlanForm({...planForm,carrier:e.target.value})}/></label>
              <label><span>渠道编码</span><input value={planForm.channel_code} onChange={e=>setPlanForm({...planForm,channel_code:e.target.value})}/></label>
              <label><span>计划到货日</span><input type="date" value={planForm.planned_eta} onChange={e=>setPlanForm({...planForm,planned_eta:e.target.value})}/></label>
            </div>
          </div>
        </AccessibleModal>
      )}

      {receivePlanModal && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setReceivePlanModal(null)}>
                取消
              </Button>
              <Button onClick={() => void handleReceivePlan()}>确认签收上架</Button>
          </>}
          title={`目的仓分批签收 · ${receivePlanModal.plan_no}`}
          onClose={() => setReceivePlanModal(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">本次上架数量 *</span>
              <input
                type="number"
                min="1"
                value={planRecForm.receive_qty}
                onChange={(e) => setPlanRecForm({ ...planRecForm, receive_qty: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">签收幂等键 request_key *</span>
              <input
                value={planRecForm.request_key}
                onChange={(e) => setPlanRecForm({ ...planRecForm, request_key: e.target.value })}
                className={`${erpInputClass} font-mono`}
              />
            </label>
            </div>
        </AccessibleModal>
      )}

      {countingSnap && (
        <AccessibleModal footer={<>
              <Button variant="outline" disabled={savingCount} onClick={() => setCountingSnap(null)}>
                取消
              </Button>
              <Button disabled={!canSaveCount} onClick={() => void handleSubmitCount()}>
                {savingCount ? "保存中…" : filledLines.length < countLines.length ? "暂存实盘结果" : "保存实盘结果"}
              </Button>
          </>}
          title={`录入实盘数量 · ${countingSnap.stocktake_no}`}
          onClose={() => { if (!savingCount) setCountingSnap(null); }}
          maxWidth="max-w-md"
        >
          <p className="mb-3 text-sm text-slate-600" aria-live="polite">
            已填写 {filledLines.length} / {countLines.length} 项。未盘的可留空暂存，实盘为零请填 0。全部录入后才能过账。
          </p>
          {(countError || hasInvalidCount || clearedCount) && <p className="mb-2 text-sm text-rose-700" role="alert">
            {countError || (clearedCount ? "已保存的数量不能清空，请填写实盘数量" : "实盘数量须为非负整数")}
          </p>}
          <div className="space-y-3 text-xs">
            {countingSnap.items.map((i: any) => (
              <label key={i.id} className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 p-2.5">
                <span>
                  <b className="font-mono text-indigo-700">{i.sku_code}</b>（账面 {i.book_on_hand} 件）
                </span>
                <input
                  type="number"
                  min="0"
                  placeholder="未盘"
                  disabled={savingCount}
                  value={countValues[i.sku_id] ?? ""}
                  onChange={(e) => setCountValues({ ...countValues, [i.sku_id]: e.target.value })}
                  className={`${erpInputClass} w-28 text-right tabular-nums`}
                />
              </label>
            ))}
            </div>
        </AccessibleModal>
      )}
    </div>
  );
}
