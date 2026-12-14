import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Lock, RefreshCw, Send, Sparkles, Truck } from "lucide-react";
import {
  apiFetch,
  fmtMoney,
  runAIScenario,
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
  KpiCard,
  ScopePopover,
} from "@/components/ui/primitives";
import { HorizontalCompareChart } from "@/components/ui/charts";
import { AIPanel } from "@/components/ai/AIPanel";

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
  const [loadingAi, setLoadingAi] = useState(false);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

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
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [canViewMoney]);

  useEffect(() => {
    setAiResult(null);
    void loadAll();
  }, [loadAll, userVersion]);

  async function runEtaAgent() {
    setLoadingAi(true);
    setErr(null);
    try {
      setAiResult(await runAIScenario("logistics_eta_risk"));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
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

  async function handleQuickPlan(planId: string, action: "approve-lock" | "ship") {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/inventory/fba-plans/${planId}/${action}`, { method: "POST" });
      setNotice(
        action === "approve-lock"
          ? `调拨计划 ${res.plan_no} 已审批锁库`
          : `调拨计划 ${res.plan_no} 已打包发运（头程货件 ${res.shipment_no}）`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  const shipments: any[] = overview?.shipments || [];
  const pendingPlans: any[] = overview?.pending_plans || [];
  const pendingParcels: any[] = overview?.pending_rma_parcels || [];
  const etaChart: any[] = overview?.eta_vs_stockout_chart || [];
  const delayedCount = shipments.filter((s) => s.status === "delayed" || s.eta_pending).length;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-bold text-[#171826]">物流履约 · 头程追踪、发运协同与运费对账</h1>
            <Badge tone="amber">演示数据</Badge>
            <ScopePopover title="四段物流单据与分段在途口径">
              <p>1. 调拨计划、头程货件、尾程发货与退货包裹四段单据严格分列追溯。</p>
              <p>2. 含期初 FBA 头程与库存调拨发出的货件（例如 SKU-A300 美西仓在途可由两笔 40 件分段货件构成）。</p>
              <p>3. 缺失预计到达日期时显式标记为「待确认 ETA」，绝不静默当作准时到达。</p>
            </ScopePopover>
          </div>
          <p className="mt-1 text-xs text-[#64748B]">
            实时联动库存调拨发运、FBA 头程 ETA 断货空窗预警，以及承运商头程账单财务对账
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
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
          <Button size="sm" onClick={() => void runEtaAgent()} disabled={loadingAi}>
            <Sparkles className="h-3.5 w-3.5" />
            运行 Agent 07 · 物流 ETA 延误分析
          </Button>
        </div>
      </div>

      {/* V2.13/V2.14 Unified KPI Cards */}
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard
          label="待打包发运调拨计划"
          value={`${pendingPlans.length} 票`}
          sub="含国内仓待锁库与待装柜计划"
          badge="国内发仓"
          badgeTone="indigo"
        />
        <KpiCard
          label="授权可见头程与履约运单"
          value={`${shipments.length} 票`}
          sub="含 FBA 头程与销售尾程出库单"
          badge="全链路追踪"
          badgeTone="sky"
        />
        <KpiCard
          label="延误或 ETA 待确认货件"
          value={`${delayedCount} 票`}
          sub="缺失 ETA 自动降置信度预警"
          badge={delayedCount > 0 ? "存在延误风险" : "准点"}
          badgeTone={delayedCount > 0 ? "rose" : "emerald"}
          accent={delayedCount > 0 ? "rose" : "default"}
        />
        {canViewMoney ? (
          <KpiCard
            label="承运商运费账单对账"
            value={`${bills.length} 票`}
            sub={`待入账：${bills.filter((b) => b.status !== "booked").length} 票（美/英分币种）`}
            badge="财务对账"
            badgeTone="amber"
          />
        ) : (
          <KpiCard
            label="待收退货质检包裹"
            value={`${pendingParcels.length} 包`}
            sub="已授权待国内仓开箱清点"
            badge="逆向收货"
            badgeTone="amber"
          />
        )}
      </div>

      {(aiResult || loadingAi) && (
        <AIPanel title="Agent 07 · 头程物流延误与断货空窗风控" result={aiResult} loading={loadingAi} error={null} />
      )}

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {/* V2.14 §四.2: Compact Offline SVG Chart for Head-Haul ETA vs Stockout Window */}
      {etaChart.length > 0 && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold text-[#171826]">头程货件履约距到港天数 vs FBA 现货覆盖空窗分布图</div>
              <div className="text-xs text-[#64748B]">当头程距到港天数超过现货可售天数时产生断货空窗；缺 ETA 标为待确认</div>
            </div>
            <Badge tone="rose">红条 = 存在断货空窗或缺失 ETA</Badge>
          </CardHeader>
          <CardContent>
            <HorizontalCompareChart
              primaryLegend="预计距到仓天数 (days_until_eta)"
              secondaryLegend="目的仓现货可售天数 (cover_days)"
              rows={etaChart.map((row) => ({
                id: row.id,
                label: `${row.shipment_no} · ${row.sku_code}`,
                subLabel: `${row.carrier} · ${row.qty} 件 → ${row.warehouse_code}`,
                primary: row.eta_days !== null && row.eta_days !== undefined ? Math.max(1, row.eta_days) : 18,
                secondary: row.cover_days ?? 0,
                unit: " 天",
                status: row.eta_pending || (row.stockout_gap_days ?? 0) > 0 ? "danger" : "ok",
                note: row.eta_pending
                  ? "ETA 待确认"
                  : (row.stockout_gap_days ?? 0) > 0
                    ? `预计断货空窗 ${row.stockout_gap_days} 天`
                    : "预计不断货衔接",
              }))}
            />
          </CardContent>
        </Card>
      )}

      {/* Warehouse Actionable Cards (Ensures wh_wang has rich SZ-CN logistics workbench) */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">待打包发运调拨计划 ({pendingPlans.length})</span>
            <Badge tone="indigo">实时联动库存调拨发运</Badge>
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
                      {p.from_warehouse_id} → {p.to_warehouse_id} ·{" "}
                      {p.items.map((i: any) => `${i.sku_code} × ${i.planned_qty} 件`).join(", ")}
                    </div>
                  </div>
                  {canStock && (
                    <div className="flex items-center gap-1.5">
                      {p.status === "draft" && (
                        <Button size="sm" variant="outline" onClick={() => void handleQuickPlan(p.id, "approve-lock")}>
                          <Lock className="h-3.5 w-3.5" />
                          审批锁库
                        </Button>
                      )}
                      {p.status === "approved" && (
                        <Button size="sm" onClick={() => void handleQuickPlan(p.id, "ship")}>
                          <Send className="h-3.5 w-3.5" />
                          打包发运
                        </Button>
                      )}
                    </div>
                  )}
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

      {/* Carrier Freight Bills Reconciliation (Strictly hidden when !canViewMoney) */}
      {canViewMoney && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold text-[#171826]">承运商头程运费账单与附加费对账（分币种）</div>
              <div className="text-xs text-[#64748B]">核对报价与海关查验附加费差异；财务确认入账不污染历史 SKU 贡献利润快照</div>
            </div>
            <Badge tone="amber">美线 USD / 英线 GBP 分币种核算</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[820px] text-left text-xs">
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
            </table>
          </CardContent>
        </Card>
      )}

      {/* Shipments Table */}
      <Card>
        <CardHeader className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Truck className="h-4 w-4 text-indigo-600" />
            <span className="text-sm font-semibold text-[#171826]">头程与尾程货件追踪明细</span>
          </div>
          <span className="text-xs text-[#64748B]">含期初 FBA 头程与调拨发出的货件</span>
        </CardHeader>
        <CardContent className="overflow-x-auto p-0">
          <table className="w-full min-w-[780px] text-left text-xs">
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
              {shipments.map((s) => (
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
          </table>
        </CardContent>
      </Card>
    </div>
  );
}
