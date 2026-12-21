import { useAgentStream } from "@/components/ai/AgentStream";
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { DataState, Head, ChartCard, Metrics, Plot, Ring, Switch, Delta } from "@/components/ui/Workspace";
import { initialProfitFilters, ProfitControls, ProfitBridge, profitPayload } from "@/components/ai/ProfitAnalysisPanel";
import { useCallback, useEffect, useRef, useState } from "react";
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
import { AgentDialog, DiagnosisStart } from "@/components/ai/AgentDialog";

import { useLinkedRecord } from "@/lib/useLinkedRecord";

type FinTab = "profit" | "orders" | "settlements" | "payments" | "ledger" | "invoices" | "fx";
const emptyRequest = { purpose: "purchase", po_id: "", supplier_id: "", amount: "", note: "" };
const cashLabels: Record<string, string> = {
  settlement_receipt: "平台回款", ad_billing: "广告扣费", supplier_payment: "供应商付款",
  customer_refund: "客户退款", freight_payment: "运费",
};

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

  const [filters, setFilters] = useState(initialProfitFilters);
  const [stores,setStores]=useState<{id:string;name:string}[]>([]);
  const [selectedSku, selectSku]=useState("");
  const request = useRef(0);
  const loadingRequest=useRef(0);
  const [optionsOpen, showOptions]=useState(false);
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const stream = useAgentStream();
  const [loadingAi, setLoadingAi] = useState(false);
  const [profitTarget, setProfitTarget] = useState<{sku_code?: string; store_id?: string; as_of?: string} | null>(null);
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [newPayOpen, setNewPayOpen] = useState(false);
  const [payForm, setPayForm] = useState(emptyRequest);
  const [payableOrders, setPayableOrders] = useState<any[]>([]);
  const [cashLedger, setCashLedger] = useState<any>(null);
  const [payError, setPayError] = useState("");
  const [payBusy, setPayBusy] = useState(false);
  const [extraIds, setExtraIds] = useState<string[]>([]);
  const [bankAmount, setBankAmount] = useState("");
  const [payingReq, setPayingReq] = useState<any | null>(null);
  const [bankRef, setBankRef] = useState("");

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
    const seq=++loadingRequest.current;
    setProfitTarget(null);
    request.current++;
    setLoadingAi(false);
    setAiResult(null);
    setLoading(true);
    setErr(null);
    try {
      const [pRes, opRes, sRes, prRes, lRes, cashRes, iRes, fxRes, supRes, ordRes] = await Promise.all([
        apiFetch<any>("/api/finance-rma/profit?days="+filters.days+(filters.date?"&as_of="+filters.date:"")),
        apiFetch<any>("/api/finance-rma/order-profits"),
        apiFetch<{ items: any[] }>("/api/finance-rma/settlements"),
        apiFetch<{ items: any[]; payable_orders?: any[] }>("/api/finance-rma/payment-requests"),
        apiFetch<any>("/api/finance-rma/ledger"),
        apiFetch<any>("/api/finance-rma/cash-ledger"),
        apiFetch<{ disclaimer?: string; items: any[] }>("/api/finance-rma/invoices"),
        apiFetch<{ items: any[] }>("/api/finance-rma/fx-rates"),
        apiFetch<{ items: any[] }>("/api/procurement/suppliers").catch(() => ({ items: [] })),
        canSales
          ? apiFetch<{ items: any[] }>("/api/sales-ads/orders?limit=25").catch(() => ({ items: [] }))
          : Promise.resolve({ items: [] }),
      ]);
      if(seq!==loadingRequest.current) return;
      setProfit(pRes);
      if (!filters.date) setStores(Array.from(new Map<string,{id:string;name:string}>(
        pRes.items.map((r:any)=>[r.store_id,{id:r.store_id,name:r.store_name}])).values()));
      setOrderProfits(opRes);
      setSettlements(sRes.items || []);
      setPayments(prRes.items || []);
      setPayableOrders(prRes.payable_orders || []);
      setCashLedger(cashRes);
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
      if(seq===loadingRequest.current) {
        setProfit(null);
        setErr(e instanceof Error ? e.message : String(e));
      }
    } finally {
      if(seq===loadingRequest.current) setLoading(false);
    }
  }, [canSales,filters.days,filters.date]);

  useEffect(() => {
    setAiResult(null);
    void loadAll();
    return ()=>{ request.current++; loadingRequest.current++; };
  }, [loadAll, userVersion]);

  useEffect(() => {
    if (!deepLink || deepLink.module !== "finance") return;
    if (deepLink.tab === "orders") {
      setTab("orders");
      setOrderQuery(deepLink.refId || "");
      setOrderCurrency(deepLink.scope?.currency || "");
    } else if (deepLink.tab === "invoices") {
      setTab("invoices");
      setInvoicePane(1);
    } else if (deepLink.tab === "fx" || deepLink.tab === "ledger") {
      setTab(deepLink.tab);
      if (deepLink.tab === "ledger") setMode("资金收支");
    } else if (deepLink.tab === "profit" || deepLink.refId?.startsWith("SKU-")) {
      setTab("profit"); selectSku(deepLink.refId || "");
      const store = deepLink.scope?.store_id || "";
      setFilters(old => old.store === store ? old : {...old, store});
      const target=profit?.items.find((r:any)=>r.sku_code===deepLink.refId && (!store || store===r.store_id));
      if(deepLink.scope?.currency || target) choose(deepLink.scope?.currency || target.currency);
    } else if (deepLink.refId?.startsWith("SET-") || deepLink.refId?.startsWith("AD-SET-")) {
      setTab("settlements");
    } else if (deepLink.tab === "payments" || deepLink.refId?.startsWith("REQ-") || deepLink.refId?.startsWith("AP-")) {
      setPayPane(2);
      setTab("payments");
    }
  }, [deepLink,profit]);
  useLinkedRecord(deepLink, ready && !loading);

  function invalidate() {
    setProfitTarget(null);
    request.current++; setAiResult(null); setLoadingAi(false); setErr(null);
  }
  async function runProfitAgent(row?:any) {
    const seq=++request.current;
    setLoadingAi(true); setAiResult(null); setErr(null);
    try {
      const payload=profitPayload({...filters,currency:site,store:row?.store_id||filters.store,
        date:row?.as_of||filters.date||(rows.length===1?rows[0].as_of:"")});
      const result=await stream.run("profit_attribution", {...payload,...(row&&{sku_code:row.sku_code})});
      if(!result.profit_analysis) throw new Error("当前服务尚未加载 Agent 08 自主分析，未展示旧版归因。");
      if(seq===request.current) setAiResult(result);
    } catch (e) {
      if(seq===request.current) setErr(e instanceof Error ? e.message : String(e));
    } finally {
      if(seq===request.current) setLoadingAi(false);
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

  const byOrder = payForm.purpose === "purchase";
  const po = payableOrders.find(o => o.id === payForm.po_id);
  const supplier = suppliers.find(s => s.id === (byOrder ? po?.supplier_id : payForm.supplier_id));
  const amount = Number(payForm.amount);
  const validRequest = /^\d+(\.\d{1,2})?$/.test(payForm.amount) && amount > 0 &&
    (byOrder ? po && amount <= Number(po.remaining) : supplier?.status === "active" && payForm.note.trim().length > 0);

  async function handleCreatePaymentReq() {
    if (!validRequest || payBusy) return;
    setPayBusy(true);
    setPayError("");
    try {
      const res = await apiFetch<any>("/api/finance-rma/payment-requests", {
        method: "POST",
        body: JSON.stringify({
          purpose: payForm.purpose, amount, note: payForm.note.trim(),
          ...(byOrder ? { po_id: po.id } : { supplier_id: supplier.id, currency: supplier.currency }),
        }),
      });
      setNewPayOpen(false);
      setNotice(`已发起请款单 ${res.req_no}，已推送老板终审`);
      await loadAll();
    } catch (e) {
      setPayError(e instanceof Error ? e.message : String(e));
    } finally {
      setPayBusy(false);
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

  const mergeable = payments.filter(p => p.status === "approved_pending_payment" && p.id !== payingReq?.id &&
    p.supplier_id === payingReq?.supplier_id && p.currency === payingReq?.currency);
  const totalCents = [payingReq, ...mergeable.filter(p => extraIds.includes(p.id))]
    .reduce((sum, p) => sum + Math.round(Number(p?.amount || 0) * 100), 0);
  const validWire = !!bankRef.trim() && /^\d+(\.\d{1,2})?$/.test(bankAmount) &&
    Math.round(Number(bankAmount) * 100) === totalCents && totalCents > 0;

  async function handlePaySubmit() {
    if (!payingReq || !validWire || payBusy) return;
    setPayBusy(true);
    setPayError("");
    try {
      const res = await apiFetch<any>(`/api/finance-rma/payment-requests/${payingReq.id}/pay`, {
        method: "POST",
        body: JSON.stringify({ payment_ref: bankRef.trim(), additional_ids: extraIds, total_amount: Number(bankAmount) }),
      });
      setPayingReq(null);
      setNotice(`已登记回执 ${res.payment_ref}，共 ${res.paid_count} 笔，支出 ${fmtMoney(res.paid_total, payingReq.currency)}`);
      await loadAll();
    } catch (e) {
      setPayError(e instanceof Error ? e.message : String(e));
    } finally {
      setPayBusy(false);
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
  const allRows:any[]=profit?.items??[];
  const scoped=allRows.filter(x=>!filters.store||x.store_id===filters.store);
  const sites=Array.from(new Set<string>(scoped.map(x=>x.currency))).sort().reverse();
  const site=sites.includes(choice)?choice:sites[0]||choice;
  const rows=scoped.filter(d=>d.currency===site);
  const totals=filters.store&&rows.length ? Object.fromEntries(
    ["contribution_profit","revenue","ad_spend","cogs","platform_fee","refund"]
      .map(k=>[k,rows.reduce((n,r)=>n+Math.round(r[k]*100),0)/100])) : rows.length?profit?.totals_by_currency[site]:null;
  const focus=rows.find(d=>d.sku_code===selectedSku)||rows[0];
  const partial=rows.some(r=>r.comparable===false);
  const period=Array.from(new Set(rows.map(r=>r.recent_range||profit?.recent_range))).join(" / ");
  const amounts=[totals?.contribution_profit,totals?.revenue,totals?.ad_spend];
  const parts=["profit_delta","revenue_delta","ad_spend_delta"].map(key=>rows.reduce((a,d)=>a+d[key],0));
  const cash = cashLedger?.totals_by_currency?.[site];
  const inflow = Number(cash?.inflow ?? 0), outflow = Number(cash?.outflow ?? 0);
  const net = Number(cash?.net_cash_flow ?? 0);
  const cashTotals = Object.entries(cashLedger?.totals_by_currency ?? {}) as [string, any][];
  const receivables = settlements.filter(s => s.batch_type === "platform_settlement");
  if (!ready) return <DataState title="财务中心" loading={loading} error={err} retry={loadAll}/>;
  return (
    <div className="v214 finance" data-pane={tab}>
      {loading && <div className="workspace-refresh" role="status">正在更新财务中心…</div>}
      <Head title="财务中心" sub={tab==="profit"?"按站点原币核算 · 近 "+filters.days+" 天快照与本轮资金流水分列":"多币种利润核算、平台结算对账、应收应付请款、资金流水、成本分摊与未来汇率锁定 · 本地演示 · "+(profile?.display_name||"")} info={<>
              <p>1. 贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款（严禁等同于最终净利润）。</p>
              <p>2. 未计入项：头程物流费、FBA 长期仓储费、公司人工管理费、税费与汇兑损益。</p>
              <p>3. 严禁跨币种直接相加；请款遵循职责分离：老板终审批准，财务专员登记水单付款。</p>
        <p>资金净流量按原币汇总实际回款、广告扣费、退款与付款。利润桥展示经营损益变动。</p>
      </>} more={<>
          {profit && (
            <CsvExportButton
              filename="finance_sku_profit.csv"
              headers={["SKU", "币种", "净收入", "COGS", "平台费", "广告费", "退款", "贡献利润", "环比变动"]}
              rows={rows.map((x: any) => [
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
        <button className="bi-primary" onClick={()=>setProfitTarget({})} disabled={loadingAi||loading||!rows.length}>✦ Agent 08 分析当前范围</button>
      </Head>
      {profitTarget && <AgentDialog title="Agent 08 · 贡献利润归因" scenario="profit_attribution" busy={loadingAi} onClose={invalidate}>
        <div id="profit-result" className="v214 finance">
          {err && <p role="alert">{err}</p>}
          {!aiResult && !loadingAi ? <DiagnosisStart goal="对比两期贡献利润，核对收入、成本、广告费和退款变化"
            scope={[profitTarget.store_id || filters.store || "授权店铺", site, profitTarget.sku_code || "全部商品", `${filters.days} 天`, profitTarget.as_of || filters.date].filter(Boolean).join(" · ")}
            onStart={()=>void runProfitAgent(profitTarget.sku_code ? profitTarget : undefined)}/> : loadingAi && stream.preview ? stream.preview : <AIPanel
            businessReport title="Agent 08 · SKU 贡献利润分析"
            result={aiResult}
            loading={loadingAi}
            error={null}
          />}
        </div>
      </AgentDialog>}

      {tab!=="profit"&&<div className="d-grid f-metrics">
        <button onClick={()=>setTab("profit")}>历史快照贡献利润（{filters.days}d）<strong>{Object.keys(profit?.totals_by_currency??{}).map(c=>fmtMoney(profit.totals_by_currency[c].contribution_profit,c)).join(" / ")||"—"}</strong><small>各币种独立快照，按交易原币核算</small></button>
        <button onClick={()=>setTab("ledger")}>本轮资金流水净额<strong>{cashTotals.map(([c,t])=>fmtMoney(t.net_cash_flow,c)).join(" / ") || "暂无实际收付"}</strong><small>已入账收支，按币种汇总</small></button>
        <button onClick={()=>setTab("settlements")}>待核结算差异行<strong>{pendingSettlements} 条</strong><small>{settlements.filter(t=>t.status!=="reconciled").map(t=>fmtMoney(t.diff_amount,t.currency)).join(" · ")||"暂无待核差异"}</small></button>
        <button onClick={()=>setTab("payments")}>待审请款 / 待付数<strong>{pendingPayCount} 笔</strong><small>终审与付款分离，登记水单后确认支付</small></button>
      </div>}
      <SubTabs
        active={tab}
        onChange={(next) => {
          invalidate();
          setTab(next);
        }}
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
            <div className="vzFilter"><Switch options={sites} value={site} onChange={c=>{invalidate();choose(c);selectSku("")}}/>
              {period||"当前范围无流水"}
              <button className="v-link" aria-expanded={optionsOpen} onClick={()=>showOptions(v=>!v)}>分析条件与提问 {optionsOpen?"−":"+"}</button>
            </div>
            {optionsOpen&&<ProfitControls stores={stores} value={filters}
              change={v=>{invalidate();setFilters(v);selectSku("")}}/>}
            {!totals ? <p className="p-4 text-sm">{rows.length?"各店截止日不同，请选择店铺或共同截止日。":"当前范围暂无入账流水，请调整店铺或截止日。"}</p> : <>
            <Metrics items={[partial?"已入账小计":"贡献利润","销售收入","广告花费","资金净流量"].map((label,i)=>{
              const diff=parts[i],base=amounts[i]-diff;
              const weights=[[15,12,17,16,12,13,15],[12,14,13,15,15,16,15],[11,14,15,13,14,17,16]];
              return {label,color:[1,0,2,4][i],value:fmtMoney(i===3?net:amounts[i],site),
                sub:i===3?"本轮已入账":partial?"待核对":<Delta value={base>0?diff/base*100:null} bad={i===2}/>,
                data:i===3?[0,inflow,net]:weights[i].map(w=>w*amounts[i]/100),hint:i===3?"本币全部授权店铺实际收付":"期间金额按权重模拟分摊"};
            })}/>
            <div className="vzPair">
              <ChartCard title={(focus?.sku_code||"SKU")+" · 贡献利润桥"} sub={site+" · "+filters.days+" 天对比上期"}
                actions={<button className="v-link" disabled={loadingAi||loading} onClick={()=>setProfitTarget(focus)}>分析此 SKU</button>}>
                {focus&&<ProfitBridge group={{...focus,previous:focus.prev_contribution_profit,current:focus.contribution_profit}}/>}
              </ChartCard>
              <ChartCard title="资金流水" sub={site+" · 全部授权店铺 · 已入账 · 出账以负数展示"}
                actions={<Switch options={["资金收支","费用结构"]} value={mode} onChange={setMode}/>}>
                {mode==="资金收支"?(cash?<Plot kind="cash" labels={["回款入账","付款出账","净流量"]} palette={[1,3,0]}
                  rows={["回款入账","付款出账","净流量"].map((name,i)=>{
                    const n=[inflow,-outflow,net][i];
                    return {name,v:[n],color:[1,3,0][i],hint:name+" · "+fmtMoney(n,site)};
                  })}/>:<div className="vzEmpty">本轮暂无已入账资金收支，确认平台回款或登记付款后自动更新</div>):<Ring center={site} caption="费用结构" items={["采购成本","平台费用","广告支出","退款"].map((label,i)=>({label,value:totals[["cogs","platform_fee","ad_spend","refund"][i]]}))}/>}
              </ChartCard>
            </div>
            <details className="vzDetail"><summary>核对{site} 收支与费用构成 · {focus?.sku_code} 利润桥</summary>
              <p>{profit.formula}。未计入 {profit.excluded_items?.join("、")}。</p>
              {focus&&<p>上期 {fmtMoney(focus.prev_contribution_profit,site)} · 本期 {fmtMoney(focus.contribution_profit,site)} · {focus.comparable?"净变动 "+fmtMoney(focus.profit_delta,site):"待核对"}</p>}
            </details>
            </>}
          </div>

          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-semibold text-[#171826]">SKU 贡献利润核算表（{period||"暂无数据"}）</span>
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
                  {rows.map((x: any) => (
                    <tr key={[x.store_id,x.sku_code,x.currency].join(":")} className="hover:bg-slate-50/70">
                      <td className="px-4 py-3">
                        <CopyCode text={x.sku_code} />
                        <div className="mt-0.5 text-[11px] text-[#64748B]">{x.store_name} · {x.sku_title}</div>
                        <button className="v-link" disabled={loadingAi||loading} onClick={()=>setProfitTarget(x)}>分析本行</button>
                      </td>
                      <td className="px-4 py-3 font-mono">{x.currency}</td>
                      <td className="px-4 py-3 text-right tabular-nums">{x.revenue.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right tabular-nums">{x.cogs.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right tabular-nums">{x.platform_fee.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right tabular-nums text-amber-700">{x.ad_spend.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right tabular-nums text-rose-600">{x.refund.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right font-bold text-[#171826] tabular-nums">
                        {x.comparable?x.contribution_profit.toFixed(2)+" ("+(x.contribution_margin_pct==null?"—":x.contribution_margin_pct+"%")+")":"已入账小计 "+x.contribution_profit.toFixed(2)}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <Badge tone={x.profit_delta < 0 ? "rose" : "emerald"}>
                          {!x.comparable?"待核":x.profit_delta >= 0 ? `+${x.profit_delta.toFixed(2)}` : x.profit_delta.toFixed(2)}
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
                  <tr key={s.id} data-erp-ref={s.batch_no} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <CopyCode text={s.batch_no} />
                      <div className="mt-0.5 text-[11px] text-[#64748B]">{s.batch_type === "ad_billing" ? "广告扣费" : "平台回款"}</div>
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
                        {s.status !== "reconciled" && (s.batch_type !== "ad_billing" || !profile || ["finance", "admin"].includes(profile.role)) && (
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
        <div className="d-chips">{["应收管理（平台回款）","应付管理（采购与争议挂起）","请款池（审批与实际付款分离）"].map((t,i)=><button key={t} aria-pressed={i===payPane} onClick={()=>setPayPane(i)}>{t} · {i===0?receivables.length:i===1?pendingPayCount:payments.length}</button>)}</div>
        {payPane===0?<Card><CardHeader>应收管理 · 平台回款</CardHeader><ResponsiveTable><thead><tr><th>批次</th><th>系统应收</th><th>实结</th><th>差异</th><th>操作</th></tr></thead><tbody>{receivables.map(s=><tr key={s.id}><td>{s.batch_no}</td><td>{fmtMoney(s.expected_amount,s.currency)}</td><td>{fmtMoney(s.settled_amount,s.currency)}</td><td>{fmtMoney(s.diff_amount,s.currency)}</td><td><button className="v-link" onClick={()=>setTab("settlements")}>平台对账</button></td></tr>)}</tbody></ResponsiveTable></Card>:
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
              <Button size="sm" onClick={() => { setPayForm(emptyRequest); setPayError(""); setNewPayOpen(true); }}>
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
                  <tr key={p.id} data-erp-ref={p.req_no} className="hover:bg-slate-50/70">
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
                              setPayError("");
                              setBankRef("");
                              setExtraIds([]);
                              setBankAmount(Number(p.amount).toFixed(2));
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

      {tab === "ledger" && cashLedger && (
        <Card>
          <CardHeader>实际资金流水 · 按原币核算</CardHeader>
          <CardContent>
            <div className="d-note">{cashLedger.notice}</div>
            {!cashTotals.length ? <p className="p-4">暂无实际收付</p> : <>
              <ResponsiveTable>
                <thead><tr><th>币种</th><th>入账</th><th>出账</th><th>资金净流量</th></tr></thead>
                <tbody>{cashTotals.map(([c, t]) => <tr key={c}>
                  <td>{c}</td><td>{fmtMoney(t.inflow, c)}</td><td>{fmtMoney(t.outflow, c)}</td>
                  <td className="font-semibold">{fmtMoney(t.net_cash_flow, c)}</td>
                </tr>)}</tbody>
              </ResponsiveTable>
              <ResponsiveTable>
                <thead><tr><th>入账日</th><th>流水号</th><th>类别</th><th>关联单据</th>
                  <th>对方</th><th>银行回执</th><th>收支金额</th></tr></thead>
                <tbody>{cashLedger.items.map((tx: any) => <tr key={tx.id} data-erp-ref={tx.entry_no}>
                  <td>{tx.entry_date}</td><td><CopyCode text={tx.entry_no} /></td>
                  <td>{cashLabels[tx.category] ?? tx.category}</td><td>{tx.ref_id}</td>
                  <td>{tx.counterparty || "—"}</td><td>{tx.payment_ref || "—"}</td>
                  <td className={tx.direction === "outflow" ? "text-rose-700" : "text-emerald-700"}>
                    {tx.direction === "outflow" ? "−" : "+"}{fmtMoney(tx.amount, tx.currency)}
                  </td>
                </tr>)}</tbody>
              </ResponsiveTable>
            </>}
          </CardContent>
        </Card>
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
                  <tr key={inv.id} data-erp-ref={inv.invoice_no}>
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
                  <tr key={fx.id} data-erp-ref={fx.version_no}>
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
        <AccessibleModal title="发起供应商请款" onClose={() => { if (!payBusy) setNewPayOpen(false); }}
          maxWidth="max-w-md" footer={<>
            <Button variant="outline" disabled={payBusy} onClick={() => setNewPayOpen(false)}>取消</Button>
            <Button disabled={payBusy || !validRequest} onClick={() => void handleCreatePaymentReq()}>提交老板终审</Button>
          </>}>
          <div className="space-y-3 text-sm">
            <label className="block">请款用途
              <select className={erpSelectClass} value={payForm.purpose} onChange={e => {
                setPayForm({ ...emptyRequest, purpose: e.target.value }); setPayError("");
              }}>
                <option value="purchase">按采购单请款</option>
                <option value="advance">独立预付款</option>
                <option value="other">其他独立款项</option>
              </select>
            </label>
            {byOrder ? <>
              <label className="block">关联采购单
                <select className={erpSelectClass} value={payForm.po_id}
                  onChange={e => setPayForm({ ...payForm, po_id: e.target.value, amount: "" })}>
                  <option value="">{payableOrders.length ? "请选择采购单" : "暂无可请款采购单"}</option>
                  {payableOrders.map(o => <option key={o.id} value={o.id}>
                    {o.po_no} · 可请款 {fmtMoney(o.remaining, o.currency)}
                  </option>)}
                </select>
              </label>
              {po && <p className="d-note">{supplier?.name || po.supplier_id} · 剩余可请款 {fmtMoney(po.remaining, po.currency)}</p>}
            </> : <>
              <label className="block">收款供应商
                <select className={erpSelectClass} value={payForm.supplier_id}
                  onChange={e => setPayForm({ ...payForm, supplier_id: e.target.value, amount: "" })}>
                  <option value="">请选择供应商</option>
                  {suppliers.filter(s => s.status === "active").map(s =>
                    <option key={s.id} value={s.id}>{s.name} ({s.currency})</option>)}
                </select>
              </label>
              <p className="d-note">独立款项须说明原因并提交老板终审。采购单货款请关联原单。</p>
            </>}
            <label className="block">请款金额 {byOrder ? po?.currency : supplier?.currency}
              <input type="number" min="0.01" step="0.01" max={byOrder ? po?.remaining : undefined}
                value={payForm.amount} onChange={e => setPayForm({ ...payForm, amount: e.target.value })}
                className={erpInputClass} />
            </label>
            {po && amount > Number(po.remaining) && <p role="alert" className="text-rose-700">金额超过采购单可请款余额</p>}
            <label className="block">用途说明 {byOrder ? "（选填）" : "（必填）"}
              <input className={erpInputClass} maxLength={240} value={payForm.note}
                onChange={e => setPayForm({ ...payForm, note: e.target.value })} />
            </label>
            {payError && <p role="alert" className="text-rose-700">{payError}</p>}
          </div>
        </AccessibleModal>
      )}

      {payingReq && (
        <AccessibleModal title={`登记付款银行水单 · ${payingReq.req_no}`}
          subtitle={`${payingReq.supplier_name} · 本单 ${fmtMoney(payingReq.amount, payingReq.currency)}`}
          onClose={() => { if (!payBusy) setPayingReq(null); }} maxWidth="max-w-md" footer={<>
            <Button variant="outline" disabled={payBusy} onClick={() => setPayingReq(null)}>取消</Button>
            <Button disabled={payBusy || !validWire} onClick={() => void handlePaySubmit()}>确认付款过账</Button>
          </>}>
          <div className="space-y-3 text-sm">
            {mergeable.length > 0 && <fieldset>
              <legend>合并同一笔转账中的其他请款（可选）</legend>
              {mergeable.map(p => <label key={p.id} className="flex items-center gap-2 py-1">
                <input type="checkbox" checked={extraIds.includes(p.id)}
                  disabled={extraIds.length >= 49 && !extraIds.includes(p.id)}
                  onChange={e => {
                    setExtraIds(e.target.checked ? [...extraIds, p.id] : extraIds.filter(id => id !== p.id));
                    setBankAmount("");
                  }} />
                {p.req_no} · {p.po_no || "独立请款"} · {fmtMoney(p.amount, p.currency)}
              </label>)}
            </fieldset>}
            <p className="d-note">共 {1 + extraIds.length} 笔，应付 {fmtMoney(totalCents / 100, payingReq.currency)}。每张回执仅登记一次。</p>
            <label className="block">银行付款回执号
              <input value={bankRef} maxLength={80} onChange={e => setBankRef(e.target.value)} className={erpInputClass}/>
            </label>
            <label className="block">回执总金额 {payingReq.currency}
              <input type="number" min="0.01" step="0.01" value={bankAmount}
                onChange={e => setBankAmount(e.target.value)} className={erpInputClass}/>
            </label>
            {bankAmount && Math.round(Number(bankAmount) * 100) !== totalCents &&
              <p role="alert" className="text-rose-700">回执金额与所选请款合计不符</p>}
            {payError && <p role="alert" className="text-rose-700">{payError}</p>}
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
