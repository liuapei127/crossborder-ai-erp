import {ProductThumb} from '@/modules/catalog/ProductThumb';
import { AgentDialog } from "@/components/ai/AgentDialog";
import { DataState, Head } from "@/components/ui/Workspace";
import { useCallback, useEffect, useRef, useState } from "react";
import { OutboundLots, useOutboundLots } from "./OutboundLots";
import { OrderTrends } from "./OrderTrends";
import "./orders.css";
import { inQueue, orderTypes, validOrderPrice, orderLabels, orderStage, orderWeek, queues, reviewLabels, type Order, type Queue } from "./orderQueue";
import {
  CheckCircle2,
  Link2,
  Lock,
  RefreshCw,
  Search,
  ShieldCheck,
  Truck,
  Unlock,
} from "lucide-react";
import {
  apiFetch,
  fmtMoney,
  type DeepLinkTarget,
  type UserProfile,
} from "@/lib/api";
import {
  AccessibleModal,
  Badge,
  Button,
  Card,
  CopyCode,
  CsvExportButton,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { SalesInvestigation } from "./SalesInvestigation";

export function SalesWorkspace({
  userVersion,
  profile,
  deepLink,
}: {
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  const canOps = !profile || profile.role === "admin" || profile.allowed_actions.includes("ops");

  const [orders, setOrders] = useState<Order[]>([]);
  const [stores, setStores] = useState<any[]>([]);
  const [warehouses, setWarehouses] = useState<any[]>([]);

  const [q, setQ] = useState(deepLink?.module === "sales" ? deepLink.refId ?? "" : "");
  const [search, setSearch] = useState(q);
  const [bucket, setBucket] = useState<Queue>("all");
  const [weeklyOnly, setWeeklyOnly] = useState(false);
  const [page, setPage] = useState(1);
  const [expandedId, setExpandedId] = useState("");
  const list = useRef<HTMLDivElement>(null);
  const target = useRef<HTMLTableRowElement>(null);
  const loadId = useRef(0);
  const [loadedKey, setLoadedKey] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState("");
  const [reviewFilter, setReviewFilter] = useState("");
  const [storeFilter, setStoreFilter] = useState(deepLink?.scope?.store_id ?? "");

  const [investigating, setInvestigating] = useState(false);
  const [investigationStore, setInvestigationStore] = useState("");
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [importOpen, setImportOpen] = useState(false);
  const [importForm, setImportForm] = useState({
    store_id: "store-amz-us",
    platform_order_no: "114-8899001-7766554",
    msku: "US-A100-BLK",
    qty: "2",
    unit_price: "29.99",
    order_type: "normal", reason: "",
    paid: true,
  });

  const [pairingOrder, setPairingOrder] = useState<Order | null>(null);
  const [pairForm, setPairForm] = useState({ sku_id: "", create_listing: true });

  const [freezingOrder, setFreezingOrder] = useState<any | null>(null);
  const [freezeReason, setFreezeReason] = useState("买家收件地址不完整，暂停发货待客服核实");

  const [reviewing, setReviewing] = useState<Order | null>(null);
  const [reviewError, setReviewError] = useState("");
  const [reviewBusy, setReviewBusy] = useState(false);
  const [shippingOrder, setShippingOrder] = useState<Order | null>(null);
  const [shipError, setShipError] = useState("");
  const [shipBusy, setShipBusy] = useState(false);
  const [shipForm, setShipForm] = useState({
    order_item_id: "",
    warehouse_id: "wh-fba-us",
    ship_qty: "1",
    carrier: "UPS-Demo",
    request_key: "",
  });

  const lots = useOutboundLots(shippingOrder?.id, shipForm.order_item_id, shipForm.warehouse_id,
    Number(shipForm.ship_qty), userVersion);
  useEffect(()=>{setShippingOrder(null)},[userVersion]);

  const qs = new URLSearchParams({ limit: "100" });
  if (search) qs.set("q", search);
  if (statusFilter) qs.set("status", statusFilter);
  if (reviewFilter) qs.set("review_status", reviewFilter);
  if (storeFilter) qs.set("store_id", storeFilter);
  const query = qs.toString();
  const loadOrders = useCallback(async () => {
    const id = ++loadId.current;
    setLoading(true);
    setLoadError(null);
    try {
      const [oRes, stRes, whRes] = await Promise.all([
        apiFetch<{ items: Order[] }>(`/api/sales-ads/orders?${query}`),
        apiFetch<{ items: any[] }>("/api/catalog/stores").catch(() => ({ items: [] })),
        apiFetch<{ items: any[] }>("/api/inventory/warehouses").catch(() => ({ items: [] })),
      ]);
      if (loadId.current !== id) return;
      setOrders(oRes.items || []);
      setStores(stRes.items || []);
      setWarehouses(whRes.items || []);
      setLoadedKey(query);
    } catch (e) {
      if (loadId.current === id) setLoadError(e instanceof Error ? e.message : String(e));
    } finally {
      if (loadId.current === id) setLoading(false);
    }
  }, [query]);

  useEffect(() => {
    void loadOrders();
    return () => { loadId.current++; };
  }, [userVersion, loadOrders]);

  function chooseQueue(key: Queue, week = false) {
    setBucket(key);
    setWeeklyOnly(week);
    setPage(1);
    setExpandedId("");
  }

  function clearFilters() {
    setQ("");
    setSearch("");
    setStatusFilter("");
    setReviewFilter("");
    setStoreFilter("");
    chooseQueue("all");
  }

  const [cancelTarget, setCancelTarget] = useState<Order | null>(null);
  const [cancelReason, setCancelReason] = useState("");
  const [cancelError, setCancelError] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [cancelKey, setCancelKey] = useState("");

  async function requestCancellation() {
    if (!cancelTarget || cancelling || !cancelReason.trim()) return;
    setCancelling(true);
    setCancelError("");
    try {
      const result = await apiFetch<{ refund_no: string }>("/api/finance-rma/refunds", {
        method: "POST", body: JSON.stringify({
          refund_type: "cancel_refund", order_id: cancelTarget.id, amount: cancelTarget.total_amount,
          currency: cancelTarget.currency, reason: cancelReason.trim(), request_key: cancelKey,
        }),
      });
      setCancelTarget(null);
      setNotice(`取消退款单 ${result.refund_no} 已送审，订单已暂停发货`);
      await loadOrders();
    } catch (e) {
      setCancelError(e instanceof Error ? e.message : String(e));
    } finally { setCancelling(false); }
  }

  const freeOrder = importForm.order_type !== "normal";
  const priceOK = validOrderPrice(importForm.order_type, importForm.unit_price, importForm.reason);
  const canImport = priceOK && importForm.platform_order_no.trim() && importForm.msku.trim()
    && /^\d+$/.test(importForm.qty) && Number(importForm.qty) > 0 && Number(importForm.qty) <= 2147483647;

  async function handleImport() {
    if (!canImport) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/sales-ads/orders/import", {
        method: "POST",
        body: JSON.stringify({
          store_id: importForm.store_id,
          platform_order_no: importForm.platform_order_no.trim(),
          msku: importForm.msku.trim(),
          qty: Number(importForm.qty),
          unit_price: Number(importForm.unit_price),
          paid: freeOrder || importForm.paid,
          order_type: importForm.order_type, reason: importForm.reason.trim(),
        }),
      });
      setImportOpen(false);
      setNotice(
        res.duplicate_skipped
          ? `幂等去重命中：平台单号 ${importForm.platform_order_no} 已存在，直接返回原单 ${res.order.order_no}`
          : `已导入订单 ${res.order.order_no}（状态：${res.order.status}）`,
      );
      await loadOrders();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handlePairMsku() {
    if (!pairingOrder?.pairing_skus?.some(s => s.id === pairForm.sku_id)) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/sales-ads/orders/${pairingOrder.id}/pair-msku`, {
        method: "POST",
        body: JSON.stringify({
          sku_id: pairForm.sku_id,
          create_listing: pairForm.create_listing,
        }),
      });
      setPairingOrder(null);
      setNotice(`订单 ${res.order.order_no} 已完成内部 SKU 配对，状态更新为 ${res.order.status}`);
      await loadOrders();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function quickAction(orderId: string, action: "review" | "unfreeze" | "mark-paid" | "cancel") {
    setErr(null);
    setNotice(null);
    if (action === "review") {
      setReviewBusy(true);
      setReviewError("");
    }
    try {
      const res = await apiFetch<any>(`/api/sales-ads/orders/${orderId}/${action}`, { method: "POST" });
      const labels = {
        review: "已审核通过",
        unfreeze: res.order.review_status === "pending_verify"
          ? "已解除冻结，仍需核实订单后才能发货"
          : "已解除冻结",
        "mark-paid": "已登记买家付款",
        cancel: "已取消未付款订单",
      };
      setNotice(`${res.order.order_no} ${labels[action]}`);
      if (action === "review") setReviewing(null);
      await loadOrders();
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      if (action === "review") setReviewError(message);
      else setErr(message);
    } finally {
      setReviewBusy(false);
    }
  }

  async function handleFreeze() {
    if (!freezingOrder) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/sales-ads/orders/${freezingOrder.id}/freeze`, {
        method: "POST",
        body: JSON.stringify({ reason: freezeReason }),
      });
      setFreezingOrder(null);
      setNotice(`已冻结订单 ${res.order.order_no}（冻结期间严禁发货出库）`);
      await loadOrders();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleShip() {
    if (!shippingOrder || shipBusy || !lots.valid) return;
    const current = orders.find(o => o.id === shippingOrder.id);
    if (!canOps || !current || !inQueue(current, "dispatch")) {
      setShipError("订单尚未审核通过或状态已变更，请返回列表重新核实。");
      return;
    }
    const item = current.items.find(i => i.id === shipForm.order_item_id);
    const qty = Number(shipForm.ship_qty);
    if (!item || !Number.isInteger(qty) || qty < 1 || qty > item.remaining_qty || !shipForm.warehouse_id) {
      setShipError("请选择可用仓库，并填写不超过待发数量的正整数。");
      return;
    }
    if (!shipForm.carrier.trim()) {
      setShipError("请填写承运商，重试时须与原运单一致。");
      return;
    }
    setShipBusy(true);
    setShipError("");
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/sales-ads/orders/${shippingOrder.id}/ship`, {
        method: "POST",
        body: JSON.stringify({
          ...lots.payload,
          order_item_id: shipForm.order_item_id,
          warehouse_id: shipForm.warehouse_id,
          ship_qty: Number(shipForm.ship_qty),
          carrier: shipForm.carrier.trim(),
          request_key: shipForm.request_key.trim(),
        }),
      });
      setNotice(
        res.idempotent_replay
          ? `该批次已发货，未重复扣减库存。原运单 ${res.shipment_no}`
          : `发货成功！运单 ${res.shipment_no} · 库存流水 ${res.inventory_txn_no} · 剩余可用库存 ${res.remaining_available} 件` +
              (res.batch_allocations?.length ? ` · 已登记 ${res.batch_allocations.length} 个采购批次` : " · 无批号库存") +
              (lots.payload.batch_allocations.some(p=>p.resale_qty) ? " · 已核销退回良品序列号" : ""),
      );
      setShippingOrder(null);
      await loadOrders();
    } catch (e) {
      setShipError(e instanceof Error ? e.message : String(e));
    } finally {
      setShipBusy(false);
    }
  }


  const [site, setSite] = useState("USD");
  const currencies = [...new Set(orders.map(o => o.currency))].sort().reverse();
  const currency = currencies.includes(site) ? site : currencies[0] || site;
  const week = orderWeek(orders, currency);
  const scope = weeklyOnly ? week.rows : orders;
  const filteredOrders = scope.filter(o => inQueue(o, bucket));
  const pageSize = 20;
  const pageCount = Math.max(1, Math.ceil(filteredOrders.length / pageSize));
  const currentPage = Math.min(page, pageCount);
  const start = (currentPage - 1) * pageSize;
  const rows = filteredOrders.slice(start, start + pageSize);
  const filtersActive = Boolean(search || storeFilter || statusFilter || reviewFilter || weeklyOnly || bucket !== "all");
  const changing = loadedKey !== query;
  useEffect(() => {
    list.current?.scrollTo({ top: 0, left: 0 });
    if (!changing && search && deepLink?.refId === search) {
      target.current?.scrollIntoView({ block: "center", inline: "nearest" });
    }
  }, [currentPage, bucket, weeklyOnly, changing, search, deepLink]);

  if (!loadedKey) return <DataState title="销售中心" loading={loading} error={loadError} retry={loadOrders}/>;

  function showWeek(key: Queue) {
    chooseQueue(key, true);
    requestAnimationFrame(() => list.current?.scrollIntoView({ block: "start" }));
  }

  function beginImport(manual:boolean){
    setImportForm(f=>({...f,store_id:stores.find(s=>s.currency===currency)?.id||stores[0]?.id||f.store_id,
      order_type:"normal",reason:"",unit_price:"29.99",paid:true,platform_order_no:manual?"":"114-8899001-7766554"}));
    setImportOpen(true);
  }
  return (
    <div className="v214 sales">
      <Head title="销售中心" sub="订单列表 · 授权店铺 · 最多显示最近 100 单" info={<>
        <p>同一店铺内按平台单号避免重复导入。无法识别的 MSKU 需先配对商品。</p>
        <p>待核实的订单需先审核，冻结的订单需先处理异常。已付款或部分发货且已审核的订单进入待发货队列。</p>
        <p>趋势按检索结果中所选币种的最新下单日往前统计 7 天。有效订单含待发货、已发货和已妥投。</p>
        <p>每次检索最多返回 100 单。导出包含当前筛选结果的所有分页。</p>
      </>}>
        {loading && <span role="status">正在更新订单…</span>}
        <button className="bi-ai" aria-expanded={investigating} onClick={()=>{setInvestigationStore(storeFilter); setInvestigating(true);}}>✦ 销售异常诊断</button>
        {canOps && <><button onClick={()=>beginImport(true)}>手工建单</button>
          <button className="bi-primary" onClick={()=>beginImport(false)}>模拟同步平台订单</button></>}
      </Head>
      {investigating && <AgentDialog title="Agent 04 · 销售异常诊断" scenario="sales_anomaly" onClose={()=>setInvestigating(false)}>
        <div className="v214 sales"><SalesInvestigation key={`${userVersion}:${investigationStore}`} store={investigationStore}
        canReadCatalog={profile?.allowed_modules.includes("catalog") ?? false}
        stores={stores} onStoreChange={setInvestigationStore}
        skuCodes={changing ? [] : [...new Set(orders
          .filter(o => !investigationStore || o.store_code === stores.find(s => s.id === investigationStore)?.store_code)
          .flatMap(o => o.items.map(item => item.sku_code)).filter(Boolean))]}
        onOrder={(value, store)=>{
          clearFilters(); setStoreFilter(store); setQ(value); setSearch(value); setInvestigating(false);
        }}/></div></AgentDialog>}
      {err && <div className="data-error" role="alert">{err}</div>}
      {notice && <div className="flex items-center gap-2 rounded-lg bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800" role="status">
        <CheckCircle2 className="h-4 w-4 shrink-0"/>{notice}
      </div>}
      <Card className="order-list">
        <form className="order-filters" onSubmit={e => {
          e.preventDefault();
          chooseQueue("all");
          if (search === q.trim()) void loadOrders();
          else setSearch(q.trim());
        }}>
          <div className="order-query">
            <input value={q} onChange={e=>setQ(e.target.value)} aria-label="搜索订单号、平台单号或 SKU"
              placeholder="订单号、平台单号或 SKU" className={erpInputClass}/>
            <Button size="sm" type="submit" variant="outline" disabled={loading}>
              <Search size={15} aria-hidden/>检索
            </Button>
            <Button size="sm" type="button" variant="ghost" onClick={loadOrders} disabled={loading}
              aria-label="刷新订单" title="刷新订单">
              <RefreshCw size={16} aria-hidden className={loading ? "animate-spin" : ""}/>
            </Button>
          </div>
          <select aria-label="店铺筛选" value={storeFilter} className={erpSelectClass}
            onChange={e => { setStoreFilter(e.target.value); chooseQueue("all"); }}>
            <option value="">全部授权店铺</option>
            {stores.map(s => <option key={s.id} value={s.id}>{s.store_code} ({s.currency})</option>)}
          </select>
          <select aria-label="订单状态筛选" value={statusFilter} className={erpSelectClass}
            onChange={e => { setStatusFilter(e.target.value); chooseQueue("all"); }}>
            <option value="">全部履约状态</option>
            {Object.entries(orderLabels).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
          <select aria-label="审核状态筛选" value={reviewFilter} className={erpSelectClass}
            onChange={e => { setReviewFilter(e.target.value); chooseQueue("all"); }}>
            <option value="">全部审核状态</option>
            {Object.entries(reviewLabels).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
          {!changing && <CsvExportButton filename="sales_orders.csv"
            headers={["内部单号", "平台单号", "店铺", "日期", "币种", "总金额", "订单状态", "审核状态"]}
            rows={filteredOrders.map(o => [
              o.order_no, o.platform_order_no, o.store_code, o.order_date, o.currency, o.total_amount,
              o.status, o.review_status,
            ])}/>}
        </form>
        {loadError && <div className="data-error" role="alert">
          <span>{changing ? "查询失败" : "更新失败，保留上次结果"}。{loadError}</span>
          <button type="button" onClick={loadOrders}>重新加载</button>
        </div>}
        {!changing && <OrderTrends week={week} currencies={currencies} currency={currency}
          onCurrency={value => { setSite(value); chooseQueue("all"); }} onFilter={showWeek}/>}
        {filtersActive && <div className="order-scope">
          {search && <strong>搜索 · {search}</strong>}
          {weeklyOnly && <span>{currency} · {week.range}</span>}
          {bucket !== "all" && <span>{bucket === "valid" ? "有效订单" : queues.find(item=>item.key===bucket)?.label}</span>}
          <button type="button" className="v-link" onClick={clearFilters}>清除筛选</button>
        </div>}
        {!changing && <>
          <div className="order-queues" role="group" aria-label="按当前范围筛选订单">
            {queues.map(({ key, label }) =>
              <button key={key} type="button" aria-pressed={bucket === key} onClick={()=>chooseQueue(key, weeklyOnly)}>
                {label}<b>{scope.filter(o => inQueue(o, key)).length}</b>
              </button>)}
          </div>
          {filteredOrders.length === 0 && <div className="list-empty" role="status">
            {filtersActive ? <>当前筛选条件下没有符合的订单<button onClick={clearFilters}>查看全部订单</button></> : "当前授权店铺暂无订单"}
          </div>}
          {rows.length > 0 && <div ref={list} className="orders-scroll" tabIndex={0} role="region" aria-label="销售订单明细">
          <table className="order-table">
            <thead>
              <tr>
                <th scope="col">订单号 / 平台单号</th>
                <th scope="col">店铺 / 日期</th>
                <th scope="col">商品明细</th>
                <th scope="col" className="text-right">订单总额</th>
                <th scope="col">履约</th>
                <th scope="col">审核与风险</th>
                {canOps && <th scope="col" className="text-right">操作</th>}
              </tr>
            </thead>
            <tbody>
              {rows.map(o => {
                const stage = orderStage(o);
                const isFrozen = stage === "frozen";
                const pending = stage === "verify";
                const canShip = canOps && stage === "dispatch" && o.items.some(item => item.remaining_qty > 0);
                const canFreeze = !isFrozen && ["mapping_exception", "unpaid", "paid", "partially_shipped"].includes(o.status);
                const match = Boolean(search) && [o.order_no, o.platform_order_no].includes(search);
                const expanded = expandedId === o.id;
                return (
                  <tr key={o.id} ref={match ? target : undefined} data-hit={match || undefined} data-expanded={expanded}>
                    <td className="order-id">
                      <CopyCode text={o.order_no} />
                      {o.order_type && o.order_type !== "normal" && <div className="break-words text-xs text-indigo-700">{orderTypes[o.order_type]} · {o.reason}</div>}
                      <div className="order-platform">{o.platform_order_no}</div>
                      <button className="order-details v-link" type="button" aria-expanded={expanded}
                        onClick={() => setExpandedId(expanded ? "" : o.id)}>{expanded ? "收起明细" : "金额与明细"}</button>
                    </td>
                    <td className="order-shop">
                      <div>{o.store_code}</div><div className="text-xs text-slate-500">{o.order_date}</div>
                    </td>
                    <td className="order-lines">
                      {o.items.length ? o.items.map(i => <div key={i.id} style={{display:'flow-root'}}>
                        <span style={{float:'left'}}><ProductThumb code={i.sku_code} size={36}/></span>
                        <strong>{i.sku_code}</strong> × {i.ordered_qty} 件
                        <div className="text-xs text-slate-500">已发 {i.shipped_qty} · 待发 {i.remaining_qty}</div>
                      </div>) : <span className="text-rose-700">待配对 MSKU · {o.msku_raw}</span>}
                    </td>
                    <td className="order-money text-right">{fmtMoney(o.total_amount, o.currency)}</td>
                    <td className="order-status">
                      <Badge tone={isFrozen || stage === "mapping" ? "rose" : canShip ? "indigo" : o.status === "shipped" ? "emerald" : "slate"}>
                        {o.status === "paid" && o.order_type && o.order_type !== "normal" ? "无需收款" : orderLabels[o.status] || "待确认"}
                      </Badge>
                    </td>
                    <td className="order-risk">
                      <Badge tone={isFrozen ? "rose" : pending ? "amber" : "emerald"}>
                        {isFrozen ? "已冻结" : reviewLabels[o.review_status] || "待确认"}
                      </Badge>
                      {o.frozen_reason && <div className="mt-1 text-xs text-rose-700">{o.frozen_reason}</div>}
                    </td>
                    {canOps && <td className="order-tools text-right">
                      <div className="order-actions">
                        {pending && <Button size="sm" onClick={() => { setReviewing(o); setReviewError(""); }}>
                          <ShieldCheck size={15}/>核实订单
                        </Button>}
                        {stage === "mapping" && <Button size="sm" onClick={() => {
                          setPairingOrder(o);
                          setPairForm({ sku_id: o.pairing_skus?.[0]?.id || "", create_listing: true });
                        }}><Link2 size={15}/>配对 SKU</Button>}
                        {stage === "unpaid" && o.items.length > 0 &&
                          <Button size="sm" variant="outline" onClick={() => void quickAction(o.id, "mark-paid")}>确认收款</Button>}
                        {isFrozen && <Button size="sm" onClick={() => void quickAction(o.id, "unfreeze")}>
                          <Unlock size={14}/>解冻
                        </Button>}
                        {canShip && <Button size="sm" onClick={() => {
                          const item = o.items.find(i => i.remaining_qty > 0)!;
                          const preferred = o.currency === "GBP" ? "wh-fba-uk" : "wh-fba-us";
                          setShipError("");
                          setShippingOrder(o);
                          setShipForm({
                            order_item_id: item.id, warehouse_id: warehouses.find(w => w.id === preferred)?.id || "",
                            ship_qty: "1", carrier: "UPS-Demo", request_key: `ship-${o.order_no}-${Date.now()}`,
                          });
                        }}><Truck size={15}/>发货</Button>}
                        {canFreeze && <details className="order-more" onKeyDown={e=>{
                          if (e.key === "Escape") { e.currentTarget.open = false; e.currentTarget.querySelector("summary")?.focus(); }
                        }}>
                          <summary aria-label={o.order_no+" 更多操作"}>更多</summary>
                          <div onClick={e=>{ if ((e.target as Element).closest("button")) e.currentTarget.closest("details")?.removeAttribute("open"); }}>
                            <Button size="sm" variant="outline" onClick={() => {
                              setFreezingOrder(o);
                              setFreezeReason(o.frozen_reason || "地址或金额异常，暂停履约待客服核实");
                            }}><Lock size={14}/>冻结订单</Button>
                            {o.status === "paid" && o.total_amount > 0 && o.items.every(i => !i.shipped_qty) &&
                              <Button size="sm" variant="ghost" onClick={() => {
                                setCancelTarget(o); setCancelReason(""); setCancelError("");
                                setCancelKey("cancel-" + crypto.randomUUID());
                              }}>取消并退款</Button>}
                            {["unpaid", "mapping_exception"].includes(o.status) &&
                              <Button size="sm" variant="ghost" onClick={() => void quickAction(o.id, "cancel")}>取消订单</Button>}
                          </div>
                        </details>}
                      </div>
                    </td>}
                  </tr>
                );
              })}
            </tbody>
          </table>
          </div>}
          {filteredOrders.length > 0 && <div className="order-pages" role="group" aria-label="订单分页">
            <span aria-live="polite">第 {start + 1}–{start + rows.length} 条，共 {filteredOrders.length} 条</span>
            {pageCount > 1 && <div>
              <Button size="sm" variant="outline" disabled={currentPage <= 1} onClick={()=>setPage(currentPage - 1)}>上一页</Button>
              <select aria-label="跳至订单页" value={currentPage} onChange={e=>setPage(Number(e.target.value))}>
                {Array.from({length:pageCount}, (_, i)=><option key={i+1} value={i+1}>{i+1} / {pageCount}</option>)}
              </select>
              <Button size="sm" variant="outline" disabled={currentPage >= pageCount} onClick={()=>setPage(currentPage + 1)}>下一页</Button>
            </div>}
          </div>}
        </>}
      </Card>

      {reviewing && <AccessibleModal title={`核实订单 · ${reviewing.order_no}`}
        subtitle="请先与客户核对异常信息，审核通过后才能发货。" maxWidth="max-w-lg"
        onClose={()=>{ if (!reviewBusy) setReviewing(null); }}
        footer={<>
          <Button variant="outline" disabled={reviewBusy} onClick={()=>setReviewing(null)}>暂不通过</Button>
          <Button disabled={reviewBusy} onClick={()=>void quickAction(reviewing.id, "review")}>
            {reviewBusy ? "审核中…" : "确认核实并通过"}
          </Button>
        </>}>
        <div className="space-y-3 text-sm">
          <p role="alert" className="rounded-lg bg-amber-50 p-3 text-amber-900">
            {reviewing.frozen_reason || "订单需要人工核实，请确认付款和收货信息。"}
          </p>
          <p>{reviewing.store_code} · {reviewing.order_date} · {orderLabels[reviewing.status]} · {fmtMoney(reviewing.total_amount, reviewing.currency)}</p>
          <p>{reviewing.items.map(item => item.sku_code + " × " + item.ordered_qty + " 件").join("、")}</p>
          {reviewError && <p role="alert" className="text-rose-700">{reviewError}</p>}
        </div>
      </AccessibleModal>}

      {cancelTarget && <AccessibleModal title="取消未发货订单并全额退款" maxWidth="max-w-md"
        onClose={() => { if (!cancelling) setCancelTarget(null); }}
        footer={<><Button variant="outline" disabled={cancelling} onClick={() => setCancelTarget(null)}>返回</Button>
          <Button disabled={cancelling || !cancelReason.trim()} onClick={() => void requestCancellation()}>
            {cancelling ? "提交中…" : "申请取消退款"}</Button></>}>
        <div className="space-y-3 text-sm">
          <p>{cancelTarget.order_no} · <strong>{fmtMoney(cancelTarget.total_amount, cancelTarget.currency)}</strong></p>
          <p className="d-note">申请后暂停发货。财务确认退款后订单取消，驳回后恢复原状态。</p>
          <label className="block">取消原因（必填）
            <textarea className="mt-1 w-full rounded-lg border p-2" rows={3} maxLength={255}
              value={cancelReason} onChange={e => setCancelReason(e.target.value)}/>
          </label>
          {cancelError && <p role="alert" className="text-rose-700">{cancelError}</p>}
        </div>
      </AccessibleModal>}

      {/* Import Order Modal */}
      {importOpen && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setImportOpen(false)}>
                取消
              </Button>
              <Button disabled={!canImport} onClick={() => void handleImport()}>确认导入</Button>
          </>}
          title="手工录入 / 模拟同步平台订单"
          subtitle="同一店铺导入相同平台订单号将触发幂等去重；输入未映射 MSKU 将进入 mapping_exception 待人工配对"
          onClose={() => setImportOpen(false)}
        >
          <div className="grid gap-3 text-xs sm:grid-cols-2">
            <div className="sm:col-span-2 d-note">店铺 + 平台单号唯一。重复同步不会重复建单。未映射的 MSKU 在订单审核时人工配对。</div>
            <label className="space-y-1"><span>订单类型</span>
              <select value={importForm.order_type} className={erpSelectClass} onChange={e => setImportForm({
                ...importForm, order_type: e.target.value, unit_price: e.target.value === "normal" ? "" : "0", reason: "",
              })}>{Object.entries(orderTypes).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select>
            </label>
            {freeOrder && <label className="space-y-1"><span>赠品或补发原因 *</span>
              <input value={importForm.reason} maxLength={255} className={erpInputClass}
                onChange={e => setImportForm({...importForm, reason:e.target.value})}/></label>}
            <label className="space-y-1">
              <span className="font-medium text-slate-700">目标店铺</span>
              <select
                value={importForm.store_id}
                onChange={(e) => setImportForm({ ...importForm, store_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {stores.map((st) => (
                  <option key={st.id} value={st.id}>
                    {st.store_code} ({st.currency})
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">平台订单号 *</span>
              <input
                value={importForm.platform_order_no}
                onChange={(e) => setImportForm({ ...importForm, platform_order_no: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">平台 MSKU *</span>
              <input
                value={importForm.msku}
                onChange={(e) => setImportForm({ ...importForm, msku: e.target.value })}
                placeholder="如 US-A100-BLK 或输入新码测试异常"
                className={erpInputClass}
              />
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">购买数量 *</span>
              <input
                type="number"
                min="1"
                value={importForm.qty}
                onChange={(e) => setImportForm({ ...importForm, qty: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">成交单价 *</span>
              <input
                type="number"
                step="0.01"
                min={freeOrder ? 0 : 0.01} disabled={freeOrder}
                value={importForm.unit_price}
                onChange={(e) => setImportForm({ ...importForm, unit_price: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <label className="flex items-center gap-2 pt-5">
              <input
                type="checkbox"
                disabled={freeOrder} checked={!freeOrder && importForm.paid}
                onChange={(e) => setImportForm({ ...importForm, paid: e.target.checked })}
              />
              <span>{freeOrder ? "零价发货，无需收款" : "买家已完成支付 (paid)"}</span>
            </label>
            {!priceOK && <p className="sm:col-span-2 text-rose-700" role="alert">
              {freeOrder ? "请填写赠品或补发原因" : "普通订单单价最低 0.01，最多两位小数"}
            </p>}

            <div className="sm:col-span-2 d-note"><b>平台行 1 · 导入预检</b><div className="d-stats">
              <div>平台 MSKU<strong>{importForm.msku||"—"}</strong></div>
              <div>订购数量<strong>{importForm.qty}</strong></div>
              <div>原币合计<strong>{fmtMoney(Number(importForm.qty)*Number(importForm.unit_price),stores.find(x=>x.id===importForm.store_id)?.currency||currency)}</strong></div></div>
              当前接口每笔订单接收一条明细。多笔订单可通过 AI 工作台的批量导入处理。</div>
          </div>
        </AccessibleModal>
      )}

      {/* Pair MSKU Modal */}
      {pairingOrder && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setPairingOrder(null)}>
                取消
              </Button>
              <Button disabled={!pairForm.sku_id} onClick={() => void handlePairMsku()}>确认配对</Button>
          </>}
          title={`配对未知 MSKU · ${pairingOrder.order_no}`}
          subtitle={`原始平台 MSKU：${pairingOrder.msku_raw}`}
          onClose={() => setPairingOrder(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">绑定至本店已上架的 SKU</span>
              <select
                value={pairForm.sku_id}
                onChange={(e) => setPairForm({ ...pairForm, sku_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {!pairingOrder.pairing_skus?.length && <option value="">请先到商品中心为该店铺上架商品</option>}
                {pairingOrder.pairing_skus?.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.sku_code} · {s.title}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={pairForm.create_listing}
                onChange={(e) => setPairForm({ ...pairForm, create_listing: e.target.checked })}
              />
              <span>同时写入店铺 Listing 映射表，后续同 MSKU 自动识别</span>
            </label>
            </div>
        </AccessibleModal>
      )}

      {/* Freeze Modal */}
      {freezingOrder && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setFreezingOrder(null)}>
                取消
              </Button>
              <Button variant="danger" onClick={() => void handleFreeze()}>
                确认冻结
              </Button>
          </>}
          title={`冻结异常订单 · ${freezingOrder.order_no}`}
          subtitle="冻结后将拦截一切出库发货请求，并保留原状态供核实后恢复"
          onClose={() => setFreezingOrder(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">冻结原因 *</span>
              <textarea
                rows={3}
                value={freezeReason}
                onChange={(e) => setFreezeReason(e.target.value)}
                className="w-full rounded-lg border border-slate-300 p-2.5 text-xs outline-none focus:border-indigo-500"
              />
            </label>
            </div>
        </AccessibleModal>
      )}

      {/* Ship Modal */}
      {shippingOrder && (
        <AccessibleModal footer={<>
<Button variant="outline" disabled={shipBusy} onClick={() => setShippingOrder(null)}>
                取消
              </Button>
              <Button disabled={shipBusy || !lots.valid} onClick={() => void handleShip()}>{shipBusy ? "提交中…" : "确认出库并生成运单"}</Button>
          </>}
          title={`销售订单分批发货出库 · ${shippingOrder.order_no}`}
          subtitle="已审核通过。请核对仓库及本次发货数量，重试同一批次不会重复扣减库存。"
          onClose={() => { if (!shipBusy) setShippingOrder(null); }}
          maxWidth="max-w-lg"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">发货明细行</span>
              <select
                value={shipForm.order_item_id}
                onChange={(e) => setShipForm({ ...shipForm, order_item_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {shippingOrder.items.filter(i => i.remaining_qty > 0).map(i => (
                  <option key={i.id} value={i.id}>
                    {i.sku_code}（待发 {i.remaining_qty} / 共 {i.ordered_qty} 件）
                  </option>
                ))}
              </select>
            </label>
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">发货仓库</span>
                <select
                  value={shipForm.warehouse_id}
                  onChange={(e) => setShipForm({ ...shipForm, warehouse_id: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  <option value="">请选择发货仓库</option>
                  {warehouses.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.code} · {w.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">本次发货数量 *</span>
                <input
                  type="number"
                  min="1"
                  value={shipForm.ship_qty}
                  onChange={(e) => setShipForm({ ...shipForm, ship_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">承运商</span>
                <input
                  value={shipForm.carrier}
                  onChange={(e) => setShipForm({ ...shipForm, carrier: e.target.value })}
                  className={erpInputClass}
                />
              </label>
            </div>
            <OutboundLots lots={lots} busy={shipBusy}/>
            <details className="text-slate-500"><summary>防重复提交编号</summary>
              <code>{shipForm.request_key}</code>
            </details>
            {shipError && <p className="text-rose-700" role="alert">{shipError}</p>}
          </div>
        </AccessibleModal>
      )}
    </div>
  );
}
