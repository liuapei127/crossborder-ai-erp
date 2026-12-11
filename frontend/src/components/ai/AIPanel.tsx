import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  GitBranch,
  ShieldAlert,
  Sparkles,
  XCircle,
} from "lucide-react";
import { approveDraft, type AIScenarioResponse } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";

interface AIPanelProps {
  title: string;
  result: AIScenarioResponse | null;
  loading?: boolean;
  error?: string | null;
  onDraftExecuted?: () => void;
}

export function AIPanel({ title, result, loading, error, onDraftExecuted }: AIPanelProps) {
  const [approving, setApproving] = useState(false);
  const [approvalMsg, setApprovalMsg] = useState<string | null>(null);
  const [approvalErr, setApprovalErr] = useState<string | null>(null);

  async function handleDraftDecision(approved: boolean) {
    if (!result?.draft_ref) return;
    setApproving(true);
    setApprovalMsg(null);
    setApprovalErr(null);
    try {
      const res = await approveDraft(result.draft_ref.draft_id, approved, approved ? "前端审批通过" : "前端人工驳回");
      setApprovalMsg(res.message);
      onDraftExecuted?.();
    } catch (e) {
      setApprovalErr(e instanceof Error ? e.message : String(e));
    } finally {
      setApproving(false);
    }
  }

  return (
    <Card className="border-indigo-200/80 bg-gradient-to-b from-indigo-50/40 to-white">
      <CardHeader className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sparkles className="h-4 w-4 text-indigo-600" />
          <span className="text-sm font-semibold text-slate-900">{title}</span>
          {result && (
            <>
              <Badge tone="indigo">{result.agent_id}</Badge>
              <Badge tone="amber">演示数据</Badge>
            </>
          )}
        </div>
        {result && (
          <div className="flex items-center gap-2 text-xs text-slate-500">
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
            正在执行 LangGraph 编排与白名单工具取证，请稍候...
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
            点击上方 AI 场景按钮触发分析。所有结果均强制返回数据证据、置信度、LangGraph 执行轨迹与限制说明。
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
              {result.summary}
            </div>

            {/* HITL Draft Approval Box */}
            {result.draft_ref && (
              <div className="rounded-lg border-2 border-indigo-300 bg-indigo-50/70 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <Badge tone="indigo">LangGraph HITL 已挂起</Badge>
                      <span className="text-sm font-semibold text-slate-900">{result.draft_ref.title}</span>
                    </div>
                    <div className="mt-1 text-xs text-slate-600">
                      草稿 ID：{result.draft_ref.draft_id} · Thread：{result.draft_ref.graph_thread_id} · 幂等键：
                      {result.draft_ref.request_key}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={approving || Boolean(approvalMsg)}
                      onClick={() => handleDraftDecision(true)}
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      人工批准并创建正式 PO
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={approving || Boolean(approvalMsg)}
                      onClick={() => handleDraftDecision(false)}
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      驳回
                    </Button>
                  </div>
                </div>
                {approvalMsg && (
                  <div className="mt-3 rounded-md bg-emerald-100 px-3 py-2 text-xs font-medium text-emerald-800">
                    {approvalMsg}
                  </div>
                )}
                {approvalErr && (
                  <div className="mt-3 rounded-md bg-rose-100 px-3 py-2 text-xs font-medium text-rose-800">
                    审批失败：{approvalErr}
                  </div>
                )}
              </div>
            )}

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
                          {f.severity}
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
                          <td className="px-3 py-2 font-semibold text-indigo-700">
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
                  LangGraph / Agent 节点执行轨迹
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
