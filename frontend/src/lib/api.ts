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

let currentDemoUser = "u-leader";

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

export function approveDraft(draftId: string, approved: boolean, note = "") {
  return apiFetch<{
    draft_id: string;
    status: string;
    executed_ref_id?: string | null;
    message: string;
  }>(`/api/ai/drafts/${draftId}/approve`, {
    method: "POST",
    body: JSON.stringify({ approved, note }),
  });
}
