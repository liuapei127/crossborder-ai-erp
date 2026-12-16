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

export interface DeepLinkTarget {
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
  title: string;
  severity: "high" | "medium" | "low" | "info";
  detail: string;
  sku_code?: string | null;
}

export interface RecommendationItem {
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

export interface AIScenarioResponse {
  profit_analysis?: import("@/components/ai/ProfitAnalysisPanel").ProfitAnalysis | null;
  ad_analysis?: import("@/modules/sales_ads/AdDecisionPanel").AdOptimizationPayload | null;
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

let currentDemoUser = "u-admin";

export function setCurrentDemoUser(userId: string) {
  currentDemoUser = userId;
}

export function getCurrentDemoUser() {
  return currentDemoUser;
}

export async function apiFetch<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  headers.set("X-Demo-User", currentDemoUser);
  if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(path, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || `请求失败 (${res.status})`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data as T;
}

export function runAIScenario(scenarioKey: string, payload: Record<string, unknown> = {}) {
  // A server without the two-step protocol must never treat diagnosis as a write.
  const endpoint = scenarioKey === "smart_replenishment" ? "/api/ai/replenishment/v2" : `/api/ai/scenarios/${scenarioKey}`;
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
