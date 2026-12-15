import { AIMarkdownReport } from "@/components/ai/AIMarkdownReport";
import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  GitBranch,
  ShieldAlert,
  Sparkles,
  XCircle,
} from "lucide-react";
import { approveDraft, type AIScenarioResponse, type DraftRef, type DraftOverrides, type ProcurementMeta } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";

interface AIPanelProps {
  title: string;
  result: AIScenarioResponse | null;
  loading?: boolean;
  error?: string | null;
  onDraftExecuted?: (poId?: string) => void;
  procurementMeta?: ProcurementMeta;
  canApprove?: boolean;
}

export function PurchaseDraftApproval({ draft, procurementMeta, canApprove = true, onExecuted, onOpenPO }: {
  draft: DraftRef; procurementMeta?: ProcurementMeta; canApprove?: boolean;
  onExecuted?: (poId?: string) => void; onOpenPO?: (poId: string) => void;
}) {
  const [approving, setApproving] = useState(false);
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
    setQty(String(draft.payload.ordered_qty ?? "")); setCost(String(draft.payload.unit_cost ?? ""));
    setSupplier(String(draft.payload.supplier_id || "")); setWarehouse(String(draft.payload.warehouse_id || "")); setNote("");
    return () => { generation.current += 1; };
  }, [draft.draft_id, draft.payload]);
  const isPO = draft.action_type === "create_purchase_order";
  const settled = draft.status !== "pending_approval";
  const numericQty = Number(qty), numericCost = Number(cost);
  const valid = /^\d+$/.test(qty) && Number.isSafeInteger(numericQty) && numericQty > 0 && cost.trim() !== "" && Number.isFinite(numericCost) && numericCost > 0;
  const originalQty = Number(draft.payload.ordered_qty || 0);
  const originalCost = Number(draft.payload.unit_cost || 0);
  const currency = String(draft.payload.currency || "USD");
  const control = "mt-1 h-9 w-full rounded-lg border border-slate-300 bg-white px-2 text-sm outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100";

  async function handleDraftDecision(approved: boolean) {
    if (approved && isPO && !valid) { setApprovalErr("数量须为正整数，单价须大于 0"); return; }
    const current = generation.current;
    setApproving(true);
    setApprovalMsg(null);
    setApprovalErr(null);
    try {
      const overrides: DraftOverrides = isPO && approved ? { ordered_qty: numericQty, unit_cost: numericCost,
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
        <Button size="sm" title={isPO ? "恢复 LangGraph HITL 线程，直接生成已审批正式采购单（PO）" : "人工批准草稿并执行"} disabled={!canApprove || settled || approving || !!approvalMsg || (isPO && !valid)} onClick={() => handleDraftDecision(true)}>
          <CheckCircle2 className="h-3.5 w-3.5" />{approving ? "审批中…" : isPO ? "批准并下达采购单" : "批准并执行"}</Button>
        <Button size="sm" variant="outline" disabled={!canApprove || settled || approving || !!approvalMsg} onClick={() => handleDraftDecision(false)}><XCircle className="h-3.5 w-3.5" />驳回</Button>
      </div>
    </div>
    {!canApprove && <p className="mt-3 text-xs text-amber-800">{isPO ? "当前账号无采购草稿审批权限，请由管理员或采购专员处理。" : "当前账号无终审权限，请由老板或系统管理员审批。"}</p>}
    {isPO && <details className="mt-3 rounded-lg border border-slate-200 bg-white p-3">
      <summary className="cursor-pointer text-xs font-semibold text-indigo-700">审批前微调参数</summary>
      <fieldset disabled={settled || approving || !!approvalMsg || !canApprove} className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4 disabled:opacity-60">
        <label className="text-xs text-slate-600">采购数量<input aria-label="审批采购数量" type="number" min="1" step="1" placeholder="0" className={control} value={qty} onChange={e => setQty(e.target.value.replace(/^0+(?=\d)/, ""))} /></label>
        <label className="text-xs text-slate-600">单价 · {currency}<input aria-label="审批单价" type="number" min="0.01" step="0.01" placeholder="0" className={control} value={cost} onChange={e => setCost(e.target.value.replace(/^0+(?=\d)/, ""))} /></label>
        {procurementMeta && <><label className="text-xs text-slate-600">供应商<select aria-label="审批供应商" className={control} value={supplier} onChange={e => setSupplier(e.target.value)}><option value="">请选择供应商</option>{procurementMeta.suppliers.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
          <label className="text-xs text-slate-600">目标仓库<select aria-label="审批目标仓库" className={control} value={warehouse} onChange={e => setWarehouse(e.target.value)}><option value="">请选择目标仓库</option>{procurementMeta.warehouses.map(w => <option key={w.id} value={w.id}>{w.code} · {w.name}</option>)}</select></label></>}
        <label className="text-xs text-slate-600 sm:col-span-2 lg:col-span-4">审批备注<input aria-label="审批备注" className={control} value={note} placeholder="记录调整依据或驳回原因" onChange={e => setNote(e.target.value)} /></label>
      </fieldset>
      <div className="mt-3 text-sm font-semibold tabular-nums text-slate-900">调整后预估金额：{currency} {(valid ? numericQty * numericCost : 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</div>
      <p className="mt-1 text-xs text-slate-500">原始建议：{originalQty} 件 × {currency} {originalCost.toFixed(2)}
        {(numericQty !== originalQty || numericCost !== originalCost || supplier !== String(draft.payload.supplier_id || "") || warehouse !== String(draft.payload.warehouse_id || "")) && <span className="ml-2 text-amber-700">参数已调整，原值与调整值均会记录在审计日志中。</span>}</p>
      {!valid && <p role="alert" className="mt-2 text-xs text-rose-700">数量须为正整数，单价须大于 0。</p>}
    </details>}
    {approvalMsg && <div role="status" className="mt-3 rounded-md bg-emerald-100 p-3 text-xs text-emerald-800">{approvalMsg}
      {poId && onOpenPO && <Button size="sm" variant="ghost" onClick={() => onOpenPO(poId)}>查看采购单追溯 →</Button>}</div>}
    {approvalErr && <div role="alert" className="mt-3 rounded-md bg-rose-100 p-3 text-xs text-rose-800">审批失败：{approvalErr}</div>}
  </div>;
}

export function AIPanel({ title, result, loading, error, onDraftExecuted, procurementMeta, canApprove }: AIPanelProps) {

  return (
    <Card className="border-indigo-200/80 bg-gradient-to-b from-indigo-50/40 to-white">
      <CardHeader className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sparkles className="h-4 w-4 text-indigo-600" />
          <span className="text-sm font-semibold text-slate-900">{title}</span>
          {result && (
            <>
              <Badge tone="amber">演示数据</Badge>
            </>
          )}
        </div>
        {result && (
          <div className="flex items-center gap-2 text-xs text-slate-500">
            <span title="AI 场景与实现标识">{result.agent_id}</span>
            <span>模型：{result.model_used}</span>
            <span>·</span>
            <span>数据截至：{result.data_as_of}</span>
            <span>·</span>
            <span>Trace：{result.trace_id}</span>
          </div>
        )}
      </CardHeader>

      <CardContent className="space-y-4">
        {loading && (
          <div className="rounded-lg border border-indigo-100 bg-white p-4 text-sm text-indigo-700">
            正在核对业务数据、整理采购建议，请稍候…
          </div>
        )}

        {error && (
          <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <div>{error}</div>
          </div>
        )}

        {!loading && !error && !result && (
          <div className="text-sm text-slate-500">
            点击上方按钮开始分析，结果会列出建议、数据依据和需要人工确认的事项。
          </div>
        )}

        {result && (
          <>
            {/* Summary */}
            <div
              className={`rounded-lg border p-4 text-sm leading-relaxed whitespace-pre-line ${
                result.success
                  ? "border-slate-200 bg-white text-slate-800"
                  : "border-rose-200 bg-rose-50 text-rose-800"
              }`}
            >
              {result.evidence.some(e => e.source_type === 'rag_document') ? <AIMarkdownReport content={result.summary} /> : result.summary}
            </div>

            {/* HITL Draft Approval Box */}
            {result.draft_ref && <PurchaseDraftApproval key={`${result.draft_ref.draft_id}:${result.trace_id}`}
              draft={result.draft_ref} procurementMeta={procurementMeta} canApprove={canApprove} onExecuted={onDraftExecuted} />}

            {/* Findings */}
            {result.findings.length > 0 && (
              <div>
                <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
                  关键发现 ({result.findings.length})
                </div>
                <div className="grid gap-2 md:grid-cols-2">
                  {result.findings.map((f, idx) => (
                    <div key={idx} className="rounded-lg border border-slate-200 bg-white p-3">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-slate-900">{f.title}</span>
                        <Badge tone={f.severity === "high" ? "rose" : f.severity === "medium" ? "amber" : "sky"}>
                          {{ high: "高风险", medium: "需关注", low: "低风险", info: "提示" }[f.severity]}
                        </Badge>
                      </div>
                      <p className="mt-1 text-xs text-slate-600">{f.detail}</p>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Recommendations */}
            {result.recommendations.length > 0 && (
              <div>
                <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
                  可执行建议（只出草稿，不自动写库）
                </div>
                <div className="space-y-2">
                  {result.recommendations.map((rec, idx) => (
                    <div key={idx} className="flex items-start justify-between gap-3 rounded-lg border border-slate-200 bg-white p-3 text-xs">
                      <div>
                        <div className="font-semibold text-slate-900">{rec.action}</div>
                        <div className="mt-0.5 text-slate-600">{rec.rationale}</div>
                      </div>
                      <div className="flex shrink-0 items-center gap-1.5">
                        <Badge tone={rec.priority === "P0" ? "rose" : "indigo"}>{rec.priority}</Badge>
                        {rec.requires_approval && <Badge tone="amber">需人工审批</Badge>}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Evidence Table */}
            {result.evidence.length > 0 && (
              <div>
                <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
                  可追溯数据证据 ({result.evidence.length})
                </div>
                <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
                  <table className="w-full text-left text-xs">
                    <thead className="bg-slate-50 text-slate-500">
                      <tr>
                        <th className="px-3 py-2">来源</th>
                        <th className="px-3 py-2">指标 / 段落</th>
                        <th className="px-3 py-2">计算值</th>
                        <th className="px-3 py-2">口径与备注</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {result.evidence.map((ev, idx) => (
                        <tr key={idx}>
                          <td className="px-3 py-2 font-mono text-[11px] text-slate-500">
                            {ev.source_type}:{ev.source_id}
                          </td>
                          <td className="px-3 py-2 font-medium text-slate-800">{ev.metric}</td>
                          <td className={ev.source_type === "rag_document" ? "max-w-[min(52rem,60vw)] whitespace-pre-wrap break-words px-3 py-2" : "px-3 py-2 font-semibold text-indigo-700"}>
                            {String(ev.value)} {ev.currency || ev.unit || ""}
                          </td>
                          <td className="px-3 py-2 text-slate-600">{ev.calculation_note || ev.time_range || "-"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {/* LangGraph Execution Trace */}
            {result.graph_trace.length > 0 && (
              <div>
                <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">
                  <GitBranch className="h-3.5 w-3.5" />
                  分析过程 <span className="font-normal normal-case text-slate-400">LangGraph / Agent 执行轨迹</span>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {result.graph_trace.map((step, idx) => (
                    <div
                      key={idx}
                      className="flex items-center gap-1.5 rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs"
                    >
                      <span className="font-mono font-semibold text-indigo-700">{step.node}</span>
                      <span className="text-slate-500">→ {step.summary}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Limitations */}
            {result.limitations.length > 0 && (
              <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50/70 p-3 text-xs text-amber-900">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                <div>
                  <span className="font-semibold">口径边界与限制（置信度 {Math.round(result.confidence * 100)}%）：</span>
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
