import { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Link2,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Star,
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
  PillSwitch,
  ScopePopover,
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { DonutBreakdownChart, HorizontalCompareChart } from "@/components/ui/charts";
import { AIPanel } from "@/components/ai/AIPanel";

type RmaTab = "returns" | "refunds" | "tickets" | "reviews";

const REASON_LABELS: Record<string, string> = {
  size_mismatch: "尺寸不符 (size_mismatch)",
  quality_defect: "质量瑕疵 (quality_defect)",
  packaging_damaged: "外箱破损 (packaging_damaged)",
  not_as_described: "与描述不符 (not_as_described)",
  buyer_remorse: "买家无理由退回 (buyer_remorse)",
  unclassified: "待归类原因",
};

export function RmaWorkspace({
  userVersion,
  profile,
  deepLink,
}: {
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  const canOps = !profile || profile.role === "admin" || profile.allowed_actions.includes("ops");
  const canRefund = !profile || profile.role === "admin" || profile.allowed_actions.includes("refund");
  const canDecideRefund =
    canRefund || Boolean(profile?.allowed_actions.includes("final"));
  const canApply = canOps || canRefund;
  const canWarehouseQc = !profile || ["admin", "warehouse"].includes(profile.role);

  const [tab, setTab] = useState<RmaTab>("returns");
  const [overview, setOverview] = useState<any | null>(null);
  const [returns, setReturns] = useState<any[]>([]);
  const [refunds, setRefunds] = useState<any[]>([]);
  const [tickets, setTickets] = useState<any[]>([]);
  const [reviews, setReviews] = useState<any[]>([]);
  const [orders, setOrders] = useState<any[]>([]);

  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [newReturnOpen, setNewReturnOpen] = useState(false);
  const [retForm, setRetForm] = useState({
    order_id: "",
    sku_id: "",
    requested_qty: "1",
    reason_category: "size_mismatch",
    customer_comment: "桌面隔层尺寸偏窄，申请退货",
  });
  const [retSummary, setRetSummary] = useState<any | null>(null);

  // DESIGN.md Refund Modal State
  const [refundModalOpen, setRefundModalOpen] = useState(false);
  const [rfOrderId, setRfOrderId] = useState("");
  const [rfSummary, setRfSummary] = useState<any | null>(null);
  const [rfType, setRfType] = useState<"return_refund" | "refund_only_exception">("refund_only_exception");
  const [rfReturnId, setRfReturnId] = useState("");
  const [rfSkuId, setRfSkuId] = useState("");
  const [rfAmount, setRfAmount] = useState("");
  const [rfReason, setRfReason] = useState("");
  const [rfRequestKey, setRfRequestKey] = useState("");
  const [rfSubmitting, setRfSubmitting] = useState(false);
  const [rfFieldErr, setRfFieldErr] = useState<string | null>(null);

  const [bindingTicket, setBindingTicket] = useState<any | null>(null);
  const [bindOrderId, setBindOrderId] = useState("");

  const canSales = !profile || profile.allowed_modules.includes("sales");

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const [ovRes, retRes, refRes, tktRes, revRes, ordRes] = await Promise.all([
        apiFetch<any>("/api/finance-rma/aftersales-overview"),
        apiFetch<{ items: any[] }>("/api/finance-rma/returns"),
        apiFetch<{ items: any[] }>("/api/finance-rma/refunds"),
        apiFetch<{ items: any[] }>("/api/finance-rma/tickets"),
        apiFetch<{ items: any[] }>("/api/finance-rma/reviews"),
        canSales
          ? apiFetch<{ items: any[] }>("/api/sales-ads/orders?limit=40").catch(() => ({ items: [] }))
          : Promise.resolve({ items: [] }),
      ]);
      setOverview(ovRes);
      setReturns(retRes.items || []);
      setRefunds(refRes.items || []);
      setTickets(tktRes.items || []);
      setReviews(revRes.items || []);
      const fallbackOrders = Array.from(
        new Map(
          (retRes.items || []).map((r: any) => [
            r.order_id,
            { id: r.order_id, order_no: r.order_id, store_code: r.store_id, store_id: r.store_id, status: "shipped", total_amount: 29.99, currency: r.store_id === "store-amz-uk" ? "GBP" : "USD" },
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
    if (!deepLink || deepLink.module !== "rma") return;
    if (deepLink.refId?.startsWith("TKT-")) setTab("tickets");
    else if (deepLink.refId?.startsWith("RF-") || deepLink.refId?.startsWith("rf-")) setTab("refunds");
    else if (deepLink.refId?.startsWith("RMA-")) setTab("returns");
  }, [deepLink]);

  async function loadOrderRefundable(orderId: string, forReturn = false) {
    if (!orderId) return;
    try {
      const sum = await apiFetch<any>(`/api/finance-rma/orders/${orderId}/refundable-summary`);
      if (forReturn) {
        setRetSummary(sum);
        if (sum.items?.[0]) {
          setRetForm((prev) => ({ ...prev, order_id: orderId, sku_id: sum.items[0].sku_id }));
        }
      } else {
        setRfSummary(sum);
        setRfOrderId(orderId);
        setRfSkuId(sum.items?.[0]?.sku_id || "");
        const matchedRet = returns.find((r) => r.order_id === orderId && r.status === "received");
        setRfReturnId(matchedRet?.id || "");
        setRfAmount(String(Number(sum.remaining_refundable || 0).toFixed(2)));
        setRfReason("");
        setRfFieldErr(null);
        setRfRequestKey(`rf-${sum.order_no}-${Date.now().toString().slice(-5)}`);
      }
    } catch (e) {
      setRfFieldErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function runRmaAgent() {
    setLoadingAi(true);
    setErr(null);
    try {
      setAiResult(await runAIScenario("return_insights"));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  async function handleCreateReturn() {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/finance-rma/returns", {
        method: "POST",
        body: JSON.stringify({
          order_id: retForm.order_id,
          sku_id: retForm.sku_id,
          requested_qty: Number(retForm.requested_qty),
          reason_category: retForm.reason_category,
          customer_comment: retForm.customer_comment,
        }),
      });
      setNewReturnOpen(false);
      setNotice(`已发起退货申请单 ${res.return_no}`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleAuthorizeReturn(retId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/returns/${retId}/authorize`, { method: "POST" });
      setNotice(`退货单 ${res.return_no} 已审批授权，已自动推送仓库主管待清点交接项`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleQuickWarehouseQc(ret: any) {
    setErr(null);
    setNotice(null);
    try {
      const rem = Math.max(1, ret.requested_qty - ret.received_qty);
      await apiFetch(`/api/finance-rma/returns/${ret.id}/qc-receive`, {
        method: "POST",
        body: JSON.stringify({
          sellable_qty: rem,
          damaged_qty: 0,
          request_key: `rma-finqc-${ret.return_no}-${Date.now().toString().slice(-5)}`,
        }),
      });
      setNotice(`退货单 ${ret.return_no} 已完成质检收货入库，并交接财务复核退款`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleSubmitRefund() {
    if (!rfSummary || rfSubmitting) return;
    const amt = Number(rfAmount);
    const remaining = Number(rfSummary.remaining_refundable || 0);
    if (!Number.isFinite(amt) || amt <= 0) {
      setRfFieldErr("请输入大于 0 的有效退款金额");
      return;
    }
    if (amt > remaining + 1e-6) {
      setRfFieldErr(
        `超出可退余额 ${rfSummary.currency} ${(amt - remaining).toFixed(2)}，最多可退 ${rfSummary.currency} ${remaining.toFixed(2)}`,
      );
      return;
    }
    if (rfType === "refund_only_exception" && !rfReason.trim()) {
      setRfFieldErr("例外仅退款必须填写凭证与原因");
      return;
    }
    setRfSubmitting(true);
    setRfFieldErr(null);
    try {
      const res = await apiFetch<any>("/api/finance-rma/refunds", {
        method: "POST",
        body: JSON.stringify({
          order_id: rfOrderId,
          sku_id: rfSkuId,
          refund_type: rfType,
          return_id: rfType === "return_refund" ? rfReturnId || null : null,
          amount: amt,
          currency: rfSummary.currency,
          reason: rfReason,
          request_key: rfRequestKey.trim(),
        }),
      });
      setRefundModalOpen(false);
      setNotice(`退款审批单 ${res.refund_no} 已提交（在审占额已实时锁定，防止并发超额退款）`);
      setTab("refunds");
      await loadAll();
    } catch (e) {
      setRfFieldErr(e instanceof Error ? e.message : String(e));
    } finally {
      setRfSubmitting(false);
    }
  }

  async function handleRefundDecision(rfId: string, approved: boolean) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/refunds/${rfId}/decide`, {
        method: "POST",
        body: JSON.stringify({ approved }),
      });
      setNotice(
        approved
          ? `退款单 ${res.refund_no} 已审批通过，待财务确认模拟退款过账`
          : `退款单 ${res.refund_no} 已驳回，原订单在审占额已释放恢复`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleConfirmRefund(rfId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/refunds/${rfId}/confirm`, { method: "POST" });
      setNotice(
        res.idempotent_replay
          ? `退款单 ${res.refund_no} 已入账（幂等重放保护，未重复写入资金流水）`
          : `退款单 ${res.refund_no} 已确认模拟退款并单次记入财务流水，SKU 贡献利润已同步扣减`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleBindTicketOrder() {
    if (!bindingTicket || !bindOrderId) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/tickets/${bindingTicket.id}/bind-order`, {
        method: "POST",
        body: JSON.stringify({ order_id: bindOrderId }),
      });
      setBindingTicket(null);
      setNotice(`无单包裹工单 ${res.ticket_no} 已成功绑定订单`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleResolveTicket(ticketId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/tickets/${ticketId}/resolve`, { method: "POST" });
      setNotice(`客服工单 ${res.ticket_no} 已办结，顶栏对应待办已同步消解`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  const reasonCounts = (overview?.reason_counts || {}) as Record<string, number>;
  const statusCounts = (overview?.status_counts || {}) as Record<string, number>;

  const shippedOrders = orders.filter((o) => ["paid", "partially_shipped", "shipped"].includes(o.status));
  const openTicketsCount = tickets.filter((t) => t.status !== "resolved").length;

  // Live over-refund validation per DESIGN.md
  const typedAmt = Number(rfAmount);
  const remainingAmt = Number(rfSummary?.remaining_refundable ?? 0);
  const overDiff = Number.isFinite(typedAmt) && rfSummary ? typedAmt - remainingAmt : 0;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-bold text-[#171826]">售后中心 · RMA 逆向质检、工单取证与退款内控</h1>
            <Badge tone="amber">演示数据</Badge>
            <ScopePopover title="退货隔离与订单共享退款上限规则">
              <p>1. 普通退货未收货质检前严禁申请退款；次品进入 `damaged` 隔离池，绝不混入可用库存。</p>
              <p>2. 同一张订单的普通退货退款与仅退款共享 `原收 - 已退 - 在审占额` 上限，实时拦截超退。</p>
              <p>3. 财务审批并确认模拟退款后，单次幂等写入资金流水并联动扣减 SKU 贡献利润。</p>
            </ScopePopover>
          </div>
          <p className="mt-1 text-xs text-[#64748B]">
            串联客诉工单、退货授权、仓库良品/次品隔离、订单可退余额重算与财务退款终审
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <CsvExportButton
            filename="rma_returns.csv"
            headers={["退货单号", "订单ID", "SKU", "申请数量", "已收数量", "良品", "次品", "原因分类", "状态"]}
            rows={returns.map((r) => [
              r.return_no,
              r.order_id,
              r.sku_code,
              r.requested_qty,
              r.received_qty,
              r.qc_sellable_qty,
              r.qc_damaged_qty,
              r.reason_category,
              r.status,
            ])}
          />
          {canApply && (
            <>
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  const firstOrd = shippedOrders.find((o) => o.items?.some((i: any) => i.shipped_qty > 0)) || shippedOrders[0];
                  setNewReturnOpen(true);
                  if (firstOrd) void loadOrderRefundable(firstOrd.id, true);
                }}
              >
                <Plus className="h-3.5 w-3.5" />
                发起退货申请
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  const defaultOrd = shippedOrders[0];
                  setRefundModalOpen(true);
                  if (defaultOrd) void loadOrderRefundable(defaultOrd.id, false);
                }}
              >
                申请仅退款（例外路径）
              </Button>
            </>
          )}
          <Button size="sm" onClick={() => void runRmaAgent()} disabled={loadingAi}>
            <Sparkles className="h-3.5 w-3.5" />
            运行 Agent 09 · 退货原因聚类洞察
          </Button>
        </div>
      </div>

      {/* V2.14 §四.4: 7-Col Return Reason Horizontal Bar + 5-Col Ticket & RMA Status Ring Chart */}
      <div className="grid gap-4 lg:grid-cols-12">
        <Card className="lg:col-span-7">
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">退货与客诉根因分布（按授权站点统计）</span>
            <Badge tone="indigo">联动商品文案与包装改进</Badge>
          </CardHeader>
          <CardContent>
            <HorizontalCompareChart
              primaryLegend="退货单笔数"
              rows={Object.entries(reasonCounts).map(([reason, cnt]) => ({
                id: reason,
                label: REASON_LABELS[reason] || reason,
                primary: cnt,
                unit: " 单",
                status: reason === "size_mismatch" || reason === "quality_defect" ? "danger" : "warn",
              }))}
            />
          </CardContent>
        </Card>

        <Card className="lg:col-span-5">
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">工单与 RMA 状态分布</span>
            <Button size="sm" variant="ghost" onClick={() => void loadAll()} disabled={loading}>
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            </Button>
          </CardHeader>
          <CardContent>
            <DonutBreakdownChart
              centerTitle="售后总单量"
              unit="单"
              slices={Object.entries(statusCounts).map(([st, cnt], idx) => ({
                label: st,
                value: cnt,
                color: ["#4F46E5", "#F59E0B", "#10B981", "#E11D48", "#0EA5E9", "#64748B"][idx % 6],
              }))}
            />
          </CardContent>
        </Card>
      </div>

      {(aiResult || loadingAi) && (
        <AIPanel title="Agent 09 · 售后退货高频原因聚类与改进建议" result={aiResult} loading={loadingAi} error={null} />
      )}

      <SubTabs
        active={tab}
        onChange={setTab}
        ariaLabel="售后中心子页签"
        tabs={[
          { key: "returns", label: "退货单管理 (RMA)", badge: returns.length },
          {
            key: "refunds",
            label: "退款审批与记账",
            badge: refunds.filter((r) => r.status !== "refunded" && r.status !== "rejected").length || undefined,
          },
          { key: "tickets", label: "客服工单与邮件", badge: openTicketsCount || undefined, alert: openTicketsCount > 0 },
          { key: "reviews", label: "授权站点评论", badge: reviews.length },
        ]}
      />

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {tab === "returns" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">退货单作业台（次品严格隔离，不展示无权禁用按钮）</span>
            <Badge tone="sky">质检入库后方可申请普通退货退款</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[820px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">退货单号</th>
                  <th className="px-4 py-2.5">SKU / 退回仓</th>
                  <th className="px-4 py-2.5 text-right">申请 / 已收</th>
                  <th className="px-4 py-2.5 text-right">良品 / 次品隔离</th>
                  <th className="px-4 py-2.5">原因与买家原话</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5 text-right">岗位可执行操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {returns.map((r) => (
                  <tr key={r.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <CopyCode text={r.return_no} />
                    </td>
                    <td className="px-4 py-3 font-mono">
                      {r.sku_code} <span className="text-[#64748B]">@ {r.warehouse_id || "wh-sz-cn"}</span>
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums">
                      {r.requested_qty} / <b>{r.received_qty}</b>
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums">
                      <span className="text-emerald-700 font-semibold">{r.qc_sellable_qty}</span> /{" "}
                      <span className="text-rose-600 font-semibold">{r.qc_damaged_qty}</span>
                    </td>
                    <td className="px-4 py-3">
                      <Badge tone="amber">{r.reason_category}</Badge>
                      <div className="mt-1 text-[#64748B]">{r.customer_comment}</div>
                    </td>
                    <td className="px-4 py-3">
                      <Badge
                        tone={
                          r.status === "received" ? "emerald" : r.status === "authorized" ? "indigo" : "amber"
                        }
                      >
                        {r.status}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        {r.status === "requested" && canOps && (
                          <Button size="sm" variant="outline" onClick={() => void handleAuthorizeReturn(r.id)}>
                            授权退货
                          </Button>
                        )}
                        {r.status === "authorized" &&
                          (canWarehouseQc ? (
                            <Button size="sm" onClick={() => void handleQuickWarehouseQc(r)}>
                              质检入库
                            </Button>
                          ) : (
                            <Badge tone="slate">待仓库质检</Badge>
                          ))}
                        {r.status === "received" && canApply && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              setRefundModalOpen(true);
                              setRfType("return_refund");
                              void loadOrderRefundable(r.order_id, false).then(() => setRfReturnId(r.id));
                            }}
                          >
                            发起退货退款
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

      {tab === "refunds" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">退款审批与模拟入账队列（仅展示当前岗位有权执行的操作）</span>
            <Badge tone="indigo">单次幂等写入资金流水</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[780px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">退款单号 / 类型</th>
                  <th className="px-4 py-2.5">原订单 / SKU</th>
                  <th className="px-4 py-2.5 text-right">退款金额 (原币)</th>
                  <th className="px-4 py-2.5">原因说明</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {refunds.map((rf) => (
                  <tr key={rf.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <CopyCode text={rf.refund_no} />
                      <div className="mt-0.5 text-[11px] text-[#64748B]">{rf.refund_type}</div>
                    </td>
                    <td className="px-4 py-3 font-mono">
                      {rf.order_id} · <span className="font-semibold text-indigo-700">{rf.sku_code}</span>
                    </td>
                    <td className="px-4 py-3 text-right font-bold text-rose-600 tabular-nums">
                      {fmtMoney(rf.amount, rf.currency)}
                    </td>
                    <td className="px-4 py-3 text-[#64748B]">{rf.reason || "退货质检后退款"}</td>
                    <td className="px-4 py-3">
                      <Badge
                        tone={
                          rf.status === "refunded"
                            ? "emerald"
                            : rf.status === "rejected"
                              ? "rose"
                              : rf.status === "approved"
                                ? "indigo"
                                : "amber"
                        }
                      >
                        {rf.status}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        {rf.status === "requested" && canDecideRefund && (
                          <>
                            <Button size="sm" onClick={() => void handleRefundDecision(rf.id, true)}>
                              <ShieldCheck className="h-3.5 w-3.5" />
                              批准
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => void handleRefundDecision(rf.id, false)}>
                              驳回
                            </Button>
                          </>
                        )}
                        {rf.status === "approved" && canRefund && (
                          <Button size="sm" onClick={() => void handleConfirmRefund(rf.id)}>
                            确认模拟退款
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

      {tab === "tickets" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">买家客服工单与无单退件取证</span>
            <Badge tone="amber">办结工单同步消除顶栏待办红点</Badge>
          </CardHeader>
          <CardContent className="space-y-2.5 text-xs">
            {tickets.map((t) => (
              <div
                key={t.id}
                className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border p-3.5 ${
                  deepLink?.refId === t.ticket_no ? "border-indigo-300 bg-indigo-50/40" : "border-slate-200"
                }`}
              >
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <CopyCode text={t.ticket_no} />
                    <Badge tone={t.status === "resolved" ? "emerald" : t.order_id ? "indigo" : "rose"}>
                      {t.status === "resolved" ? "已办结" : t.order_id ? "已关联原单" : "无单包裹待取证"}
                    </Badge>
                    <span className="font-semibold text-[#171826]">{t.subject}</span>
                  </div>
                  <p className="text-[#4A4D63]">买家留言：{t.customer_message}</p>
                  {t.ai_reply_draft && (
                    <p className="text-[11px] text-indigo-700">AI 建议回复：{t.ai_reply_draft}</p>
                  )}
                </div>
                {canOps && t.status !== "resolved" && (
                  <div className="flex items-center gap-2">
                    {!t.order_id && (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => {
                          const storeOrders = orders.filter((o) => o.store_id === t.store_id);
                          setBindingTicket(t);
                          setBindOrderId(storeOrders[0]?.id || "");
                        }}
                      >
                        <Link2 className="h-3.5 w-3.5" />
                        绑定关联订单
                      </Button>
                    )}
                    <Button size="sm" onClick={() => void handleResolveTicket(t.id)}>
                      办结工单
                    </Button>
                  </div>
                )}
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {tab === "reviews" && (
        <Card>
          <CardHeader>
            <span className="text-sm font-semibold text-[#171826]">授权站点商品评价监控</span>
          </CardHeader>
          <CardContent className="space-y-2.5 text-xs">
            {reviews.map((r) => (
              <div key={r.id} className="rounded-xl border border-slate-200 p-3.5">
                <div className="flex items-center gap-2">
                  <CopyCode text={r.review_no} />
                  <Badge tone={r.rating <= 2 ? "rose" : "emerald"}>
                    <Star className="mr-0.5 inline h-3 w-3" />
                    {r.rating} 星 · {r.topic}
                  </Badge>
                  <span className="font-mono font-semibold text-indigo-700">{r.sku_code}</span>
                </div>
                <p className="mt-1.5 text-slate-700">{r.content}</p>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {/* DESIGN.md Specification Refund Application Modal */}
      {refundModalOpen && (
        <AccessibleModal
          title="申请退款 / 仅退款（实时核算剩余可退额度）"
          subtitle="提交前自动扣减已退金额与在审占额；切换订单自动重算并清除上一单凭证"
          onClose={() => setRefundModalOpen(false)}
          maxWidth="max-w-lg"
        >
          <div className="space-y-4 text-xs">
            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">1. 选择原销售订单 *</span>
              <select
                value={rfOrderId}
                onChange={(e) => void loadOrderRefundable(e.target.value, false)}
                className={`${erpSelectClass} w-full`}
              >
                {shippedOrders.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.order_no} · {o.store_code} · 实收 {fmtMoney(o.total_amount, o.currency)}
                  </option>
                ))}
              </select>
            </label>

            {rfSummary && (
              <div className="rounded-xl border border-indigo-200/90 bg-indigo-50/40 p-4">
                <div className="flex items-baseline justify-between gap-2">
                  <span className="font-semibold text-[#4A4D63]">当前剩余最多可退金额</span>
                  <span className="text-2xl font-bold text-[#171826] tabular-nums">
                    {rfSummary.currency} {Number(rfSummary.remaining_refundable).toFixed(2)}
                  </span>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-3 border-t border-indigo-100 pt-2 text-[11px] tabular-nums text-[#64748B]">
                  <span>原单实收：{rfSummary.currency} {Number(rfSummary.paid_amount).toFixed(2)}</span>
                  <span>·</span>
                  <span>已退入账：{rfSummary.currency} {Number(rfSummary.refunded_amount).toFixed(2)}</span>
                  <span>·</span>
                  <span className="font-medium text-amber-800">
                    在审占额：{rfSummary.currency} {Number(rfSummary.pending_hold_amount).toFixed(2)}
                  </span>
                </div>
              </div>
            )}

            <div className="space-y-1.5">
              <span className="font-semibold text-slate-700">2. 退款路径政策</span>
              <PillSwitch
                value={rfType}
                onChange={setRfType}
                options={[
                  { key: "refund_only_exception", label: "仅退款（例外路径 · 须填原因）" },
                  { key: "return_refund", label: "普通退货退款（须关联已收货RMA）" },
                ]}
              />
            </div>

            {rfType === "return_refund" && (
              <label className="block space-y-1">
                <span className="font-semibold text-slate-700">关联已质检入库退货单 *</span>
                <select
                  value={rfReturnId}
                  onChange={(e) => setRfReturnId(e.target.value)}
                  className={`${erpSelectClass} w-full`}
                >
                  <option value="">请选择已收货退货单</option>
                  {returns
                    .filter((r) => r.order_id === rfOrderId && r.status === "received")
                    .map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.return_no}（已收 {r.received_qty} 件）
                      </option>
                    ))}
                </select>
              </label>
            )}

            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="font-semibold text-slate-700">
                  3. 申请退款金额 ({rfSummary?.currency || "USD"}) *
                </span>
                <input
                  type="number"
                  step="0.01"
                  value={rfAmount}
                  onChange={(e) => {
                    setRfAmount(e.target.value);
                    setRfFieldErr(null);
                  }}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-700">幂等键 request_key *</span>
                <input
                  value={rfRequestKey}
                  onChange={(e) => setRfRequestKey(e.target.value)}
                  className={`${erpInputClass} font-mono`}
                />
              </label>
            </div>

            {overDiff > 1e-6 && rfSummary && (
              <div role="alert" className="flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-700 font-medium tabular-nums">
                <AlertCircle className="h-4 w-4 shrink-0" />
                <span>
                  超出可退余额 {rfSummary.currency} {overDiff.toFixed(2)}，最多可退 {rfSummary.currency}{" "}
                  {remainingAmt.toFixed(2)}
                </span>
              </div>
            )}

            {rfFieldErr && (
              <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-800">
                {rfFieldErr}
              </div>
            )}

            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">4. 凭证与申请理由 {rfType === "refund_only_exception" ? "*" : ""}</span>
              <textarea
                rows={2}
                value={rfReason}
                onChange={(e) => setRfReason(e.target.value)}
                placeholder="记录客诉证据编号或补偿协商说明..."
                className="w-full rounded-lg border border-slate-300 p-2.5 text-xs outline-none focus:border-indigo-500"
              />
            </label>

            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setRefundModalOpen(false)}>
                取消
              </Button>
              <Button disabled={rfSubmitting || overDiff > 1e-6} onClick={() => void handleSubmitRefund()}>
                {rfSubmitting ? "提交中…" : "提交审批"}
              </Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {/* New Return Modal */}
      {newReturnOpen && (
        <AccessibleModal title="发起买家退货申请 (RMA)" onClose={() => setNewReturnOpen(false)} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">已发货订单 *</span>
              <select
                value={retForm.order_id}
                onChange={(e) => void loadOrderRefundable(e.target.value, true)}
                className={`${erpSelectClass} w-full`}
              >
                {shippedOrders.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.order_no} ({o.status})
                  </option>
                ))}
              </select>
            </label>
            {retSummary?.items?.[0] && (
              <div className="rounded-lg bg-slate-50 p-2.5 text-[#64748B] tabular-nums">
                商品 <b className="font-mono text-indigo-700">{retSummary.items[0].sku_code}</b> · 已发{" "}
                {retSummary.items[0].shipped_qty} 件 · 当前剩余可退件数：<b>{retSummary.items[0].returnable_qty} 件</b>
              </div>
            )}
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">退货数量 *</span>
                <input
                  type="number"
                  min="1"
                  value={retForm.requested_qty}
                  onChange={(e) => setRetForm({ ...retForm, requested_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">原因分类</span>
                <select
                  value={retForm.reason_category}
                  onChange={(e) => setRetForm({ ...retForm, reason_category: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  {Object.entries(REASON_LABELS).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">买家退货描述</span>
              <input
                value={retForm.customer_comment}
                onChange={(e) => setRetForm({ ...retForm, customer_comment: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setNewReturnOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateReturn()}>提交退货申请</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {/* Bind Ticket Modal */}
      {bindingTicket && (
        <AccessibleModal
          title={`关联绑定订单 · ${bindingTicket.ticket_no}`}
          onClose={() => setBindingTicket(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">同站点订单</span>
              <select
                value={bindOrderId}
                onChange={(e) => setBindOrderId(e.target.value)}
                className={`${erpSelectClass} w-full`}
              >
                {orders
                  .filter((o) => o.store_id === bindingTicket.store_id)
                  .map((o) => (
                    <option key={o.id} value={o.id}>
                      {o.order_no} ({fmtMoney(o.total_amount, o.currency)})
                    </option>
                  ))}
              </select>
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setBindingTicket(null)}>
                取消
              </Button>
              <Button onClick={() => void handleBindTicketOrder()}>确认绑定</Button>
            </div>
          </div>
        </AccessibleModal>
      )}
    </div>
  );
}
