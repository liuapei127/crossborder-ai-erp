import { useCallback, useEffect, useRef, useState } from "react";
import { ClipboardList, Layers, PackageSearch, RefreshCw, CheckCircle2 } from "lucide-react";
import { apiFetch, getCurrentDemoUser, runAIScenario, type AIScenarioResponse, type AIActionDraft,
  type DemoUser, type ProcurementMeta, type PurchaseOrder, type ReplenishmentRecommendationItem,
  type ReplenishmentScanResp, type ReplenishmentPlanItem } from "@/lib/api";
import { Badge, Button } from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";
import { ReplenishmentTab, type ScanParams } from "./procurement/ReplenishmentTab";
import { PurchaseOrdersTab } from "./procurement/PurchaseOrdersTab";
import { DraftsTab } from "./procurement/DraftsTab";
import { POEditor, type POEditorSeed } from "./procurement/POEditor";
import { ReceiptDialog } from "./procurement/ReceiptDialog";
import { TraceDrawer } from "./procurement/TraceDrawer";
import { ReasonDialog, type ReasonAction } from "./procurement/ReasonDialog";
import { ErrorBox, errorText } from "./procurement/ui";

const initialParams: ScanParams = { target_cover_days: 30, sales_window_days: 7, warehouse_id: "", transit_days: 15 };
const emptyMeta: ProcurementMeta = { skus: [], suppliers: [], warehouses: [] };
function queryFor(params: ScanParams) {
  const query = new URLSearchParams({ target_cover_days: String(params.target_cover_days), sales_window_days: String(params.sales_window_days), transit_days: String(params.transit_days) });
  if (params.warehouse_id) query.set("warehouse_id", params.warehouse_id);
  return query;
}

export function ProcurementPage({ userVersion, highlightRef }: { userVersion: number; highlightRef?: string | null }) {
  // A new identity gets a fresh workspace: forms, cached data, traces and permissions reset together.
  return <ProcurementWorkspace key={userVersion} highlightRef={highlightRef} />;
}

function ProcurementWorkspace({ highlightRef }: { highlightRef?: string | null }) {
  const [tab, setTab] = useState(0);
  const [params, setParams] = useState<ScanParams>(initialParams), [applied, setApplied] = useState<ScanParams>(initialParams);
  const [meta, setMeta] = useState<ProcurementMeta>(emptyMeta), [scan, setScan] = useState<ReplenishmentScanResp | null>(null);
  const [recommendations, setRecommendations] = useState<ReplenishmentRecommendationItem[]>([]);
  const [orders, setOrders] = useState<PurchaseOrder[]>([]), [drafts, setDrafts] = useState<AIActionDraft[]>([]);
  const [role, setRole] = useState("");
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ text: string; poId?: string } | null>(null);
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null), [aiBusy, setAiBusy] = useState(false), [aiError, setAiError] = useState<string | null>(null);
  const [editor, setEditor] = useState<POEditorSeed | null>(null), [receipt, setReceipt] = useState<PurchaseOrder | null>(null);
  const [traceId, setTraceId] = useState<string | null>(null), [reason, setReason] = useState<ReasonAction | null>(null);
  const loadId = useRef(0);
  const canManage = ["admin", "buyer"].includes(role), canGenerate = ["admin", "buyer", "operator"].includes(role);
  const canReceive = ["admin", "buyer", "warehouse"].includes(role);

  const refresh = useCallback(async () => {
    const current = ++loadId.current;
    setLoading(true); setError(null);
    const results = await Promise.allSettled([
      apiFetch<ProcurementMeta>("/api/procurement/meta"),
      apiFetch<ReplenishmentScanResp>(`/api/procurement/replenishment/scan?${queryFor(applied)}`),
      apiFetch<{ items: ReplenishmentRecommendationItem[] }>("/api/procurement/replenishment/recommendations"),
      apiFetch<{ items: PurchaseOrder[] }>("/api/procurement/purchase-orders"),
      apiFetch<{ items: AIActionDraft[] }>("/api/ai/drafts"),
      apiFetch<{ items: DemoUser[] }>("/api/system/users"),
    ]);
    if (loadId.current !== current) return;
    const [m, s, r, p, d, u] = results;
    if (m.status === "fulfilled") setMeta(m.value);
    if (s.status === "fulfilled") setScan(s.value); else setScan(null);
    if (r.status === "fulfilled") setRecommendations(r.value.items);
    if (p.status === "fulfilled") setOrders(p.value.items);
    if (d.status === "fulfilled") {
      setDrafts(d.value.items.filter(item => item.action_type === "create_purchase_order"));
      setAiResult(previous => {
        const stored = d.value.items.find(item => item.id === previous?.draft_ref?.draft_id);
        return previous?.draft_ref && stored && stored.status !== previous.draft_ref.status
          ? { ...previous, requires_approval: stored.status === "pending_approval", draft_ref: { ...previous.draft_ref, status: stored.status } }
          : previous;
      });
    }
    if (u.status === "fulfilled") setRole(u.value.items.find(user => user.id === getCurrentDemoUser())?.role || "");
    const names = ["采购基础资料", "补货扫描", "建议单", "采购单", "AI 草稿", "账号权限"];
    const errors = results.flatMap((result, idx) => result.status === "rejected" ? [`${names[idx]}：${errorText(result.reason)}`] : []);
    setError(errors.length ? errors.join("；") : null); setLoading(false);
  }, [applied]);

  useEffect(() => { void refresh(); return () => { loadId.current += 1; }; }, [refresh]);

  async function generate() {
    setBusy(true); setError(null);
    try {
      const result = await apiFetch<{ items: ReplenishmentRecommendationItem[] }>("/api/procurement/replenishment/recommendations/generate", {
        method: "POST", body: JSON.stringify({ ...params, warehouse_id: params.warehouse_id || null, only_needed: true }),
      });
      setNotice({ text: `已保存或更新 ${result.items.length} 张补货单，相同商品与目标仓的待处理建议会复用。` });
      setApplied({ ...params });
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }

  async function runAI(plan?: ReplenishmentPlanItem, rec?: ReplenishmentRecommendationItem) {
    setAiBusy(true); setAiError(null); setAiResult(null);
    try {
      const payload = plan ? { sku_code: plan.sku_code, target_cover_days: plan.target_cover_days,
        sales_window_days: plan.sales_window_days, warehouse_id: plan.warehouse_id || undefined,
        transit_days: rec?.transit_days ?? plan.transit_days ?? applied.transit_days,
        ...(rec ? { recommendation_id: rec.id } : {}) } : {};
      const result = await runAIScenario(plan ? "smart_replenishment" : "supplier_evaluation", payload);
      setAiResult(result); void refresh();
      requestAnimationFrame(() => document.getElementById("procurement-ai")?.scrollIntoView({ behavior: "smooth", block: "start" }));
    } catch (e) { setAiError(errorText(e)); } finally { setAiBusy(false); }
  }

  function onExecuted(poId?: string) {
    setNotice({ text: poId ? "采购单已下达。补货试算已刷新，已下单待到货数量自动抵扣采购缺口。" : "草稿处理结果已保存，补货建议与审批队列已刷新。", poId });
    void refresh();
  }
  async function transition(po: PurchaseOrder, action: "submit" | "approve") {
    setBusy(true); setError(null);
    try {
      await apiFetch(`/api/procurement/purchase-orders/${po.id}/${action}`, { method: "POST", body: JSON.stringify({ note: "采购工作台人工处理" }) });
      setNotice({ text: `${po.po_no} 已${action === "submit" ? "提交审批" : "审批通过"}，已保留操作审计。`, poId: po.id });
      await refresh();
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }
  function poReason(po: PurchaseOrder, action: "reject" | "cancel" | "close-remaining") {
    const labels = { reject: "驳回采购单", cancel: "取消采购单", "close-remaining": "短装结案" };
    setReason({ title: `${labels[action]} · ${po.po_no}`, path: `/api/procurement/purchase-orders/${po.id}/${action}`,
      description: action === "close-remaining" ? "结案后剩余未收量将不再计入待到货供给，并保留已有收货记录。" : "请记录业务原因，单据与历史操作将继续保留。" });
  }
  const tabs = [
    { title: "智能补货建议", icon: PackageSearch, count: scan?.summary.p0_count ?? 0, hint: "P0" },
    { title: "采购单与质检收货", icon: ClipboardList, count: orders.length, hint: "" },
    { title: "待审批草稿与供应商", icon: Layers, count: drafts.filter(d => d.status === "pending_approval").length, hint: "待审" },
  ];
  return <div className="min-w-0 space-y-5">
    <header className="flex flex-wrap items-center justify-between gap-3"><div><div className="flex items-center gap-2"><h1 className="text-xl font-bold tracking-tight text-slate-900">采购补货工作台</h1><Badge tone="amber">演示数据</Badge></div><p className="mt-1.5 text-xs text-slate-500">从库存缺口到采购审批、质检入库，串联每一笔业务与决策依据。</p></div><Button variant="outline" onClick={() => refresh()} disabled={loading || busy}><RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />刷新全部数据</Button></header>
    <nav aria-label="采购工作台" className="flex gap-1 overflow-x-auto border-b border-slate-200">{tabs.map((t, i) => <button key={t.title} aria-current={tab === i ? "page" : undefined} onClick={() => setTab(i)} className={`flex shrink-0 cursor-pointer items-center gap-2 border-b-2 px-4 py-3 text-sm font-medium transition ${tab === i ? "border-indigo-600 text-indigo-700" : "border-transparent text-slate-500 hover:text-slate-900"}`}><t.icon className="h-4 w-4" />{t.title}<span className={`rounded px-1.5 py-0.5 text-[10px] ${i === 0 && t.count ? "bg-rose-50 text-rose-600" : "bg-slate-100 text-slate-500"}`}>{t.hint} {t.count}</span></button>)}</nav>
    {error && <ErrorBox>{error}</ErrorBox>}
    {notice && <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-800"><span className="flex items-center gap-2"><CheckCircle2 className="h-4 w-4 shrink-0" />{notice.text}</span>{notice.poId && <Button variant="ghost" size="sm" onClick={() => setTraceId(notice.poId!)}>查看采购单追溯 →</Button>}</div>}
    {loading && <div aria-live="polite" className="text-xs text-slate-400">正在刷新当前账号可见数据与操作权限…</div>}
    {tab === 0 && <ReplenishmentTab meta={meta} scan={scan} recommendations={recommendations} params={params} setParams={setParams} loading={loading || busy} canManage={canManage} canGenerate={canGenerate} aiBusy={aiBusy} highlightSku={highlightRef}
      onRefresh={() => setApplied({ ...params })} onGenerate={generate} onAI={runAI} onManual={(plan, rec) => setEditor({ plan, recommendationId: rec?.id })}
      onDismiss={rec => setReason({ title: `忽略补货建议 · ${rec.rec_no}`, path: `/api/procurement/replenishment/recommendations/${rec.id}/dismiss`, description: "忽略后补货单将归档，保留当时的计算依据和处理原因。" })} onOpenPO={setTraceId} />}
    {tab === 1 && <PurchaseOrdersTab orders={orders} canManage={canManage} canApprove={["admin", "approver"].includes(role)} canReceive={canReceive} busy={busy || loading}
      onNew={() => setEditor({})} onEdit={po => setEditor({ po })} onOpen={setTraceId} onReceive={setReceipt} onTransition={transition} onReason={poReason} />}
    {tab === 2 && <DraftsTab drafts={drafts} meta={meta} orders={orders} canApprove={canManage} aiBusy={aiBusy} onExecuted={onExecuted} onOpenPO={setTraceId} onSupplier={() => runAI()} />}
    {(tab === 0 || tab === 2) && <div id="procurement-ai" className="scroll-mt-4"><AIPanel title="采购 AI 决策与审批" result={aiResult} loading={aiBusy} error={aiError} procurementMeta={meta} canApprove={canManage} onDraftExecuted={onExecuted} /></div>}
    {editor && <POEditor meta={meta} seed={editor} plans={scan?.items} onClose={() => setEditor(null)} onSaved={po => { setEditor(null); setNotice({ text: `${po.po_no} 已保存，当前状态为${po.status === "submitted" ? "待审批" : "草稿"}。`, poId: po.id }); void refresh(); }} />}
    {receipt && <ReceiptDialog po={receipt} onClose={() => setReceipt(null)} onReceived={() => refresh()} />}
    {traceId && <TraceDrawer key={traceId} poId={traceId} onClose={() => setTraceId(null)} />}
    {reason && <ReasonDialog action={reason} onClose={() => setReason(null)} onDone={() => { setReason(null); setNotice({ text: "处理结果已保存，相关单据与试算已刷新。" }); void refresh(); }} />}
  </div>;
}
