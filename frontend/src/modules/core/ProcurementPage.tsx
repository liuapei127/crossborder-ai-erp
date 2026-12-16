import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { DataState, Head } from "@/components/ui/Workspace";
import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2 } from "lucide-react";
import { apiFetch, getCurrentDemoUser, runAIScenario, type AIScenarioResponse, type AIActionDraft,
  type DemoUser, type ProcurementMeta, type PurchaseOrder, type ReplenishmentRecommendationItem,
  type ReplenishmentScanResp, type ReplenishmentPlanItem, type SupplierHandoffCheckResp } from "@/lib/api";
import { Button } from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";
import { ReplenishmentDecision } from "./procurement/ReplenishmentDecision";
import { ReplenishmentTab, type ScanParams } from "./procurement/ReplenishmentTab";
import type { SupplierEvalQuery } from "./procurement/SupplierEvaluationPanel";
import { OrderChanges } from "./procurement/OrderChanges";
import { PurchaseOrdersTab } from "./procurement/PurchaseOrdersTab";
import { RiskCenter } from "./procurement/RiskCenter";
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
  if (params.store_id) query.set("store_id", params.store_id);
  if (params.warehouse_id) query.set("warehouse_id", params.warehouse_id);
  return query;
}

export function ProcurementPage({ userVersion, highlightRef, risk }: { userVersion: number; risk?: boolean; highlightRef?: string | null }) {
  // A new identity gets a fresh workspace: forms, cached data, traces and permissions reset together.
  return <ProcurementWorkspace key={userVersion} highlightRef={highlightRef} risk={risk} />;
}

function ProcurementWorkspace({ highlightRef, risk }: { highlightRef?: string | null; risk?: boolean }) {
  const [tab, setTab] = useState(risk ? 3 : 0);
  const [params, setParams] = useState<ScanParams>(initialParams), [applied, setApplied] = useState<ScanParams>(initialParams);
  const [meta, setMeta] = useState<ProcurementMeta>(emptyMeta), [scan, setScan] = useState<ReplenishmentScanResp | null>(null);
  const [recommendations, setRecommendations] = useState<ReplenishmentRecommendationItem[]>([]);
  const [orders, setOrders] = useState<PurchaseOrder[]>([]), [drafts, setDrafts] = useState<AIActionDraft[]>([]);
  const [role, setRole] = useState("");
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ text: string; poId?: string } | null>(null);
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null), [aiBusy, setAiBusy] = useState(false), [aiError, setAiError] = useState<string | null>(null);
  const [editor, setEditor] = useState<POEditorSeed | null>(null), [receipt, setReceipt] = useState<PurchaseOrder | null>(null);
  const [traceId, setTraceId] = useState<string | null>(null), [reason, setReason] = useState<ReasonAction | null>(null);
  const loadId = useRef(0);
  const aiSeq = useRef(0);
  const canPatrol = ["admin","buyer","approver"].includes(role);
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
    setScan(s.status === "fulfilled" ? s.value : null);
    if (m.status === "fulfilled" || s.status === "fulfilled" || p.status === "fulfilled") setReady(true);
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

  useEffect(() => {
    if (tab !== 0 || busy || aiBusy || loading) return;
    let cancelled = false;
    const update = async () => {
      if (document.hidden) return;
      const current = loadId.current;
      try {
        const next = await apiFetch<ReplenishmentScanResp>(`/api/procurement/replenishment/scan?${queryFor(applied)}`);
        if (cancelled || current !== loadId.current) return;
        setScan(next);
        if (aiResult?.decision && !aiResult.draft_ref && !aiResult.decision.historical) {
          const d = aiResult.decision;
          const latest = next.items.find(item => item.sku_code === d.inputs.sku_code && item.store_id === d.inputs.store_id);
          if (latest && (latest.data_as_of !== aiResult.data_as_of || latest.freshness?.status !== d.freshness.status)) {
            setAiResult(null);
            setNotice({text: "销量或有效期已更新，试算已刷新，请重新诊断。"});
          }
        }
      } catch (err) { if (current === loadId.current) setError(errorText(err)); }
    };
    const timer = window.setInterval(update, 60000);
    return () => {cancelled = true; window.clearInterval(timer);};
  }, [applied, tab, busy, aiBusy, loading, aiResult]);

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

  async function runAI(plan?: ReplenishmentPlanItem, rec?: ReplenishmentRecommendationItem, patrolSku?: string) {
    const seq = ++aiSeq.current;
    setAiBusy(true); setAiError(null); setAiResult(null);
    try {
      const payload = patrolSku ? {mode: "diagnose", sku_code: patrolSku, transit_days: 15, sales_window_days: 7, target_cover_days: 30} : plan ? { mode: "diagnose", sku_code: plan.sku_code, target_cover_days: plan.target_cover_days,
        sales_window_days: plan.sales_window_days, store_id: plan.store_id || undefined, warehouse_id: plan.warehouse_id || undefined,
        transit_days: rec?.transit_days ?? plan.transit_days ?? applied.transit_days,
        ...(rec ? { recommendation_id: rec.id } : {}) } : {};
      const result = await runAIScenario(plan || patrolSku ? "smart_replenishment" : "supplier_evaluation", payload);
      if (seq !== aiSeq.current) return;
      setAiResult(result);
      requestAnimationFrame(() => document.getElementById("procurement-ai")?.scrollIntoView({ behavior: "smooth", block: "start" }));
    } catch (e) { if (seq === aiSeq.current) setAiError(errorText(e)); } finally { if (seq === aiSeq.current) setAiBusy(false); }
  }

  async function runSupplierAI(query: SupplierEvalQuery = {}) {
    const seq = ++aiSeq.current;
    setAiBusy(true); setAiError(null);
    try {
      const result = await runAIScenario("supplier_evaluation", query as Record<string, unknown>);
      if (seq !== aiSeq.current) return;
      setAiResult(result);
      requestAnimationFrame(() => document.getElementById("procurement-ai")?.scrollIntoView({ behavior: "smooth", block: "start" }));
    } catch (e) { if (seq === aiSeq.current) setAiError(errorText(e)); } finally { if (seq === aiSeq.current) setAiBusy(false); }
  }

  async function handoffToAgent12(check: SupplierHandoffCheckResp) {
    if (!check.agent12_supported) return;
    pick(check.sku_code);
    setTab(0);
    const matchingPlan = scan?.items.find(x => x.sku_code === check.sku_code);
    await runAI(matchingPlan || undefined, undefined, matchingPlan ? undefined : check.sku_code);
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
  const {go,user}=useWorkspace();
  const [sku,pick]=useState(highlightRef||"SKU-A100");
  const current=scan?.items.find(x=>x.sku_code===sku)??scan?.items[0];
  if (!ready) return <DataState title="采购供应链" loading={loading} error={error} retry={refresh}/>;
  return <div className="v214 procurement">
    <Head title="采购供应链 & 智能补货" sub="从补货依据到送货批次、入库与付款 · 本地演示"
      info="按海外可售天数和采购交期比较。试算另扣除有效在途与未收订单，并计入头程天数。"
      more={<><button onClick={()=>refresh()} disabled={loading||busy}>刷新全部数据</button>
        {canManage&&<button onClick={()=>setEditor({})}>新建采购单</button>}</>}>
      {canManage && user?.allowed_modules.includes("inventory") && <button className="bi-primary" disabled={!current} onClick={()=>go("inventory",current?.currency==="GBP"?"plan-uk":"plan",current?.sku_id)}>提交 FBA 计划</button>}
      <button className="bi-ai" disabled={!current||aiBusy} onClick={()=>{setTab(0);void runAI(current)}}>✦ Agent 12 补货诊断</button>
    </Head>
    <nav aria-label="采购工作台">{(canPatrol ? [0,3,2,1] : [0,2,1]).map(i=><button key={i} aria-current={tab===i?"page":undefined} onClick={()=>setTab(i)}>
      {["补货工作台","采购订单 · "+orders.length,"草稿与审批","风险中心"][i]}</button>)}</nav>
    {error && <ErrorBox>{error}</ErrorBox>}
    {notice && <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-800"><span className="flex items-center gap-2"><CheckCircle2 className="h-4 w-4 shrink-0" />{notice.text}</span>{notice.poId && <Button variant="ghost" size="sm" onClick={() => setTraceId(notice.poId!)}>查看采购单追溯 →</Button>}</div>}
    {loading && <div aria-live="polite" className="text-xs text-slate-400">正在刷新当前账号可见数据与操作权限…</div>}
    {tab === 3 && canPatrol && <RiskCenter canManage={canManage} refresh={refresh}
      diagnose={code => {pick(code); setTab(0); void runAI(undefined, undefined, code);}}
      openPO={setTraceId} openTransfers={() => go("inventory","transfers")}/>}
    {tab === 0 && <ReplenishmentTab meta={meta} scan={scan} recommendations={recommendations} params={params} setParams={setParams} loading={loading || busy} canManage={canManage} canGenerate={canGenerate} aiBusy={aiBusy} highlightSku={sku} onPick={code => { aiSeq.current++; pick(code); setAiResult(null); }}
      onRefresh={() => { aiSeq.current++; setAiResult(null); setApplied({ ...params }); }} onGenerate={generate} onAI={runAI} onSupplierAI={p => void runSupplierAI({ sku_code: p.sku_code, from_replenishment: true, store_id: p.store_id || undefined, warehouse_id: p.warehouse_id || undefined, transit_days: p.transit_days })} onManual={(plan, rec) => setEditor({ plan, recommendationId: rec?.id })}
      onDismiss={rec => setReason({ title: `忽略补货建议 · ${rec.rec_no}`, path: `/api/procurement/replenishment/recommendations/${rec.id}/dismiss`, description: "忽略后补货单将归档，保留当时的计算依据和处理原因。" })} onOpenPO={setTraceId} />}
    {tab === 1 && (canManage || role==="approver") && <OrderChanges orders={orders}
      manage={canManage} approve={["admin","approver"].includes(role)} refresh={refresh}/>}
    {tab === 1 && <PurchaseOrdersTab orders={orders} canManage={canManage} canApprove={["admin", "approver"].includes(role)} canReceive={canReceive} busy={busy || loading}
      onNew={() => setEditor({})} onEdit={po => setEditor({ po })} onOpen={setTraceId} onReceive={setReceipt} onTransition={transition} onReason={poReason} />}
    {tab === 2 && <DraftsTab drafts={drafts} meta={meta} orders={orders} canApprove={canManage} aiBusy={aiBusy} onExecuted={onExecuted} onOpenPO={setTraceId} onSupplier={() => runAI()} />}
    {(tab === 0 || tab === 2) && <div id="procurement-ai" className="scroll-mt-32 lg:scroll-mt-20">
      {tab === 0 && aiResult?.decision && !aiResult.draft_ref && <ReplenishmentDecision
        key={aiResult.trace_id} decision={aiResult.decision} asOf={aiResult.data_as_of} meta={meta}
        evidence={aiResult.evidence} onChecked={next => setAiResult(prev => prev?.trace_id === aiResult.trace_id ? next : prev)} busy={busy || aiBusy}
        onManual={canManage ? () => {
          const d = aiResult.decision!;
          const sku = meta.skus.find(s => s.sku_code === d.inputs.sku_code);
          if (sku) setEditor({costUnverified: true, plan: {
            sku_id: sku.id, supplier_id: sku.default_supplier_id, warehouse_id: d.inputs.warehouse_id, receiving_ids: d.receiving_ids,
            recommended_qty: d.recommended_qty, unit_cost: d.unit_cost, currency: d.currency,
            slow_moving_alert: scan?.items.find(p => p.sku_id === sku.id)?.slow_moving_alert ?? false,
          }});
        } : undefined}
        onReview={() => { setTab(2); void refresh(); }}
        onCreated={canManage ? result => {
          setAiResult(result); void refresh();
          requestAnimationFrame(() => document.getElementById("procurement-ai")?.scrollIntoView({ behavior: "smooth", block: "start" }));
        } : undefined} />}
      <AIPanel title="采购 AI 决策与审批" result={aiResult} loading={aiBusy} error={aiError} procurementMeta={meta} canApprove={canManage} onDraftExecuted={onExecuted} supplierBusy={aiBusy} onRerunSupplier={q => void runSupplierAI(q)} onOpenPO={setTraceId} onHandoffAgent12={c => void handoffToAgent12(c)} /></div>}
    {editor && <POEditor meta={meta} seed={editor} plans={scan?.items} onClose={() => setEditor(null)} onSaved={po => { setEditor(null); setNotice({ text: `${po.po_no} 已保存，当前状态为${po.status === "submitted" ? "待审批" : "草稿"}。`, poId: po.id }); void refresh(); }} />}
    {receipt && <ReceiptDialog po={receipt} onClose={() => setReceipt(null)} onReceived={() => refresh()} />}
    {traceId && <TraceDrawer key={traceId} poId={traceId} onClose={() => setTraceId(null)} />}
    {reason && <ReasonDialog action={reason} onClose={() => setReason(null)} onDone={() => { setReason(null); setNotice({ text: "处理结果已保存，相关单据与试算已刷新。" }); void refresh(); }} />}
  </div>;
}
