import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  FileSpreadsheet,
  FileText,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sparkles,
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
  KpiCard,
  ScopePopover,
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { HorizontalCompareChart } from "@/components/ui/charts";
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
  const [loading, setLoading] = useState(false);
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

  const usd = profit?.totals_by_currency?.USD;
  const gbp = profit?.totals_by_currency?.GBP;
  const pendingSettlements = settlements.filter((s) => s.status !== "reconciled").length;
  const pendingPayCount = payments.filter((p) => p.status !== "paid" && p.status !== "rejected").length;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-bold text-[#171826]">财务中心 · 多币种贡献利润与业财内控</h1>
            <Badge tone="amber">演示数据</Badge>
            <ScopePopover title="财务核算公式与审批职责分离红线">
              <p>1. 贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款（严禁等同于最终净利润）。</p>
              <p>2. 未计入项：头程物流费、FBA 长期仓储费、公司人工管理费、税费与汇兑损益。</p>
              <p>3. 严禁跨币种直接相加；请款遵循职责分离：老板终审批准，财务专员登记水单付款。</p>
            </ScopePopover>
          </div>
          <p className="mt-1 text-xs text-[#64748B]">
            覆盖 SKU/订单利润、平台结算对账、请款审批职责分离、资金流水、模拟商业发票与未来汇率版本治理
          </p>
        </div>

        {/* V2.14 §四.1: Secondary Outline Export + Primary Solid Agent 08 */}
        <div className="flex flex-wrap items-center gap-2">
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
          <Button size="sm" onClick={() => void runProfitAgent()} disabled={loadingAi}>
            <Sparkles className="h-3.5 w-3.5" />
            ✦ Agent 08 利润归因 (P0)
          </Button>
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard
          label="USD 贡献利润（近 7 天）"
          value={usd ? fmtMoney(usd.contribution_profit, "USD") : "—"}
          sub={usd ? `净收入 ${fmtMoney(usd.revenue, "USD")}` : "无美站权限"}
          badge="非最终净利"
          badgeTone="indigo"
          accent="indigo"
        />
        <KpiCard
          label="GBP 贡献利润（近 7 天）"
          value={gbp ? fmtMoney(gbp.contribution_profit, "GBP") : "—"}
          sub={gbp ? `净收入 ${fmtMoney(gbp.revenue, "GBP")}` : "无英站权限"}
          badge="原币隔离"
          badgeTone="sky"
        />
        <KpiCard
          label="待核销平台/广告结算单"
          value={`${pendingSettlements} 批`}
          sub="含迟到 18h 与 $5.50 跨期差异"
          badge={pendingSettlements > 0 ? "待对账" : "已全部平账"}
          badgeTone={pendingSettlements > 0 ? "amber" : "emerald"}
          onClick={() => setTab("settlements")}
        />
        <KpiCard
          label="在途应付请款流程"
          value={`${pendingPayCount} 笔`}
          sub="终审与付款登记强制分离"
          badge="内控合规"
          badgeTone="emerald"
          onClick={() => setTab("payments")}
        />
      </div>

      {(aiResult || loadingAi) && (
        <AIPanel title="Agent 08 · SKU 贡献利润下滑多因子归因 (P0)" result={aiResult} loading={loadingAi} error={null} />
      )}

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
          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-sm font-semibold text-[#171826]">SKU 贡献利润与广告/退款损耗对比图</div>
                <div className="text-xs text-[#64748B]">{profit.formula}</div>
              </div>
              <Badge tone="amber">未计入：{profit.excluded_items.join("、")}</Badge>
            </CardHeader>
            <CardContent>
              <HorizontalCompareChart
                primaryLegend="本期贡献利润"
                secondaryLegend="广告费 + 退款损耗"
                rows={profit.items.map((x: any) => ({
                  id: `${x.sku_code}-${x.currency}`,
                  label: `${x.sku_code} (${x.currency})`,
                  subLabel: x.sku_title,
                  primary: x.contribution_profit,
                  secondary: Number((x.ad_spend + x.refund).toFixed(2)),
                  unit: ` ${x.currency}`,
                  status: x.profit_delta < 0 ? "danger" : "ok",
                  note: `利润率 ${x.contribution_margin_pct}% · 环比 ${x.profit_delta >= 0 ? `+${x.profit_delta}` : x.profit_delta}`,
                }))}
              />
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-semibold text-[#171826]">SKU 贡献利润核算表（{profit.recent_range}）</span>
              <span className="text-xs text-[#64748B]">{profit.notice}</span>
            </CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <table className="w-full min-w-[780px] text-left text-xs">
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
              </table>
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "orders" && orderProfits && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-sm font-semibold text-[#171826]">订单级毛利与退款追溯明细</span>
            <span className="text-xs text-[#64748B]">{orderProfits.notice}</span>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[760px] text-left text-xs">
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
                {(orderProfits.items || []).slice(0, 40).map((row: any, i: number) => (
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
            </table>
          </CardContent>
        </Card>
      )}

      {tab === "settlements" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">Amazon 平台周结算与广告扣款对账批次</span>
            <Badge tone="indigo">{canBook ? "可确认对账核销" : "管理层只读督办视图"}</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[780px] text-left text-xs">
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
            </table>
          </CardContent>
        </Card>
      )}

      {tab === "payments" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold text-[#171826]">采购应付请款台（审批与出纳付款职责分离）</div>
              <div className="text-xs text-[#64748B]">
                财务发起请款 → 老板 (`boss`) 终审批准为 `approved_pending_payment`（老板直接付款将被 403 拦截）→ 财务登记水单付款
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
            <table className="w-full min-w-[780px] text-left text-xs">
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
                {payments.map((p) => (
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
            </table>
          </CardContent>
        </Card>
      )}

      {tab === "ledger" && ledger && (
        <div className="space-y-4">
          <div className="grid gap-4 md:grid-cols-2">
            {Object.entries((ledger.totals_by_currency || {}) as Record<string, any>).map(([curr, t]) => (
              <Card key={curr}>
                <CardHeader className="flex items-center justify-between">
                  <span className="text-sm font-bold text-[#171826]">原币总账汇总 · {curr}</span>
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
              <table className="w-full text-left text-xs">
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
              </table>
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "invoices" && (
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
            <table className="w-full text-left text-xs">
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
            </table>
          </CardContent>
        </Card>
      )}

      {tab === "fx" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold text-[#171826]">多币种汇率版本管理（严禁追溯篡改历史订单）</div>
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
            <table className="w-full text-left text-xs">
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
            </table>
          </CardContent>
        </Card>
      )}

      {/* Modals */}
      {newPayOpen && (
        <AccessibleModal title="发起供应商应付请款申请" onClose={() => setNewPayOpen(false)} maxWidth="max-w-md">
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
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setNewPayOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreatePaymentReq()}>提交老板终审</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {payingReq && (
        <AccessibleModal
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
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setPayingReq(null)}>
                取消
              </Button>
              <Button onClick={() => void handlePaySubmit()}>确认付款过账</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {newInvOpen && (
        <AccessibleModal title="按订单开具模拟商业发票草稿" onClose={() => setNewInvOpen(false)} maxWidth="max-w-md">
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
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setNewInvOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateInvoice()}>生成发票草稿</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {newFxOpen && (
        <AccessibleModal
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
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setNewFxOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateFx()}>发布汇率版本</Button>
            </div>
          </div>
        </AccessibleModal>
      )}
    </div>
  );
}
