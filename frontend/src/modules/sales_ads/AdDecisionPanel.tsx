import { useEffect, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  GitBranch,
  Lock,
  ShieldAlert,
  Sparkles,
  Table2,
  X,
} from "lucide-react";
import {
  fmtMoney,
  fmtPct,
  type AIScenarioResponse,
} from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader, erpInputClass, erpSelectClass } from "@/components/ui/primitives";
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";

export interface AdTypeSubtotal {
  ad_type: string;
  spend: number;
  attributed_sales: number;
  clicks: number;
  orders: number;
  acos_pct: number | null;
  roas: number | null;
  campaign_count: number;
}

export interface CurrencyWindowGroup {
  group_key: string;
  store_id: string;
  store_name: string;
  marketplace: string;
  currency: string;
  attribution_window: string;
  date_range: string | null;
  prev_date_range: string | null;
  spend: number;
  attributed_sales: number;
  clicks: number;
  orders: number;
  impressions: number;
  acos_pct: number | null;
  roas: number | null;
  cpc: number | null;
  ctr_pct: number | null;
  cvr_pct: number | null;
  cpa: number | null;
  prev_spend: number;
  prev_attributed_sales: number;
  prev_acos_pct: number | null;
  prev_roas: number | null;
  campaign_count: number;
  attribution_maturity_note: string;
  zero_denominator_notes: string[];
  ad_type_subtotals: AdTypeSubtotal[];
}

export interface BreakEvenEstimate {
  sku_code: string;
  store_id: string;
  currency: string;
  visibility: "visible" | "restricted" | "unavailable";
  status: "estimated" | "restricted" | "unavailable";
  revenue: number | null;
  cogs: number | null;
  platform_fee: number | null;
  refund: number | null;
  booked_ad_spend: number | null;
  booked_contribution_profit: number | null;
  pre_ad_contribution_profit: number | null;
  break_even_acos_pct: number | null;
  actual_acos_pct: number | null;
  acos_headroom_pct: number | null;
  profitable_under_pre_ad: boolean | null;
  formula: string;
  assumptions: string[];
  excluded_costs: string[];
  scope_note: string;
  gaps: string[];
}

export interface InventoryLinkage {
  sku_code: string;
  store_id: string;
  warehouse_id: string | null;
  visibility: "visible" | "restricted" | "missing";
  available: number | null;
  on_hand: number | null;
  reserved: number | null;
  damaged: number | null;
  inspection_hold: number | null;
  avg_daily_sales: number | null;
  fba_cover_days: number | null;
  inbound: number | null;
  inbound_eta: string | null;
  timely_inbound: number | null;
  projected_cover_days: number | null;
  stockout_gap_days: number | null;
  delayed_shipments: string[];
  domestic_available: number | null;
  is_stale: boolean;
  stale_reason: string | null;
  updated_at: string | null;
  current_stock_risk: "critical" | "low" | "healthy" | "slow_moving" | "unknown";
  historical_stockout_detected: boolean;
  historical_stockout_note: string | null;
  allow_scale_up: boolean;
  summary_note: string;
}

export interface NegativeCandidate {
  keyword_id: string;
  campaign_id: string;
  campaign_name: string | null;
  store_id: string;
  sku_code: string;
  term_type: string;
  keyword_text: string;
  match_type: string;
  clicks: number;
  spend: number;
  orders: number;
  attributed_sales: number;
  currency: string;
  status: string;
  eligible_for_negative: boolean;
  protection_reason: string | null;
  rule_code: string | null;
  attribution_delay_note: string | null;
}

export interface ActionAlternative {
  action_code: string;
  action_type: "maintain" | "decrease_budget" | "scale_up" | "negative_keywords";
  label: string;
  recommended: boolean;
  feasibility: "recommended" | "viable" | "blocked" | "not_meaningful";
  rationale: string;
  counter_arguments: string[];
  suggested_budget: number | null;
  budget_delta_note: string | null;
  utilization_note: string | null;
  keyword_ids: string[];
}

export interface BudgetDraftPrefill {
  campaign_id: string;
  campaign_name: string;
  store_id: string;
  currency: string;
  current_daily_budget: number;
  suggested_daily_budget: number;
  reason: string;
  caveat: string;
}

export interface NegativeDraftPrefill {
  store_id: string;
  campaign_id: string;
  keyword_ids: string[];
  keywords: string[];
  total_term_spend: number;
  currency: string;
  reason: string;
  caveat: string;
}

export interface CampaignDecision {
  campaign_id: string;
  campaign_name: string;
  store_id: string;
  store_name: string;
  sku_id: string;
  sku_code: string;
  ad_type: string;
  status: string;
  currency: string;
  attribution_window: string;
  date_range: string | null;
  prev_date_range: string | null;
  daily_budget: number;
  period_budget_cap: number;
  avg_daily_spend: number | null;
  budget_utilization_pct: number | null;
  budget_binding: boolean;
  budget_utilization_note: string;
  spend: number | null;
  attributed_sales: number | null;
  clicks: number | null;
  orders: number | null;
  impressions: number | null;
  acos_pct: number | null;
  roas: number | null;
  cpc: number | null;
  ctr_pct: number | null;
  cvr_pct: number | null;
  cpa: number | null;
  prev_spend: number | null;
  prev_attributed_sales: number | null;
  prev_acos_pct: number | null;
  prev_roas: number | null;
  attribution_note: string;
  zero_denominator_notes: string[];
  waste_score: number;
  waste_rank: number;
  severity: "high" | "medium" | "low" | "info";
  recommended_action: "maintain" | "decrease_budget" | "scale_up" | "negative_keywords";
  recommended_action_label: string;
  priority: "P0" | "P1" | "P2";
  review_after_days: number;
  stop_conditions: string[];
  key_evidence_ids: string[];
  counter_arguments: string[];
  alternatives: ActionAlternative[];
  break_even: BreakEvenEstimate;
  inventory: InventoryLinkage;
  negative_candidates: NegativeCandidate[];
  protected_keywords: NegativeCandidate[];
  prefill_budget_draft: BudgetDraftPrefill | null;
  prefill_negative_draft: NegativeDraftPrefill | null;
}

export interface ReviewWindowMetrics {
  date_range: string | null;
  days_with_data: number;
  spend: number | null;
  attributed_sales: number | null;
  avg_daily_spend: number | null;
  clicks: number | null;
  orders: number | null;
  acos_pct: number | null;
  roas: number | null;
}

export interface PostApprovalReviewItem {
  draft_id: string;
  action_type: string;
  title: string;
  store_id: string;
  campaign_id: string | null;
  campaign_name: string | null;
  sku_code: string | null;
  currency: string | null;
  approved_by: string | null;
  effective_at: string;
  effective_date: string;
  change_summary: string;
  status: "comparable" | "observing" | "insufficient_data";
  before_metrics: ReviewWindowMetrics;
  after_metrics: ReviewWindowMetrics;
  delta_notes: string[];
  observation_note: string;
  causality_caveat: string;
}

export interface AdOptimizationPayload {
  scope: Record<string, unknown>;
  currency_groups: CurrencyWindowGroup[];
  campaigns: CampaignDecision[];
  negative_candidates: NegativeCandidate[];
  protected_keywords: NegativeCandidate[];
  post_approval_reviews: PostApprovalReviewItem[];
  keyword_report_note: string;
  profit_visibility: "visible" | "restricted";
  inventory_visibility: "visible" | "restricted";
  billing_alerts: {
    batch_no: string;
    store_id: string;
    currency: string;
    period_label: string;
    diff_amount: number;
    diff_reason: string;
    status: string;
  }[];
  data_freshness_notes: string[];
  run_meta: {
    run_mode: "model" | "rules" | "partial";
    model_used: string;
    fallback_reason: string | null;
    unfinished_items: string[];
    rounds: number;
    model_calls: number;
    tools_called: string[];
    snapshot_changed: boolean;
    prompt_version: string;
  };
}

const PRESET_QUESTIONS = [
  "美国站哪些活动浪费预算？如果 A100 快断货还该加投吗？",
  "哪些活动 ACOS 高于盈亏平衡线，哪些可以维持或放量？",
  "哪些买家搜索词满足否词条件，小样本词是否已保护？",
];

const FEASIBILITY_META: Record<
  ActionAlternative["feasibility"],
  { label: string; tone: "emerald" | "indigo" | "rose" | "amber" | "slate" }
> = {
  recommended: { label: "优先推荐", tone: "indigo" },
  viable: { label: "备选可行", tone: "emerald" },
  not_meaningful: { label: "控耗/放量意义有限", tone: "amber" },
  blocked: { label: "已拦截", tone: "rose" },
};

const RUN_MODE_LABEL: Record<"model" | "rules" | "partial", { label: string; tone: "emerald" | "indigo" | "amber" }> = {
  model: { label: "Qwen 自主取证", tone: "emerald" },
  rules: { label: "确定性规则核算", tone: "indigo" },
  partial: { label: "部分降级", tone: "amber" },
};

interface AdDecisionPanelProps {
  result: AIScenarioResponse | null;
  loading: boolean;
  error: string | null;
  question: string;
  onQuestionChange: (q: string) => void;
  analysisMode: "auto" | "quick";
  onModeChange: (m: "auto" | "quick") => void;
  scopeLabel: string;
  canWriteAds: boolean;
  onRun: (override?: { campaignId?: string; skuCode?: string; question?: string }) => void;
  onClose?: () => void;
  onPrefillBudget: (prefill: BudgetDraftPrefill, traceId: string) => void;
  onSubmitNegative: (payload: {
    campaignId: string;
    keywordIds: string[];
    reason: string;
    requestKey: string;
  }) => Promise<void>;
}

function campaignKey(c: CampaignDecision) {
  return JSON.stringify([c.store_id, c.campaign_id, c.currency, c.attribution_window]);
}

export function AdDecisionPanel({
  result,
  loading,
  error,
  question,
  onQuestionChange,
  analysisMode,
  onModeChange,
  scopeLabel,
  canWriteAds,
  onRun,
  onClose,
  onPrefillBudget,
  onSubmitNegative,
}: AdDecisionPanelProps) {
  const analysis = result?.ad_analysis || null;
  const campaigns = analysis?.campaigns || [];
  const [activeCampId, setActiveCampId] = useState<string>("");
  const [selectedNegIds, setSelectedNegIds] = useState<string[]>([]);
  const [submittingNeg, setSubmittingNeg] = useState(false);
  const [showEvidence, setShowEvidence] = useState(false);

  useEffect(() => {
    const first = campaigns[0] ? campaignKey(campaigns[0]) : "";
    setActiveCampId((prev) => (campaigns.some((c) => campaignKey(c) === prev) ? prev : first));
    setSelectedNegIds([]);
    setShowEvidence(false);
  }, [result?.trace_id]);

  const activeCamp = campaigns.find((c) => campaignKey(c) === activeCampId) || campaigns[0] || null;

  useEffect(() => {
    if (!activeCamp) {
      setSelectedNegIds([]);
      return;
    }
    setSelectedNegIds(activeCamp.negative_candidates.map((k) => k.keyword_id));
  }, [activeCamp, result?.trace_id]);

  async function handleConfirmNegative() {
    if (!activeCamp || !selectedNegIds.length || !result) return;
    setSubmittingNeg(true);
    try {
      const sortedIds = [...selectedNegIds].sort();
      const key = `neg-${result.trace_id}-${activeCamp.campaign_id}-${sortedIds.join("_")}`.slice(0, 80);
      await onSubmitNegative({
        campaignId: activeCamp.campaign_id,
        keywordIds: sortedIds,
        reason:
          activeCamp.prefill_negative_draft?.reason ||
          `Agent 05 确认否词（${sortedIds.length} 词）`,
        requestKey: key,
      });
    } finally {
      setSubmittingNeg(false);
    }
  }

  return (
    <Card className="border-indigo-200/90 bg-white shadow-[0_2px_10px_rgba(30,41,59,0.05)]">
      <CardHeader className="flex flex-wrap items-center justify-between gap-2 bg-slate-50/80">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex h-7 w-7 items-center justify-center rounded-lg border border-indigo-200 bg-white text-indigo-600">
            <Sparkles className="h-4 w-4" />
          </span>
          <div>
            <div className="flex flex-wrap items-center gap-1.5 text-sm font-semibold text-slate-900">
              <span>Agent 05 · AI 广告投手决策台</span>
              <Badge tone="amber">演示数据</Badge>
              <Badge tone="slate">分析默认只读</Badge>
              {analysis && (
                <Badge tone={RUN_MODE_LABEL[analysis.run_meta.run_mode].tone}>
                  {RUN_MODE_LABEL[analysis.run_meta.run_mode].label}
                </Badge>
              )}
            </div>
            <div className="text-[11px] text-slate-500">当前范围：{scopeLabel}</div>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
          {result && (
            <>
              <span className="rounded border border-slate-200 bg-white px-2 py-0.5 font-mono text-slate-700">
                {result.model_used}
              </span>
              <span className="rounded border border-slate-200 bg-white px-2 py-0.5 tabular-nums">
                截至 {result.data_as_of}
              </span>
              <span className="rounded border border-slate-200 bg-white px-2 py-0.5 font-mono">
                {result.trace_id}
              </span>
            </>
          )}
          {onClose && (
            <Button size="sm" variant="ghost" aria-label="收起决策台" onClick={onClose}>
              <X className="h-3.5 w-3.5" />
            </Button>
          )}
        </div>
      </CardHeader>

      <CardContent className="space-y-4">
        {/* Controls & Question Bar */}
        <div className="space-y-2 rounded-xl border border-slate-200 bg-slate-50/70 p-3">
          <div className="flex flex-wrap items-end gap-2">
            <label className="min-w-[220px] flex-1 space-y-1 text-xs">
              <span className="font-medium text-slate-700">投放诊断问题（仅作业务提问，不突破岗位权限）</span>
              <input
                aria-label="广告诊断问题"
                value={question}
                maxLength={600}
                onChange={(e) => onQuestionChange(e.target.value)}
                placeholder="例如：美国站哪些活动浪费预算？如果 A100 快断货还该加投吗？"
                className={erpInputClass}
              />
            </label>
            <label className="w-36 space-y-1 text-xs">
              <span className="font-medium text-slate-700">运行模式</span>
              <select
                aria-label="广告诊断模式"
                value={analysisMode}
                onChange={(e) => onModeChange(e.target.value as "auto" | "quick")}
                className={`${erpSelectClass} w-full`}
              >
                <option value="auto">自主取证 (Qwen)</option>
                <option value="quick">快速规则核算</option>
              </select>
            </label>
            <Button size="sm" disabled={loading} onClick={() => onRun()}>
              <Sparkles className="h-3.5 w-3.5" />
              {loading ? "诊断中…" : "开始诊断"}
            </Button>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {PRESET_QUESTIONS.map((q) => (
              <button
                key={q}
                type="button"
                className="rounded-full border border-slate-200 bg-white px-2.5 py-1 text-[11px] text-slate-600 transition hover:border-indigo-300 hover:text-indigo-700"
                onClick={() => {
                  onQuestionChange(q);
                  onRun({ question: q });
                }}
              >
                {q}
              </button>
            ))}
          </div>
        </div>

        {loading && (
          <div className="flex items-center gap-2.5 rounded-xl border border-indigo-200 bg-indigo-50/50 p-3.5 text-xs text-indigo-900">
            <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-indigo-600" />
            <span>正在聚合授权站点广告事实，并按权限联动库存、盈亏平衡与搜索词保护规则…</span>
          </div>
        )}

        {error && (
          <div role="alert" className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {result && analysis && (
          <>
            {/* Degradation / Permission / Freshness Banners */}
            {analysis.run_meta.fallback_reason && (
              <div className="rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900">
                <div className="font-semibold">模型降级提示：{analysis.run_meta.fallback_reason}</div>
                {analysis.run_meta.unfinished_items.length > 0 && (
                  <div className="mt-1 text-[11px]">
                    未完成项：{analysis.run_meta.unfinished_items.join("；")}
                  </div>
                )}
              </div>
            )}

            {analysis.profit_visibility === "restricted" && (
              <div className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2 text-xs text-slate-700">
                <Lock className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                <span>
                  当前岗位无成本与贡献利润明细权限，已隐藏盈亏平衡 ACOS 及利润数值，仅基于广告效率和授权库存提供决策参考。
                </span>
              </div>
            )}

            {analysis.data_freshness_notes.length > 0 && (
              <div className="rounded-lg border border-amber-200/80 bg-amber-50/60 px-3.5 py-2 text-xs text-amber-900">
                {analysis.data_freshness_notes.join("；")}
              </div>
            )}

            {/* 1. Currency & Attribution Window Groups */}
            {analysis.currency_groups.length > 0 && (
              <section className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-semibold text-slate-700">
                  <span>同店铺 / 同币种 / 同归因窗口聚合总览</span>
                  <span className="font-normal text-slate-500">先汇总分子分母再求 ACOS / ROAS，绝不跨币种或跨窗口混算</span>
                </div>
                <div className="grid gap-3 md:grid-cols-2">
                  {analysis.currency_groups.map((g) => (
                    <div key={g.group_key} className="rounded-xl border border-slate-200 bg-slate-50/50 p-3.5 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-1.5">
                        <span className="font-semibold text-slate-900">{g.store_name}</span>
                        <div className="flex items-center gap-1.5">
                          <Badge tone="indigo">{g.currency}</Badge>
                          <Badge tone="slate">{g.attribution_window}</Badge>
                        </div>
                      </div>
                      <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4 tabular-nums">
                        <div>
                          <div className="text-[11px] text-slate-500">总花费</div>
                          <div className="font-semibold text-slate-900">{fmtMoney(g.spend, g.currency)}</div>
                        </div>
                        <div>
                          <div className="text-[11px] text-slate-500">归因销售</div>
                          <div className="font-semibold text-slate-900">{fmtMoney(g.attributed_sales, g.currency)}</div>
                        </div>
                        <div>
                          <div className="text-[11px] text-slate-500">ACOS</div>
                          <div className="font-semibold text-indigo-700">{fmtPct(g.acos_pct, 2)}</div>
                        </div>
                        <div>
                          <div className="text-[11px] text-slate-500">ROAS</div>
                          <div className="font-semibold text-slate-900">{g.roas ?? "—"}</div>
                        </div>
                      </div>
                      {g.ad_type_subtotals.length > 0 && (
                        <div className="mt-2 flex flex-wrap gap-1.5 border-t border-slate-200/80 pt-2 text-[11px] text-slate-600 tabular-nums">
                          {g.ad_type_subtotals.map((st) => (
                            <span key={st.ad_type} className="rounded bg-white px-2 py-0.5 border border-slate-200">
                              <b>{st.ad_type}</b>: {fmtMoney(st.spend, g.currency)} / {fmtMoney(st.attributed_sales, g.currency)} · ACOS {fmtPct(st.acos_pct, 2)}
                            </span>
                          ))}
                        </div>
                      )}
                      <div className="mt-2 text-[11px] text-slate-500">{g.attribution_maturity_note}</div>
                      {g.zero_denominator_notes.length > 0 && (
                        <div className="mt-1 text-[11px] text-amber-800">{g.zero_denominator_notes.join("；")}</div>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            )}

            {/* 2. Multi-Campaign Ranking Table */}
            {campaigns.length > 0 ? (
              <section className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-semibold text-slate-700">
                    活动优先级排名（共 {campaigns.length} 个 · 点击行下钻单活动决策）
                  </span>
                  <span className="text-[11px] text-slate-500">按浪费/风险优先排序</span>
                </div>
                <div className="overflow-x-auto rounded-xl border border-slate-200">
                  <ResponsiveTable className="w-full min-w-[780px] text-left text-xs">
                    <thead className="bg-slate-50 text-slate-600">
                      <tr>
                        <th className="px-3 py-2">#</th>
                        <th className="px-3 py-2">活动 / SKU</th>
                        <th className="px-3 py-2 text-right">花费 / 归因销售</th>
                        <th className="px-3 py-2 text-right">ACOS (上期)</th>
                        <th className="px-3 py-2 text-right">日预算 / 利用率</th>
                        <th className="px-3 py-2 text-right">盈亏平衡 ACOS</th>
                        <th className="px-3 py-2 text-right">FBA 覆盖</th>
                        <th className="px-3 py-2">首选建议</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {campaigns.map((c) => {
                        const selected = activeCamp === c;
                        return (
                          <tr
                            key={campaignKey(c)}
                            onClick={() => setActiveCampId(campaignKey(c))}
                            className={`cursor-pointer transition ${
                              selected ? "bg-indigo-50/70" : "hover:bg-slate-50/70"
                            }`}
                          >
                            <td className="px-3 py-2.5 font-mono font-semibold text-slate-500">#{c.waste_rank}</td>
                            <td className="px-3 py-2.5">
                              <div className="font-semibold text-slate-900">{c.campaign_name}</div>
                              <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-slate-500">
                                <Badge tone="indigo">{c.ad_type}</Badge>
                                <span className="font-mono">{c.sku_code}</span>
                                <span>{c.attribution_window}</span>
                              </div>
                            </td>
                            <td className="px-3 py-2.5 text-right tabular-nums">
                              <div>{fmtMoney(c.spend, c.currency)}</div>
                              <div className="text-[11px] text-slate-500">{fmtMoney(c.attributed_sales, c.currency)}</div>
                            </td>
                            <td className="px-3 py-2.5 text-right tabular-nums">
                              <Badge tone={c.severity === "high" ? "rose" : c.severity === "medium" ? "amber" : "emerald"}>
                                {c.acos_pct !== null ? fmtPct(c.acos_pct, 2) : c.spend === null ? "缺少数据" : "零销售"}
                              </Badge>
                              <div className="mt-0.5 text-[11px] text-slate-500">
                                上期 {c.prev_acos_pct !== null ? fmtPct(c.prev_acos_pct, 2) : "—"}
                              </div>
                            </td>
                            <td className="px-3 py-2.5 text-right tabular-nums">
                              <div>{fmtMoney(c.daily_budget, c.currency)}</div>
                              <div className="text-[11px] text-slate-500">
                                利用率 {c.budget_utilization_pct !== null ? fmtPct(c.budget_utilization_pct, 1) : "—"}
                              </div>
                            </td>
                            <td className="px-3 py-2.5 text-right tabular-nums">
                              {c.break_even.status === "estimated" ? (
                                <>
                                  <div className="font-semibold text-slate-900">
                                    {fmtPct(c.break_even.break_even_acos_pct, 2)}
                                  </div>
                                  <div
                                    className={`text-[11px] ${
                                      c.break_even.profitable_under_pre_ad ? "text-emerald-700" : "text-rose-600"
                                    }`}
                                  >
                                    {c.break_even.profitable_under_pre_ad ? "仍有空间" : "已穿透"}
                                  </div>
                                </>
                              ) : c.break_even.status === "restricted" ? (
                                <Badge tone="slate">权限隐藏</Badge>
                              ) : (
                                <Badge tone="amber">口径缺口</Badge>
                              )}
                            </td>
                            <td className="px-3 py-2.5 text-right tabular-nums">
                              {c.inventory.visibility === "visible" ? (
                                <>
                                  <span
                                    className={
                                      c.inventory.current_stock_risk === "critical"
                                        ? "font-bold text-rose-600"
                                        : "font-medium text-slate-800"
                                    }
                                  >
                                    {c.inventory.fba_cover_days !== null ? `${c.inventory.fba_cover_days} 天` : "—"}
                                  </span>
                                  {c.inventory.is_stale && <div className="text-[10px] text-amber-700">库存过期</div>}
                                </>
                              ) : (
                                <Badge tone="slate">受限</Badge>
                              )}
                            </td>
                            <td className="px-3 py-2.5">
                              <div className="flex flex-wrap items-center gap-1">
                                <Badge tone={c.priority === "P0" ? "rose" : c.priority === "P1" ? "indigo" : "slate"}>
                                  {c.priority}
                                </Badge>
                                <span className="font-medium text-slate-800">{c.recommended_action_label}</span>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </ResponsiveTable>
                </div>
              </section>
            ) : (
              <div className="rounded-xl border border-dashed border-slate-200 p-4 text-center text-xs text-slate-500">
                当前筛选范围暂无匹配的广告活动，请切换店铺、广告类型或时间周期后重试。
              </div>
            )}

            {/* 3. Single Campaign Drilldown: Profit, Stock, 4 Alternatives & Human-Confirmed Draft Prefill */}
            {activeCamp && (
              <section className="space-y-3 rounded-xl border border-indigo-200/80 bg-indigo-50/20 p-4">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-2 text-sm font-semibold text-slate-900">
                      <span>单活动下钻 · {activeCamp.campaign_name} · {activeCamp.attribution_window}</span>
                      <Badge tone="indigo">{activeCamp.ad_type}</Badge>
                      <Badge tone="slate">{activeCamp.sku_code}</Badge>
                      <Badge tone={activeCamp.priority === "P0" ? "rose" : activeCamp.priority === "P1" ? "indigo" : "slate"}>
                        {activeCamp.priority} · 建议 {activeCamp.review_after_days} 天后复查
                      </Badge>
                    </div>
                    <p className="mt-1 text-xs text-slate-600">{activeCamp.budget_utilization_note}</p>
                  </div>
                  {canWriteAds && activeCamp.prefill_budget_draft && (
                    <Button
                      size="sm"
                      onClick={() => onPrefillBudget(activeCamp.prefill_budget_draft!, result.trace_id)}
                    >
                      确认并预填预算调整草稿
                    </Button>
                  )}
                </div>

                {/* Profit & Inventory Linkage Side-by-Side */}
                <div className="grid gap-3 lg:grid-cols-2">
                  {/* Break-even Card */}
                  <div className="rounded-lg border border-slate-200 bg-white p-3.5 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-900">广告前贡献空间与盈亏平衡 ACOS</span>
                      <Badge
                        tone={
                          activeCamp.break_even.status === "estimated"
                            ? activeCamp.break_even.profitable_under_pre_ad
                              ? "emerald"
                              : "rose"
                            : "slate"
                        }
                      >
                        {activeCamp.break_even.status === "estimated"
                          ? `盈亏平衡 ${fmtPct(activeCamp.break_even.break_even_acos_pct, 2)}`
                          : activeCamp.break_even.status === "restricted"
                            ? "岗位权限隐藏"
                            : "无法匹配估算"}
                      </Badge>
                    </div>
                    <p className="mt-1.5 text-slate-600">{activeCamp.break_even.scope_note}</p>
                    {activeCamp.break_even.status === "estimated" && (
                      <div className="mt-2 grid grid-cols-2 gap-2 rounded-lg bg-slate-50 p-2.5 text-[11px] tabular-nums">
                        <div>销售净收入：{fmtMoney(activeCamp.break_even.revenue, activeCamp.currency)}</div>
                        <div>广告前贡献利润：{fmtMoney(activeCamp.break_even.pre_ad_contribution_profit, activeCamp.currency)}</div>
                        <div>已扣广告贡献利润：{fmtMoney(activeCamp.break_even.booked_contribution_profit, activeCamp.currency)}</div>
                        <div>账本广告费：{fmtMoney(activeCamp.break_even.booked_ad_spend, activeCamp.currency)}</div>
                      </div>
                    )}
                    <div className="mt-2 text-[11px] text-slate-500">
                      <div>公式：{activeCamp.break_even.formula}</div>
                      <div className="mt-0.5">
                        未计成本：{activeCamp.break_even.excluded_costs.join("、")}
                      </div>
                      {activeCamp.break_even.gaps.length > 0 && (
                        <div className="mt-0.5 text-amber-800">
                          缺口/提示：{activeCamp.break_even.gaps.join("；")}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Inventory & ETA Linkage Card */}
                  <div className="rounded-lg border border-slate-200 bg-white p-3.5 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-900">库存与在途 ETA 联动</span>
                      <Badge
                        tone={
                          activeCamp.inventory.current_stock_risk === "critical"
                            ? "rose"
                            : activeCamp.inventory.is_stale
                              ? "amber"
                              : activeCamp.inventory.allow_scale_up
                                ? "emerald"
                                : "slate"
                        }
                      >
                        {activeCamp.inventory.visibility === "restricted"
                          ? "无仓权受限"
                          : activeCamp.inventory.is_stale
                            ? "库存数据过期"
                            : activeCamp.inventory.allow_scale_up
                              ? "满足放量库存条件"
                              : "当前不宜放量"}
                      </Badge>
                    </div>
                    <p className="mt-1.5 text-slate-600">{activeCamp.inventory.summary_note}</p>
                    {activeCamp.inventory.visibility === "visible" && (
                      <div className="mt-2 grid grid-cols-2 gap-2 rounded-lg bg-slate-50 p-2.5 text-[11px] tabular-nums">
                        <div>FBA 可售：{activeCamp.inventory.available ?? "—"} 件</div>
                        <div>当前覆盖：{activeCamp.inventory.fba_cover_days ?? "—"} 天</div>
                        <div>在途 / 售罄前入库：{activeCamp.inventory.inbound ?? "—"} / {activeCamp.inventory.timely_inbound ?? "—"} 件</div>
                        <div>预计到仓 ETA：{activeCamp.inventory.inbound_eta || "—"}</div>
                      </div>
                    )}
                    {activeCamp.inventory.historical_stockout_note && (
                      <div className="mt-2 text-[11px] text-slate-500">
                        历史断货区分：{activeCamp.inventory.historical_stockout_note}
                      </div>
                    )}
                  </div>
                </div>

                {/* 4 Action Alternatives Comparison */}
                <div className="space-y-2">
                  <div className="text-xs font-semibold text-slate-800">多方案对比与反方理由</div>
                  <div className="grid gap-2.5 md:grid-cols-2">
                    {activeCamp.alternatives.map((alt) => {
                      const meta = FEASIBILITY_META[alt.feasibility];
                      return (
                        <div
                          key={alt.action_code}
                          className={`rounded-lg border p-3 text-xs ${
                            alt.recommended
                              ? "border-indigo-300 bg-white shadow-2xs"
                              : "border-slate-200 bg-white/80"
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-1.5">
                            <span className="font-semibold text-slate-900">{alt.label}</span>
                            <Badge tone={meta.tone}>{meta.label}</Badge>
                          </div>
                          <p className="mt-1.5 leading-relaxed text-slate-700">{alt.rationale}</p>
                          {alt.budget_delta_note && (
                            <div className="mt-1 text-[11px] text-indigo-700">{alt.budget_delta_note}</div>
                          )}
                          {alt.counter_arguments.length > 0 && (
                            <div className="mt-1.5 rounded bg-amber-50/70 px-2.5 py-1.5 text-[11px] text-amber-900">
                              <b>反对理由/风险：</b>
                              {alt.counter_arguments.join("；")}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Stop Conditions */}
                {activeCamp.stop_conditions.length > 0 && (
                  <div className="rounded-lg border border-slate-200 bg-white px-3.5 py-2.5 text-xs text-slate-700">
                    <b>复查周期与停止条件（{activeCamp.review_after_days} 天后复查）：</b>
                    {activeCamp.stop_conditions.join("；")}
                  </div>
                )}

                {/* Negative Keyword Candidates + Small Sample Protection */}
                {(activeCamp.negative_candidates.length > 0 || activeCamp.protected_keywords.length > 0) && (
                  <div className="rounded-lg border border-slate-200 bg-white p-3.5 text-xs space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <span className="font-semibold text-slate-900">搜索词否词候选与小样本保护</span>
                        <span className="ml-2 text-[11px] text-slate-500">{analysis.keyword_report_note}</span>
                      </div>
                      {canWriteAds && activeCamp.negative_candidates.length > 0 && (
                        <Button
                          size="sm"
                          disabled={selectedNegIds.length === 0 || submittingNeg}
                          onClick={() => void handleConfirmNegative()}
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" />
                          {submittingNeg ? "提交中…" : `确认提交否词草稿 (${selectedNegIds.length})`}
                        </Button>
                      )}
                    </div>

                    {activeCamp.negative_candidates.length > 0 && (
                      <div className="space-y-1.5">
                        {activeCamp.negative_candidates.map((k) => {
                          const checked = selectedNegIds.includes(k.keyword_id);
                          return (
                            <label
                              key={k.keyword_id}
                              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-200/80 bg-rose-50/30 px-3 py-2"
                            >
                              <span className="flex items-center gap-2">
                                {canWriteAds && (
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={(e) =>
                                      setSelectedNegIds((prev) =>
                                        e.target.checked
                                          ? [...prev, k.keyword_id]
                                          : prev.filter((id) => id !== k.keyword_id),
                                      )
                                    }
                                  />
                                )}
                                <span className="font-mono font-semibold text-slate-900">{k.keyword_text}</span>
                                <Badge tone="slate">{k.term_type}</Badge>
                                {k.rule_code && <Badge tone="indigo">{k.rule_code}</Badge>}
                              </span>
                              <span className="tabular-nums text-rose-700">
                                点击 {k.clicks} · 花费 {fmtMoney(k.spend, k.currency)} · 0 单
                              </span>
                            </label>
                          );
                        })}
                      </div>
                    )}

                    {activeCamp.protected_keywords.length > 0 && (
                      <div className="rounded-lg border border-amber-200 bg-amber-50/60 p-2.5 text-[11px] text-amber-900">
                        <b>小样本保护（点击 &lt; 10 次禁止否词）：</b>
                        {activeCamp.protected_keywords
                          .map((p) => `${p.keyword_text}（${p.clicks} 次点击 / ${fmtMoney(p.spend, p.currency)}）`)
                          .join("、")}
                      </div>
                    )}
                  </div>
                )}
              </section>
            )}

            {/* 4. Execution Trace (Actual Tool Calls Only) */}
            {result.graph_trace.length > 0 && (
              <section className="space-y-1.5">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-700">
                  <GitBranch className="h-3.5 w-3.5 text-slate-500" />
                  <span>
                    执行轨迹（{analysis.run_meta.rounds} 轮取证 · {analysis.run_meta.model_calls} 次模型调用）
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  {result.graph_trace.map((step, idx) => (
                    <div key={idx} className="flex items-center gap-1.5">
                      <div className="flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px]">
                        <span className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-slate-800 text-[10px] font-semibold text-white">
                          {idx + 1}
                        </span>
                        <span className="font-mono font-semibold text-slate-800">{step.node}</span>
                        <span className="text-slate-600">{step.summary}</span>
                      </div>
                      {idx < result.graph_trace.length - 1 && (
                        <ArrowRight className="h-3 w-3 shrink-0 text-slate-300" />
                      )}
                    </div>
                  ))}
                </div>
              </section>
            )}

            {/* 5. Collapsible Evidence Table */}
            {result.evidence.length > 0 && (
              <section className="space-y-2">
                <div className="flex items-center justify-between">
                  <button
                    type="button"
                    onClick={() => setShowEvidence((v) => !v)}
                    className="inline-flex items-center gap-1.5 text-xs font-semibold text-indigo-700 hover:underline"
                  >
                    <Table2 className="h-3.5 w-3.5" />
                    <span>可追溯数据证据 ({result.evidence.length} 条)</span>
                    {showEvidence ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  </button>
                </div>
                {showEvidence && (
                  <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                        <tr>
                          <th className="whitespace-nowrap px-3 py-2">证据编号 / 来源</th>
                          <th className="whitespace-nowrap px-3 py-2">指标</th>
                          <th className="whitespace-nowrap px-3 py-2">计算值</th>
                          <th className="px-3 py-2">口径与备注</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {result.evidence.map((ev, idx) => (
                          <tr key={idx}>
                            <td className="whitespace-nowrap px-3 py-2 font-mono text-[11px] text-slate-500">
                              {ev.evidence_id ? `[${ev.evidence_id}] ` : ""}
                              {ev.source_type}:{ev.source_id}
                            </td>
                            <td className="px-3 py-2 font-medium text-slate-800">{ev.metric}</td>
                            <td className="whitespace-nowrap px-3 py-2 font-semibold tabular-nums text-indigo-700">
                              {ev.value === null || ev.value === undefined ? "—" : String(ev.value)}{" "}
                              {ev.currency || ev.unit || ""}
                            </td>
                            <td className="px-3 py-2 text-slate-600">{ev.calculation_note || ev.time_range || "—"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            )}

            {/* 6. Limitations */}
            {result.limitations.length > 0 && (
              <div className="flex items-start gap-2 rounded-xl border border-amber-200/90 bg-amber-50/60 p-3 text-xs text-amber-950">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                <div>
                  <span className="font-semibold">口径与风控红线：</span>
                  {result.limitations.join("；")}
                </div>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
