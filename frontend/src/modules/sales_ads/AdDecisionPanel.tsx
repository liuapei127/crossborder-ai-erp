import { useEffect, useRef, useState } from "react";
import { DiagnosisReport } from "@/components/ai/DiagnosisReport";
import { AdDecisionBrief, campaignAdvice, campaignKey } from "./AdDecisionBrief";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Info,
  Lock,
  ShieldAlert,
  Sparkles,
  X,
} from "lucide-react";
import {
  fmtMoney,
  fmtPct,
  type AIScenarioResponse,
} from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader, erpSelectClass } from "@/components/ui/primitives";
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

export const defaultAdQuestion = "请分析所选范围的广告表现，找出浪费预算和可能断货的商品，并按优先级给出投放建议。";
const PRESET_QUESTIONS: { label: string; question: string }[] = [
  { label: "综合投放诊断", question: defaultAdQuestion },
  {
    label: "预算浪费排查",
    question: "哪些广告或搜索词花费高、转化低？请列出浪费预算的依据和调整建议。",
  },
  { label: "库存与断货风险", question: "结合可售库存和在途到货时间，哪些商品有断货风险？是否适合继续加投？" },
  {
    label: "盈亏平衡对比",
    question: "哪些活动 ACOS 高于盈亏平衡线，哪些可以维持或放量？",
  },
  {
    label: "否词与小样本",
    question: "哪些买家搜索词满足否词条件，小样本词是否已保护？",
  },
  { label: "自定义问题", question: "" },
];

const FEASIBILITY_META: Record<
  ActionAlternative["feasibility"],
  { label: string; tone: "emerald" | "indigo" | "rose" | "amber" | "slate" }
> = {
  recommended: { label: "优先推荐", tone: "indigo" },
  viable: { label: "备选可行", tone: "emerald" },
  not_meaningful: { label: "意义有限", tone: "amber" },
  blocked: { label: "已拦截", tone: "rose" },
};

const RUN_MODE_LABEL: Record<"model" | "rules" | "partial", { label: string; tone: "emerald" | "indigo" | "amber" }> = {
  model: { label: "Qwen 自主取证", tone: "emerald" },
  rules: { label: "规则核算", tone: "indigo" },
  partial: { label: "部分降级", tone: "amber" },
};

interface AdDecisionPanelProps {
  preview?: React.ReactNode;
  result: AIScenarioResponse | null;
  loading: boolean;
  error: string | null;
  question: string;
  onQuestionChange: (q: string) => void;
  analysisMode: "auto" | "quick";
  onModeChange: (m: "auto" | "quick") => void;
  scopeLabel: string;
  canWriteAds: boolean;
  onRun: () => void;
  onClose?: () => void;
  onPrefillBudget: (prefill: BudgetDraftPrefill, traceId: string) => void;
  onSubmitNegative: (payload: {
    campaignId: string;
    keywordIds: string[];
    reason: string;
    requestKey: string;
  }) => Promise<void>;
}

function conciseLine(text: string, max = 56): string {
  const first = text.split(/[；。\n]/)[0]?.trim() || text.trim();
  return first.length > max ? `${first.slice(0, max)}…` : first;
}

export function AdDecisionPanel({
  preview,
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
  const [editing, setEditing] = useState(false);
  useEffect(() => { setEditing(false); }, [result?.trace_id]);

  return (
    <Card className="border-slate-200/90 bg-white shadow-[0_2px_12px_rgba(15,23,42,0.05)]">
      {/* 1. Clean Header */}
      <CardHeader className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 bg-white px-5 py-3.5">
        <div className="flex items-center gap-3">
          <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-indigo-50 text-indigo-600">
            <Sparkles className="h-4 w-4" />
          </span>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold tracking-tight text-slate-900">
                {analysis ? "本次诊断" : "确认投放范围与问题"}
              </span>
              {analysis && (
                <Badge tone={RUN_MODE_LABEL[analysis.run_meta.run_mode].tone}>
                  {RUN_MODE_LABEL[analysis.run_meta.run_mode].label}
                </Badge>
              )}
            </div>
            <div className="mt-0.5 text-xs text-slate-500">
              诊断范围：{scopeLabel}
              {result?.data_as_of ? ` · 统计窗口 ${result.data_as_of}` : ""}
            </div>
          </div>
        </div>
        {onClose && (
          <Button size="sm" variant="ghost" aria-label="收起决策台" onClick={onClose}>
            <X className="h-4 w-4" />
          </Button>
        )}
      </CardHeader>

      <CardContent className="space-y-6 p-5">
        {result && <div className="flex flex-wrap items-center gap-3 text-sm">
          <span className="min-w-0 flex-1">{question}</span>
          <Button size="sm" variant="outline" onClick={()=>setEditing(!editing)}>{editing ? "收起条件" : "修改条件"}</Button>
          {!editing && <Button size="sm" disabled={loading} onClick={onRun}>重新诊断</Button>}
        </div>}
        <fieldset hidden={!!result && !editing} disabled={loading} className="min-w-0 space-y-3">
          <legend className="text-sm font-semibold text-slate-900">诊断目标</legend>
          <div className="flex flex-wrap gap-2">
            {PRESET_QUESTIONS.map((item) => (
              <button
                key={item.label}
                type="button"
                aria-pressed={item.question ? question === item.question : !PRESET_QUESTIONS.some((p) => p.question && p.question === question)}
                className="rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-700 hover:border-indigo-300 aria-pressed:border-indigo-500 aria-pressed:bg-indigo-50 aria-pressed:font-semibold aria-pressed:text-indigo-800"
                onClick={() => {
                  onQuestionChange(item.question);
                  document.getElementById("ad-diagnosis-question")?.focus();
                }}
              >
                {item.label}
              </button>
            ))}
          </div>
          <label htmlFor="ad-diagnosis-question" className="block text-sm font-medium text-slate-800">
            本次诊断问题（可编辑）
          </label>
          <textarea
              id="ad-diagnosis-question"
              aria-label="广告诊断问题"
              value={question}
              maxLength={600}
              rows={3}
              onChange={(e) => onQuestionChange(e.target.value)}
              placeholder="例如：哪些搜索词有点击却没有带来订单？"
              className="block w-full resize-y rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm leading-6 text-slate-900 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-100"
            />
          <div className="flex flex-wrap items-center gap-3">
            <span className="mr-auto text-xs text-slate-600">
              {analysisMode === "quick" ? "快速模式按固定规则核算，不使用 AI 自主取证。" : "选择目标只会填入问题。"}
              诊断不会修改广告预算。
            </span>
            <select
              aria-label="广告诊断模式"
              value={analysisMode}
              onChange={(e) => onModeChange(e.target.value as "auto" | "quick")}
              className={`${erpSelectClass} w-36`}
            >
              <option value="auto">自主取证 (Qwen)</option>
              <option value="quick">快速规则核算</option>
            </select>
            <Button size="sm" disabled={loading || !question.trim()} onClick={() => onRun()}>
              <Sparkles className="h-3.5 w-3.5" />
              {loading ? "诊断中…" : result ? "重新诊断" : "开始诊断"}
            </Button>
          </div>
        </fieldset>

        {loading && (preview ??
          <div className="flex items-center gap-2.5 rounded-xl border border-indigo-200/80 bg-indigo-50/40 px-4 py-3 text-xs text-indigo-900">
            <span className="h-2 w-2 animate-pulse rounded-full bg-indigo-600" />
            <span role="status">正在{analysisMode === "quick" ? "按规则核算" : "分析"}所选范围内的广告数据，请稍候…</span>
          </div>
        )}

        {error && (
          <div role="alert" className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {result && analysis && (
          <AdDecisionReport key={result.trace_id} result={result} analysis={analysis}
            actions={canWriteAds ? {onPrefillBudget, onSubmitNegative} : undefined}/>
        )}
      </CardContent>
    </Card>
  );
}

export function AdDecisionReport({result, analysis, actions}: {
  result: AIScenarioResponse;
  analysis: AdOptimizationPayload;
  actions?: Pick<AdDecisionPanelProps, "onPrefillBudget" | "onSubmitNegative">;
}) {
  const campaigns = analysis.campaigns;
  const [activeCampId, setActiveCampId] = useState<string>("");
  const [selectedNegIds, setSelectedNegIds] = useState<string[]>([]);
  const [submittingNeg, setSubmittingNeg] = useState(false);
  const [showAllAlts, setShowAllAlts] = useState(false);
  const [showCaliber, setShowCaliber] = useState(false);
  const decision = useRef<HTMLElement>(null);
  const keywords = useRef<HTMLDivElement>(null);
  const calculation = useRef<HTMLDetailsElement>(null);

  function review(campaign: CampaignDecision, target: "decision" | "keywords" | "calculation") {
    setActiveCampId(campaignKey(campaign));
    requestAnimationFrame(() => {
      if (target === "calculation" && calculation.current) calculation.current.open = true;
      const section = { decision, keywords, calculation }[target].current;
      section?.focus({ preventScroll: true });
      section?.scrollIntoView({ block: "start" });
    });
  }

  useEffect(() => {
    const first = campaigns[0] ? campaignKey(campaigns[0]) : "";
    setActiveCampId((prev) => (campaigns.some((c) => campaignKey(c) === prev) ? prev : first));
    setSelectedNegIds([]);
    setShowAllAlts(false);
    setShowCaliber(false);
  }, [result.trace_id]);

  const activeCamp = campaigns.find((c) => campaignKey(c) === activeCampId) || campaigns[0] || null;

  useEffect(() => {
    if (!activeCamp) {
      setSelectedNegIds([]);
      return;
    }
    setSelectedNegIds(activeCamp.negative_candidates.map((k) => k.keyword_id));
    setShowAllAlts(false);
  }, [activeCamp, result.trace_id]);

  async function handleConfirmNegative() {
    if (!activeCamp || !selectedNegIds.length || !actions) return;
    setSubmittingNeg(true);
    try {
      const sortedIds = [...selectedNegIds].sort();
      const key = `neg-${result.trace_id}-${activeCamp.campaign_id}-${sortedIds.join("_")}`.slice(0, 80);
      await actions.onSubmitNegative({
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

  const caliberNotes = [
    ...analysis.data_freshness_notes,
    ...analysis.currency_groups.map((g) => g.attribution_maturity_note).filter(Boolean),
    ...analysis.currency_groups.flatMap((g) => g.zero_denominator_notes),
  ];

  return (
    <DiagnosisReport result={result} detailLabel="活动与优化"
      lead={open=><AdDecisionBrief summary={result.summary} campaigns={campaigns}
        onReview={(campaign,target)=>{open();review(campaign,target)}}/>}
      notices={<>
      {/* Critical banners only (degradation / restricted permission) */}
      {analysis.run_meta.fallback_reason && (
        <div className="rounded-xl border border-amber-200 bg-amber-50/70 px-4 py-2.5 text-xs text-amber-900">
          <span className="font-semibold">已切换规则核算：</span>
          {analysis.run_meta.fallback_reason}
        </div>
      )}

      {analysis.profit_visibility === "restricted" && (
        <div className="flex items-center gap-2 rounded-xl border border-slate-200 bg-slate-50 px-4 py-2.5 text-xs text-slate-600">
          <Lock className="h-3.5 w-3.5 shrink-0 text-slate-400" />
          <span>当前岗位隐藏成本与盈亏平衡数值，仅展示广告效率与授权库存。</span>
        </div>
      )}

      </>}
      overview={()=> <div className="mt-4">
      {analysis.currency_groups.length > 0 && (
        <section className="space-y-2.5">
          <div
            className={`grid gap-4 ${
              analysis.currency_groups.length === 1 ? "grid-cols-1" : "grid-cols-1 lg:grid-cols-2"
            }`}
          >
            {analysis.currency_groups.map((g) => (
              <div
                key={g.group_key}
                className="rounded-xl border border-slate-200/90 bg-slate-50/60 px-5 py-4"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold text-slate-900">{g.store_name}</span>
                    <Badge tone="indigo">{g.currency}</Badge>
                    <Badge tone="slate">{g.attribution_window}</Badge>
                  </div>
                  {g.ad_type_subtotals.length > 1 && (
                    <div className="flex flex-wrap gap-1.5 text-[11px] text-slate-500 tabular-nums">
                      {g.ad_type_subtotals.map((st) => (
                        <span
                          key={st.ad_type}
                          className="rounded-md border border-slate-200/80 bg-white px-2 py-0.5"
                        >
                          <b className="text-slate-700">{st.ad_type}</b> · ACOS {fmtPct(st.acos_pct, 2)}
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                <div className="mt-4 grid grid-cols-2 gap-4 sm:grid-cols-4 tabular-nums">
                  <div>
                    <div className="text-xs text-slate-500">广告花费</div>
                    <div className="mt-1 text-lg font-semibold text-slate-900">
                      {fmtMoney(g.spend, g.currency)}
                    </div>
                  </div>
                  <div>
                    <div className="text-xs text-slate-500">广告归因销售额</div>
                    <div className="mt-1 text-lg font-semibold text-slate-900">
                      {fmtMoney(g.attributed_sales, g.currency)}
                    </div>
                  </div>
                  <div>
                    <div className="text-xs text-slate-500">广告成本占比 ACOS</div>
                    <div className="mt-1 text-lg font-semibold text-indigo-700">
                      {fmtPct(g.acos_pct, 2)}
                    </div>
                  </div>
                  <div>
                    <div className="text-xs text-slate-500">广告支出回报率 ROAS</div>
                    <div className="mt-1 text-lg font-semibold text-slate-900">
                      {g.roas ?? "—"}
                    </div>
                  </div>
                </div>
              </div>
            ))}
          </div>

          {/* Single quiet expandable line for data freshness / attribution maturity */}
          {caliberNotes.length > 0 && (
            <div className="rounded-lg bg-slate-50/80 px-3.5 py-2 text-xs text-slate-500">
              <button
                type="button"
                onClick={() => setShowCaliber((v) => !v)}
                className="flex w-full items-center justify-between gap-2 text-left hover:text-slate-800"
              >
                <span className="flex items-center gap-1.5 truncate">
                  <Info className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                  <span className="truncate">
                    口径提示：{conciseLine(caliberNotes[0], 68)}
                    {caliberNotes.length > 1 ? `（共 ${caliberNotes.length} 条）` : ""}
                  </span>
                </span>
                <span className="inline-flex shrink-0 items-center gap-0.5 text-[11px] font-medium text-indigo-600">
                  {showCaliber ? "收起" : "详情"}
                  {showCaliber ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                </span>
              </button>
              {showCaliber && (
                <ul className="mt-2 space-y-1 border-t border-slate-200/70 pt-2 text-[11px] leading-relaxed text-slate-600">
                  {caliberNotes.map((n, i) => (
                    <li key={i}>· {n}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </section>
      )}

      </div>}>
      <div className="space-y-6">
      {campaigns.length > 0 ? (
        <section className="space-y-2.5">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-slate-800">
              广告活动对比（{campaigns.length}）
            </span>
            <span className="text-slate-400">按风险排序 · 点击行查看决策</span>
          </div>
          <div className="overflow-x-auto rounded-xl border border-slate-200/90">
            <ResponsiveTable className="w-full min-w-[620px] text-left text-xs">
              <thead className="bg-slate-50/90 text-slate-500">
                <tr>
                  <th className="px-3.5 py-2.5 font-medium">活动 / SKU</th>
                  <th className="px-3.5 py-2.5 text-right font-medium">ACOS</th>
                  <th className="px-3.5 py-2.5 text-right font-medium">预估盈亏平衡 ACOS</th>
                  <th className="px-3.5 py-2.5 text-right font-medium">FBA 覆盖</th>
                  <th className="px-3.5 py-2.5 font-medium">首选建议</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {campaigns.map((c) => {
                  const selected = activeCamp === c;
                  return (
                    <tr
                      key={campaignKey(c)}
                      onClick={() => review(c, "decision")}
                      className={`cursor-pointer transition ${
                        selected
                          ? "bg-indigo-50/60 shadow-[inset_3px_0_0_0_#4f46e5]"
                          : "hover:bg-slate-50/70"
                      }`}
                    >
                      <td className="px-3.5 py-3">
                        <button type="button" aria-pressed={selected} className="text-left font-semibold text-slate-900 hover:text-indigo-700"
                          onClick={e => { e.stopPropagation(); review(c, "decision"); }}>
                          {c.campaign_name}
                        </button>
                        <div className="mt-0.5 text-[11px] text-slate-500">
                          {c.ad_type} · <span className="font-mono">{c.sku_code}</span>
                          {analysis.currency_groups.length > 1 && ` · ${c.store_name} · ${c.currency} · ${c.attribution_window}`}
                        </div>
                      </td>
                      <td className="px-3.5 py-3 text-right tabular-nums">
                        <Badge tone={c.acos_pct == null || c.break_even.profitable_under_pre_ad == null ? "slate"
                          : c.break_even.profitable_under_pre_ad ? "emerald" : "rose"}>
                          {c.acos_pct !== null ? fmtPct(c.acos_pct, 2) : c.spend === null ? "缺数据" : "无归因销售"}
                        </Badge>
                      </td>
                      <td className="px-3.5 py-3 text-right tabular-nums">
                        {c.break_even.status === "estimated" ? (
                          <span className="font-medium text-slate-900">{fmtPct(c.break_even.break_even_acos_pct, 2)}</span>
                        ) : c.break_even.status === "restricted" ? (
                          <span className="text-slate-400">权限隐藏</span>
                        ) : (
                          <span className="text-amber-600">口径缺口</span>
                        )}
                      </td>
                      <td className="px-3.5 py-3 text-right tabular-nums">
                        {c.inventory.visibility === "visible" ? (
                          <>
                            <span
                              className={
                                c.inventory.current_stock_risk === "critical"
                                  ? "font-semibold text-rose-600"
                                  : "text-slate-800"
                              }
                            >
                              {c.inventory.fba_cover_days !== null ? `${c.inventory.fba_cover_days} 天` : "—"}
                            </span>
                            {c.inventory.is_stale && <div className="text-[10px] text-amber-600">数据过期</div>}
                          </>
                        ) : (
                          <span className="text-slate-500">{c.inventory.visibility === "restricted" ? "权限隐藏" : "缺数据"}</span>
                        )}
                      </td>
                      <td className="px-3.5 py-3">
                        <div className="flex items-center gap-1.5">
                          <Badge tone={c.priority === "P0" ? "rose" : c.priority === "P1" ? "indigo" : "slate"}>
                            {c.priority}
                          </Badge>
                          <span className="font-medium text-slate-800">{campaignAdvice(c).label}</span>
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
        <div className="rounded-xl border border-dashed border-slate-200 py-6 text-center text-xs text-slate-500">
          当前筛选范围暂无匹配的广告活动，请切换店铺、广告类型或时间周期后重试。
        </div>
      )}

      {/* 5. Focused Single-Campaign Decision View */}
      {activeCamp && (
        <section ref={decision} tabIndex={-1} aria-label="活动投放建议"
          className="ad-review-target space-y-4 rounded-2xl border border-slate-200/90 bg-slate-50/50 p-3 sm:p-5">
          {/* 5A. Hero Recommendation Header */}
          <div className="flex flex-wrap items-start justify-between gap-4 border-b border-slate-200/70 pb-4">
            <div className="min-w-0 space-y-1.5 [overflow-wrap:anywhere]">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={activeCamp.priority === "P0" ? "rose" : activeCamp.priority === "P1" ? "indigo" : "slate"}>
                  {activeCamp.priority}
                </Badge>
                <h3 className="text-base font-semibold text-slate-900">
                  {activeCamp.campaign_name}
                </h3>
                <span className="text-xs text-slate-500">
                  {activeCamp.ad_type} · <span className="font-mono">{activeCamp.sku_code}</span> · {activeCamp.attribution_window}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <span className="font-semibold text-indigo-700">
                  {activeCamp.prefill_budget_draft ? campaignAdvice(activeCamp).label : activeCamp.recommended_action_label}
                </span>
                {activeCamp.prefill_budget_draft && (
                  <span className="rounded-md bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700 tabular-nums">
                    日预算 {fmtMoney(activeCamp.prefill_budget_draft.current_daily_budget, activeCamp.currency)} →{" "}
                    {fmtMoney(activeCamp.prefill_budget_draft.suggested_daily_budget, activeCamp.currency)}
                  </span>
                )}
                {activeCamp.alternatives.length > 0 && <span className="text-xs text-slate-500">{activeCamp.review_after_days} 天后复查</span>}
              </div>
              {activeCamp.prefill_budget_draft && <p className="text-xs text-slate-600">预算调整经人工审批后生效，预算差额不代表实际节省。</p>}
            </div>
            {actions && activeCamp.prefill_budget_draft && (
              <Button
                size="sm"
                onClick={() => actions.onPrefillBudget(activeCamp.prefill_budget_draft!, result.trace_id)}
              >
                确认并预填预算调整草稿
              </Button>
            )}
          </div>

          {/* 5B. Actionable Negative Keywords */}
          {(activeCamp.negative_candidates.length > 0 || activeCamp.protected_keywords.length > 0) && (
            <div ref={keywords} role="region" tabIndex={-1} aria-label="搜索词优化建议" className="ad-review-target space-y-3 rounded-xl border border-slate-200/80 bg-white p-4 text-xs [overflow-wrap:anywhere]">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="font-semibold text-slate-800">搜索词优化建议</span>
                  {activeCamp.negative_candidates.length > 0 && (
                    <Badge tone="rose">{activeCamp.negative_candidates.length} 个候选词</Badge>
                  )}
                </div>
                {actions && activeCamp.negative_candidates.length > 0 && (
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
                <div className="divide-y divide-slate-100 rounded-lg border border-slate-200/80">
                  <p className="px-3.5 py-2 leading-relaxed text-slate-600">以下搜索词有点击但暂无订单。请先排除延迟转化，再确认是否与商品无关。否词需审批后生效。</p>
                  {activeCamp.negative_candidates.map((k) => {
                    const checked = selectedNegIds.includes(k.keyword_id);
                    return (
                      <label
                        key={k.keyword_id}
                        className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 hover:bg-slate-50/70"
                      >
                        <span className="flex items-center gap-2.5">
                          {actions && (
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
                          <span className="font-mono font-medium text-slate-900">{k.keyword_text}</span>
                          <span className="text-[11px] text-slate-400">{k.term_type}</span>
                        </span>
                        <span className="tabular-nums text-rose-600">
                          {k.clicks} 点击 · {fmtMoney(k.spend, k.currency)} · 0 单
                        </span>
                      </label>
                    );
                  })}
                </div>
              )}

              {activeCamp.protected_keywords.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
                  <Badge tone="amber">小样本保护 (&lt;10 点击)</Badge>
                  <span>
                    {activeCamp.protected_keywords
                      .map((p) => `${p.keyword_text} (${p.clicks}次 / ${fmtMoney(p.spend, p.currency)})`)
                      .join("、")}
                  </span>
                </div>
              )}
            </div>
          )}

          <details key={campaignKey(activeCamp)} ref={calculation} tabIndex={-1} className="ad-review-target">
            <summary className="cursor-pointer font-semibold text-sm text-indigo-700 hover:underline">
              详细诊断依据与备选方案
            </summary>
            <div className="mt-4 space-y-4">
              <div className="grid grid-cols-2 gap-3 rounded-xl border border-slate-200 bg-white p-4 text-xs text-slate-600 tabular-nums lg:grid-cols-3">
                <div>广告花费<strong className="mt-1 block text-slate-900">{fmtMoney(activeCamp.spend, activeCamp.currency)}</strong></div>
                <div>广告归因销售额<strong className="mt-1 block text-slate-900">{fmtMoney(activeCamp.attributed_sales, activeCamp.currency)}</strong></div>
                <div>上期 ACOS<strong className="mt-1 block text-slate-900">{fmtPct(activeCamp.prev_acos_pct, 2)}</strong></div>
                <div>当前日预算<strong className="mt-1 block text-slate-900">{fmtMoney(activeCamp.daily_budget, activeCamp.currency)}</strong></div>
                <div>日均花费<strong className="mt-1 block text-slate-900">{fmtMoney(activeCamp.avg_daily_spend, activeCamp.currency)}</strong></div>
                <div>预算利用率<strong className="mt-1 block text-slate-900">{fmtPct(activeCamp.budget_utilization_pct, 1)}</strong></div>
                <p className="col-span-full leading-relaxed">{activeCamp.budget_utilization_note} {activeCamp.attribution_note}</p>
              </div>
              {/* 5C. Clean Metric Cards: Break-even & Inventory */}
              <div className="grid gap-4 lg:grid-cols-2">
                {/* Break-even Card */}
                <div className="flex flex-col justify-between rounded-xl border border-slate-200/80 bg-white p-4">
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-slate-700">盈亏平衡 ACOS</span>
                      <Badge
                        tone={
                          activeCamp.break_even.status === "estimated" && activeCamp.break_even.profitable_under_pre_ad != null
                            ? activeCamp.break_even.profitable_under_pre_ad
                              ? "emerald"
                              : "rose"
                            : "slate"
                        }
                      >
                        {activeCamp.break_even.status === "estimated"
                          ? activeCamp.break_even.profitable_under_pre_ad == null ? "暂无可比 ACOS"
                            : activeCamp.break_even.profitable_under_pre_ad ? "未超平衡线" : "高于平衡线"
                          : activeCamp.break_even.status === "restricted"
                            ? "权限隐藏"
                            : "无法估算"}
                      </Badge>
                    </div>

                    {activeCamp.break_even.status === "estimated" ? (
                      <>
                        <div className="mt-3 flex items-baseline gap-4 tabular-nums">
                          <div>
                            <div className="text-[11px] text-slate-400">盈亏平衡线</div>
                            <div className="text-2xl font-bold text-slate-900">
                              {fmtPct(activeCamp.break_even.break_even_acos_pct, 2)}
                            </div>
                          </div>
                          <div className="text-slate-300">/</div>
                          <div>
                            <div className="text-[11px] text-slate-400">当前 ACOS</div>
                            <div
                              className={`text-lg font-semibold ${
                                activeCamp.break_even.profitable_under_pre_ad == null ? "text-slate-500"
                                  : activeCamp.break_even.profitable_under_pre_ad ? "text-emerald-600" : "text-rose-600"
                              }`}
                            >
                              {activeCamp.acos_pct !== null ? fmtPct(activeCamp.acos_pct, 2) : "—"}
                            </div>
                          </div>
                        </div>

                        <div className="mt-3.5 grid grid-cols-2 gap-3 border-t border-slate-100 pt-3 text-xs tabular-nums">
                          <div>
                            <div className="text-[11px] text-slate-400">销售净收入</div>
                            <div className="mt-0.5 font-medium text-slate-800">
                              {fmtMoney(activeCamp.break_even.revenue, activeCamp.currency)}
                            </div>
                          </div>
                          <div>
                            <div className="text-[11px] text-slate-400">广告前贡献利润</div>
                            <div className="mt-0.5 font-medium text-slate-800">
                              {fmtMoney(activeCamp.break_even.pre_ad_contribution_profit, activeCamp.currency)}
                            </div>
                          </div>
                          <div>
                            <div className="text-[11px] text-slate-400">已扣广告贡献利润</div>
                            <div className="mt-0.5 font-medium text-slate-800">
                              {fmtMoney(activeCamp.break_even.booked_contribution_profit, activeCamp.currency)}
                            </div>
                          </div>
                          <div>
                            <div className="text-[11px] text-slate-400">账本广告费</div>
                            <div className="mt-0.5 font-medium text-slate-800">
                              {fmtMoney(activeCamp.break_even.booked_ad_spend, activeCamp.currency)}
                            </div>
                          </div>
                        </div>
                      </>
                    ) : (
                      <p className="mt-3 text-xs text-slate-500">{activeCamp.break_even.scope_note}</p>
                    )}
                  </div>

                  <details className="mt-3 border-t border-slate-100 pt-2.5 text-[11px] text-slate-500">
                    <summary className="cursor-pointer select-none font-medium text-slate-500 hover:text-indigo-600">
                      公式与未计成本说明
                    </summary>
                    <div className="mt-2 space-y-1 leading-relaxed text-slate-600">
                      <div>{activeCamp.break_even.scope_note}</div>
                      <div>公式：{activeCamp.break_even.formula}</div>
                      {activeCamp.break_even.excluded_costs.length > 0 && (
                        <div>未计成本：{activeCamp.break_even.excluded_costs.join("、")}</div>
                      )}
                      {activeCamp.break_even.gaps.length > 0 && (
                        <div className="text-amber-700">提示：{activeCamp.break_even.gaps.join("；")}</div>
                      )}
                    </div>
                  </details>
                </div>

                {/* Inventory & ETA Card */}
                <div className="flex flex-col justify-between rounded-xl border border-slate-200/80 bg-white p-4">
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-slate-700">库存与在途 ETA</span>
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
                          : activeCamp.inventory.visibility === "missing" ? "缺少库存记录"
                          : activeCamp.inventory.is_stale
                            ? "数据过期"
                            : activeCamp.inventory.allow_scale_up
                              ? "库存支持加投"
                              : "不宜放量"}
                      </Badge>
                    </div>

                    {activeCamp.inventory.visibility === "visible" ? (
                      <>
                        <div className="mt-3 flex items-baseline gap-4 tabular-nums">
                          <div>
                            <div className="text-[11px] text-slate-400">FBA 可售覆盖</div>
                            <div
                              className={`text-2xl font-bold ${
                                activeCamp.inventory.current_stock_risk === "critical"
                                  ? "text-rose-600"
                                  : "text-slate-900"
                              }`}
                            >
                              {activeCamp.inventory.fba_cover_days !== null
                                ? `${activeCamp.inventory.fba_cover_days} 天`
                                : "—"}
                            </div>
                          </div>
                          <div className="text-slate-300">/</div>
                          <div>
                            <div className="text-[11px] text-slate-400">当前可售</div>
                            <div className="text-lg font-semibold text-slate-800">
                              {activeCamp.inventory.available ?? "—"} 件
                            </div>
                          </div>
                          {activeCamp.inventory.stockout_gap_days !== null &&
                            activeCamp.inventory.stockout_gap_days > 0 && (
                              <span className="rounded-md bg-rose-50 px-2 py-0.5 text-[11px] font-medium text-rose-700">
                                断货缺口 {activeCamp.inventory.stockout_gap_days} 天
                              </span>
                            )}
                        </div>

                        <div className="mt-3.5 grid grid-cols-2 gap-3 border-t border-slate-100 pt-3 text-xs tabular-nums">
                          <div>
                            <div className="text-[11px] text-slate-400">近 7 天日均销量</div>
                            <div className="mt-0.5 font-medium text-slate-800">
                              {activeCamp.inventory.avg_daily_sales !== null
                                ? `${activeCamp.inventory.avg_daily_sales} 件/天`
                                : "—"}
                            </div>
                          </div>
                          <div>
                            <div className="text-[11px] text-slate-400">在途 / 售罄前入库</div>
                            <div className="mt-0.5 font-medium text-slate-800">
                              {activeCamp.inventory.inbound ?? "—"} / {activeCamp.inventory.timely_inbound ?? "—"} 件
                            </div>
                          </div>
                          <div>
                            <div className="text-[11px] text-slate-400">预计到仓 ETA</div>
                            <div className="mt-0.5 font-medium text-slate-800">
                              {activeCamp.inventory.inbound_eta || "—"}
                            </div>
                          </div>
                          <div>
                            <div className="text-[11px] text-slate-400">国内中转仓可售</div>
                            <div className="mt-0.5 font-medium text-slate-800">
                              {activeCamp.inventory.domestic_available !== null
                                ? `${activeCamp.inventory.domestic_available} 件`
                                : "—"}
                            </div>
                          </div>
                        </div>
                      </>
                    ) : (
                      <p className="mt-3 text-xs text-slate-500">{activeCamp.inventory.summary_note}</p>
                    )}
                  </div>

                  <details className="mt-3 border-t border-slate-100 pt-2.5 text-[11px] text-slate-500">
                    <summary className="cursor-pointer select-none font-medium text-slate-500 hover:text-indigo-600">
                      库存核算明细与历史断货
                    </summary>
                    <div className="mt-2 space-y-1 leading-relaxed text-slate-600">
                      <div>{activeCamp.inventory.summary_note}</div>
                      {activeCamp.inventory.historical_stockout_note && (
                        <div>历史断货区分：{activeCamp.inventory.historical_stockout_note}</div>
                      )}
                    </div>
                  </details>
                </div>
              </div>

              {/* 5D. Compact Alternative Comparison (Progressive Disclosure) */}
              <div className="space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-slate-700">
                    备选方案对比（{activeCamp.alternatives.length}）
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowAllAlts((v) => !v)}
                    className="inline-flex items-center gap-1 text-xs font-medium text-indigo-600 hover:underline"
                  >
                    <span>{showAllAlts ? "收起详细理由" : "展开理由与反方观点"}</span>
                    {showAllAlts ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  </button>
                </div>

                <div className="grid gap-2.5 md:grid-cols-2">
                  {activeCamp.alternatives.map((alt) => {
                    const meta = FEASIBILITY_META[alt.feasibility];
                    return (
                      <div
                        key={alt.action_code}
                        className={`rounded-xl border px-3.5 py-3 text-xs transition ${
                          alt.recommended
                            ? "border-indigo-300 bg-white shadow-2xs"
                            : "border-slate-200/80 bg-white/80"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold text-slate-900">{alt.label}</span>
                          <Badge tone={meta.tone}>{meta.label}</Badge>
                        </div>

                        {!showAllAlts ? (
                          <p className="mt-1.5 truncate text-[11px] text-slate-500">
                            {alt.budget_delta_note || conciseLine(alt.rationale, 48)}
                          </p>
                        ) : (
                          <div className="mt-2 space-y-1.5">
                            <p className="leading-relaxed text-slate-600">{alt.rationale}</p>
                            {alt.budget_delta_note && (
                              <div className="text-[11px] font-medium text-indigo-700">
                                {alt.budget_delta_note}
                              </div>
                            )}
                            {alt.counter_arguments.length > 0 && (
                              <div className="rounded-lg bg-amber-50/70 px-2.5 py-1.5 text-[11px] leading-relaxed text-amber-900">
                                <b>风险与反方：</b>
                                {alt.counter_arguments.join("；")}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>

                {showAllAlts && activeCamp.stop_conditions.length > 0 && (
                  <div className="rounded-xl border border-slate-200/80 bg-white px-3.5 py-2.5 text-[11px] leading-relaxed text-slate-600">
                    <b className="text-slate-800">复查与停止条件（{activeCamp.review_after_days} 天后复查）：</b>
                    {activeCamp.stop_conditions.join("；")}
                  </div>
                )}
              </div>
            </div>
          </details>
        </section>
      )}

    </div>
    </DiagnosisReport>
  );
}
