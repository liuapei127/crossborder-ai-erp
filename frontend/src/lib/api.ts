export interface DemoUser {
  id: string;
  username: string;
  display_name: string;
  role: string;
  allowed_store_ids: string;
  allowed_warehouse_ids: string;
}

export interface EvidenceItem {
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

export interface AIScenarioResponse {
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
  if (options.body && !headers.has("Content-Type")) {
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
  return apiFetch<AIScenarioResponse>(`/api/ai/scenarios/${scenarioKey}`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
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
export interface ReplenishmentPlanItem {
  sku_id: string; sku_code: string; sku_title: string; supplier_id: string | null; supplier_name: string;
  warehouse_id: string | null; lead_time_days: number; moq: number; unit_cost: number; currency: string;
  sales_window_qty: number; sales_window_days: number; actual_sample_days: number; daily_sales: number;
  total_available: number; effective_inbound: number; open_po_qty: number; open_po_details: OpenPODetail[];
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
  source_draft_id: string | null; source_recommendation_id: string | null;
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
  source_draft: { id: string; title: string; status: string; payload: Record<string, unknown> } | null;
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
