import type { PurchaseSelection, SupplierHandoffCheckResp } from "@/lib/api";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { ProfitAnalysisPanel } from "./ProfitAnalysisPanel";
import { DiagnosisReport } from "./DiagnosisReport";
import { SupplierEvaluationPanel, type SupplierEvalQuery } from "@/modules/core/procurement/SupplierEvaluationPanel";
import { LogisticsRiskPanel, type LogisticsRerunParams } from "@/modules/inventory/LogisticsRiskPanel";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Copy,
  FileText,
  GitBranch,
  ShieldAlert,
  Sparkles,
  Table2,
  X,
  XCircle,
} from "lucide-react";
import { apiFetch, approveDraft, validPurchaseUnitCost, type AIScenarioResponse, type DraftRef, type DraftOverrides, type ProcurementMeta } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { AIMarkdownReport } from "@/components/ai/AIMarkdownReport";
import { CopilotRecords } from "./CopilotRecords";
import { SqlResult } from "./SqlQuery";

function ReportBody({ result }: { result: AIScenarioResponse }) {
  if (result.copilot_parts?.length) return <div className="space-y-4">
    {result.copilot_parts.map((part, i) => <ReportBody key={i} result={part} />)}
  </div>;
  if (result.sql_result) return <SqlResult result={result} />;
  if (!result.record_list?.items.length) return <AIMarkdownReport content={result.summary} />;
  return <>
    {result.record_list.supplement && <AIMarkdownReport content={result.summary} />}
    <CopilotRecords list={result.record_list} />
  </>;
}

interface AIPanelProps {
  businessReport?: boolean;
  title: string;
  prompt?: string | null;
  onFollowUp?: () => void;
  result: AIScenarioResponse | null;
  showReport?: boolean;
  loading?: boolean;
  error?: string | null;
  onDraftExecuted?: (poId?: string) => void;
  procurementMeta?: ProcurementMeta;
  canApprove?: boolean;
  supplierBusy?: boolean;
  onRerunSupplier?: (params: SupplierEvalQuery) => void;
  onOpenPO?: (poId: string) => void;
  onHandoffAgent12?: (check: SupplierHandoffCheckResp) => void;
  logisticsBusy?: boolean;
  onRerunLogistics?: (params: LogisticsRerunParams) => void;
  onOpenShipment?: (shipmentId: string) => void;
  onClose?: () => void;
}

export function PurchaseDraftApproval({ draft, procurementMeta, canApprove = true, onExecuted, onOpenPO }: {
  draft: DraftRef; procurementMeta?: ProcurementMeta; canApprove?: boolean;
  onExecuted?: (poId?: string) => void; onOpenPO?: (poId: string) => void;
}) {
  const [approving, setApproving] = useState(false);
  const [checking, setChecking] = useState(false);
  const [review, setReview] = useState<{ changed: boolean; recommended_qty: number; estimated_amount: number;
    currency: string; formula: string; blocks: string[] } | null>(null);
  const [approvalMsg, setApprovalMsg] = useState<string | null>(null);
  const [approvalErr, setApprovalErr] = useState<string | null>(null);
  const [poId, setPoId] = useState<string | null>(null);
  const [qty, setQty] = useState(String(draft.payload.ordered_qty ?? ""));
  const [cost, setCost] = useState(String(draft.payload.unit_cost ?? ""));
  const [supplier, setSupplier] = useState(String(draft.payload.supplier_id || ""));
  const [warehouse, setWarehouse] = useState(String(draft.payload.warehouse_id || ""));
  const [note, setNote] = useState("");
  const generation = useRef(0);
  useEffect(() => {
    generation.current += 1;
    setApprovalMsg(null); setApprovalErr(null); setApproving(false); setPoId(null);
    setChecking(false); setReview(null);
    setQty(String(draft.payload.ordered_qty ?? "")); setCost(String(draft.payload.unit_cost ?? ""));
    setSupplier(String(draft.payload.supplier_id || "")); setWarehouse(String(draft.payload.warehouse_id || "")); setNote("");
    return () => { generation.current += 1; };
  }, [draft.draft_id, draft.payload]);
  const isPO = draft.action_type === "create_purchase_order";
  const settled = draft.status !== "pending_approval";
  const numericQty = Number(qty), numericCost = Number(cost);
  const multiple = Number((draft.payload.packing as {multiple?:number} | undefined)?.multiple ?? 1);
  const valid = /^\d+$/.test(qty) && Number.isSafeInteger(numericQty) && numericQty > 0 && numericQty % multiple === 0 && validPurchaseUnitCost(cost);
  const invalidMessage = "数量须为 " + multiple + " 的正整数倍。单价最低 0.01，整数最多 10 位，小数最多 2 位。";
  const selection = draft.payload.selection as PurchaseSelection | undefined;
  const originalQty = Number(draft.payload.ordered_qty || 0);
  const originalCost = Number(draft.payload.unit_cost || 0);
  const currency = String(draft.payload.currency || "USD");
  const control = "mt-1 h-9 w-full rounded-lg border border-slate-300 bg-white px-2 text-sm outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100";

  async function refreshPlan() {
    const current = generation.current;
    setChecking(true);
    setApprovalErr(null);
    try {
      const data = await apiFetch<NonNullable<typeof review>>(
        `/api/ai/drafts/${draft.draft_id}/replenishment-review`);
      if (current === generation.current) setReview(data);
    } catch (e) {
      if (current === generation.current) setApprovalErr(e instanceof Error ? e.message : String(e));
    } finally {
      if (current === generation.current) setChecking(false);
    }
  }

  async function handleDraftDecision(approved: boolean) {
    if (approved && isPO && !valid) { setApprovalErr(invalidMessage); return; }
    if (approved && isPO && (numericQty !== originalQty || numericCost !== originalCost ||
      warehouse !== draft.payload.warehouse_id || supplier !== draft.payload.supplier_id) && !note.trim()) {
      setApprovalErr("调整采购参数时请填写审批备注"); return;
    }
    const current = generation.current;
    setApproving(true);
    setApprovalMsg(null);
    setApprovalErr(null);
    try {
      const overrides: DraftOverrides = isPO && approved && !selection ? { ordered_qty: numericQty, unit_cost: numericCost,
        ...(supplier ? { supplier_id: supplier } : {}), ...(warehouse ? { warehouse_id: warehouse } : {}) } : {};
      const res = await approveDraft(draft.draft_id, approved, note, overrides);
      if (current !== generation.current) return;
      setApprovalMsg(isPO ? (approved ? `采购单已下达${res.executed_ref_id ? `：${res.executed_ref_id}` : ""}` : "草稿已驳回，未下达采购单。") : res.message);
      setPoId(res.executed_po_id || null);
      onExecuted?.(res.executed_po_id || undefined);
    } catch (e) {
      if (current === generation.current) setApprovalErr(e instanceof Error ? e.message : String(e));
    } finally {
      if (current === generation.current) setApproving(false);
    }
  }

  return <div className="rounded-lg border border-indigo-200 bg-indigo-50/50 p-4">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0"><Badge tone={settled ? "slate" : "indigo"}>{settled ? "草稿已处理" : isPO ? "待人工拍板 · 批准后生成正式采购单" : "待人工拍板 · 批准后执行业务变更"}</Badge>
        <div className="mt-2 text-sm font-semibold text-slate-900">{draft.title.replace(/\bPO\b/g, "采购单")}</div>
        <div className="mt-1 break-all text-xs text-slate-500">草稿编号 {draft.draft_id} · Thread {draft.graph_thread_id || "—"} · request_key {draft.request_key}</div>
      </div>
      <div className="flex flex-wrap gap-2">
        {isPO && canApprove && !settled && !approvalMsg && <Button size="sm" variant="outline"
          disabled={approving || checking} onClick={refreshPlan}>{checking ? "复算中…" : "复算最新建议"}</Button>}
        <Button size="sm" title={isPO ? "恢复 LangGraph HITL 线程，直接生成已审批正式采购单（PO）" : "人工批准草稿并执行"} disabled={!canApprove || settled || approving || checking || !!approvalMsg || (isPO && (!valid || review?.changed || !!review?.blocks.length))} onClick={() => handleDraftDecision(true)}>
          <CheckCircle2 className="h-3.5 w-3.5" />{approving ? "审批中…" : isPO ? "批准并下达采购单" : "批准并执行"}</Button>
        <Button size="sm" variant="outline" disabled={!canApprove || settled || approving || !!approvalMsg} onClick={() => handleDraftDecision(false)}><XCircle className="h-3.5 w-3.5" />驳回</Button>
      </div>
    </div>
    {!canApprove && <p className="mt-3 text-xs text-amber-800">{isPO ? "当前账号无采购草稿审批权限，请由管理员或采购专员处理。" : "当前账号无终审权限，请由老板或系统管理员审批。"}</p>}
    {review && !settled && !approvalMsg && <div role="status" className="mt-3 space-y-1 rounded-md bg-white p-3 text-xs leading-5">
      <div className="font-semibold">原建议 {originalQty} 件 · 当前 {review.recommended_qty} 件 · {review.currency} {review.estimated_amount.toFixed(2)}</div>
      <div>{review.formula}</div>
      <p className={review.changed || review.blocks.length ? "text-rose-700" : "text-emerald-800"}>
        {review.changed ? "依据已变化，请驳回后重新诊断。" : "与原计划一致，批准时仍会再次复核。"} {review.blocks.join("。")}
      </p>
    </div>}
    {isPO && <p className="mt-2 text-xs text-slate-600">采购倍数 {multiple} 件 · 起订 {Number(draft.payload.moq ?? 1)} 件</p>}
    {isPO && Number(draft.payload.overdue_qty) > 0 && <div className="mt-3 rounded-md bg-amber-50 p-3 text-xs text-amber-900">
      决策日 {String(draft.payload.decision_date)} · 已排除逾期未收 {Number(draft.payload.overdue_qty)} 件，批准前请再核对重复采购风险。
    </div>}
    {isPO && selection && <div className="mt-3 space-y-1 rounded-lg bg-white p-3 text-xs leading-5">
      <strong>{String(draft.payload.formula)}</strong>
      <p>收货仓 {warehouse} · 计划 {selection.case.order_date} 起算 · 工厂交期 {selection.vendor.lead_time_days} 天。批准即下达，晚于计划日按批准日起算。调整需驳回重选。</p>
      {selection.rate_source && <p>{selection.case.route === "加急" ? "加急运费 · 人工填报" : selection.rate_source} · 运费 {selection.case.freight?.toFixed(2)} · 对比成本 {selection.case.comparison?.toFixed(2)} · 常规运价版本 {selection.rate_version?.slice(0, 8)}</p>}
      {selection.case.buffer_gap > 0 && <p className="text-amber-800">采购员已确认期末安全库存差 {selection.case.buffer_gap} 件，请复核。</p>}
      {selection.transfer_plans.map(m => <p key={m.plan_no} className="break-words text-indigo-800">
        {m.plan_no} · {m.source} → {m.target} · {m.qty} 件。采购通过后到库存模块单独提交调拨审批。
      </p>)}
      {!!selection.deferred.length && <p>另有 {selection.deferred.reduce((n,m) => n + m.qty,0)} 件待到仓，未生成调拨单。</p>}
      {!settled && !approvalMsg && canApprove && <label>审批备注<input aria-label="审批备注" className={control} value={note}
        disabled={approving} placeholder="记录复核意见或驳回原因" onChange={e => setNote(e.target.value)} /></label>}
    </div>}
    {isPO && !selection && <details className="mt-3 rounded-lg border border-slate-200 bg-white p-3">
      <summary className="cursor-pointer text-xs font-semibold text-indigo-700">审批前微调参数</summary>
      <fieldset disabled={settled || approving || !!approvalMsg || !canApprove} className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4 disabled:opacity-60">
        <label className="text-xs text-slate-600">采购数量<input aria-label="审批采购数量" type="number" min="1" step="1" placeholder="0" className={control} value={qty} onChange={e => setQty(e.target.value.replace(/^0+(?=\d)/, ""))} /></label>
        <label className="text-xs text-slate-600">单价 · {currency}<input aria-label="审批单价" type="number" min="0.01" step="0.01" placeholder="0" className={control} value={cost} onChange={e => setCost(e.target.value.replace(/^0+(?=\d)/, ""))} /></label>
        {procurementMeta && <><label className="text-xs text-slate-600">供应商<select disabled={!!draft.payload.plan_hash} title="变更供应商须重新核价" aria-label="审批供应商" className={control} value={supplier} onChange={e => setSupplier(e.target.value)}><option value="">请选择供应商</option>{procurementMeta.suppliers.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
          <label className="text-xs text-slate-600">目标仓库<select disabled={!!draft.payload.transit_days} title="变更收货仓须重新确认头程" aria-label="审批目标仓库" className={control} value={warehouse} onChange={e => setWarehouse(e.target.value)}><option value="">请选择目标仓库</option>{procurementMeta.warehouses.map(w => <option key={w.id} value={w.id}>{w.code} · {w.name}</option>)}</select></label></>}
        <label className="text-xs text-slate-600 sm:col-span-2 lg:col-span-4">审批备注<input aria-label="审批备注" className={control} value={note} placeholder="记录调整依据或驳回原因" onChange={e => setNote(e.target.value)} /></label>
      </fieldset>
      <div className="mt-3 text-sm font-semibold tabular-nums text-slate-900">调整后预估金额 · {currency} {valid ? (numericQty * numericCost).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "—"}</div>
      <p className="mt-1 text-xs text-slate-500">原始建议：{originalQty} 件 × {currency} {originalCost.toFixed(2)}
        {(numericQty !== originalQty || numericCost !== originalCost || supplier !== String(draft.payload.supplier_id || "") || warehouse !== String(draft.payload.warehouse_id || "")) && <span className="ml-2 text-amber-700">参数已调整，请填写审批备注。原值与调整值均会记录在审计日志中。</span>}</p>
      {!valid && <p role="alert" className="mt-2 text-xs text-rose-700">{invalidMessage}</p>}
    </details>}
    {approvalMsg && <div role="status" className="mt-3 rounded-md bg-emerald-100 p-3 text-xs text-emerald-800">{approvalMsg}
      {poId && onOpenPO && <Button size="sm" variant="ghost" onClick={() => onOpenPO(poId)}>查看采购单追溯 →</Button>}</div>}
    {approvalErr && <div role="alert" className="mt-3 rounded-md bg-rose-100 p-3 text-xs text-rose-800">操作未完成 · {approvalErr}</div>}
  </div>;
}

const SEVERITY_ORDER: Record<string, number> = { high: 0, medium: 1, low: 2, info: 3 };
const PRIORITY_ORDER: Record<string, number> = { P0: 0, P1: 1, P2: 2 };

export function CopySummaryButton({ text }: { text: string }) {
  const [status, setStatus] = useState<"idle" | "copied" | "failed">("idle");

  useEffect(() => {
    if (status === "idle") return;
    const timer = setTimeout(() => setStatus("idle"), 1800);
    return () => clearTimeout(timer);
  }, [status]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setStatus("copied");
    } catch {
      setStatus("failed");
    }
  }

  return (
    <Button size="sm" variant="ghost" onClick={copy} aria-live="polite">
      {status === "copied" ? <Check size={14} className="text-emerald-600" /> : <Copy size={14} />}
      {status === "copied" ? "已复制" : status === "failed" ? "请手动复制" : "复制正文"}
    </Button>
  );
}

export function AIPanel({ businessReport, title, prompt, onFollowUp, result, showReport = true, loading, error, onDraftExecuted, procurementMeta, canApprove, supplierBusy, onRerunSupplier, onOpenPO, onHandoffAgent12, logisticsBusy, onRerunLogistics, onOpenShipment, onClose }: AIPanelProps) {
  const {go,user}=useWorkspace();
  const [reportCollapsed, setReportCollapsed] = useState(false);
  const [showEvidence, setShowEvidence] = useState(false);
  const [showAllEvidence, setShowAllEvidence] = useState(false);
  const [showTrace, setShowTrace] = useState(false);
  const [showLimitations, setShowLimitations] = useState(false);

  useEffect(() => {
    setReportCollapsed(false);
    setShowEvidence(false);
    setShowAllEvidence(false);
    setShowTrace(false);
    setShowLimitations(false);
  }, [result?.trace_id]);

  const metrics = useMemo(() => {
    if (!result) return null;
    let high = 0;
    let medium = 0;
    let lowOrInfo = 0;
    for (const f of result.findings) {
      if (f.severity === "high") high += 1;
      else if (f.severity === "medium") medium += 1;
      else lowOrInfo += 1;
    }
    const sortedFindings = [...result.findings].sort(
      (a, b) => (SEVERITY_ORDER[a.severity] ?? 9) - (SEVERITY_ORDER[b.severity] ?? 9),
    );
    const sortedRecs = [...result.recommendations].sort(
      (a, b) => (PRIORITY_ORDER[a.priority] ?? 9) - (PRIORITY_ORDER[b.priority] ?? 9),
    );
    const approvalRecs = sortedRecs.filter((r) => r.requires_approval).length;
    const confidencePct = Math.round(Math.max(0, Math.min(1, result.confidence)) * 100);
    return {
      high,
      medium,
      lowOrInfo,
      totalFindings: result.findings.length,
      sortedFindings,
      sortedRecs,
      approvalRecs,
      confidencePct,
    };
  }, [result]);

  if (businessReport && result && !loading && !error && !result.draft_ref) {
    const profit = result.profit_analysis;
    if (profit) return <DiagnosisReport key={result.trace_id} result={result} detailLabel="利润拆解"
      notices={<p className="text-xs text-slate-600">贡献利润 = 销售净收入 − 商品成本 − 平台费用 − 广告费用 − 退款。未扣头程、仓储及人工管理费，不是最终净利润。</p>}
      overview={()=> <div className="diagnosis-list">
        {profit.groups.slice(0,5).map(g=><div key={g.target_id}>
          <strong>{g.store_name} · {g.sku_code} · {g.currency}</strong>
          {g.comparable ? <p>上期 {g.previous} → 本期 {g.current}　变化 {g.delta} {g.currency}</p> :
            <p className="diagnosis-note">暂不可比 · {g.issues.join("；")}</p>}
        </div>)}
        {profit.groups.length>5 && <p>全部 {profit.groups.length} 组数据见利润拆解。</p>}
      </div>}>
      <ProfitAnalysisPanel data={profit}/>
    </DiagnosisReport>;
    const logistics = result.logistics_analysis;
    if (logistics) {
      const kpi = logistics.overview;
      return <DiagnosisReport key={result.trace_id} result={result} detailLabel="货件与推演"
        notices={<>
          {logistics.run_meta.snapshot_changed && <p className="diagnosis-note">底层数据已变动，请重新诊断。</p>}
          {!logistics.cost_visible && <p className="diagnosis-note">金额与运价已按岗位隐藏。</p>}
        </>}
        overview={()=><div className="diagnosis-stats">
          <div>在途货件<b>{kpi.active_shipment_count}</b></div>
          <div>延误新增断货<b>{kpi.delay_induced_stockout_count}</b></div>
          <div>原计划缺口<b>{kpi.planned_gap_only_count}</b></div>
          <div>延误但不缺货<b>{kpi.delayed_safe_count}</b></div>
          <div>资料待补<b>{kpi.unknown_count}</b></div>
        </div>}>
        <LogisticsRiskPanel data={logistics} busy={logisticsBusy ?? loading} onRerun={onRerunLogistics} onOpenShipment={onOpenShipment}/>
      </DiagnosisReport>;
    }
  }

  const visibleEvidence =
    result && !showAllEvidence && result.evidence.length > 6
      ? result.evidence.slice(0, 6)
      : result?.evidence || [];

  return (
    <Card className="border-[#DDE2EC] bg-white shadow-[0_2px_8px_rgba(15,23,42,0.04)]">
      <CardHeader className="flex flex-wrap items-center justify-between gap-3 bg-slate-50/70">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex h-7 w-7 items-center justify-center rounded-lg border border-slate-200 bg-white text-slate-800 shadow-2xs">
            <Sparkles className="h-4 w-4 text-indigo-600" />
          </span>
          <span className="text-sm font-semibold text-slate-900">{title}</span>
          {result && <Badge tone="amber">演示数据</Badge>}
          {result && !result.success && <Badge tone="rose">未命中 / 需核实</Badge>}
        </div>
        {(result || onClose) && (
          <div className="flex flex-wrap items-center gap-1.5 text-[11.5px] text-slate-500">
            {result && (
              <>
                <span className="rounded border border-slate-200 bg-white px-2 py-0.5 font-medium text-slate-700">
                  {result.agent_id}
                </span>
                <span className="rounded border border-slate-200 bg-white px-2 py-0.5 font-mono text-slate-700">
                  {result.model_used}
                </span>
                <span className="rounded border border-slate-200 bg-white px-2 py-0.5 tabular-nums">
                  数据截至 {result.data_as_of}
                </span>
                <span className="rounded border border-slate-200 bg-white px-2 py-0.5 font-mono">
                  {result.trace_id}
                </span>
              </>
            )}
            {onClose && (
              <Button size="sm" variant="ghost" onClick={onClose} aria-label="关闭诊断">
                <X className="h-3.5 w-3.5" />
                关闭
              </Button>
            )}
          </div>
        )}
      </CardHeader>

      <CardContent className="space-y-5">
        {prompt && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-indigo-200/80 bg-indigo-50/45 px-4 py-3">
            <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2.5">
              <Badge tone="indigo">本次提问</Badge>
              <span className="text-sm font-medium text-slate-900">{prompt}</span>
            </div>
            {onFollowUp && (
              <Button size="sm" variant="outline" onClick={onFollowUp}>
                去全局 Copilot 继续追问
                <ArrowRight className="h-3.5 w-3.5" />
              </Button>
            )}
          </div>
        )}

        {loading && (
          <div className="flex items-center gap-3 rounded-xl border border-slate-200 bg-slate-50/70 p-4 text-sm text-slate-700">
            <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-indigo-600" />
            <span>正在核对业务数据并调用大模型生成结构化分析，请稍候…</span>
          </div>
        )}

        {error && (
          <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-sm text-rose-700">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <div>{error}</div>
          </div>
        )}

        {!loading && !error && !result && (
          <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50/50 p-5 text-sm text-slate-500">
            点击上方按钮开始分析，结果将以「概览图表 + 风险卡片 + 建议 + 规范表格报告 + 证据清单」分层展示。
          </div>
        )}

        {result && metrics && (
          <>
            {/* 1. Top Visual Overview Strip */}
            <div className="grid gap-3 md:grid-cols-3">
              {/* Confidence Gauge */}
              <div className="rounded-xl border border-slate-200/90 bg-slate-50/50 p-3.5">
                <div className="flex items-center justify-between text-xs text-slate-500">
                  <span>分析置信度</span>
                  <span className="font-semibold tabular-nums text-slate-900">
                    {metrics.confidencePct}%
                  </span>
                </div>
                <div className="mt-2.5 h-2 w-full overflow-hidden rounded-full bg-slate-200/80">
                  <div
                    className={`h-full rounded-full transition-all duration-300 ${
                      metrics.confidencePct >= 85
                        ? "bg-emerald-500"
                        : metrics.confidencePct >= 70
                          ? "bg-sky-500"
                          : "bg-amber-500"
                    }`}
                    style={{ width: `${metrics.confidencePct}%` }}
                  />
                </div>
                <div className="mt-2 text-[11px] text-slate-500">
                  {metrics.confidencePct >= 85
                    ? "数据充分 · 结论较可靠"
                    : metrics.confidencePct >= 70
                      ? "建议结合业务明细复核"
                      : "样本或资料有限 · 需人工核实"}
                </div>
              </div>

              {/* Severity Distribution Stacked Bar */}
              <div className="rounded-xl border border-slate-200/90 bg-slate-50/50 p-3.5">
                <div className="flex items-center justify-between text-xs text-slate-500">
                  <span>风险与发现分布</span>
                  <span className="font-semibold tabular-nums text-slate-900">
                    共 {metrics.totalFindings} 项
                  </span>
                </div>
                <div className="mt-2.5 flex h-2 w-full overflow-hidden rounded-full bg-slate-200/80">
                  {metrics.totalFindings === 0 ? (
                    <div className="h-full w-full bg-emerald-400" />
                  ) : (
                    <>
                      {metrics.high > 0 && (
                        <div
                          className="h-full bg-rose-500"
                          style={{ width: `${(metrics.high / metrics.totalFindings) * 100}%` }}
                        />
                      )}
                      {metrics.medium > 0 && (
                        <div
                          className="h-full bg-amber-400"
                          style={{ width: `${(metrics.medium / metrics.totalFindings) * 100}%` }}
                        />
                      )}
                      {metrics.lowOrInfo > 0 && (
                        <div
                          className="h-full bg-sky-400"
                          style={{ width: `${(metrics.lowOrInfo / metrics.totalFindings) * 100}%` }}
                        />
                      )}
                    </>
                  )}
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] tabular-nums">
                  {metrics.totalFindings === 0 ? (
                    <span className="text-emerald-700">当前未检测到异常项</span>
                  ) : (
                    <>
                      <span className="inline-flex items-center gap-1 text-rose-700">
                        <span className="h-2 w-2 rounded-full bg-rose-500" />高风险 {metrics.high}
                      </span>
                      <span className="inline-flex items-center gap-1 text-amber-800">
                        <span className="h-2 w-2 rounded-full bg-amber-400" />需关注 {metrics.medium}
                      </span>
                      <span className="inline-flex items-center gap-1 text-sky-700">
                        <span className="h-2 w-2 rounded-full bg-sky-400" />提示 {metrics.lowOrInfo}
                      </span>
                    </>
                  )}
                </div>
              </div>

              {/* Actions & Evidence Summary */}
              <div className="rounded-xl border border-slate-200/90 bg-slate-50/50 p-3.5">
                <div className="flex items-center justify-between text-xs text-slate-500">
                  <span>建议与数据依据</span>
                  <Badge tone={result.requires_approval ? "amber" : "slate"}>
                    {result.requires_approval ? "需人工复核/审批" : "只读参考"}
                  </Badge>
                </div>
                <div className="mt-2 flex items-baseline gap-4 tabular-nums">
                  <div>
                    <span className="text-lg font-semibold text-slate-900">
                      {metrics.sortedRecs.length}
                    </span>
                    <span className="ml-1 text-xs text-slate-500">条建议</span>
                  </div>
                  <div className="h-4 w-px bg-slate-200" />
                  <div>
                    <span className="text-lg font-semibold text-slate-900">
                      {result.evidence.length}
                    </span>
                    <span className="ml-1 text-xs text-slate-500">条证据</span>
                  </div>
                </div>
                <div className="mt-1 text-[11px] text-slate-500">
                  {metrics.approvalRecs > 0
                    ? `其中 ${metrics.approvalRecs} 项建议需人工确认后执行`
                    : "仅输出诊断参考，不自动写库"}
                </div>
              </div>
            </div>

            {/* 2. HITL Draft Approval Box (Top priority when actionable) */}
            {result.draft_ref && (
              <PurchaseDraftApproval
                key={`${result.draft_ref.draft_id}:${result.trace_id}`}
                draft={result.draft_ref}
                procurementMeta={procurementMeta}
                canApprove={canApprove}
                onExecuted={onDraftExecuted}
              />
            )}

            {/* 2.5 Product Enrichment Field Matrix & Missing-Data Guidance */}
            {result.product_analysis && (() => {
              const pa = result.product_analysis;
              const allFields = Object.values(pa.fields || {});
              const isIncompleteText = (val: unknown) => typeof val === "string" && /待|过期|失效|缺|未/.test(val);
              const missingFields = allFields.filter((f) => f.state === "缺失");
              const incompletePending = allFields.filter((f) => f.state === "待核" && isIncompleteText(f.current));
              const verifyOriginal = allFields.filter((f) => f.state === "待核" && !isIncompleteText(f.current));
              const populatedCount = allFields.filter((f) => f.current !== null && f.current !== undefined && f.current !== "").length;
              const canOpenCatalog = Boolean(user?.allowed_modules.includes("catalog"));
              const openReview = () => go("catalog", "product-review/" + (pa.store_id || ""), pa.sku_code);
              const fmtFieldValue = (val: unknown, unit: string) => {
                if (val === null || val === undefined || val === "") return "—";
                const body = Array.isArray(val) ? val.join(" × ") : String(val);
                return unit ? `${body} ${unit}` : body;
              };
              return (
                <div className="space-y-3">
                  {(missingFields.length > 0 || incompletePending.length > 0 || verifyOriginal.length > 0) && (
                    <div
                      className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border p-3.5 text-xs ${
                        missingFields.length > 0
                          ? "border-amber-200 bg-amber-50/70 text-amber-950"
                          : "border-sky-200 bg-sky-50/50 text-slate-800"
                      }`}
                    >
                      <div className="min-w-0 space-y-1">
                        <div className="font-semibold">
                          {missingFields.length > 0
                            ? `${pa.sku_code} 发现 ${missingFields.length} 项欠缺字段：${missingFields.map((f) => f.label).join("、")}`
                            : `${pa.sku_code} 全部 ${populatedCount}/${allFields.length} 项主档已录入；其中 ${verifyOriginal.length} 项涉税/合规字段按风控红线标为「需核原件」${incompletePending.length > 0 ? `，${incompletePending.length} 项（${incompletePending.map((f) => f.label).join("、")}）待补齐` : ""}`}
                        </div>
                        <p className="text-[11.5px] opacity-85">
                          {missingFields.length > 0
                            ? "当前页面为只读体检，严禁模型编造缺失规格；如需补齐，请前往「商品资料复核」粘贴供应商说明或上传 CSV/XLSX 原始凭证。"
                            : "物理与装箱参数已完成交叉核验；涉税、清关及认证记录不由 AI 自动签发背书，如需上传/复核原件可直达「商品资料复核」。"}
                        </p>
                      </div>
                      {canOpenCatalog && (
                        <Button size="sm" variant={missingFields.length > 0 ? "primary" : "outline"} onClick={openReview}>
                          直接去商品资料复核上传凭证
                          <ArrowRight className="h-3.5 w-3.5" />
                        </Button>
                      )}
                    </div>
                  )}

                  {allFields.length > 0 && (
                    <section className="rounded-xl border border-slate-200/90 bg-white">
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200/80 bg-slate-50/70 px-3.5 py-2.5 text-xs">
                        <div className="flex items-center gap-2 font-semibold text-slate-800">
                          <Table2 className="h-3.5 w-3.5 text-indigo-600" />
                          <span>{pa.sku_code} 商品主档资料明细</span>
                        </div>
                        <div className="flex flex-wrap items-center gap-2 text-[11px] tabular-nums">
                          <Badge tone="emerald">已录入 {populatedCount} / {allFields.length} 项</Badge>
                          {missingFields.length > 0 && <Badge tone="rose">缺失 {missingFields.length} 项</Badge>}
                          {incompletePending.length > 0 && <Badge tone="amber">待补齐 {incompletePending.length} 项</Badge>}
                          {verifyOriginal.length > 0 && <Badge tone="sky">需核原件 {verifyOriginal.length} 项</Badge>}
                        </div>
                      </div>
                      <div className="grid gap-px bg-slate-200/70 sm:grid-cols-2 lg:grid-cols-3">
                        {allFields.map((f) => {
                          const isMissing = f.state === "缺失";
                          const isRecorded = f.state === "已记录" || f.state === "一致";
                          const isIncomplete = f.state === "待核" && isIncompleteText(f.current);
                          const isVerifyOriginal = f.state === "待核" && !isIncomplete;
                          const badgeTone = isMissing ? "rose" : isRecorded ? "emerald" : isIncomplete ? "amber" : "sky";
                          const badgeLabel = isMissing ? "缺失" : isRecorded ? f.state : isIncomplete ? "待补齐" : "需核原件";
                          return (
                            <div
                              key={f.key}
                              className={`flex flex-col justify-between gap-1.5 bg-white p-3 text-xs ${
                                isMissing ? "bg-rose-50/35" : isIncomplete ? "bg-amber-50/25" : ""
                              }`}
                            >
                              <div className="flex items-center justify-between gap-2">
                                <span className="font-medium text-slate-500">{f.label}</span>
                                <Badge tone={badgeTone}>{badgeLabel}</Badge>
                              </div>
                              <div className={`font-semibold tabular-nums break-words ${isMissing ? "text-rose-600" : "text-slate-900"}`}>
                                {isMissing ? "未录入" : fmtFieldValue(f.current, f.unit)}
                              </div>
                              {isVerifyOriginal && (
                                <span className="text-[11px] text-slate-400">涉税/合规红线 · 需核验原始凭证</span>
                              )}
                              {isIncomplete && (
                                <span className="text-[11px] text-amber-700">合规状态未完成 · 需补齐凭证</span>
                              )}
                              {isMissing && canOpenCatalog && (
                                <button className="v-link self-start text-[11px]" onClick={openReview}>
                                  去商品资料复核上传凭证 ↗
                                </button>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </section>
                  )}
                </div>
              );
            })()}

            {/* 3. Findings (Prioritized High -> Medium -> Info) */}
            {metrics.sortedFindings.length > 0 && (
              <section>
                <div className="mb-2.5 flex items-center justify-between">
                  <h4 className="text-xs font-semibold tracking-wide text-slate-700">
                    关键发现 ({metrics.sortedFindings.length})
                  </h4>
                  <span className="text-[11px] text-slate-400">按风险级别从高到低排列</span>
                </div>
                <div className="grid gap-2.5 md:grid-cols-2">
                  {metrics.sortedFindings.map((f, idx) => {
                    const accent =
                      f.severity === "high"
                        ? "border-l-rose-500 bg-rose-50/25"
                        : f.severity === "medium"
                          ? "border-l-amber-400 bg-amber-50/20"
                          : "border-l-sky-400 bg-white";
                    return (
                      <div
                        key={idx}
                        className={`rounded-lg border border-slate-200/90 border-l-4 p-3.5 ${accent}`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <span className="text-xs font-semibold text-slate-900">{f.title}</span>
                            {f.sku_code && (
                              <span className="ml-2 rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10.5px] text-slate-600">
                                {f.sku_code}
                              </span>
                            )}
                          </div>
                          <Badge tone={f.severity === "high" ? "rose" : f.severity === "medium" ? "amber" : "sky"}>
                            {{ high: "高风险", medium: "需关注", low: "低风险", info: "提示" }[f.severity]}
                          </Badge>
                        </div>
                        <p className="mt-1.5 text-xs leading-relaxed text-slate-600">{f.detail}</p>
                        {result.product_analysis && (f.title.includes("缺失") || f.detail.includes("请补充原始凭证")) && user?.allowed_modules.includes("catalog") && (
                          <button
                            className="v-link mt-1.5"
                            onClick={() => go("catalog", "product-review/" + (result.product_analysis?.store_id || ""), result.product_analysis?.sku_code)}
                          >
                            去商品资料复核上传凭证 ↗
                          </button>
                        )}
                        {result.scenario==="morning_brief" && f.sku_code && f.title.includes("利润") && user?.allowed_modules.includes("finance") &&
                          <button className="v-link" onClick={()=>go("finance","profit",f.sku_code??undefined)}>查看利润桥 ↗</button>}
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

            {/* 4. Recommendations */}
            {metrics.sortedRecs.length > 0 && (
              <section>
                <div className="mb-2.5 flex items-center justify-between">
                  <h4 className="text-xs font-semibold tracking-wide text-slate-700">
                    可执行建议 ({metrics.sortedRecs.length})
                  </h4>
                  <span className="text-[11px] text-slate-400">只出草稿与建议，不自动改库</span>
                </div>
                <div className="space-y-2">
                  {metrics.sortedRecs.map((rec, idx) => (
                    <div
                      key={idx}
                      className="flex flex-wrap items-start justify-between gap-3 rounded-lg border border-slate-200/90 bg-white p-3.5 text-xs"
                    >
                      <div className="flex min-w-0 flex-1 items-start gap-2.5">
                        <span className="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-slate-100 text-[11px] font-semibold tabular-nums text-slate-700">
                          {idx + 1}
                        </span>
                        <div className="min-w-0">
                          <div className="font-semibold text-slate-900">{rec.action}</div>
                          <div className="mt-1 leading-relaxed text-slate-600">{rec.rationale}</div>
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-1.5">
                        <Badge tone={rec.priority === "P0" ? "rose" : rec.priority === "P1" ? "indigo" : "slate"}>
                          {rec.priority}
                        </Badge>
                        {rec.requires_approval && <Badge tone="amber">需人工审批</Badge>}
                      </div>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {/* 5. Structured AI Report (Markdown Headings + Tables + Status Pills) */}
            {showReport && <section className="overflow-hidden rounded-xl border border-slate-200/90 bg-white">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50/70 px-4 py-2.5">
                <div className="flex items-center gap-2 text-xs font-semibold text-slate-800">
                  <FileText className="h-3.5 w-3.5 text-indigo-500" />
                  <span>AI 诊断简报</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <CopySummaryButton key={result.trace_id} text={result.summary} />
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setReportCollapsed((v) => !v)}
                  >
                    {reportCollapsed ? (
                      <>
                        <ChevronDown className="h-3.5 w-3.5" />展开全文
                      </>
                    ) : (
                      <>
                        <ChevronUp className="h-3.5 w-3.5" />收起正文
                      </>
                    )}
                  </Button>
                </div>
              </div>
              {!reportCollapsed && (
                <div
                  className={`p-4 sm:p-5 ${
                    result.success ? "bg-white" : "bg-rose-50/40"
                  }`}
                >
                  <ReportBody result={result} />
                </div>
              )}
            </section>}

            {result.profit_analysis && <ProfitAnalysisPanel data={result.profit_analysis}/>}
            {result.supplier_analysis && (
              <SupplierEvaluationPanel
                data={result.supplier_analysis}
                meta={procurementMeta}
                missingItems={result.missing_items}
                busy={supplierBusy}
                onRerun={onRerunSupplier}
                onOpenPO={onOpenPO}
                onHandoffAgent12={onHandoffAgent12}
              />
            )}
            {result.logistics_analysis && (
              <LogisticsRiskPanel
                key={result.trace_id}
                data={result.logistics_analysis}
                busy={logisticsBusy ?? loading}
                onRerun={onRerunLogistics}
                onOpenShipment={onOpenShipment}
              />
            )}
            {/* 6. Collapsible Audit Footer: Evidence, Trace & Limitations */}
            {(result.evidence.length > 0 || result.graph_trace.length > 0 || result.limitations.length > 0) && (
              <div className="space-y-3 border-t border-slate-100 pt-3">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-4">
                    {result.evidence.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setShowEvidence((v) => !v)}
                        className="inline-flex items-center gap-1.5 font-medium text-slate-600 transition hover:text-indigo-700"
                      >
                        <Table2 className="h-3.5 w-3.5" />
                        <span>可追溯数据证据 ({result.evidence.length})</span>
                        {showEvidence ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                      </button>
                    )}

                    {result.graph_trace.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setShowTrace((v) => !v)}
                        className="inline-flex items-center gap-1.5 font-medium text-slate-600 transition hover:text-indigo-700"
                      >
                        <GitBranch className="h-3.5 w-3.5" />
                        <span>执行轨迹 ({result.graph_trace.length})</span>
                        {showTrace ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                      </button>
                    )}

                    {result.limitations.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setShowLimitations((v) => !v)}
                        className="inline-flex items-center gap-1.5 font-medium text-slate-600 transition hover:text-amber-700"
                      >
                        <AlertTriangle className="h-3.5 w-3.5 text-amber-500" />
                        <span>口径边界与限制 ({result.limitations.length})</span>
                        {showLimitations ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                      </button>
                    )}
                  </div>
                </div>

                {showEvidence && result.evidence.length > 0 && (
                  <section className="space-y-2">
                    {result.evidence.length > 6 && (
                      <div className="flex justify-end">
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => setShowAllEvidence((v) => !v)}
                        >
                          {showAllEvidence ? "收起部分证据" : `展开全部 ${result.evidence.length} 条`}
                        </Button>
                      </div>
                    )}
                    <div className="ai-evidence-table overflow-x-auto rounded-xl border border-slate-200/90 bg-white">
                      <table className="w-full border-collapse text-left text-xs">
                        <thead className="border-b border-slate-200 bg-slate-50/90 text-slate-600">
                          <tr>
                            <th className="whitespace-nowrap px-3.5 py-2.5 font-semibold">来源</th>
                            <th className="whitespace-nowrap px-3.5 py-2.5 font-semibold">指标 / 段落</th>
                            <th className="whitespace-nowrap px-3.5 py-2.5 font-semibold">计算值</th>
                            <th className="px-3.5 py-2.5 font-semibold">口径与备注</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {visibleEvidence.map((ev, idx) => (
                            <tr key={idx} className={idx % 2 === 1 ? "bg-slate-50/40" : ""}>
                              <td className="whitespace-nowrap px-3.5 py-2 font-mono text-[11px] text-slate-500">
                                {ev.evidence_id && "[" + ev.evidence_id + "] "}
                                {ev.source_type}:{ev.source_id}
                              </td>
                              <td className="px-3.5 py-2 font-medium text-slate-800">
                                {ev.metric}
                                {ev.document_status && <div className="text-xs text-slate-600">{ev.document_status}</div>}
                              </td>
                              <td
                                className={
                                  ev.source_type === "rag_document" || result.profit_analysis
                                    ? "max-w-[min(52rem,60vw)] whitespace-pre-wrap break-words px-3.5 py-2 font-medium text-slate-700"
                                    : "whitespace-nowrap px-3.5 py-2 font-semibold tabular-nums text-indigo-700"
                                }
                              >
                                {typeof ev.value === "object" && ev.value !== null
                                  ? JSON.stringify(ev.value)
                                  : String(ev.value)}{" "}
                                {ev.currency || ev.unit || ""}
                              </td>
                              <td className="px-3.5 py-2 text-slate-600">{ev.calculation_note || ev.time_range || "-"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                )}

                {showTrace && result.graph_trace.length > 0 && (
                  <div className="flex flex-wrap items-center gap-2 rounded-xl bg-slate-50/80 p-3">
                    {result.graph_trace.map((step, idx) => (
                      <div key={idx} className="flex items-center gap-2">
                        <div className="flex items-center gap-1.5 rounded-lg border border-slate-200/90 bg-white px-2.5 py-1 text-xs">
                          <span className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-slate-700 text-[10px] font-semibold text-white">
                            {idx + 1}
                          </span>
                          <span className="font-mono font-semibold text-slate-800">{step.node}</span>
                          <span className="text-slate-500">{step.summary}</span>
                        </div>
                        {idx < result.graph_trace.length - 1 && (
                          <ArrowRight className="h-3.5 w-3.5 shrink-0 text-slate-300" />
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {showLimitations && result.limitations.length > 0 && (
                  <ul className="space-y-1 rounded-xl border border-amber-200/80 bg-amber-50/50 px-4 py-3 text-xs leading-relaxed text-amber-950">
                    {result.limitations.map((item, idx) => (
                      <li key={idx}>· {item}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
