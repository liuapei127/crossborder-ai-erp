export type NavModuleKey =
  | "dashboard"
  | "catalog"
  | "procurement"
  | "sales"
  | "inventory"
  | "logistics"
  | "ads"
  | "finance"
  | "rma"
  | "ai_workbench"
  | "system";

export interface DemoUser {
  id: string;
  user_id?: string;
  username: string;
  display_name: string;
  job_title?: string;
  role: string;
  status?: "active" | "disabled";
  home_module?: NavModuleKey;
  allowed_store_ids: string;
  allowed_warehouse_ids: string;
  allowed_modules?: string[];
  allowed_actions?: string[];
  sop_hint?: string;
  can_view_cost?: boolean;
  can_view_money?: boolean;
}

export interface UserProfile {
  demo: boolean;
  user_id: string;
  username: string;
  display_name: string;
  role: string;
  job_title: string;
  home_module: NavModuleKey;
  allowed_store_ids: string[];
  allowed_warehouse_ids: string[];
  allowed_modules: NavModuleKey[];
  allowed_actions: string[];
  sop_hint: string;
  can_view_cost: boolean;
  can_view_money: boolean;
  unread_todo_count: number;
}

export interface HandoffTodoItem {
  id: string;
  target_role: string | null;
  target_user_id: string | null;
  source_role: string;
  source_user_id: string | null;
  title: string;
  detail: string;
  todo_type: string;
  target_module: NavModuleKey;
  target_tab: string | null;
  ref_type: string;
  ref_id: string;
  store_id: string | null;
  warehouse_id: string | null;
  status: "open" | "done";
  is_read: boolean;
  created_at: string;
  resolved_at: string | null;
}

export interface RolePermissionItem {
  role: string;
  title: string;
  home_module: NavModuleKey;
  allowed_modules: string[];
  allowed_actions: string[];
  sop_hint: string;
  updated_at: string;
}

export interface AuditLogItem {
  id: string;
  user_id: string;
  actor_name: string;
  actor_role: string | null;
  action: string;
  resource_type: string;
  resource_id: string;
  result: string;
  trace_id: string | null;
  detail: string | null;
  created_at: string;
}

export const BOSS_AGENT_KEYS = new Set([
  "morning_brief",
  "global_copilot",
  "profit_attribution",
  "inventory_health",
  "smart_replenishment",
]);

export interface RecordScope {
  store_id?: string | null;
  warehouse_code?: string | null;
  currency?: string | null;
}

export interface DeepLinkTarget {
  scope?: RecordScope;
  module: NavModuleKey;
  tab?: string | null;
  refId?: string | null;
  nonce: number;
}

export function fmtMoney(val: number | null | undefined, currency = "USD"): string {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  return `${currency} ${Number(val).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtNum(val: number | null | undefined, digits = 0): string {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  return Number(val).toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function fmtPct(val: number | null | undefined, digits = 1): string {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  return `${Number(val).toFixed(digits)}%`;
}

export function safeText(val: unknown, fallback = "—"): string {
  if (val === null || val === undefined || val === "") return fallback;
  if (typeof val === "number") return Number.isFinite(val) ? String(val) : fallback;
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}

export function exportCsv(filename: string, headers: string[], rows: (string | number | null | undefined)[][]) {
  const escape = (cell: string | number | null | undefined) => {
    if (cell === null || cell === undefined) return "";
    if (typeof cell === "number" && !Number.isFinite(cell)) return "";
    const str = String(cell).replace(/"/g, '""');
    return /[",\n\r]/.test(str) ? `"${str}"` : str;
  };
  const csv = "\uFEFF" + [headers.map(escape).join(","), ...rows.map((r) => r.map(escape).join(","))].join("\r\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export interface EvidenceItem {
  evidence_id?: string | null;
  scope?: string | null;
  as_of?: string | null;
  document_version?: string | null;
  document_status?: string | null;
  heading?: string | null;
  source_type: string;
  source_id: string;
  metric: string;
  value: unknown;
  unit?: string | null;
  currency?: string | null;
  time_range?: string | null;
  calculation_note?: string | null;
}

export interface FindingItem {
  evidence_ids?: string[];
  title: string;
  severity: "high" | "medium" | "low" | "info";
  detail: string;
  sku_code?: string | null;
}

export interface RecommendationItem {
  evidence_ids?: string[];
  action: string;
  priority: "P0" | "P1" | "P2";
  rationale: string;
  requires_approval: boolean;
}

export interface GraphStepTrace {
  node: string;
  status: string;
  summary: string;
}

export interface DraftRef {
  draft_id: string;
  action_type: string;
  status: string;
  title: string;
  request_key: string;
  graph_thread_id?: string | null;
  payload: Record<string, unknown>;
}

export interface SupplyScenario {
  name: string; transfer_qty: number; purchase_qty: number; first_gap: number | null;
  lost_qty: number; gap_days: number; ending: number;
  daily: { day: number; demand: number; available: number; incoming: number; lost: number }[];
}
export interface StrategyOptions {
  promo_start?: number; seasonal_pct?: number; lost_pct?: number;
  adaptive?: boolean; lead_deviation?: number; budget?: number;
  promo_pct: number; promo_days: number; annual_pct: number; currency?: string;
  rate_id?: string; standard_rate?: number; fast_days?: number; fast_rate?: number; unit_loss?: number;
}

export type SupplierCase = ReplenishmentStrategy["cases"][number] & {
  cost_complete: boolean; choice_id: string; order_date: string; comparison: number | null; price_delta: number;
};
export interface PackRule {
  multiple: number; source: string; carton_qty: number | null; capacity: number | null;
}
export interface PackSummary {cartons:number|null; gross_kg:number|null; cubic_m:number|null}
export interface SupplierOffer {
  packing: PackRule;
  supplier_id: string; name: string; version: number; unit_cost: number; lead_time_days: number;
  moq: number; on_time_pct: number; qc_pct: number; base_match: boolean;
  score: number | null; best: number | null; cases: SupplierCase[];
}
export interface PurchaseSelection {
  rate_version?: string; rate_source?: string; standard_rate?: number;
  vendor: Omit<SupplierOffer, "cases" | "best">; case: SupplierCase;
  transfer_plans: {plan_no: string; qty: number; source: string; target: string}[];
  deferred: {qty: number}[];
}
export interface ReplenishmentStrategy {
  receiving: string[]; offers: SupplierOffer[];
  live_enabled: boolean; cost_complete: boolean; rate_version: string | null;
  cost_checks: {name: string; ok: boolean; source: string}[];
  options: StrategyOptions; horizon: number; demand: number | null; currency: string;
  issues: string[]; domestic: number; standard_rate: number | null; rate_source: string;
  unit_loss: number | null; best: number | null; saving?: number; order_date?: string | null;
  forecasts: { store: string; store_id: string; market: string; observed: number; missing?: number;
    pending: number; method?: string; trend_pct?: number | null; weekday?: boolean; qty?: number;
    next_week?: number; base_daily?: number; mae?: number | null; reason?: string;
    routes: {warehouse: string; qty: number}[] }[];
  destinations: {warehouse: string; warehouse_id: string; demand?: number; available: number;
    confirmed: number; safety?: number }[];
  routes: Record<string, {ready: number; store_id: string | null; ref: string; source: string; target: string; qty: number; day: number}[]>;
  cases: {boxes: PackSummary; label: string; route: string; transit: number; delay: number | null; arrival: number | null;
    qty: number; transfer: number; lost: number; ending: number; buffer_gap: number;
    purchase_amount: number; holding: number; freight: number | null; loss_cost: number | null; total: number | null;
    details: {warehouse_id: string; purchase: number; lost: number; first_gap: number | null; ending: number; buffer_gap: number}[] }[];
}

export interface ReplenishmentDecision {
  packing: PackRule; boxes: PackSummary; freshness: SalesFreshness; shared_supply: boolean; receiving_ids: string[];
  decision_date: string; historical: boolean; overdue_qty: number; locked_transfer_qty: number;
  overdue_scenarios: {name: string; qty: number; included_qty: number; lost_before_purchase: number | null}[];
  strategy?: ReplenishmentStrategy | null;
  investigation?: {
    rounds: number; stop: string; reason: string;
    steps: { round: number; title: string; tool: string; source: "model" | "rules" | "comparison"; summary: string;
      gaps?: { start: number; end: number; qty: number }[];
      events?: (ReplenishmentDecision["supply_events"][number] & { available_on: string | null })[];
    }[];
    references: { status: string; note: string; topics: string[]; backends: string[] };
  } | null;
  inputs: Pick<ReplenishmentPlanItem, "sku_code" | "warehouse_id" | "sales_window_days" | "target_cover_days" | "transit_days">
    & { store_id: string | null };
  plan_hash: string; formula_version: string; recommendation_id: string | null;
  recommended_qty: number; unit_cost: number; estimated_amount: number; currency: string;
  supplier_name: string; blocks: string[]; pending_review_qty: number; daily_sales: number;
  total_lead_time_days: number; overseas_available: number;
  supply_events: { kind: string; ref: string; domestic: boolean; warehouse_id: string;
    qty: number; eta: string | null; included: boolean; reason: string }[];
  supplier?: { on_time_rate: number; qc_pass_rate: number; risk_flag: string } | null;
  sales_windows: Record<string, { qty: number; days: number }>;
  projection: { warehouse: string; days: number; end_date: string; scenarios: SupplyScenario[];
    shadow_qty: number; safety_stock: number; purchase_day: number; pre_arrival_lost: number } | null;
}

export interface SupplierObservedMetrics {
  total_po_count: number;
  committed_po_count: number;
  due_po_count: number;
  not_due_count: number;
  missing_expected_date_count: number;
  uncommitted_count: number;
  cancelled_count: number;
  on_time_full_count: number;
  partial_on_time_count: number;
  late_full_count: number;
  overdue_unreceived_count: number;
  short_closed_count: number;
  promise_change_count: number;
  total_ordered_qty: number;
  due_ordered_qty: number;
  total_received_qty: number;
  on_time_received_qty: number;
  short_delivery_qty: number;
  passed_qty: number;
  damaged_qty: number;
  hold_qty: number;
  qc_total_qty: number;
  po_amount_by_currency: Record<string, string>;
  observed_on_time_full_rate: number | null;
  observed_on_time_qty_rate: number | null;
  observed_qc_pass_rate: number | null;
  observed_qc_inspected_pass_rate: number | null;
  observed_defect_rate: number | null;
  avg_delay_days: number | null;
  sample_sufficiency: "sufficient" | "insufficient";
  sample_sufficiency_note: string;
  numerators_denominators: Record<string, string>;
}

export interface SupplierEvidenceVoucher {
  po_id: string;
  po_no: string;
  warehouse_id: string;
  status: string;
  order_date: string;
  expected_date: string | null;
  original_expected_date: string | null;
  last_receipt_date: string | null;
  sku_codes: string[];
  ordered_qty: number;
  received_qty: number;
  passed_qty: number;
  damaged_qty: number;
  hold_qty: number;
  bucket: string;
  delay_days: number | null;
  promise_changed: boolean;
  receipt_nos: string[];
  change_nos: string[];
  polarity: "support" | "oppose" | "neutral";
  reconciliation_gaps: string[];
}

export interface SupplierEvaluationCard {
  supplier_id: string;
  code: string;
  name: string;
  status: string;
  master: { lead_time_days: number; on_time_rate: number; qc_pass_rate: number; currency: string };
  observed: SupplierObservedMetrics;
  sku_observed?: SupplierObservedMetrics | null;
  risk_flag: "healthy" | "watch" | "high" | "disabled";
  risk_reasons: string[];
  supporting_vouchers: SupplierEvidenceVoucher[];
  opposing_vouchers: SupplierEvidenceVoucher[];
  vouchers: SupplierEvidenceVoucher[];
}

export interface SupplierSchemeAllocation {
  supplier_id: string;
  supplier_name: string;
  quote_id: string;
  quote_version: number;
  qty: number;
  unit_cost: number;
  currency: string;
  moq: number;
  packing_multiple: number;
  packing_source: string;
  batch_capacity: number | null;
  boxes: PackSummary;
  goods_amount: number;
  freight_amount: number | null;
  total_known_cost: number | null;
  budget_share_pct: number | null;
  lead_time_days: number;
  transit_days: number;
  stage_days: number;
  supplier_delivery_date: string;
  domestic_arrival_date: string;
  overseas_sellable_date: string;
  risk_flag: string;
  risk_reasons: string[];
}

export interface SupplierScheme {
  scheme_code: "lowest_cost" | "fastest_delivery" | "quality_first" | "split_order";
  scheme_name: string;
  feasible: boolean;
  currency: string;
  requested_qty: number;
  allocated_qty: number;
  deliverable_qty: number;
  shortage_qty: number;
  over_purchase_qty: number;
  total_goods_amount: number;
  total_freight_amount: number | null;
  total_known_cost: number | null;
  budget_used_pct: number | null;
  max_stage_days: number | null;
  expected_dates: {
    supplier_delivery_date: string;
    domestic_arrival_date: string;
    overseas_sellable_date: string;
  } | null;
  allocations: SupplierSchemeAllocation[];
  blocking_reasons: string[];
  negotiation_conditions: string[];
  rationale: string;
  execution_mode: "agent12_handoff_ready" | "trial_only";
  agent12_link: {
    supported: boolean;
    reason?: string;
    plan_hash?: string;
    choice_id?: string;
    route?: string;
    order_date?: string;
  };
}

export interface SupplierEvaluationAnalysis {
  entry_mode: "overview" | "sku_partial" | "comparison";
  as_of: string;
  stat_unit: string;
  date_anchor: string;
  warehouse_scope_note: string;
  absolute_ranking_suppressed: boolean;
  suppliers: SupplierEvaluationCard[];
  concentration: {
    scope_label: string;
    total_committed_qty: number;
    qty_shares: { supplier_id: string; supplier_name: string; ordered_qty: number; share_pct: number }[];
    amount_shares_by_currency: Record<string, { supplier_id: string; supplier_name: string; amount: string; share_pct: number }[]>;
    top1_qty_share_pct: number;
    hhi_qty: number | null;
    risk_level: string;
    risk_note: string;
    alternatives: { supplier_id: string; supplier_name: string; quote_version: number; unit_cost: number; currency: string; lead_time_days: number; moq: number; is_default: boolean }[];
  };
  trends: {
    split_date: string;
    prior: SupplierObservedMetrics;
    recent: SupplierObservedMetrics;
    delivery_trend: string;
    quality_trend: string;
    overdue_note: string;
  };
  quality_trace: {
    status: "restricted" | "verified_available" | "no_batch_allocation";
    attributed_to_supplier_defect_rate: boolean;
    reason: string;
    confirmed_links: { return_no: string; order_no: string; sku_code: string; reason_category: string; qc_damaged_qty: number | null; batch_no: string; receipt_no: string; po_no: string; supplier_id: string; supplier_name: string; note: string }[];
    unattributed_returns: { return_no: string; order_no: string; sku_code: string; reason_category: string; requested_qty: number; qc_damaged_qty: number; note: string }[];
  };
  quote_comparison?: {
    sku_code: string;
    sku_title: string;
    entry_mode: string;
    target_currency: string;
    multi_currency_blocked: boolean;
    required_qty?: number;
    qty_source?: string;
    required_days?: number | null;
    target_stage?: string;
    transit_days?: number;
    transit_source?: string;
    user_budget?: number | null;
    warehouse_budget?: { warehouse_id: string; currency: string; month: string; cap: number | null; reserved: number; spent: number; available: number | null } | null;
    effective_budget?: number | null;
    freight_unit: number | null;
    freight_source: string;
    freight_kind: string;
    quotes: {
      supplier_id: string; code: string; name: string; quote_id: string; version: number;
      quote_currency: string; target_currency: string; unit_cost: number; moq: number;
      lead_time_days: number; transit_days: number; stage_days: number;
      supplier_delivery_date: string; domestic_arrival_date: string; overseas_sellable_date: string;
      packing: PackRule; deadline_met: boolean; delay_over_deadline_days: number;
      risk_flag: string; risk_reasons: string[];
    }[];
    eliminated_suppliers: { supplier_id: string; supplier_name: string; quote_version: number | null; reason: string }[];
    schemes: SupplierScheme[];
    excluded_costs: string[];
    facts_vs_estimates: { facts: string[]; estimates: string[]; assumptions: string[] };
  } | null;
  recommended_scheme_code?: string | null;
  counter_examples: { title: string; detail: string }[];
  inquiry_drafts: { supplier_id: string; supplier_name: string; purpose: string; read_only: boolean; content: string }[];
  run_meta: {
    run_mode: "model" | "rules" | "partial";
    model_used: string;
    fallback_reason: string | null;
    unfinished_items: string[];
    rounds: number;
    model_calls: number;
    tools_called: string[];
    snapshot_changed: boolean;
  };
}

export interface SupplierHandoffCheckResp {
  demo: boolean;
  read_only: boolean;
  valid: boolean;
  agent12_supported: boolean;
  differences: string[];
  sku_code: string;
  supplier_id: string;
  supplier_name: string;
  quote_version: number | null;
  qty: number;
  unit_cost: number;
  currency: string;
  agent12_plan_hash?: string | null;
  agent12_choice_id?: string | null;
  agent12_recommended_qty?: number | null;
  message: string;
}

export interface BriefFact {
  severity?:number|null; unit?:string; missing?:boolean;
  id:string; store:string; sku:string; source:string; object:string; date:string|null; text:string; currency:string; stale:boolean;
}
export interface BriefIssue extends BriefFact {
  risk:string; owner:string; action:string; priority:string; reason:string; review:string; first:string; trend:string; refs:string[];
}
export interface ExecutiveBrief {
  scheduled_for?:string;
  id:string; generated:string; cutoff:string|null; zone:string; status:string; days:number; model:string;
  filters:{store_id?:string; sku_code?:string; as_of?:string}; issues:BriefIssue[]; rows:BriefFact[];
  log:{node:string;status:string;summary:string}[]; review:{store:string;sku:string;risk:string;result:string}[];
}
export interface BriefSchedule {
  enabled:boolean;
  state:'disabled'|'invalid'|'waiting'|'pending'|'running'|'retry'|'done'|'unavailable';
  at?:string;
  next_at?:string;
  report_id?:string|null;
}
export interface CopilotRecord extends RecordScope {
  stock?: {
    product: string; warehouse: string; local: boolean; available: number | null;
    inbound: number | null; eta: string | null; cover: number | null; age?: number | null;
    risk: string; outlook: string; sales_through: string | null; business_day: string; window: number;
  } | null;
  title: string;
  detail: string;
  module: NavModuleKey;
  tab: string | null;
  ref_id: string;
  todo_id: string | null;
  is_read: boolean | null;
}

export interface CopilotRecordList {
  heading: string;
  items: CopilotRecord[];
  notes: string[];
  supplement?: boolean;
}

export type FeedbackIssueStage = "understanding" | "retrieval" | "metric" | "explanation";

export interface CopilotFeedbackRequest {
  question: string;
  issue_stage: FeedbackIssueStage;
  trace_id?: string | null;
  predicted_route?: string | null;
  comment?: string;
}

export interface CopilotFeedbackResponse {
  feedback: Required<CopilotFeedbackRequest> & {
    feedback_id: string;
    status: "pending_review";
    submitted_by_role: string;
    created_at: string;
    reviewed_by: null;
    mother_topic_id: null;
    task_kind: null;
    domains: string[];
  };
  message: string;
}

export interface LearningStatusResponse {
  feedback_counts: Record<"total" | "pending_review" | "approved" | "rejected", number>;
  shadow: {
    mode?: "off" | "shadow" | "canary";
    model_loaded?: boolean;
    model_version?: string | null;
    encoder?: string | null;
    gate_passed?: boolean;
    promotion_decision?: string | null;
    confidence_threshold?: number | null;
    dataset_sha256?: string | null;
    shadow_total?: number;
    shadow_agreed?: number;
    shadow_agreement_rate?: number | null;
    high_conf_total?: number;
    high_conf_agreed?: number;
    recent_mismatches?: Record<string, unknown>[];
  };
  auto_training_disabled: true;
}

export interface DiagnosticViewWhatIfRow {
  label: string;
  daily: number;
  cover_days: number;
  delta_days: number;
  evidence_id: string;
}

export interface DiagnosticView {
  kind: "comprehensive" | "what_if";
  subject: {
    sku_code: string;
    store_id: string;
    warehouse_id: string | null;
    days: number;
    data_as_of: string;
  };
  verdict: {
    headline: string;
    priority: "P0" | "P1" | "info";
    stop_scaling: boolean;
    budget_underutilized: boolean;
    refund_drag: boolean;
  };
  what_if: {
    budget_change_pct: number | null;
    warehouse: string;
    available: number;
    base_daily: number;
    rows: DiagnosticViewWhatIfRow[];
    note: string;
  } | null;
  handoff: {
    plan_hash: string | null;
    recommended_qty: number | null;
    estimated_amount: number | null;
    currency: string | null;
    sku_code: string;
    store_id: string;
    warehouse_id: string | null;
    sales_window_days: number;
    target_cover_days: number;
    can_verify_restock: boolean;
  } | null;
  specialists_triggered: {
    agent_id: string;
    domain: string;
    status: "ok" | "skipped";
    summary: string;
  }[];
}

export interface HandoffVerifyRequest {
  sku_code: string;
  store_id?: string | null;
  warehouse_id?: string | null;
  expected_plan_hash?: string | null;
  expected_qty?: number | null;
  sales_window_days?: number;
  target_cover_days?: number;
  transit_days?: number;
}

export interface HandoffVerifyResponse {
  sku_code: string;
  store_id: string | null;
  warehouse_id: string | null;
  sales_window_days: number;
  target_cover_days: number;
  transit_days: number;
  expected_plan_hash: string | null;
  live_plan_hash: string;
  expected_qty: number | null;
  live_qty: number;
  qty_delta: number | null;
  hash_changed: boolean;
  qty_changed: boolean;
  changed: boolean;
  requires_reconfirm: boolean;
  blocks: string[];
  diff_notes: string[];
  estimated_amount: number | null;
  currency: string | null;
  data_as_of: string | null;
  decision_date: string | null;
  read_only: boolean;
}

export interface CopilotEffectReviewItem {
  draft_id: string;
  domain: "ads" | "procurement";
  action_type: string;
  title: string;
  sku_code: string | null;
  store_id: string | null;
  warehouse_id?: string | null;
  currency: string | null;
  status: "comparable" | "observing" | "pending_receipt" | "insufficient_data";
  effective_date: string;
  approved_by: string | null;
  executed_ref_id: string | null;
  change_summary: string;
  before_metrics: Record<string, unknown>;
  after_metrics: Record<string, unknown>;
  delta_notes: string[];
  observation_note: string;
  confounders: string[];
}

export interface CopilotEffectReviewResponse {
  as_of: string;
  counts: { total: number; ads: number; procurement: number };
  caveats: string[];
  items: CopilotEffectReviewItem[];
}

export interface AIScenarioResponse {
  diagnostic_view?: DiagnosticView | null;
  copilot_plan?: {
    id: number; title: string; after: number[]; note: string; result_index: number | null;
    condition?: {
      subject: string; expression: string; matched: boolean | null;
      checks: { metric: string; unit: string; operator: string; threshold: string;
        actual: string | null; matched: boolean | null }[];
    } | null;
    status: "pending" | "answered" | "partial" | "clarify" | "refused" | "skipped" | "blocked";
  }[];
  answer_mode?: "direct" | "query" | "decision" | "knowledge" | null;
  copilot_parts?: AIScenarioResponse[];
  copilot_highlights?: string[];
  follow_up_questions?: string[];
  model_audit?: {
    calls: number; failures: number; adopted: boolean; state: string; channel: string; elapsed_ms?: number;
    steps?: { step: number; model: string; stage: string; state: string; ms: number;
      validation?: { code: string; message: string };
      input_tokens?: number | null; output_tokens?: number | null }[];
  } | null;
  record_list?: CopilotRecordList | null;
  sql_result?: { sql: string; columns: string[]; rows: string[][]; details?: CopilotRecordList[] } | null;
  product_analysis?: import("@/modules/catalog/ProductReview").ProductReport | null;
  listing_analysis?: import('@/modules/catalog/ListingReview').ListingReport | null;
  executive_brief?:ExecutiveBrief|null;
  profit_analysis?: import("@/components/ai/ProfitAnalysisPanel").ProfitAnalysis | null;
  ad_analysis?: import("@/modules/sales_ads/AdDecisionPanel").AdOptimizationPayload | null;
  supplier_analysis?: SupplierEvaluationAnalysis | null;
  logistics_analysis?: import("@/modules/inventory/LogisticsRiskPanel").LogisticsRiskAnalysis | null;
  decision?: ReplenishmentDecision | null;
  route?: string | null;
  answer_status?: "answered" | "partial" | "clarify" | "refused" | "denied" | null;
  evidence_checks?: { need: string; status: "supported" | "missing" | "stale" | "conflict" | "provisional"; evidence_ids: string[] }[];
  missing_items?: string[];
  claims?: { kind: "fact" | "reference" | "recommendation"; text: string; evidence_ids: string[] }[];
  success: boolean;
  demo: boolean;
  scenario: string;
  agent_id: string;
  owner: string;
  summary: string;
  findings: FindingItem[];
  recommendations: RecommendationItem[];
  evidence: EvidenceItem[];
  data_as_of: string;
  confidence: number;
  requires_approval: boolean;
  draft_ref?: DraftRef | null;
  limitations: string[];
  graph_trace: GraphStepTrace[];
  model_used: string;
  trace_id: string;
}

let currentDemoUser = "";

export function setCurrentDemoUser(userId: string) {
  currentDemoUser = userId;
}

export function getCurrentDemoUser() {
  return currentDemoUser;
}

async function request(path: string, options: RequestInit) {
  const headers = new Headers(options.headers || {});
  if (currentDemoUser) headers.set("X-Demo-User", currentDemoUser);
  else headers.delete("X-Demo-User");
  if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(path, { ...options, headers });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    const msg = (data && (data.detail || data.message)) || `请求失败 (${res.status})`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return res;
}

export async function apiFetch<T>(path: string, options: RequestInit = {}): Promise<T> {
  return (await request(path, options)).json().catch(() => ({})) as Promise<T>;
}

export function submitCopilotFeedback(body: CopilotFeedbackRequest, signal?: AbortSignal): Promise<CopilotFeedbackResponse> {
  return apiFetch<CopilotFeedbackResponse>("/api/ai/learning/feedback", {
    method: "POST", body: JSON.stringify(body), signal,
  });
}

export function fetchLearningStatus(signal?: AbortSignal): Promise<LearningStatusResponse> {
  return apiFetch<LearningStatusResponse>("/api/ai/learning/status", { method: "GET", signal });
}

export function verifyCopilotHandoff(body: HandoffVerifyRequest, signal?: AbortSignal): Promise<HandoffVerifyResponse> {
  return apiFetch<HandoffVerifyResponse>("/api/ai/copilot/handoff/verify", {
    method: "POST", body: JSON.stringify(body), signal,
  });
}

export function fetchCopilotEffectReviews(
  params: { sku_code?: string; store_id?: string; limit?: number } = {},
  signal?: AbortSignal,
): Promise<CopilotEffectReviewResponse> {
  const query = new URLSearchParams({ limit: String(params.limit ?? 10) });
  if (params.sku_code !== undefined) query.set("sku_code", params.sku_code);
  if (params.store_id !== undefined) query.set("store_id", params.store_id);
  return apiFetch<CopilotEffectReviewResponse>(`/api/ai/copilot/effect-reviews?${query}`, { method: "GET", signal });
}

export type AgentProgress = { status: string; text: string };
type StreamOptions = { signal?: AbortSignal; update: (progress: AgentProgress) => void };

export async function streamAnswer(path: string, payload: Record<string, unknown>, { signal, update }: StreamOptions) {
  const res = await request(path, {
    method: "POST", signal, headers: { Accept: "application/x-ndjson" }, body: JSON.stringify(payload),
  });
  // Older servers return the original JSON payload. Never repeat a POST to negotiate the format.
  if (res.headers.get("content-type")?.includes("application/json")) return await res.json() as AIScenarioResponse;
  if (!res.body) throw new Error("未收到回答。");
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  let status = "正在整理回答";
  let text = "";
  let shown = 0;
  let timer: number | undefined;
  const instant = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // Batch token bursts into short paints. Catch up in at most 16 frames for a verified report.
  function paint() {
    if (signal?.aborted) return;
    shown = instant || document.hidden ? text.length : Math.min(text.length, shown + Math.max(3, Math.ceil(text.length / 16)));
    if (shown < text.length && /[\uD800-\uDBFF]/.test(text[shown - 1])) shown++;
    update({status, text: text.slice(0, shown)});
  }
  try {
    while (true) {
      const {value, done} = await reader.read();
      signal?.throwIfAborted();
      pending += value ?? "";
      const lines = pending.split("\n");
      pending = done ? "" : lines.pop()!;
      for (const line of lines) {
        if (!line.trim()) continue;
        let event;
        try { event = JSON.parse(line); }
        catch { throw new Error("未收到完整回答，请重试。"); }
        const {type, data} = event;
        if (type === "error") throw new Error(data.detail || "分析未完成，请重试。");
        if (type === "result") {
          window.clearInterval(timer);
          while (shown < text.length && !document.hidden && !signal?.aborted) {
            await new Promise(resolve => window.setTimeout(resolve, 30));
            paint();
          }
          signal?.throwIfAborted();
          return data as AIScenarioResponse;
        }
        if (type === "status") status = data;
        if (type === "reset") { text = ""; shown = 0; }
        if (type === "delta") {
          if (!text) status = "正在输出回答";
          text += data;
          if (timer === undefined) timer = window.setInterval(() => { if (shown < text.length) paint(); }, 30);
        }
        if (type !== "delta" || !shown || instant) paint();
      }
      if (done) throw new Error("回答传输中断，请查看执行记录或重试。");
    }
  } finally {
    window.clearInterval(timer);
    await reader.cancel().catch(() => {});
  }
}

export function runAIScenario(scenarioKey: string, payload: Record<string, unknown> = {}, stream?: StreamOptions) {
  // A server without the two-step protocol must never treat diagnosis as a write.
  const endpoint = scenarioKey === "smart_replenishment" ? "/api/ai/replenishment/v2" : `/api/ai/scenarios/${scenarioKey}`;
  if (stream && payload.mode !== "create_draft") return streamAnswer(endpoint, payload, stream);
  return apiFetch<AIScenarioResponse>(endpoint, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// PurchaseOrderItem.unit_cost uses NUMERIC(12, 2) for manual and AI orders.
export function validPurchaseUnitCost(value: string) {
  return /^(?:\d{1,10}(?:\.\d{1,2})?|\.\d{1,2})$/.test(value) && Number(value) > 0;
}

export interface DraftOverrides {
  ordered_qty?: number;
  supplier_id?: string;
  warehouse_id?: string;
  unit_cost?: number;
}

export function approveDraft(draftId: string, approved: boolean, note = "", overrides: DraftOverrides = {}) {
  return apiFetch<{
    draft_id: string;
    status: string;
    executed_ref_id?: string | null;
    executed_po_id?: string | null;
    message: string;
  }>(`/api/ai/drafts/${draftId}/approve`, {
    method: "POST",
    body: JSON.stringify({ approved, note, ...overrides }),
  });
}

export interface ProcurementSKU {
  id: string; sku_code: string; title: string; currency: string; unit_cost: number;
  moq: number; default_supplier_id: string | null;
}
export interface ProcurementSupplier {
  id: string; code: string; name: string; currency: string; lead_time_days: number;
  on_time_rate: number; qc_pass_rate: number;
}
export interface ProcurementWarehouse {
  id: string; code: string; name: string; warehouse_type: string;
}
export interface ProcurementMeta {
  stores?: {id:string; name:string; market:string}[];
  skus: ProcurementSKU[]; suppliers: ProcurementSupplier[]; warehouses: ProcurementWarehouse[];
}
export interface WarehouseBreakdown {
  warehouse_id: string; warehouse_code: string; warehouse_name: string; warehouse_type: string;
  on_hand: number; reserved: number; inspection_hold: number; damaged: number;
  available: number; inbound: number; inbound_eta: string | null;
  avg_age_days?: number;
}
export interface OpenPODetail {
  po_id: string; po_no: string; status: POStatus; warehouse_id: string; remaining_qty: number; expected_date: string | null;
}
export interface SalesFreshness {
  confirmed_zero_days?:Record<string,string[]>; covered_days?:number; sync_alerts?:Record<string,string>; gaps?:Record<string,string[]>;
  status: "fresh" | "warning" | "expired" | "missing"; through: string | null; expires: string | null; days_left: number | null;
}
export interface ReplenishmentPlanItem {
  packing?: PackRule; boxes?: PackSummary; store_id?: string | null; freshness?: SalesFreshness; shared_supply?: boolean; receiving_ids?: string[];
  sku_id: string; sku_code: string; sku_title: string; supplier_id: string | null; supplier_name: string;
  warehouse_id: string | null; lead_time_days: number; moq: number; unit_cost: number; currency: string;
  sales_window_qty: number; sales_window_days: number; actual_sample_days: number; daily_sales: number;
  total_available: number; locked_transfer_qty: number; effective_inbound: number; open_po_qty: number; open_po_details: OpenPODetail[];
  warehouse_breakdown: WarehouseBreakdown[]; cover_days: number; estimated_stockout_date: string | null;
  recommended_qty: number; net_shortage: number; estimated_amount: number; target_cover_days: number;
  priority: "P0" | "P1" | "P2"; risk_level: string; data_limitations: string[]; formula: string; data_as_of: string;
  transit_days: number; total_lead_time_days: number;
  overseas_available: number; domestic_available: number; has_overseas_scope: boolean;
  overseas_cover_days: number | null; overseas_stockout_date: string | null; transfer_alert: boolean;
  earliest_overseas_inbound_days?: number | null; stockout_gap_days?: number | null; stockout_gap_note?: string | null;
  avg_inventory_age_days?: number | null; max_inventory_age_days?: number | null;
  slow_moving_alert?: boolean; slow_moving_note?: string | null;
}
export interface ReplenishmentScanResp {
  items: ReplenishmentPlanItem[];
  summary: { total_skus: number; p0_count: number; p1_count: number; need_replenish_count: number;
    total_open_po_qty: number; estimated_amount_by_currency: Record<string, number> };
}
export type RecommendationStatus = "open" | "draft_created" | "converted_to_po" | "dismissed";
export interface ReplenishmentRecommendationItem {
  id: string; rec_no: string; sku_id: string; sku_code: string; sku_title: string;
  target_warehouse_id: string | null; supplier_id: string | null; supplier_name: string | null;
  status: RecommendationStatus; priority: "P0" | "P1" | "P2"; recommended_qty: number;
  estimated_amount: number; currency: string; sales_window_days: number; target_cover_days: number;
  linked_po_id: string | null; linked_po_no: string | null; linked_draft_id: string | null;
  dismiss_reason: string | null; snapshot: ReplenishmentPlanItem; updated_at: string;
  transit_days: number; total_lead_time_days: number | null;
  overseas_available: number | null; domestic_available: number | null; has_overseas_scope: boolean | null;
  overseas_cover_days: number | null; overseas_stockout_date: string | null; transfer_alert: boolean | null;
}
export type POStatus = "draft" | "submitted" | "approved" | "rejected" | "partially_received" | "received" | "closed" | "cancelled";
export interface PurchaseOrderItem {
  id: string; sku_id: string; sku_code: string; ordered_qty: number; received_qty: number; remaining_qty: number; unit_cost: number;
}
export interface PurchaseOrder {
  id: string; po_no: string; supplier_id: string; supplier_name: string; warehouse_id: string; warehouse_name: string;
  order_date: string; expected_date: string | null; currency: string; status: POStatus;
  source_draft_id: string | null; source_recommendation_id: string | null; manual_stock?: boolean;
  approved_by: string | null; approved_at: string | null; closed_reason: string | null;
  note: string | null; total_amount: number; receipt_count: number; items: PurchaseOrderItem[];
}
export interface PurchaseReceiptItem {
  id: string; sku_id: string; sku_code: string; po_item_id: string; received_qty: number;
  passed_qty: number; damaged_qty: number; hold_qty: number; qc_status: string; inventory_txn_nos: string[];
}
export interface PurchaseReceipt {
  id: string; receipt_no: string; received_at: string; received_by: string; note: string | null;
  items: PurchaseReceiptItem[];
}
export interface ProcurementAuditLog {
  id: string; action: string; user_id: string; detail: string | null; created_at: string;
}
export interface PurchaseOrderDetail extends PurchaseOrder {
  receipts: PurchaseReceipt[];
  source_recommendation: ReplenishmentRecommendationItem | { restricted: true; id: string; message: string } | null;
  source_draft: { id: string; title: string; status: string; payload: Record<string, unknown> & {replacement_sources?: {po_no: string; qty: number; item_id: string}[]} } | null;
  audit_logs: ProcurementAuditLog[];
}
export interface AIActionDraft {
  id: string; action_type: string; title: string; status: string; request_key: string;
  graph_thread_id: string | null; payload: Record<string, unknown>; evidence: EvidenceItem[];
  created_by: string; approved_by: string | null; executed_ref_id: string | null; created_at: string; expires_at: string;
}
export interface ReceivePOResponse {
  receipt_no: string; po_no: string; po_status: POStatus; idempotent_replay: boolean;
  passed_qty: number; damaged_qty: number; hold_qty: number; inventory_txn_nos: string[];
  warehouse_available: number | null; warehouse_damaged: number | null; warehouse_inspection_hold: number | null;
  item_remaining_qty: number;
}
