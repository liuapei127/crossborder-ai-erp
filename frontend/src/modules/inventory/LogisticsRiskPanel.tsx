import { useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  CalendarClock,
  Check,
  Copy,
  RefreshCw,
  Route,
  ShieldAlert,
  Truck,
} from "lucide-react";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { fmtMoney, type NavModuleKey } from "@/lib/api";

export interface LogisticsRerunParams {
  sales_window_days?: number;
  sku_code?: string;
  warehouse_id?: string;
  store_id?: string;
  extra?: {
    as_of?: string;
    shipment_id?: string;
    shipment_no?: string;
    carrier?: string;
    horizon_days?: number;
    arrival_buffer_days?: number;
    manual_expedite_rate?: number;
    manual_expedite_currency?: "USD" | "GBP" | "EUR" | "CNY";
    manual_expedite_days?: number;
    manual_expedite_qty?: number;
    analysis_mode?: "auto" | "rules";
  };
}

export interface LogisticsAnomaly {
  code: string;
  severity: "high" | "medium" | "low" | "info";
  label: string;
  detail: string;
}

export interface LogisticsTrackingNode {
  id: string;
  sequence: number;
  stage: string;
  detail: string;
  eta: string | null;
  exception: string;
  owner: string;
  author: string;
  at: string | null;
}

export interface LogisticsPriorityShipment {
  id: string;
  shipment_no: string;
  sku_id: string;
  sku_code: string;
  warehouse_id: string;
  warehouse_code: string;
  warehouse_name: string;
  stock_pool: string;
  plan_no: string | null;
  channel_code: string | null;
  carrier: string;
  tracking_no: string;
  status: string;
  shipped_qty: number;
  received_qty: number;
  remaining_qty: number;
  partial_receipt: boolean;
  planned_eta: string | null;
  estimated_eta: string | null;
  eta_pending: boolean;
  delay_days: number | null;
  days_until_eta: number | null;
  fulfillment_stage: string;
  fulfillment_stage_label: string;
  arrived_not_shelved: boolean;
  node_count: number;
  latest_node: LogisticsTrackingNode | null;
  stale_days: number | null;
  node_out_of_order: boolean;
  anomalies: LogisticsAnomaly[];
  anomaly_codes: string[];
  is_focus: boolean;
  is_background: boolean;
  priority: "P0" | "P1" | "P2" | "normal";
  priority_score: number;
  timeline_risk_classification: string;
  timeline_risk_label: string;
  delay_added_shortage_qty: number | null;
  total_shortage_qty: number | null;
  first_stockout_date: string | null;
  recovery_date: string | null;
  same_pair_other_shipments: string[];
  nodes: LogisticsTrackingNode[];
}

export interface LogisticsTimelineDay {
  day: number;
  date: string;
  opening_available: number;
  incoming_qty: number;
  incoming_shipments: { shipment_no: string; qty: number; eta: string; sellable_date: string; is_focus: boolean }[];
  demand_qty: number;
  ending_available: number;
  lost_qty: number;
  planned_lost_qty: number;
  delay_added_lost_qty: number;
}

export interface LogisticsTimelineEntry {
  sku_id: string;
  sku_code: string;
  warehouse_id: string;
  warehouse_code: string;
  warehouse_name: string;
  initial_available: number | null;
  balance_inbound: number | null;
  shipments_remaining_total: number;
  shipment_count: number;
  shipment_nos: string[];
  inbound_reconciliation: {
    status: string;
    balance_inbound: number | null;
    shipments_remaining_total: number;
    diff: number | null;
    note: string;
  };
  demand: {
    store_ids: string[];
    marketplaces: string[];
    currency: string | null;
    daily_demand: number | null;
    observed_daily_demand: number | null;
    demand_source: string;
    is_manual_assumption: boolean;
    window_days: number;
    observed_days: number;
    missing_days: string[];
    sales_qty: number;
    latest_order_date: string | null;
    status: string;
    note: string;
  };
  cross_site_diff_note: string | null;
  site_cover_days: number | null;
  risk_classification: string;
  risk_label: string;
  simulation: {
    calculable: boolean;
    reason: string;
    conventions: string;
    first_stockout_day: number | null;
    first_stockout_date: string | null;
    stockout_windows: { start_day: number; end_day: number; start_date: string; end_date: string; days: number; lost_qty: number }[];
    total_stockout_days: number | null;
    total_shortage_qty: number | null;
    planned_stockout_days: number | null;
    planned_shortage_qty: number | null;
    delay_added_stockout_days: number | null;
    delay_added_shortage_qty: number | null;
    recovery_day: number | null;
    recovery_date: string | null;
    uncovered_demand_qty: number | null;
    ending_available: number | null;
    excluded_shipments: { shipment_no: string; qty: number; reason: string }[];
    daily_series: LogisticsTimelineDay[];
  };
}

export interface LogisticsRemediationOption {
  option_code: string;
  option_name: string;
  feasible: boolean;
  is_manual_assumption: boolean;
  latest_action_date: string | null;
  remedy_qty: number;
  expected_shortage_reduction: number | null;
  remaining_gap_qty: number | null;
  new_recovery_date: string | null;
  incremental_cost: number | null;
  currency: string | null;
  cost_status: string;
  cost_note: string;
  preconditions: string[];
  rationale: string;
}

export interface LogisticsRemediationComparison {
  sku_id: string;
  sku_code: string;
  warehouse_id: string;
  warehouse_code: string;
  warehouse_name: string;
  risk_classification: string;
  baseline_shortage_qty: number | null;
  delay_added_shortage_qty: number | null;
  first_stockout_date: string | null;
  default_recommended_option: string;
  options: LogisticsRemediationOption[];
}

export interface LogisticsRiskAnalysis {
  as_of: string;
  as_of_is_demo_default: boolean;
  inventory_as_of: string;
  horizon_days: number;
  arrival_buffer_days: number;
  sales_window_days: number;
  cost_visible: boolean;
  filters: {
    sku_code: string | null;
    warehouse_id: string | null;
    store_id: string | null;
    carrier: string | null;
    focus_shipment_no: string | null;
  };
  overview: {
    active_shipment_count: number;
    active_remaining_qty: number;
    delay_induced_stockout_count: number;
    planned_gap_only_count: number;
    delayed_safe_count: number;
    unknown_count: number;
    excluded_non_supply_count: number;
    holds_count: number;
    pending_returns_count: number;
    reconciliation_issue_count: number;
  };
  priority_queue: LogisticsPriorityShipment[];
  excluded_non_supply: {
    shipment_no: string;
    shipment_type: string;
    sku_code: string;
    warehouse_code: string;
    qty: number;
    status: string;
    reason: string;
  }[];
  timelines: LogisticsTimelineEntry[];
  remediation_comparisons: LogisticsRemediationComparison[];
  carrier_inquiry_drafts: {
    shipment_id: string;
    shipment_no: string;
    carrier: string;
    tracking_no: string;
    sku_code: string;
    warehouse_code: string;
    purpose: string;
    read_only: boolean;
    content: string;
  }[];
  delivery_review: {
    completed_sample_count: number;
    partial_receipt_count: number;
    sample_sufficiency: "sufficient" | "insufficient";
    on_time_rate_pct: number | null;
    avg_variance_days: number | null;
    note: string;
    samples: {
      shipment_no: string;
      sku_code: string;
      warehouse_code: string;
      carrier: string;
      planned_eta: string | null;
      actual_arrival_date: string | null;
      variance_days: number | null;
      on_time: boolean;
    }[];
  };
  agent12_reconciliation: {
    status: string;
    reason: string;
    items: {
      sku_code: string;
      warehouse_id: string;
      warehouse_code?: string;
      status: string;
      agent07_available?: number;
      agent12_available?: number;
      agent07_daily_sales?: number | null;
      agent12_daily_sales?: number;
      agent07_remaining_inbound?: number;
      agent12_effective_inbound?: number;
      agent12_recommended_qty?: number;
      differences: string[];
    }[];
  };
  restricted_tools: { tool: string; reason: string }[];
  navigation_links: { label: string; module: NavModuleKey; tab: string | null; ref_id: string | null }[];
  run_meta: {
    run_mode: "model" | "rules" | "partial";
    model_used: string;
    fallback_reason: string | null;
    unfinished_items: string[];
    rounds: number;
    model_calls: number;
    accepted_calls: number;
    tools_called: string[];
    snapshot_changed: boolean;
  };
}

function CopyDraftButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  }
  return (
    <Button size="sm" variant="outline" onClick={() => void handleCopy()}>
      {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
      {copied ? "已复制草案" : "复制催查文案"}
    </Button>
  );
}

export function LogisticsRiskPanel({
  data,
  busy,
  onRerun,
  onOpenShipment,
}: {
  data: LogisticsRiskAnalysis;
  busy?: boolean;
  onRerun?: (params: LogisticsRerunParams) => void;
  onOpenShipment?: (shipmentId: string) => void;
}) {
  const { go } = useWorkspace();
  const [activePairIdx, setActivePairIdx] = useState(0);
  const [showFullTimeline, setShowFullTimeline] = useState(false);
  const [expandedShipmentId, setExpandedShipmentId] = useState<string | null>(
    data.priority_queue[0]?.id ?? null,
  );

  // Explicit manual assumption freight trial inputs (only rendered when data.cost_visible)
  const [trialRate, setTrialRate] = useState("");
  const [trialCurrency, setTrialCurrency] = useState<"USD" | "GBP">("USD");
  const [trialDays, setTrialDays] = useState("5");
  const [trialQty, setTrialQty] = useState("");
  const [bufferDays, setBufferDays] = useState(String(data.arrival_buffer_days));

  const safeIdx = Math.min(activePairIdx, Math.max(0, data.timelines.length - 1));
  const activeTimeline = data.timelines[safeIdx] ?? null;
  const activeComparison =
    data.remediation_comparisons.find(
      (c) =>
        activeTimeline &&
        c.sku_id === activeTimeline.sku_id &&
        c.warehouse_id === activeTimeline.warehouse_id,
    ) ?? data.remediation_comparisons[0] ?? null;

  const visibleDays = activeTimeline
    ? showFullTimeline
      ? activeTimeline.simulation.daily_series
      : activeTimeline.simulation.daily_series.slice(0, 14)
    : [];

  function triggerManualTrial() {
    if (!onRerun) return;
    const extra: NonNullable<LogisticsRerunParams["extra"]> = {
      as_of: data.as_of,
      horizon_days: data.horizon_days,
      arrival_buffer_days: Math.max(0, Math.min(14, Number(bufferDays) || 0)),
    };
    if (data.filters.carrier) extra.carrier = data.filters.carrier;
    if (data.filters.focus_shipment_no) extra.shipment_no = data.filters.focus_shipment_no;
    if (data.cost_visible && trialRate.trim() && Number(trialRate) > 0) {
      extra.manual_expedite_rate = Number(trialRate);
      extra.manual_expedite_currency = trialCurrency;
    }
    if (trialDays.trim() && Number(trialDays) >= 1) {
      extra.manual_expedite_days = Math.floor(Number(trialDays));
    }
    if (trialQty.trim() && Number(trialQty) >= 1) {
      extra.manual_expedite_qty = Math.floor(Number(trialQty));
    }
    onRerun({
      sales_window_days: data.sales_window_days,
      ...(data.filters.sku_code ? { sku_code: data.filters.sku_code } : {}),
      ...(data.filters.warehouse_id ? { warehouse_id: data.filters.warehouse_id } : {}),
      ...(data.filters.store_id ? { store_id: data.filters.store_id } : {}),
      extra,
    });
  }

  return (
    <div className="space-y-4">
      {/* 1. Meta & Navigation Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50/80 p-3.5 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="indigo">Agent 07 物流风险决策</Badge>
          <Badge tone="amber">演示数据 · 基准日 {data.as_of}</Badge>
          <Badge tone={data.run_meta.run_mode === "model" ? "emerald" : "slate"}>
            {data.run_meta.run_mode === "model"
              ? `Qwen 自主调查 (${data.run_meta.rounds} 轮 / ${data.run_meta.tools_called.length} 工具)`
              : data.run_meta.run_mode === "partial"
                ? "部分降级 · 规则兜底"
                : "确定性规则模式"}
          </Badge>
          {!data.cost_visible && <Badge tone="slate">金额与运价已按岗位隐藏</Badge>}
          {data.run_meta.snapshot_changed && (
            <Badge tone="rose">底层数据已变动 · 请重新诊断</Badge>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {onRerun && (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() =>
                onRerun({
                  sales_window_days: data.sales_window_days,
                  ...(data.filters.sku_code ? { sku_code: data.filters.sku_code } : {}),
                  ...(data.filters.warehouse_id ? { warehouse_id: data.filters.warehouse_id } : {}),
                  ...(data.filters.store_id ? { store_id: data.filters.store_id } : {}),
                  extra: {
                    as_of: data.as_of,
                    horizon_days: data.horizon_days,
                    ...(data.filters.carrier ? { carrier: data.filters.carrier } : {}),
                    ...(data.filters.focus_shipment_no ? { shipment_no: data.filters.focus_shipment_no } : {}),
                    arrival_buffer_days: data.arrival_buffer_days,
                  },
                })
              }
            >
              <RefreshCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} />
              重新复查
            </Button>
          )}
          {data.navigation_links.map((link) => (
            <button
              key={link.label}
              type="button"
              className="v-link inline-flex items-center gap-0.5 text-xs"
              onClick={() => {
                if (link.module === "logistics" && link.tab === "tracking" && link.ref_id && onOpenShipment) {
                  onOpenShipment(link.ref_id);
                } else {
                  go(link.module, link.tab ?? undefined, link.ref_id ?? undefined);
                }
              }}
            >
              {link.label}
              <ArrowUpRight className="h-3 w-3" />
            </button>
          ))}
        </div>
      </div>

      {/* 2. Overview Metrics Strip */}
      <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-200 bg-white p-3">
          <div className="text-[11px] text-slate-500">活跃在途 FBA 货件</div>
          <div className="mt-1 text-lg font-bold tabular-nums text-slate-900">
            {data.overview.active_shipment_count} 票 · {data.overview.active_remaining_qty} 件
          </div>
          <div className="mt-0.5 text-[11px] text-slate-500">
            已排除 {data.overview.excluded_non_supply_count} 票非补给/取消单
          </div>
        </div>
        <div className="rounded-xl border border-rose-200 bg-rose-50/40 p-3">
          <div className="text-[11px] text-rose-700">延误新增断货 / 原计划缺口</div>
          <div className="mt-1 text-lg font-bold tabular-nums text-rose-900">
            {data.overview.delay_induced_stockout_count} / {data.overview.planned_gap_only_count} 票
          </div>
          <div className="mt-0.5 text-[11px] text-rose-700">
            区分延误责任与原计划缺口，不重复叠加
          </div>
        </div>
        <div className="rounded-xl border border-emerald-200 bg-emerald-50/40 p-3">
          <div className="text-[11px] text-emerald-800">延误但不缺货 / 资料待补</div>
          <div className="mt-1 text-lg font-bold tabular-nums text-emerald-900">
            {data.overview.delayed_safe_count} / {data.overview.unknown_count} 票
          </div>
          <div className="mt-0.5 text-[11px] text-emerald-800">
            库存充足不盲目加急；缺 ETA/销量不臆测
          </div>
        </div>
        <div className="rounded-xl border border-amber-200 bg-amber-50/40 p-3">
          <div className="text-[11px] text-amber-800">余额在途对账 / 待检退货</div>
          <div className="mt-1 text-lg font-bold tabular-nums text-amber-900">
            差异 {data.overview.reconciliation_issue_count} · 质检 {data.overview.holds_count + data.overview.pending_returns_count}
          </div>
          <div className="mt-0.5 text-[11px] text-amber-800">
            在途、待检与退货均不计入当前可售
          </div>
        </div>
      </div>

      {/* 3. Priority Queue & Single-Shipment Tracking Drill-Down */}
      <Card>
        <CardHeader className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Truck className="h-4 w-4 text-indigo-600" />
            <span className="text-sm font-semibold text-slate-900">
              在途异常优先级与单票轨迹核查 ({data.priority_queue.length})
            </span>
          </div>
          <span className="text-xs text-slate-500">单票下钻自动保留同仓同 SKU 其他在途作为背景</span>
        </CardHeader>
        <CardContent className="space-y-3 text-xs">
          {data.priority_queue.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-200 p-4 text-center text-slate-500">
              当前筛选与授权仓库范围内暂无活跃在途 FBA 货件。
            </div>
          ) : (
            data.priority_queue.map((shp) => {
              const expanded = expandedShipmentId === shp.id;
              return (
                <div
                  key={shp.id}
                  className={`rounded-xl border p-3.5 ${
                    shp.is_focus
                      ? "border-indigo-400 bg-indigo-50/30"
                      : shp.priority === "P0"
                        ? "border-rose-200 bg-rose-50/20"
                        : "border-slate-200 bg-white"
                  }`}
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge tone={shp.priority === "P0" ? "rose" : shp.priority === "P1" ? "amber" : "slate"}>
                          {shp.priority === "normal" ? "正常" : shp.priority}
                        </Badge>
                        {shp.is_focus && <Badge tone="indigo">焦点货件</Badge>}
                        {shp.is_background && <Badge tone="slate">同仓背景供给</Badge>}
                        <span className="font-mono font-semibold text-slate-900">{shp.shipment_no}</span>
                        <span className="font-mono text-indigo-700">
                          {shp.sku_code} → {shp.warehouse_code}
                        </span>
                        <span className="text-slate-500">{shp.carrier}</span>
                      </div>
                      <div className="flex flex-wrap gap-x-4 gap-y-1 text-slate-600 tabular-nums">
                        <span>
                          已发 / 实收 / 剩余在途：<b>{shp.shipped_qty} / {shp.received_qty} / {shp.remaining_qty}</b> 件
                        </span>
                        <span>
                          计划 ETA：{shp.planned_eta || "缺失"} → 预计 ETA：
                          <b className={shp.eta_pending || (shp.delay_days ?? 0) > 0 ? "text-rose-700" : "text-slate-900"}>
                            {shp.estimated_eta || "待确认"}
                          </b>
                          {shp.delay_days !== null && shp.delay_days > 0 ? `（延误 ${shp.delay_days} 天）` : ""}
                        </span>
                        <span>阶段：{shp.fulfillment_stage_label}</span>
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                        <Badge
                          tone={
                            shp.timeline_risk_classification === "delay_induced_stockout"
                              ? "rose"
                              : shp.timeline_risk_classification === "planned_baseline_stockout"
                                ? "amber"
                                : shp.timeline_risk_classification === "delayed_stock_sufficient"
                                  ? "emerald"
                                  : "slate"
                          }
                        >
                          {shp.timeline_risk_label}
                        </Badge>
                        {shp.anomalies.map((a) => (
                          <Badge
                            key={a.code}
                            tone={a.severity === "high" ? "rose" : a.severity === "medium" ? "amber" : "sky"}
                          >
                            {a.label}
                          </Badge>
                        ))}
                        {shp.same_pair_other_shipments.length > 0 && (
                          <span className="text-[11px] text-slate-500">
                            同仓并发在途：{shp.same_pair_other_shipments.join("、")}
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setExpandedShipmentId(expanded ? null : shp.id)}
                      >
                        {expanded ? "收起轨迹" : `轨迹 (${shp.node_count})`}
                      </Button>
                      {onRerun && (
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={busy}
                          onClick={() =>
                            onRerun({
                              sales_window_days: data.sales_window_days,
                              ...(data.filters.store_id ? { store_id: data.filters.store_id } : {}),
                              sku_code: shp.sku_code,
                              warehouse_id: shp.warehouse_id,
                              extra: {
                                as_of: data.as_of,
                                horizon_days: data.horizon_days,
                                shipment_id: shp.id,
                                arrival_buffer_days: data.arrival_buffer_days,
                              },
                            })
                          }
                        >
                          单票复查
                        </Button>
                      )}
                      {onOpenShipment && (
                        <Button size="sm" variant="outline" onClick={() => onOpenShipment(shp.id)}>
                          轨迹页
                        </Button>
                      )}
                    </div>
                  </div>

                  {expanded && (
                    <div className="mt-3 space-y-2 border-t border-slate-200/80 pt-2.5">
                      {shp.nodes.length === 0 ? (
                        <div className="text-slate-500">暂无承运轨迹节点（系统不编造实时轨迹，请通过下方催查草案核实）。</div>
                      ) : (
                        <div className="space-y-1.5">
                          {shp.nodes.map((n) => (
                            <div
                              key={n.id}
                              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-100 bg-slate-50 px-2.5 py-1.5"
                            >
                              <div className="min-w-0">
                                <span className="font-semibold text-slate-900">
                                  #{n.sequence} {n.stage}
                                </span>
                                <span className="ml-2 text-slate-600">{n.detail}</span>
                              </div>
                              <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
                                {n.eta && <Badge tone="indigo">ETA {n.eta}</Badge>}
                                {n.exception !== "无异常" && <Badge tone="rose">{n.exception}</Badge>}
                                <span>{n.at ? n.at.slice(0, 16).replace("T", " ") : ""}</span>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })
          )}

          {data.excluded_non_supply.length > 0 && (
            <details className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5">
              <summary className="cursor-pointer font-medium text-slate-700">
                已排除的非补给 / 取消单据 ({data.excluded_non_supply.length} 票，绝不作为补给在途计量)
              </summary>
              <div className="mt-2 space-y-1">
                {data.excluded_non_supply.map((ex, idx) => (
                  <div key={`${ex.shipment_no}-${idx}`} className="flex flex-wrap justify-between gap-2 text-[11px] text-slate-600">
                    <span className="font-mono">
                      {ex.shipment_no} ({ex.shipment_type} · {ex.status}) · {ex.sku_code} → {ex.warehouse_code} × {ex.qty}
                    </span>
                    <span>{ex.reason}</span>
                  </div>
                ))}
              </div>
            </details>
          )}
        </CardContent>
      </Card>

      {/* 4. Multi-Shipment Joint Supply & Stockout Timeline */}
      {activeTimeline && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <CalendarClock className="h-4 w-4 text-indigo-600" />
              <span className="text-sm font-semibold text-slate-900">
                同仓多票联合供给与断货推演时间线
              </span>
            </div>
            {data.timelines.length > 1 && (
              <div className="flex flex-wrap gap-1.5">
                {data.timelines.map((t, idx) => (
                  <button
                    key={`${t.sku_id}-${t.warehouse_id}`}
                    type="button"
                    className={`rounded-md border px-2 py-1 text-xs ${
                      idx === safeIdx
                        ? "border-indigo-500 bg-indigo-50 font-semibold text-indigo-800"
                        : "border-slate-200 bg-white text-slate-600"
                    }`}
                    onClick={() => setActivePairIdx(idx)}
                  >
                    {t.sku_code}@{t.warehouse_code}
                  </button>
                ))}
              </div>
            )}
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5 text-slate-600">
              {activeTimeline.simulation.conventions}
            </div>
            <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-lg border border-slate-200 p-2.5">
                <div className="text-[11px] text-slate-500">初始可售 / 活跃剩余在途</div>
                <div className="mt-1 font-bold tabular-nums text-slate-900">
                  {activeTimeline.initial_available === null ? "余额待核" : `${activeTimeline.initial_available} 件`} / {activeTimeline.shipments_remaining_total} 件（{activeTimeline.shipment_count} 票）
                </div>
                <div className="mt-0.5 text-[11px] text-slate-500">
                  {activeTimeline.inbound_reconciliation.status === "matched"
                    ? "与库存余额在途一致"
                    : activeTimeline.inbound_reconciliation.note}
                </div>
              </div>
              <div className="rounded-lg border border-slate-200 p-2.5">
                <div className="text-[11px] text-slate-500">分站日均需求</div>
                <div className="mt-1 font-bold tabular-nums text-slate-900">
                  {activeTimeline.demand.daily_demand !== null
                    ? `${activeTimeline.demand.daily_demand} 件/天`
                    : "未知（销量缺失或受限）"}
                </div>
                <div className="mt-0.5 text-[11px] text-slate-500">
                  {activeTimeline.demand.is_manual_assumption ? "人工假设" : activeTimeline.demand.note}
                </div>
              </div>
              <div className="rounded-lg border border-slate-200 p-2.5">
                <div className="text-[11px] text-slate-500">首次断货日 / 预计恢复日</div>
                <div className="mt-1 font-bold tabular-nums text-slate-900">
                  {activeTimeline.simulation.calculable
                    ? `${activeTimeline.simulation.first_stockout_date || "不断货"} / ${activeTimeline.simulation.recovery_date || "—"}`
                    : "待核"}
                </div>
                <div className="mt-0.5 text-[11px] text-slate-500">
                  窗口内仍未覆盖需求：{activeTimeline.simulation.uncovered_demand_qty ?? "—"} 件
                </div>
              </div>
              <div className="rounded-lg border border-slate-200 p-2.5">
                <div className="text-[11px] text-slate-500">总缺货 / 原计划缺口 / 延误新增</div>
                <div className="mt-1 font-bold tabular-nums text-slate-900">
                  {activeTimeline.simulation.calculable
                    ? `${activeTimeline.simulation.total_shortage_qty} / ${activeTimeline.simulation.planned_shortage_qty} / ${activeTimeline.simulation.delay_added_shortage_qty} 件`
                    : "待核"}
                </div>
                <div className="mt-0.5 text-[11px] text-slate-500">
                  合并断货 {activeTimeline.simulation.total_stockout_days ?? "—"} 天（延误新增{" "}
                  {activeTimeline.simulation.delay_added_stockout_days ?? "—"} 天）
                </div>
              </div>
            </div>

            {activeTimeline.cross_site_diff_note && (
              <div className="rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-sky-900">
                {activeTimeline.cross_site_diff_note}
              </div>
            )}

            {!activeTimeline.simulation.calculable ? (
              <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-amber-900">
                {activeTimeline.simulation.reason}
              </div>
            ) : (
              <>
                <div className="overflow-x-auto rounded-xl border border-slate-200">
                  <table className="w-full min-w-[620px] border-collapse text-left text-xs">
                    <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                      <tr>
                        <th className="px-3 py-2">天数 / 日期</th>
                        <th className="px-3 py-2 text-right">期初可售</th>
                        <th className="px-3 py-2 text-right">日初可售到货</th>
                        <th className="px-3 py-2 text-right">当日需求</th>
                        <th className="px-3 py-2 text-right">期末可售</th>
                        <th className="px-3 py-2 text-right">当日缺货</th>
                        <th className="px-3 py-2 text-right">其中延误新增</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 tabular-nums">
                      {visibleDays.map((d) => (
                        <tr
                          key={d.day}
                          className={
                            d.delay_added_lost_qty > 0
                              ? "bg-rose-50/50"
                              : d.incoming_qty > 0
                                ? "bg-emerald-50/40"
                                : ""
                          }
                        >
                          <td className="px-3 py-1.5 font-mono">
                            D{d.day} · {d.date}
                          </td>
                          <td className="px-3 py-1.5 text-right">{d.opening_available}</td>
                          <td className="px-3 py-1.5 text-right">
                            {d.incoming_qty > 0 ? (
                              <span className="font-semibold text-emerald-700">
                                +{d.incoming_qty}
                                <span className="ml-1 font-mono text-[10px] text-slate-500">
                                  ({d.incoming_shipments.map((s) => s.shipment_no).join(",")})
                                </span>
                              </span>
                            ) : (
                              "0"
                            )}
                          </td>
                          <td className="px-3 py-1.5 text-right">{d.demand_qty}</td>
                          <td className="px-3 py-1.5 text-right font-semibold">{d.ending_available}</td>
                          <td className={`px-3 py-1.5 text-right font-semibold ${d.lost_qty > 0 ? "text-rose-700" : "text-slate-400"}`}>
                            {d.lost_qty}
                          </td>
                          <td className={`px-3 py-1.5 text-right font-semibold ${d.delay_added_lost_qty > 0 ? "text-rose-700" : "text-slate-400"}`}>
                            {d.delay_added_lost_qty}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {activeTimeline.simulation.daily_series.length > 14 && (
                  <div className="flex justify-end">
                    <Button size="sm" variant="ghost" onClick={() => setShowFullTimeline((v) => !v)}>
                      {showFullTimeline
                        ? "仅看前 14 天"
                        : `展开全部 ${activeTimeline.simulation.daily_series.length} 天推演`}
                    </Button>
                  </div>
                )}
              </>
            )}
          </CardContent>
        </Card>
      )}

      {/* 5. Remediation Options Comparison & Explicit Manual Trial */}
      {activeComparison && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Route className="h-4 w-4 text-indigo-600" />
              <span className="text-sm font-semibold text-slate-900">
                补救方案对比 · {activeComparison.sku_code}@{activeComparison.warehouse_code}
              </span>
            </div>
            <Badge tone="amber">仅方案试算与复核 · 严禁 AI 自动改 ETA 或安排发运</Badge>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div className="overflow-x-auto rounded-xl border border-slate-200">
              <table className="w-full min-w-[700px] border-collapse text-left text-xs">
                <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                  <tr>
                    <th className="px-3 py-2">方案</th>
                    <th className="px-3 py-2">可行性</th>
                    <th className="px-3 py-2">最晚行动日</th>
                    <th className="px-3 py-2 text-right">补救量</th>
                    <th className="px-3 py-2 text-right">预计减缺 / 剩余缺口</th>
                    {data.cost_visible && <th className="px-3 py-2 text-right">增量运费</th>}
                    <th className="px-3 py-2">前置条件与说明</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {activeComparison.options.map((opt) => (
                    <tr
                      key={opt.option_code}
                      className={
                        opt.option_code === activeComparison.default_recommended_option
                          ? "bg-indigo-50/40"
                          : ""
                      }
                    >
                      <td className="px-3 py-2.5 font-semibold text-slate-900">
                        {opt.option_name}
                        {opt.option_code === activeComparison.default_recommended_option && (
                          <span className="ml-1.5">
                            <Badge tone="indigo">建议</Badge>
                          </span>
                        )}
                        {opt.is_manual_assumption && (
                          <span className="ml-1.5">
                            <Badge tone="amber">假设试算</Badge>
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2.5">
                        <Badge tone={opt.feasible ? "emerald" : "slate"}>
                          {opt.feasible ? "可行" : "不可行"}
                        </Badge>
                      </td>
                      <td className="px-3 py-2.5 font-mono tabular-nums">
                        {opt.latest_action_date || "—"}
                      </td>
                      <td className="px-3 py-2.5 text-right tabular-nums">{opt.remedy_qty} 件</td>
                      <td className="px-3 py-2.5 text-right tabular-nums">
                        {opt.expected_shortage_reduction !== null
                          ? `-${opt.expected_shortage_reduction} / 剩 ${opt.remaining_gap_qty ?? "—"} 件`
                          : "待核"}
                      </td>
                      {data.cost_visible && (
                        <td className="px-3 py-2.5 text-right tabular-nums">
                          {opt.incremental_cost !== null && opt.currency ? (
                            <span className="font-semibold text-slate-900">
                              {fmtMoney(opt.incremental_cost, opt.currency)}
                            </span>
                          ) : (
                            <span className="text-slate-400">
                              {opt.cost_status === "quote_missing" ? "缺可比报价" : "—"}
                            </span>
                          )}
                          <div className="text-[10.5px] text-slate-500">{opt.cost_note}</div>
                        </td>
                      )}
                      <td className="px-3 py-2.5 text-slate-600">
                        <div>{opt.rationale}</div>
                        {opt.preconditions.length > 0 && (
                          <div className="mt-0.5 text-[11px] text-slate-500">
                            前置：{opt.preconditions.join("；")}
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {onRerun && (
              <details className="rounded-xl border border-slate-200 bg-slate-50/60 p-3">
                <summary className="cursor-pointer font-semibold text-indigo-700">
                  显式人工假设试算（上架缓冲 / 应急运输单价与时效）
                </summary>
                <div className="mt-3 grid gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-600">到仓上架缓冲（天）</span>
                    <input
                      aria-label="到仓上架缓冲天数"
                      type="number"
                      min="0"
                      max="14"
                      className="h-8 w-full rounded border border-slate-300 bg-white px-2 text-xs"
                      value={bufferDays}
                      onChange={(e) => setBufferDays(e.target.value)}
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-600">加急预计时效（天）</span>
                    <input
                      aria-label="加急预计时效天数"
                      type="number"
                      min="1"
                      max="60"
                      className="h-8 w-full rounded border border-slate-300 bg-white px-2 text-xs"
                      value={trialDays}
                      onChange={(e) => setTrialDays(e.target.value)}
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-600">加急件数（留空按缺口）</span>
                    <input
                      aria-label="加急件数"
                      type="number"
                      min="1"
                      className="h-8 w-full rounded border border-slate-300 bg-white px-2 text-xs"
                      value={trialQty}
                      onChange={(e) => setTrialQty(e.target.value)}
                    />
                  </label>
                  {data.cost_visible && (
                    <>
                      <label className="space-y-1">
                        <span className="text-[11px] text-slate-600">人工假设单件运价</span>
                        <input
                          aria-label="人工假设单件运价"
                          type="number"
                          step="0.01"
                          min="0.01"
                          placeholder="如 6.50"
                          className="h-8 w-full rounded border border-slate-300 bg-white px-2 text-xs"
                          value={trialRate}
                          onChange={(e) => setTrialRate(e.target.value)}
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-slate-600">币种</span>
                        <select
                          aria-label="人工假设币种"
                          className="h-8 w-full rounded border border-slate-300 bg-white px-2 text-xs"
                          value={trialCurrency}
                          onChange={(e) => setTrialCurrency(e.target.value as "USD" | "GBP")}
                        >
                          <option value="USD">USD</option>
                          <option value="GBP">GBP</option>
                        </select>
                      </label>
                    </>
                  )}
                </div>
                <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[11px] text-amber-800">
                    人工填报参数仅用于离线假设试算，不代表真实承运商报价，也不会写入业务表。
                  </span>
                  <Button size="sm" disabled={busy} onClick={triggerManualTrial}>
                    按假设重新试算
                  </Button>
                </div>
              </details>
            )}
          </CardContent>
        </Card>
      )}

      {/* 6. Carrier Inquiry Drafts & Post-Arrival Review + Agent 12 Reconciliation */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex items-center justify-between gap-2">
            <span className="text-sm font-semibold text-slate-900">
              承运商催查草案 ({data.carrier_inquiry_drafts.length})
            </span>
            <Badge tone="slate">只读可复制 · 不自动发送</Badge>
          </CardHeader>
          <CardContent className="space-y-2.5 text-xs">
            {data.carrier_inquiry_drafts.length === 0 ? (
              <div className="py-4 text-center text-slate-500">当前无须发起承运商催查的异常货件</div>
            ) : (
              data.carrier_inquiry_drafts.map((d) => (
                <div key={d.shipment_id} className="rounded-xl border border-slate-200 bg-slate-50/70 p-3">
                  <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                    <div className="font-semibold text-slate-900">
                      {d.shipment_no} · {d.carrier}（{d.purpose}）
                    </div>
                    <CopyDraftButton text={d.content} />
                  </div>
                  <pre className="whitespace-pre-wrap break-words rounded-lg border border-slate-200 bg-white p-2.5 font-sans text-[11.5px] leading-relaxed text-slate-700">
                    {d.content}
                  </pre>
                </div>
              ))
            )}
          </CardContent>
        </Card>

        <div className="space-y-4">
          <Card>
            <CardHeader className="flex items-center justify-between gap-2">
              <span className="text-sm font-semibold text-slate-900">实际到货偏差复盘</span>
              <Badge tone={data.delivery_review.sample_sufficiency === "sufficient" ? "emerald" : "amber"}>
                {data.delivery_review.sample_sufficiency === "sufficient" ? "样本充足" : "样本不足"}
              </Badge>
            </CardHeader>
            <CardContent className="space-y-2 text-xs text-slate-600">
              <div className="grid grid-cols-3 gap-2 rounded-lg border border-slate-200 bg-slate-50 p-2.5 text-center tabular-nums">
                <div>
                  <div className="text-[11px] text-slate-500">已闭环样本</div>
                  <div className="font-bold text-slate-900">{data.delivery_review.completed_sample_count} 票</div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-500">准点率</div>
                  <div className="font-bold text-slate-900">
                    {data.delivery_review.on_time_rate_pct !== null ? `${data.delivery_review.on_time_rate_pct}%` : "—"}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-500">平均偏差</div>
                  <div className="font-bold text-slate-900">
                    {data.delivery_review.avg_variance_days !== null
                      ? `${data.delivery_review.avg_variance_days > 0 ? "+" : ""}${data.delivery_review.avg_variance_days} 天`
                      : "—"}
                  </div>
                </div>
              </div>
              <p>{data.delivery_review.note}</p>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex items-center justify-between gap-2">
              <span className="text-sm font-semibold text-slate-900">Agent 12 智能补货口径对账</span>
              <Badge tone={data.agent12_reconciliation.status === "checked" ? "indigo" : "slate"}>
                {data.agent12_reconciliation.status}
              </Badge>
            </CardHeader>
            <CardContent className="space-y-2 text-xs text-slate-600">
              <p>{data.agent12_reconciliation.reason}</p>
              {data.agent12_reconciliation.items.map((item) => (
                <div
                  key={`${item.sku_code}-${item.warehouse_id}`}
                  className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5"
                >
                  <div className="font-mono font-semibold text-slate-900">
                    {item.sku_code}@{item.warehouse_code || item.warehouse_id} · 12 建议补货 {item.agent12_recommended_qty ?? "—"} 件
                  </div>
                  {item.differences.length > 0 ? (
                    <ul className="mt-1 list-disc pl-4 text-[11px] text-amber-900">
                      {item.differences.map((d, i) => (
                        <li key={i}>{d}</li>
                      ))}
                    </ul>
                  ) : (
                    <div className="mt-0.5 text-[11px] text-emerald-700">核心可售、日均销量与有效在途完全一致</div>
                  )}
                </div>
              ))}
              {data.restricted_tools.length > 0 && (
                <div className="flex items-start gap-1.5 rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-[11px] text-amber-900">
                  <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <div>
                    受限证据：{data.restricted_tools.map((r) => r.reason).join("；")}
                  </div>
                </div>
              )}
              {data.run_meta.fallback_reason && (
                <div className="flex items-start gap-1.5 rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-[11px] text-amber-900">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <div>{data.run_meta.fallback_reason}</div>
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
