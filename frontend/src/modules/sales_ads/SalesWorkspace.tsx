import { ChartCard, Head, Metrics, Plot, Switch } from "@/components/ui/Workspace";
import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  Link2,
  Lock,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Truck,
  Unlock,
} from "lucide-react";
import {
  apiFetch,
  fmtMoney,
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
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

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

  const [orders, setOrders] = useState<any[]>([]);
  const [stores, setStores] = useState<any[]>([]);
  const [skus, setSkus] = useState<any[]>([]);
  const [warehouses, setWarehouses] = useState<any[]>([]);

  const [q, setQ] = useState(deepLink?.module === "sales" ? deepLink.refId ?? "" : "");
  const [bucket,setBucket]=useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [reviewFilter, setReviewFilter] = useState("");
  const [storeFilter, setStoreFilter] = useState("");

  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [importOpen, setImportOpen] = useState(false);
  const [importForm, setImportForm] = useState({
    store_id: "store-amz-us",
    platform_order_no: "114-8899001-7766554",
    msku: "US-A100-BLK",
    qty: "2",
    unit_price: "29.99",
    paid: true,
  });

  const [pairingOrder, setPairingOrder] = useState<any | null>(null);
  const [pairForm, setPairForm] = useState({ sku_id: "", create_listing: true });

  const [freezingOrder, setFreezingOrder] = useState<any | null>(null);
  const [freezeReason, setFreezeReason] = useState("买家收件地址不完整，暂停发货待客服核实");

  const [shippingOrder, setShippingOrder] = useState<any | null>(null);
  const [shipForm, setShipForm] = useState({
    order_item_id: "",
    warehouse_id: "wh-fba-us",
    ship_qty: "1",
    carrier: "UPS-Demo",
    request_key: "",
  });

  const loadOrders = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const qs = new URLSearchParams({ limit: "100" });
      if (q.trim()) qs.set("q", q.trim());
      if (statusFilter) qs.set("status", statusFilter);
      if (reviewFilter) qs.set("review_status", reviewFilter);
      if (storeFilter) qs.set("store_id", storeFilter);

      const [oRes, stRes, skuRes, whRes] = await Promise.all([
        apiFetch<{ items: any[] }>(`/api/sales-ads/orders?${qs.toString()}`),
        apiFetch<{ items: any[] }>("/api/catalog/stores").catch(() => ({ items: [] })),
        apiFetch<{ items: any[] }>("/api/catalog/skus").catch(() => ({ items: [] })),
        apiFetch<{ items: any[] }>("/api/inventory/warehouses").catch(() => ({ items: [] })),
      ]);
      setOrders(oRes.items || []);
      setStores(stRes.items || []);
      setSkus(skuRes.items || []);
      setWarehouses(whRes.items || []);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [q, reviewFilter, statusFilter, storeFilter]);

  useEffect(() => {
    setAiResult(null);
    void loadOrders();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [userVersion, statusFilter, reviewFilter, storeFilter]);

  useEffect(() => {
    if (!deepLink || deepLink.module !== "sales") return;
    if (deepLink.refId) {
      setQ(deepLink.refId);
    }
  }, [deepLink]);

  async function runSalesAgent() {
    setLoadingAi(true);
    setErr(null);
    try {
      setAiResult(await runAIScenario("sales_anomaly"));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  async function handleImport() {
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
          paid: importForm.paid,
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
    if (!pairingOrder) return;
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
    try {
      const res = await apiFetch<any>(`/api/sales-ads/orders/${orderId}/${action}`, { method: "POST" });
      const labels = {
        review: "已审核通过",
        unfreeze: "已解除冻结恢复正常履约",
        "mark-paid": "已登记买家付款",
        cancel: "已取消未付款订单",
      };
      setNotice(`${res.order.order_no} ${labels[action]}`);
      await loadOrders();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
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
    if (!shippingOrder) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/sales-ads/orders/${shippingOrder.id}/ship`, {
        method: "POST",
        body: JSON.stringify({
          order_item_id: shipForm.order_item_id,
          warehouse_id: shipForm.warehouse_id,
          ship_qty: Number(shipForm.ship_qty),
          carrier: shipForm.carrier,
          request_key: shipForm.request_key.trim(),
        }),
      });
      setNotice(
        res.idempotent_replay
          ? `发货幂等重放命中：未重复扣减库存，返回原运单 ${res.shipment_no}`
          : `发货成功！运单 ${res.shipment_no} · 库存流水 ${res.inventory_txn_no} · 剩余可用库存 ${res.remaining_available} 件`,
      );
      setShippingOrder(null);
      await loadOrders();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }


  const [site,setSite]=useState("USD");
  const currencies=Array.from(new Set(orders.map(o=>o.currency))).sort().reverse();
  const currency=currencies.includes(site)?site:currencies[0]||site;
  const sample=orders.filter(o=>o.currency===currency);
  const end=Date.parse(sample[0]?.order_date||"2026-12-11");
  const status=(o:any)=>o.review_status==="frozen"||o.review_status==="pending_verify"||["frozen","mapping_exception","cancelled"].includes(o.status)?3:
    o.status==="shipped"?1:o.status==="delivered"?0:["paid","partially_shipped"].includes(o.status)?2:-1;
  // Quick filters refine the authorized order list and CSV together.
  const buckets = [
    {key:"",label:"授权订单",match:()=>true},
    {key:"dispatch",label:"待完成发货",match:(o:any)=>status(o)===2},
    {key:"verify",label:"待核收款",match:(o:any)=>o.status==="unpaid"||o.review_status==="pending_verify"},
    {key:"exception",label:"异常与冻结",match:(o:any)=>o.review_status==="frozen"||["mapping_exception","frozen","cancelled"].includes(o.status)},
  ];
  const filteredOrders=orders.filter((buckets.find(b=>b.key===bucket)??buckets[0]).match);
  const days=Array.from({length:7},(_,i)=>{
    const name=new Date(end-(6-i)*86400000).toISOString().slice(0,10);
    const all=sample.filter(o=>o.order_date===name);
    const paid=all.filter(o=>status(o)>=0&&status(o)<3);
    const sales=paid.reduce((sum,o)=>sum+o.total_amount,0);
    const v=[0,1,2,3].map(k=>all.filter(o=>status(o)===k).length);
    return {name,v,sales,count:paid.length};
  });
  const sums=[0,1,2,3].map(i=>days.reduce((n,d)=>n+d.v[i],0));
  const weekly=[days.map(d=>d.sales),days.map(d=>d.count),days.map(d=>d.v[2]),days.map(d=>d.v[3])];
  function beginImport(manual:boolean){
    setImportForm(f=>({...f,store_id:stores.find(s=>s.currency===currency)?.id||stores[0]?.id||f.store_id,
      platform_order_no:manual?"":"114-8899001-7766554"}));
    setImportOpen(true);
  }
  return (
    <div className="v214 sales">
      <Head title="销售中心" sub="订单列表 · Amazon 自营店铺 · 全部数据与凭证均为本地演示" info={<>
              <p>1. 平台订单按 `(store_id, platform_order_no)` 唯一约束幂等防重，重复导入自动跳过。</p>
              <p>2. 未知 MSKU 自动落为 `mapping_exception` 待人工配对内部 SKU，绝不静默丢单。</p>
              <p>3. 冻结订单禁止发货；发货统一调用库存事务 `post_outbound` 并校验 `request_key` 幂等。</p>
        <p>按当前筛选结果最近 100 笔订单，取所选币种最后一个订单日起的近七天。未付款订单不计入有效订单。</p>
      </>}>
        {canOps && <><button onClick={()=>beginImport(true)}>手工建单</button>
          <button className="bi-primary" onClick={()=>beginImport(false)}>模拟同步平台订单</button></>}
      </Head>
      <div className="vzBoard">
        <Metrics items={["有效销售额","有效订单","待发货","异常冻结"].map((label,i)=>{
          const total=weekly[i].reduce((a,b)=>a+b,0);
          return {label,data:weekly[i],value:i?total+" 单":fmtMoney(total,currency),sub:[currency+" · 订单样本","近 7 天","含部分发货","含取消及待核"][i]};
        })}/>
        <div className="vzPair">
          <ChartCard title="订单与销售趋势" sub="近 7 天 · 有效订单样本 · 左轴金额，右轴订单数"
            actions={<Switch value={currency} options={currencies} onChange={setSite}/>}>
            <Plot kind="trend" unit={currency} right="单" labels={["销售额","订单量"]} rows={days.map(d=>({
              name:d.name,v:[d.sales,d.count],hint:d.name+"　"+fmtMoney(d.sales,currency)+" · "+d.count+" 单"
            }))}/>
          </ChartCard>
          <ChartCard title="订单履约状态" sub="按下单日 · 全部样本 · 部分发货计入待发货">
            <Plot kind="stack" unit="单" labels={["已妥投","运输中","待发货","异常冻结"]} palette={[1,0,2,3]}
              rows={[{name:"合计",v:sums},...days.filter(d=>d.v.some(Boolean)).map(d=>({name:d.name.slice(-5),v:d.v}))]}/>
          </ChartCard>
        </div>
        <details className="vzDetail"><summary>核对每日订单 · {currency}</summary>
          {days.map(d=><p key={d.name}>{d.name} · {fmtMoney(d.sales,currency)} · 有效 {d.count} 单 · 待发货 {d.v[2]} 单</p>)}
        </details>
        <div className="v-strip" style={{justifyContent:"start",padding:2}}>
          {buckets.map(({label,key,match})=>
            <button key={label} className="rounded-lg px-3 py-1.5 aria-pressed:bg-indigo-50" aria-pressed={bucket===key}
              onClick={()=>setBucket(key)}>{label}<b>{orders.filter(match).length}</b></button>)}
        </div>
      </div>
      {(aiResult || loadingAi) && (
        <AIPanel title="Agent 04 · 销售波动与异常订单诊断" result={aiResult} loading={loadingAi} error={null} />
      )}

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {/* Filter Bar */}
      <Card>
        <CardHeader className="flex flex-wrap justify-between gap-2">订单列表<div className="flex gap-2">
          <CsvExportButton
            filename="sales_orders.csv"
            headers={["内部单号", "平台单号", "店铺", "日期", "币种", "总金额", "订单状态", "审核状态"]}
            rows={filteredOrders.map((o) => [
              o.order_no,
              o.platform_order_no,
              o.store_code,
              o.order_date,
              o.currency,
              o.total_amount,
              o.status,
              o.review_status,
            ])}
          />
          <Button size="sm" onClick={() => void runSalesAgent()} disabled={loadingAi}>
            <Sparkles className="h-3.5 w-3.5" />
            运行 Agent 04 · 销售异常诊断
          </Button>
        </div></CardHeader>
        <CardContent className="flex flex-wrap items-center gap-2.5 p-3.5 text-xs">
          <select
            aria-label="店铺筛选"
            value={storeFilter}
            onChange={(e) => setStoreFilter(e.target.value)}
            className={erpSelectClass}
          >
            <option value="">全部授权店铺</option>
            {stores.map((s) => (
              <option key={s.id} value={s.id}>
                {s.store_code} ({s.currency})
              </option>
            ))}
          </select>

          <select
            aria-label="订单状态筛选"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className={erpSelectClass}
          >
            <option value="">全部履约状态</option>
            <option value="paid">已付款待发 (paid)</option>
            <option value="partially_shipped">部分发货 (partially_shipped)</option>
            <option value="shipped">已全部发货 (shipped)</option>
            <option value="unpaid">未付款 (unpaid)</option>
            <option value="mapping_exception">MSKU未配对 (mapping_exception)</option>
            <option value="frozen">已冻结 (frozen)</option>
            <option value="cancelled">已取消 (cancelled)</option>
          </select>

          <select
            aria-label="审核状态筛选"
            value={reviewFilter}
            onChange={(e) => setReviewFilter(e.target.value)}
            className={erpSelectClass}
          >
            <option value="">全部审核状态</option>
            <option value="pending_verify">待核实 (pending_verify)</option>
            <option value="reviewed">已审核通过 (reviewed)</option>
            <option value="frozen">异常冻结中 (frozen)</option>
          </select>

          <div className="flex min-w-[220px] flex-1 items-center gap-1.5">
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void loadOrders()}
              placeholder="搜索订单号 SO-US-88431 / 平台单号 / SKU..."
              className={erpInputClass}
            />
            <Button size="sm" variant="outline" onClick={() => void loadOrders()} disabled={loading}>
              <Search className="h-3.5 w-3.5" />
              检索
            </Button>
            <Button size="sm" variant="ghost" onClick={() => void loadOrders()} disabled={loading}>
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            </Button>
          </div>
        </CardContent>
      </Card>

      {/* Orders Table */}
      <Card>
        <CardHeader className="flex items-center justify-between">
          <span className="text-sm font-semibold text-[#171826]">销售订单作业列表</span>
          <span className="text-xs text-[#64748B]">审核/冻结/解冻自动闭环对应待办交接项</span>
        </CardHeader>
        <CardContent className="overflow-x-auto p-0">
          <table className="w-full min-w-[920px] text-left text-xs">
            <thead className="bg-slate-50 text-[#64748B]">
              <tr>
                <th className="px-4 py-2.5">内部订单号 / 平台单号</th>
                <th className="px-4 py-2.5">店铺 / 日期</th>
                <th className="px-4 py-2.5">商品明细 (已发/订购)</th>
                <th className="px-4 py-2.5 text-right">订单总额</th>
                <th className="px-4 py-2.5">履约状态</th>
                <th className="px-4 py-2.5">审核与风控状态</th>
                {canOps && <th className="px-4 py-2.5 text-right">作业操作</th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {filteredOrders.map((o) => {
                const isFrozen = o.status === "frozen" || o.review_status === "frozen";
                const canShip = canOps && !isFrozen && (o.status === "paid" || o.status === "partially_shipped");
                return (
                  <tr
                    key={o.id}
                    className={`hover:bg-slate-50/70 ${
                      deepLink?.refId === o.order_no ? "border-l-[3px] border-l-indigo-600 bg-indigo-50/50" : ""
                    }`}
                  >
                    <td className="px-4 py-3">
                      <CopyCode text={o.order_no} />
                      <div className="mt-0.5 font-mono text-[11px] text-[#64748B]">{o.platform_order_no}</div>
                    </td>
                    <td className="px-4 py-3">
                      <div className="font-medium text-[#171826]">{o.store_code}</div>
                      <div className="text-[11px] text-[#64748B] tabular-nums">{o.order_date}</div>
                    </td>
                    <td className="px-4 py-3">
                      {o.items.length > 0 ? (
                        o.items.map((i: any) => (
                          <div key={i.id} className="tabular-nums">
                            <span className="font-mono font-semibold text-indigo-700">{i.sku_code}</span> × {i.ordered_qty} 件{" "}
                            <span className="text-[#64748B]">(已发 {i.shipped_qty} / 待发 {i.remaining_qty})</span>
                          </div>
                        ))
                      ) : (
                        <span className="text-rose-700 font-medium">未映射 MSKU: {o.msku_raw}</span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-right font-semibold text-[#171826] tabular-nums">
                      {fmtMoney(o.total_amount, o.currency)}
                    </td>
                    <td className="px-4 py-3">
                      <Badge
                        tone={
                          o.status === "shipped"
                            ? "emerald"
                            : o.status === "mapping_exception" || o.status === "frozen"
                              ? "rose"
                              : o.status === "paid" || o.status === "partially_shipped"
                                ? "indigo"
                                : "slate"
                        }
                      >
                        {o.status}
                      </Badge>
                    </td>
                    <td className="px-4 py-3">
                      <Badge
                        tone={
                          isFrozen ? "rose" : o.review_status === "pending_verify" ? "amber" : "emerald"
                        }
                      >
                        {isFrozen ? "已冻结拦截" : o.review_status === "pending_verify" ? "待人工核实" : "已审核"}
                      </Badge>
                      {o.frozen_reason && <div className="mt-1 text-[11px] text-rose-700">原因：{o.frozen_reason}</div>}
                    </td>
                    {canOps && (
                      <td className="px-4 py-3 text-right">
                        <div className="inline-flex flex-wrap justify-end gap-1.5">
                          {o.status === "mapping_exception" && (
                            <Button
                              size="sm"
                              onClick={() => {
                                setPairingOrder(o);
                                setPairForm({ sku_id: skus[0]?.id || "sku-a100", create_listing: true });
                              }}
                            >
                              <Link2 className="h-3.5 w-3.5" />
                              配对 SKU
                            </Button>
                          )}
                          {o.status === "unpaid" && o.items.length > 0 && (
                            <Button size="sm" variant="outline" onClick={() => void quickAction(o.id, "mark-paid")}>
                              确认收款
                            </Button>
                          )}
                          {!isFrozen && o.review_status === "pending_verify" && (
                            <Button size="sm" variant="outline" onClick={() => void quickAction(o.id, "review")}>
                              <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
                              审核通过
                            </Button>
                          )}
                          {!isFrozen && !["cancelled", "shipped"].includes(o.status) && (
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => {
                                setFreezingOrder(o);
                                setFreezeReason("地址或金额异常，暂停履约待客服核实");
                              }}
                            >
                              <Lock className="h-3.5 w-3.5 text-amber-600" />
                              冻结异常订单
                            </Button>
                          )}
                          {isFrozen && (
                            <Button size="sm" variant="primary" onClick={() => void quickAction(o.id, "unfreeze")}>
                              <Unlock className="h-3.5 w-3.5" />
                              解冻
                            </Button>
                          )}
                          {canShip && (
                            <Button
                              size="sm"
                              onClick={() => {
                                const firstLine = o.items.find((x: any) => x.remaining_qty > 0) || o.items[0];
                                const defaultWh = o.currency === "GBP" ? "wh-fba-uk" : "wh-fba-us";
                                setShippingOrder(o);
                                setShipForm({
                                  order_item_id: firstLine?.id || "",
                                  warehouse_id: defaultWh,
                                  ship_qty: String(Math.min(1, firstLine?.remaining_qty || 1)),
                                  carrier: "UPS-Demo",
                                  request_key: `ship-${o.order_no}-${Date.now().toString().slice(-5)}`,
                                });
                              }}
                            >
                              <Truck className="h-3.5 w-3.5" />
                              发货
                            </Button>
                          )}
                          {(o.status === "unpaid" || o.status === "mapping_exception") && !isFrozen && (
                            <Button size="sm" variant="ghost" onClick={() => void quickAction(o.id, "cancel")}>
                              取消
                            </Button>
                          )}
                        </div>
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </CardContent>
      </Card>

      {/* Import Order Modal */}
      {importOpen && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setImportOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleImport()}>确认导入</Button>
          </>}
          title="手工录入 / 模拟同步平台订单"
          subtitle="同一店铺导入相同平台订单号将触发幂等去重；输入未映射 MSKU 将进入 mapping_exception 待人工配对"
          onClose={() => setImportOpen(false)}
        >
          <div className="grid gap-3 text-xs sm:grid-cols-2">
            <div className="sm:col-span-2 d-note">店铺 + 平台单号唯一。重复同步不会重复建单。未映射的 MSKU 在订单审核时人工配对。</div>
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
                value={importForm.unit_price}
                onChange={(e) => setImportForm({ ...importForm, unit_price: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <label className="flex items-center gap-2 pt-5">
              <input
                type="checkbox"
                checked={importForm.paid}
                onChange={(e) => setImportForm({ ...importForm, paid: e.target.checked })}
              />
              <span>买家已完成支付 (paid)</span>
            </label>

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
              <Button onClick={() => void handlePairMsku()}>确认配对</Button>
          </>}
          title={`配对未知 MSKU · ${pairingOrder.order_no}`}
          subtitle={`原始平台 MSKU：${pairingOrder.msku_raw}`}
          onClose={() => setPairingOrder(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">绑定至内部主档 SKU</span>
              <select
                value={pairForm.sku_id}
                onChange={(e) => setPairForm({ ...pairForm, sku_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {skus.map((s) => (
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
<Button variant="outline" onClick={() => setShippingOrder(null)}>
                取消
              </Button>
              <Button onClick={() => void handleShip()}>确认出库并生成运单</Button>
          </>}
          title={`销售订单分批发货出库 · ${shippingOrder.order_no}`}
          subtitle="传入唯一幂等键 request_key，重试相同键将安全返回原运单且不重复扣库存"
          onClose={() => setShippingOrder(null)}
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
                {shippingOrder.items.map((i: any) => (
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
              <label className="space-y-1">
                <span className="font-medium text-slate-700">幂等键 request_key *</span>
                <input
                  value={shipForm.request_key}
                  onChange={(e) => setShipForm({ ...shipForm, request_key: e.target.value })}
                  className={`${erpInputClass} font-mono`}
                />
              </label>
            </div>
            </div>
        </AccessibleModal>
      )}
    </div>
  );
}
