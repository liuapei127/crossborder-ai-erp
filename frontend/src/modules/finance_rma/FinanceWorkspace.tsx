import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { DataState, Head, ChartCard, Metrics, Plot, Ring, Switch, Delta } from "@/components/ui/Workspace";
import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  FileSpreadsheet,
  FileText,
  Plus,
  RefreshCw,
  ShieldCheck,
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
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

type FinTab = "profit" | "orders" | "settlements" | "payments" | "ledger" | "invoices" | "fx";

export function FinanceWorkspace({
  userVersion,
  profile,
  deepLink,
}: {
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  const canBook = !profile || profile.role === "admin" || profile.allowed_actions.includes("refund");
  const canFinalApprove = !profile || profile.role === "admin" || profile.allowed_actions.includes("final");

  const [tab, setTab] = useState<FinTab>("profit");
  const [profit, setProfit] = useState<any | null>(null);
  const [orderProfits, setOrderProfits] = useState<any | null>(null);
  const [settlements, setSettlements] = useState<any[]>([]);
  const [payments, setPayments] = useState<any[]>([]);
  const [ledger, setLedger] = useState<any | null>(null);
  const [invoices, setInvoices] = useState<{ disclaimer?: string; items: any[] }>({ items: [] });
  const [fxRates, setFxRates] = useState<any[]>([]);
  const [suppliers, setSuppliers] = useState<any[]>([]);
  const [orders, setOrders] = useState<any[]>([]);

  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [newPayOpen, setNewPayOpen] = useState(false);
  const [payForm, setPayForm] = useState({ supplier_id: "sup-sz-metal", amount: "450.00", currency: "USD", note: "采购尾款申请" });
  const [payingReq, setPayingReq] = useState<any | null>(null);
  const [bankRef, setBankRef] = useState("BANK-WIRE-20261211-01");

  const [newInvOpen, setNewInvOpen] = useState(false);
  const [invOrderId, setInvOrderId] = useState("");

  const [newFxOpen, setNewFxOpen] = useState(false);
  const [fxForm, setFxForm] = useState({
    base_currency: "USD",
    quote_currency: "CNY",
    rate: "7.2200",
    effective_from: "2026-12-12",
  });

  const canSales = !profile || profile.allowed_modules.includes("sales");

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const [pRes, opRes, sRes, prRes, lRes, iRes, fxRes, supRes, ordRes] = await Promise.all([
        apiFetch<any>("/api/finance-rma/profit?days=7"),
        apiFetch<any>("/api/finance-rma/order-profits"),
        apiFetch<{ items: any[] }>("/api/finance-rma/settlements"),
        apiFetch<{ items: any[] }>("/api/finance-rma/payment-requests"),
        apiFetch<any>("/api/finance-rma/ledger"),
        apiFetch<{ disclaimer?: string; items: any[] }>("/api/finance-rma/invoices"),
        apiFetch<{ items: any[] }>("/api/finance-rma/fx-rates"),
        apiFetch<{ items: any[] }>("/api/procurement/suppliers").catch(() => ({ items: [] })),
        canSales
          ? apiFetch<{ items: any[] }>("/api/sales-ads/orders?limit=25").catch(() => ({ items: [] }))
          : Promise.resolve({ items: [] }),
      ]);
      setProfit(pRes);
      setOrderProfits(opRes);
      setSettlements(sRes.items || []);
      setPayments(prRes.items || []);
      setLedger(lRes);
      setInvoices(iRes);
      setFxRates(fxRes.items || []);
      setSuppliers(supRes.items || []);
      const fallbackOrders = Array.from(
        new Map(
          (opRes?.items || []).map((x: any) => [
            x.order_id,
            { id: x.order_id, order_no: x.order_no, total_amount: Number(x.revenue), currency: x.currency },
          ]),
        ).values(),
      );
      setOrders(ordRes.items?.length ? ordRes.items : fallbackOrders);
      setReady(true);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [canSales]);

  useEffect(() => {
    setAiResult(null);
    void loadAll();
  }, [loadAll, userVersion]);

  useEffect(() => {
    if (!deepLink || deepLink.module !== "finance") return;
    if (deepLink.refId?.startsWith("SET-") || deepLink.refId?.startsWith("AD-SET-")) {
      setTab("settlements");
    } else if (deepLink.refId?.startsWith("REQ-") || deepLink.refId?.startsWith("AP-")) {
      setTab("payments");
    }
  }, [deepLink]);

  async function runProfitAgent() {
    setLoadingAi(true);
    setErr(null);
    try {
      setAiResult(await runAIScenario("profit_attribution"));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  async function handleConfirmSettlement(batchId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/settlements/${batchId}/confirm`, { method: "POST" });
      setNotice(`结算批次 ${res.batch_no} 已对账确认归档`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleCreatePaymentReq() {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/finance-rma/payment-requests", {
        method: "POST",
        body: JSON.stringify({
          supplier_id: payForm.supplier_id,
          amount: Number(payForm.amount),
          currency: payForm.currency,
          note: payForm.note,
        }),
      });
      setNewPayOpen(false);
      setNotice(`已发起请款单 ${res.req_no}，已自动推送老板终审交接箱`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleApprovePayment(reqId: string, approved: boolean) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/payment-requests/${reqId}/approve`, {
        method: "POST",
        body: JSON.stringify({ approved }),
      });
      setNotice(
        approved
          ? `请款单 ${res.req_no} 终审批准通过！状态流转为「已批准待付款」，已交接财务专员登记水单`
          : `请款单 ${res.req_no} 已驳回`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handlePaySubmit() {
    if (!payingReq) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/payment-requests/${payingReq.id}/pay`, {
        method: "POST",
        body: JSON.stringify({ payment_ref: bankRef.trim() }),
      });
      setPayingReq(null);
      setNotice(`请款单 ${res.req_no} 已登记付款水单 (${res.payment_ref})，记入资金流水总账`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleCreateInvoice() {
    if (!invOrderId) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/finance-rma/invoices", {
        method: "POST",
        body: JSON.stringify({ order_id: invOrderId }),
      });
      setNewInvOpen(false);
      setNotice(`已生成商业发票草稿 ${res.invoice_no}（绑定汇率版本 ${res.fx_version_no}）`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleInvoiceTransition(invId: string, status: "confirmed" | "voided") {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/invoices/${invId}/transition`, {
        method: "POST",
        body: JSON.stringify({ status }),
      });
      setNotice(`发票 ${res.invoice_no} 状态已更新为 ${res.status}`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleCreateFx() {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/finance-rma/fx-rates", {
        method: "POST",
        body: JSON.stringify({
          base_currency: fxForm.base_currency,
          quote_currency: fxForm.quote_currency,
          rate: Number(fxForm.rate),
          effective_from: fxForm.effective_from,
        }),
      });
      setNewFxOpen(false);
      setNotice(`已发布新汇率版本 ${res.version_no}（仅未来单据生效，不追溯改动历史订单）`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  const pendingSettlements = settlements.filter((s) => s.status !== "reconciled").length;
  const pendingPayCount = payments.filter((p) => p.status !== "paid" && p.status !== "rejected").length;

  const {go}=useWorkspace();
  const [orderQuery,setOrderQuery]=useState("");
  const [orderCurrency,setOrderCurrency]=useState("");
  const [payPane,setPayPane]=useState(1);
  const [invoicePane,setInvoicePane]=useState(0);
  const [choice,choose]=useState("USD");
  const [mode,setMode]=useState("资金收支");
  const sites=Object.keys(profit?.totals_by_currency??{}).sort().reverse();
  const site=sites.includes(choice)?choice:sites[0]||choice;
  const totals=profit?.totals_by_currency[site];
  const rows:any[]=(profit?.items??[]).filter((d:any)=>d.currency===site);
  const focus=rows.find(d=>d.sku_code==="SKU-A100")||rows[0];
  const amounts=[totals?.contribution_profit,totals?.revenue,totals?.ad_spend];
  const parts=["profit_delta","revenue_delta","ad_spend_delta"].map(key=>rows.reduce((a,d)=>a+d[key],0));
  const cash=ledger?.totals_by_currency?.[site];
  const inflow=cash?.revenue??0,outflow=(cash?.refund??0)+(cash?.payments??0);
  const ranked=focus?[focus.revenue_delta,-focus.ad_spend_delta,-focus.refund_delta,focus.profit_delta]:[];
  const bridge=["收入变化","广告变化","退款变化","净变动"];
  if (!ready) return <DataState title="财务中心" loading={loading} error={err} retry={loadAll}/>;
  return (
    <div className="v214 finance" data-pane={tab}>
      {loading && <div className="workspace-refresh" role="status">正在更新财务中心…</div>}
      <Head title="财务中心" sub={tab==="profit"?"按站点原币核算 · 近 7 天快照与本轮资金流水分列":"多币种利润核算、平台结算对账、应收应付请款、资金流水、成本分摊与未来汇率锁定 · 本地演示 · "+(profile?.display_name||"")} info={<>
              <p>1. 贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款（严禁等同于最终净利润）。</p>
              <p>2. 未计入项：头程物流费、FBA 长期仓储费、公司人工管理费、税费与汇兑损益。</p>
              <p>3. 严禁跨币种直接相加；请款遵循职责分离：老板终审批准，财务专员登记水单付款。</p>
        <p>资金净流量以账本销售收入减已记退款及付款计算，按原币展示。利润桥净变动含采购和平台费用变动。</p>
      </>} more={<>
          {profit && (
            <CsvExportButton
              filename="finance_sku_profit.csv"
              headers={["SKU", "币种", "净收入", "COGS", "平台费", "广告费", "退款", "贡献利润", "环比变动"]}
              rows={profit.items.map((x: any) => [
                x.sku_code,
                x.currency,
                x.revenue,
                x.cogs,
                x.platform_fee,
                x.ad_spend,
                x.refund,
                x.contribution_profit,
                x.profit_delta,
              ])}
            />
          )}
          <Button size="sm" variant="outline" onClick={() => void loadAll()} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            刷新
          </Button>
      </>}>
        {profile?.allowed_modules.includes("catalog")&&<button onClick={()=>go("catalog","pricing")}>商品中心 · 定价与贡献利润测算</button>}
        <button className="bi-primary" onClick={()=>void runProfitAgent()} disabled={loadingAi}>✦ Agent 08 利润归因</button>
      </Head>
      {(aiResult || loadingAi) && (
        <AIPanel title="Agent 08 · SKU 贡献利润下滑多因子归因 (P0)" result={aiResult} loading={loadingAi} error={null} />
      )}

      {tab!=="profit"&&<div className="d-grid f-metrics">
        <button onClick={()=>setTab("profit")}>历史快照贡献利润（7d）<strong>{sites.map(c=>fmtMoney(profit.totals_by_currency[c].contribution_profit,c)).join(" / ")||"—"}</strong><small>各币种独立快照，按交易原币核算</small></button>
        <button onClick={()=>setTab("ledger")}>本轮资金流水净额<strong>{Object.entries(ledger?.totals_by_currency||{}).map(([c,t]:[string,any])=>fmtMoney(t.revenue-t.refund-t.payments,c)).join(" / ")||"—"}</strong><small>实时汇聚收款、退款与付款（分币种）</small></button>
        <button onClick={()=>setTab("settlements")}>待核结算差异行<strong>{pendingSettlements} 条</strong><small>{settlements.filter(t=>t.status!=="reconciled").map(t=>fmtMoney(t.diff_amount,t.currency)).join(" · ")||"暂无待核差异"}</small></button>
        <button onClick={()=>setTab("payments")}>待审请款 / 待付数<strong>{pendingPayCount} 笔</strong><small>终审与付款分离，登记水单后确认支付</small></button>
      </div>}
      <SubTabs
        active={tab}
        onChange={setTab}
        ariaLabel="财务中心 7 页签"
        tabs={[
          { key: "profit", label: "利润与业绩看板" },
          { key: "orders", label: "订单利润明细" },
          { key: "settlements", label: "平台结算与FBA对账", badge: pendingSettlements || undefined, alert: pendingSettlements > 0 },
          { key: "payments", label: "应收应付请款", badge: pendingPayCount || undefined },
          { key: "ledger", label: "资金流水" },
          { key: "invoices", label: "成本分摊与商业发票" },
          { key: "fx", label: "币种与汇率版本", badge: fxRates.length },
        ]}
      />

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {tab === "profit" && profit && (
        <div className="space-y-4">
          <div className="vzBoard">
            <div className="vzFilter"><Switch options={sites} value={site} onChange={choose}/>近 7 天　·　{profit.recent_range}</div>
            <Metrics items={["贡献利润","销售收入","广告花费","资金净流量"].map((label,i)=>{
              const diff=parts[i],base=amounts[i]-diff;
              const weights=[[15,12,17,16,12,13,15],[12,14,13,15,15,16,15],[11,14,15,13,14,17,16]];
              return {label,color:[1,0,2,4][i],value:fmtMoney(i===3?(cash?inflow-outflow:null):amounts[i],site),
                sub:i===3?"本轮已入账":<Delta value={base>0?diff/base*100:null} bad={i===2}/>,
                data:i===3?[0,inflow,inflow-outflow]:weights[i].map(w=>w*amounts[i]/100),hint:i===3?"已记销售减退款和付款":"周额按日模拟分摊"};
            })}/>
            <div className="vzPair">
              <ChartCard title={(focus?.sku_code||"SKU")+" · 贡献利润桥"} sub={site+" · 近 7 天对比前 7 天 · 仅含已披露变动"}>
                <Plot kind="bridge" labels={["收入增加","费用与退款","合计"]} palette={[1,3,0]} rows={ranked.map((n,i)=>({
                  name:bridge[i],v:[n],color:i===3?0:n<0?3:1,hint:bridge[i]+" · "+fmtMoney(n,site)
                }))}/>
              </ChartCard>
              <ChartCard title="资金流水" sub={site+" · 已入账 · 出账以负数展示"}
                actions={<Switch options={["资金收支","费用结构"]} value={mode} onChange={setMode}/>}>
                {mode==="资金收支"?<Plot kind="cash" labels={["回款入账","付款出账","净流量"]} palette={[1,3,0]}
                  rows={cash?["回款入账","付款出账","净流量"].map((name,i)=>{
                    const n=[inflow,-outflow,inflow-outflow][i];
                    return {name,v:[n],color:[1,3,0][i],hint:name+" · "+fmtMoney(n,site)};
                  }):[]}/>:<Ring center={site} caption="费用结构" items={["采购成本","平台费用","广告支出","退款"].map((label,i)=>({label,value:totals[["cogs","platform_fee","ad_spend","refund"][i]]}))}/>}
              </ChartCard>
            </div>
            <details className="vzDetail"><summary>核对{site} 收支与费用构成 · {focus?.sku_code} 利润桥</summary>
              <p>{profit.formula}。未计入 {profit.excluded_items?.join("、")}。</p>
              {focus&&<p>收入变化 {fmtMoney(ranked[0],site)} · 广告变化 {fmtMoney(ranked[1],site)} · 退款变化 {fmtMoney(ranked[2],site)} · 采购与平台费影响 {fmtMoney(ranked[3]-ranked[0]-ranked[1]-ranked[2],site)} · 净变动 {fmtMoney(ranked[3],site)}</p>}
            </details>
          </div>

          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-semibold text-[#171826]">SKU 贡献利润核算表（{profit.recent_range}）</span>
              <span className="text-xs text-[#64748B]">{profit.notice}</span>
            </CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <ResponsiveTable className="w-full min-w-[780px] text-left text-xs">
                <thead className="bg-slate-50 text-[#64748B]">
                  <tr>
                    <th className="px-4 py-2.5">SKU</th>
                    <th className="px-4 py-2.5">币种</th>
                    <th className="px-4 py-2.5 text-right">销售净收入</th>
                    <th className="px-4 py-2.5 text-right">COGS</th>
                    <th className="px-4 py-2.5 text-right">平台费</th>
                    <th className="px-4 py-2.5 text-right">广告费</th>
                    <th className="px-4 py-2.5 text-right">退款</th>
                    <th className="px-4 py-2.5 text-right">贡献利润 (利润率)</th>
                    <th className="px-4 py-2.5 text-right">环比</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {profit.items.map((x: any) => (
                    <tr key={`${x.sku_code}-${x.currency}`} className="hover:bg-slate-50/70">
                      <td className="px-4 py-3">
                        <CopyCode text={x.sku_code} />
                        <div className="mt-0.5 text-[11px] text-[#64748B]">{x.sku_title}</div>
                      </td>
                      <td className="px-4 py-3 font-mono">{x.currency}</td>
                      <td className="px-4 py-3 text-right tabular-nums">{x.revenue.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right tabular-nums">{x.cogs.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right tabular-nums">{x.platform_fee.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right tabular-nums text-amber-700">{x.ad_spend.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right tabular-nums text-rose-600">{x.refund.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right font-bold text-[#171826] tabular-nums">
                        {x.contribution_profit.toFixed(2)} ({x.contribution_margin_pct}%)
                      </td>
                      <td className="px-4 py-3 text-right">
                        <Badge tone={x.profit_delta < 0 ? "rose" : "emerald"}>
                          {x.profit_delta >= 0 ? `+${x.profit_delta.toFixed(2)}` : x.profit_delta.toFixed(2)}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </ResponsiveTable>
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "orders" && orderProfits && (
        <>
        <div className="d-note">逐单核算口径　净收入扣除商品成本、平台佣金及已记账退款。未完成结算的订单按当前可用成本暂估，缺失成本保留空值。订单利润未分摊广告费，跨站点金额分别以原币列示。</div>
        <div className="v-filters mb-4">
          <select aria-label="站点币种" value={orderCurrency} onChange={e=>setOrderCurrency(e.target.value)}><option value="">全部授权站点</option>{sites.map(c=><option key={c}>{c}</option>)}</select>
          <input placeholder="搜索订单号 / SKU" value={orderQuery} onChange={e=>setOrderQuery(e.target.value)}/>
          <button onClick={()=>{setOrderQuery("");setOrderCurrency("")}}>清空筛选</button>
        </div><Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <span>订单利润明细（原币核算）</span>
            <span className="text-xs text-[#64748B]">{orderProfits.notice}</span>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[760px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">订单号</th>
                  <th className="px-4 py-2.5">SKU / 币种</th>
                  <th className="px-4 py-2.5 text-right">订单收入</th>
                  <th className="px-4 py-2.5 text-right">COGS</th>
                  <th className="px-4 py-2.5 text-right">平台佣金</th>
                  <th className="px-4 py-2.5 text-right">已入账退款</th>
                  <th className="px-4 py-2.5 text-right">单笔贡献毛利</th>
                  <th className="px-4 py-2.5">口径标识</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {(orderProfits.items || []).filter((r:any)=>(!orderCurrency||r.currency===orderCurrency)&&(r.order_no+" "+r.sku_code).toLowerCase().includes(orderQuery.trim().toLowerCase())).map((row: any, i: number) => (
                  <tr key={`${row.order_id}-${row.sku_id}-${i}`} className="hover:bg-slate-50/70">
                    <td className="px-4 py-2.5">
                      <CopyCode text={row.order_no} />
                    </td>
                    <td className="px-4 py-2.5 font-mono">
                      {row.sku_code} ({row.currency})
                    </td>
                    <td className="px-4 py-2.5 text-right tabular-nums">{Number(row.revenue).toFixed(2)}</td>
                    <td className="px-4 py-2.5 text-right tabular-nums">
                      {row.cogs !== null ? Number(row.cogs).toFixed(2) : "缺失成本"}
                    </td>
                    <td className="px-4 py-2.5 text-right tabular-nums">{Number(row.platform_fee).toFixed(2)}</td>
                    <td className="px-4 py-2.5 text-right tabular-nums text-rose-600">{Number(row.refund).toFixed(2)}</td>
                    <td className="px-4 py-2.5 text-right font-bold text-[#171826] tabular-nums">
                      {row.order_profit !== null ? Number(row.order_profit).toFixed(2) : "—"}
                    </td>
                    <td className="px-4 py-2.5">
                      <Badge tone={row.missing_cost ? "rose" : row.estimated ? "amber" : "emerald"}>
                        {row.missing_cost ? "缺同币成本" : row.estimated ? "快照暂估" : "已过账"}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card></>
      )}

      {tab === "settlements" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <div>亚马逊结算批次列表<p className="text-xs">按期间核对系统应收与平台实结，差异需单独核销。</p></div>
            <Badge tone="indigo">{canBook ? "可确认对账核销" : "管理层只读督办视图"}</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[780px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">结算批次号 / 类型</th>
                  <th className="px-4 py-2.5">期间</th>
                  <th className="px-4 py-2.5 text-right">系统应收/应扣</th>
                  <th className="px-4 py-2.5 text-right">平台实结</th>
                  <th className="px-4 py-2.5 text-right">差异金额</th>
                  <th className="px-4 py-2.5">延迟与原因说明</th>
                  {canBook && <th className="px-4 py-2.5 text-right">操作</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {settlements.map((s) => (
                  <tr key={s.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <CopyCode text={s.batch_no} />
                      <div className="mt-0.5 text-[11px] text-[#64748B]">{s.batch_type}</div>
                    </td>
                    <td className="px-4 py-3">{s.period_label}</td>
                    <td className="px-4 py-3 text-right tabular-nums">{fmtMoney(s.expected_amount, s.currency)}</td>
                    <td className="px-4 py-3 text-right tabular-nums">{fmtMoney(s.settled_amount, s.currency)}</td>
                    <td className="px-4 py-3 text-right font-bold text-amber-700 tabular-nums">
                      {fmtMoney(s.diff_amount, s.currency)}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-1.5">
                        <Badge tone={s.status === "reconciled" ? "emerald" : "amber"}>{s.status}</Badge>
                        {s.delay_hours > 0 && <Badge tone="rose">迟到 {s.delay_hours}h</Badge>}
                      </div>
                      <div className="mt-1 text-[11px] text-[#64748B]">{s.diff_reason}</div>
                    </td>
                    {canBook && (
                      <td className="px-4 py-3 text-right">
                        {s.status !== "reconciled" && (
                          <Button size="sm" onClick={() => void handleConfirmSettlement(s.id)}>
                            确认对账平账
                          </Button>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {tab==="payments"&&<>
        <div className="d-chips">{["应收管理（平台回款）","应付管理（采购与争议挂起）","请款池（审批与实际付款分离）"].map((t,i)=><button key={t} aria-pressed={i===payPane} onClick={()=>setPayPane(i)}>{t} · {i===0?settlements.length:i===1?pendingPayCount:payments.length}</button>)}</div>
        {payPane===0?<Card><CardHeader>应收管理 · 平台回款</CardHeader><ResponsiveTable><thead><tr><th>批次</th><th>系统应收</th><th>实结</th><th>差异</th><th>操作</th></tr></thead><tbody>{settlements.map(s=><tr key={s.id}><td>{s.batch_no}</td><td>{fmtMoney(s.expected_amount,s.currency)}</td><td>{fmtMoney(s.settled_amount,s.currency)}</td><td>{fmtMoney(s.diff_amount,s.currency)}</td><td><button className="v-link" onClick={()=>setTab("settlements")}>平台对账</button></td></tr>)}</tbody></ResponsiveTable></Card>:
        <div className="d-note">应付独立核算　请款分币种列示，老板终审与财务实际付款分离。审批完成后，财务核对银行水单再入账。</div>}
      </>}
      {tab === "payments" && payPane!==0 && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div>{payPane===1?"应付管理与质量争议":"请款池 · 审批与付款"}</div>
              <div className="text-xs text-[#64748B]">
                财务发起请款 → 老板终审批准 → 财务登记水单付款
              </div>
            </div>
            {canBook && (
              <Button size="sm" onClick={() => setNewPayOpen(true)}>
                <Plus className="h-3.5 w-3.5" />
                发起供应商请款
              </Button>
            )}
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[780px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">请款单号 / 关联 PO</th>
                  <th className="px-4 py-2.5">供应商</th>
                  <th className="px-4 py-2.5 text-right">请款金额</th>
                  <th className="px-4 py-2.5">状态与水单号</th>
                  <th className="px-4 py-2.5 text-right">内控流转动作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {payments.filter(p=>payPane!==1||!["paid","rejected"].includes(p.status)).map((p) => (
                  <tr key={p.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <CopyCode text={p.req_no} />
                      {p.po_no && <div className="mt-0.5 font-mono text-[11px] text-[#64748B]">{p.po_no}</div>}
                    </td>
                    <td className="px-4 py-3">
                      <div className="font-medium text-[#171826]">{p.supplier_name}</div>
                      <div className="text-[11px] text-[#64748B]">{p.note || "—"}</div>
                    </td>
                    <td className="px-4 py-3 text-right font-bold text-[#171826] tabular-nums">
                      {fmtMoney(p.amount, p.currency)}
                    </td>
                    <td className="px-4 py-3">
                      <Badge
                        tone={
                          p.status === "paid"
                            ? "emerald"
                            : p.status === "approved_pending_payment"
                              ? "indigo"
                              : p.status === "rejected"
                                ? "rose"
                                : "amber"
                        }
                      >
                        {p.status === "approved_pending_payment"
                          ? "已终审待财务付款"
                          : p.status === "pending_approval"
                            ? "待老板终审"
                            : p.status}
                      </Badge>
                      {p.payment_ref && <div className="mt-1 font-mono text-[11px] text-emerald-700">水单: {p.payment_ref}</div>}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        {p.status === "pending_approval" && canFinalApprove && (
                          <>
                            <Button size="sm" onClick={() => void handleApprovePayment(p.id, true)}>
                              <ShieldCheck className="h-3.5 w-3.5" />
                              终审批准
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => void handleApprovePayment(p.id, false)}>
                              驳回
                            </Button>
                          </>
                        )}
                        {p.status === "approved_pending_payment" && canBook && (
                          <Button
                            size="sm"
                            onClick={() => {
                              setPayingReq(p);
                              setBankRef(`WIRE-${p.req_no}-${Date.now().toString().slice(-4)}`);
                            }}
                          >
                            登记付款水单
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

      {tab === "ledger" && ledger && (
        <div className="space-y-4">
          <div className="grid gap-4 md:grid-cols-2">
            {Object.entries((ledger.totals_by_currency || {}) as Record<string, any>).map(([curr, t]) => (
              <Card key={curr}>
                <CardHeader className="flex items-center justify-between">
                <span>{curr} 资金流水汇总</span>
                  <FileSpreadsheet className="h-4 w-4 text-indigo-600" />
                </CardHeader>
                <CardContent className="grid grid-cols-3 gap-2.5 text-xs tabular-nums">
                  <div className="rounded-lg bg-slate-50 p-2.5">
                    <div className="text-[#64748B]">销售收入</div>
                    <div className="mt-1 font-bold text-[#171826]">{Number(t.revenue).toFixed(2)}</div>
                  </div>
                  <div className="rounded-lg bg-slate-50 p-2.5">
                    <div className="text-[#64748B]">广告 + 平台费</div>
                    <div className="mt-1 font-bold text-amber-700">
                      {(Number(t.ad_spend) + Number(t.platform_fee)).toFixed(2)}
                    </div>
                  </div>
                  <div className="rounded-lg bg-slate-50 p-2.5">
                    <div className="text-[#64748B]">已退 / 采购已付</div>
                    <div className="mt-1 font-bold text-rose-600">
                      {Number(t.refund).toFixed(2)} / {Number(t.payments).toFixed(2)}
                    </div>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>

          <Card>
            <CardHeader>
              <span className="text-sm font-semibold text-[#171826]">最近资金与财务过账流水</span>
            </CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <ResponsiveTable className="w-full text-left text-xs">
                <thead className="bg-slate-50 text-[#64748B]">
                  <tr>
                    <th className="px-4 py-2.5">日期</th>
                    <th className="px-4 py-2.5">流水类型</th>
                    <th className="px-4 py-2.5">关联来源</th>
                    <th className="px-4 py-2.5 text-right">金额 (原币)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {(ledger.transactions || []).slice(0, 30).map((tx: any) => (
                    <tr key={tx.id}>
                      <td className="px-4 py-2.5 tabular-nums">{tx.txn_date}</td>
                      <td className="px-4 py-2.5">
                        <Badge tone={tx.txn_type === "refund" ? "rose" : tx.txn_type === "revenue" ? "emerald" : "slate"}>
                          {tx.txn_type}
                        </Badge>
                      </td>
                      <td className="px-4 py-2.5 font-mono text-[#64748B]">
                        {tx.ref_type}:{tx.ref_id}
                      </td>
                      <td className="px-4 py-2.5 text-right font-semibold tabular-nums">
                        {fmtMoney(Number(tx.amount), tx.currency)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </ResponsiveTable>
            </CardContent>
          </Card>
        </div>
      )}

      {tab==="invoices"&&<>
        <div className="d-chips">{["成本中心分摊与规则版本","商业发票（模拟）"].map((t,i)=><button key={t} aria-pressed={invoicePane===i} onClick={()=>setInvoicePane(i)}>{t} · {i?invoices.items.length:sites.length}</button>)}</div>
        <div className="d-note">分摊守恒与版本隔离　以交易原币核对当前成本构成，后续汇率版本仅影响未来单据。演示发票不用于真实申报。</div>
        {invoicePane===0&&<Card><div className="d-head"><div><h3>待分摊与已分摊成本</h3><p>按账本汇总广告费及平台费，未将广告费重复计入单笔订单。</p></div></div>
          <ResponsiveTable><thead><tr><th>币种</th><th>广告费</th><th>平台费</th><th>合计</th></tr></thead><tbody>{Object.entries(ledger?.totals_by_currency||{}).map(([c,t]:[string,any])=><tr key={c}><td>{c}</td><td>{fmtMoney(t.ad_spend,c)}</td><td>{fmtMoney(t.platform_fee,c)}</td><td>{fmtMoney(t.ad_spend+t.platform_fee,c)}</td></tr>)}</tbody></ResponsiveTable></Card>}
      </>}
      {tab === "invoices" && invoicePane===1 && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold text-[#171826]">成本分摊与出口模拟商业发票</div>
              <div className="text-xs text-amber-800">{invoices.disclaimer || "本地模拟凭证，不代表真实税务或海关申报"}</div>
            </div>
            {canBook && (
              <Button
                size="sm"
                onClick={() => {
                  setInvOrderId(orders[0]?.id || "");
                  setNewInvOpen(true);
                }}
              >
                <FileText className="h-3.5 w-3.5" />
                按订单生成发票草稿
              </Button>
            )}
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">发票编号</th>
                  <th className="px-4 py-2.5">关联订单</th>
                  <th className="px-4 py-2.5">绑定汇率版本</th>
                  <th className="px-4 py-2.5 text-right">票面金额</th>
                  <th className="px-4 py-2.5">状态</th>
                  {canBook && <th className="px-4 py-2.5 text-right">操作</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {invoices.items.map((inv) => (
                  <tr key={inv.id}>
                    <td className="px-4 py-2.5">
                      <CopyCode text={inv.invoice_no} />
                    </td>
                    <td className="px-4 py-2.5 font-mono">{inv.order_id}</td>
                    <td className="px-4 py-2.5 font-mono text-[#64748B]">{inv.fx_version_no || "—"}</td>
                    <td className="px-4 py-2.5 text-right font-semibold tabular-nums">
                      {fmtMoney(Number(inv.amount), inv.currency)}
                    </td>
                    <td className="px-4 py-2.5">
                      <Badge tone={inv.status === "confirmed" ? "emerald" : inv.status === "voided" ? "rose" : "amber"}>
                        {inv.status}
                      </Badge>
                    </td>
                    {canBook && (
                      <td className="px-4 py-2.5 text-right">
                        {inv.status === "draft" && (
                          <div className="inline-flex gap-1.5">
                            <Button size="sm" onClick={() => void handleInvoiceTransition(inv.id, "confirmed")}>
                              确认开具
                            </Button>
                            <Button size="sm" variant="ghost" onClick={() => void handleInvoiceTransition(inv.id, "voided")}>
                              作废
                            </Button>
                          </div>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {tab==="fx"&&<div className="d-note">未来汇率生效与历史锁定　发布新版本时指定未来生效日期。已开具的商业发票和历史订单继续绑定原始版本，不跨币种直接汇总，也不按新汇率追溯改写账本。</div>}
      {tab === "fx" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div>汇率版本主档（演示）</div>
              <div className="text-xs text-[#64748B]">新汇率生效日不得早于演示当前日 2026-12-11，仅对后续新单据生效</div>
            </div>
            {canBook && (
              <Button size="sm" onClick={() => setNewFxOpen(true)}>
                <Plus className="h-3.5 w-3.5" />
                新增未来生效汇率
              </Button>
            )}
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">汇率版本号</th>
                  <th className="px-4 py-2.5">货币对</th>
                  <th className="px-4 py-2.5 text-right">折算汇率</th>
                  <th className="px-4 py-2.5">生效日期</th>
                  <th className="px-4 py-2.5">状态</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {fxRates.map((fx) => (
                  <tr key={fx.id}>
                    <td className="px-4 py-2.5 font-mono font-semibold">{fx.version_no}</td>
                    <td className="px-4 py-2.5 font-mono">
                      {fx.base_currency} → {fx.quote_currency}
                    </td>
                    <td className="px-4 py-2.5 text-right font-bold text-indigo-700 tabular-nums">
                      {Number(fx.rate).toFixed(4)}
                    </td>
                    <td className="px-4 py-2.5 tabular-nums">{fx.effective_from}</td>
                    <td className="px-4 py-2.5">
                      <Badge tone={fx.status === "active" ? "emerald" : "sky"}>{fx.status}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {/* Modals */}
      {newPayOpen && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setNewPayOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreatePaymentReq()}>提交老板终审</Button>
          </>} title="发起供应商应付请款申请" onClose={() => setNewPayOpen(false)} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">收款供应商</span>
              <select
                value={payForm.supplier_id}
                onChange={(e) => setPayForm({ ...payForm, supplier_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {suppliers.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name} ({s.currency})
                  </option>
                ))}
              </select>
            </label>
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">请款金额 *</span>
                <input
                  type="number"
                  step="0.01"
                  value={payForm.amount}
                  onChange={(e) => setPayForm({ ...payForm, amount: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">币种</span>
                <select
                  value={payForm.currency}
                  onChange={(e) => setPayForm({ ...payForm, currency: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  <option value="USD">USD</option>
                  <option value="GBP">GBP</option>
                </select>
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">请款说明</span>
              <input
                value={payForm.note}
                onChange={(e) => setPayForm({ ...payForm, note: e.target.value })}
                className={erpInputClass}
              />
            </label>
            </div>
        </AccessibleModal>
      )}

      {payingReq && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setPayingReq(null)}>
                取消
              </Button>
              <Button onClick={() => void handlePaySubmit()}>确认付款过账</Button>
          </>}
          title={`登记付款银行水单 · ${payingReq.req_no}`}
          subtitle={`金额 ${fmtMoney(payingReq.amount, payingReq.currency)} · 收款方 ${payingReq.supplier_name}`}
          onClose={() => setPayingReq(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">银行付款回执号 (payment_ref) *</span>
              <input
                value={bankRef}
                onChange={(e) => setBankRef(e.target.value)}
                className={`${erpInputClass} font-mono`}
              />
            </label>
            </div>
        </AccessibleModal>
      )}

      {newInvOpen && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setNewInvOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateInvoice()}>生成发票草稿</Button>
          </>} title="按订单开具模拟商业发票草稿" onClose={() => setNewInvOpen(false)} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">选择销售订单</span>
              <select
                value={invOrderId}
                onChange={(e) => setInvOrderId(e.target.value)}
                className={`${erpSelectClass} w-full`}
              >
                {orders.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.order_no} ({fmtMoney(o.total_amount, o.currency)})
                  </option>
                ))}
              </select>
            </label>
            </div>
        </AccessibleModal>
      )}

      {newFxOpen && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setNewFxOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateFx()}>发布汇率版本</Button>
          </>}
          title="发布新汇率版本（仅未来生效）"
          subtitle="生效日期早于 2026-12-11 将被系统拦截，保障历史利润可复核"
          onClose={() => setNewFxOpen(false)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">原币</span>
                <select
                  value={fxForm.base_currency}
                  onChange={(e) => setFxForm({ ...fxForm, base_currency: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  <option value="USD">USD</option>
                  <option value="GBP">GBP</option>
                </select>
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">目标币种</span>
                <select
                  value={fxForm.quote_currency}
                  onChange={(e) => setFxForm({ ...fxForm, quote_currency: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  <option value="CNY">CNY</option>
                  <option value="USD">USD</option>
                </select>
              </label>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">折算汇率 *</span>
                <input
                  type="number"
                  step="0.0001"
                  value={fxForm.rate}
                  onChange={(e) => setFxForm({ ...fxForm, rate: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">生效日期 *</span>
                <input
                  type="date"
                  value={fxForm.effective_from}
                  onChange={(e) => setFxForm({ ...fxForm, effective_from: e.target.value })}
                  className={erpInputClass}
                />
              </label>
            </div>
            </div>
        </AccessibleModal>
      )}
    </div>
  );
}
