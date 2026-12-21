import { ChevronDown } from "lucide-react";
import type { AIScenarioResponse, GraphStepTrace } from "@/lib/api";

const labels: Record<string, string> = {
  decision_review: "业务判断", case_analysis: "题设分析", scope_guidance: "权限核对",
  decompose: "拆分任务", replan: "调整计划", condition: "核对条件", task_status: "任务状态",
  plan: "选择工具", conversation: "对话", recall: "聊天记忆", classify_intent: "确定查询范围", demo_intent: "业务识别",
  synthesize: "整理结果", authorize_view: "核对权限", nl2sql: "生成查询", validate_sql: "校验查询",
  query: "执行查询", sql_followup: "沿用统计条件", run_hybrid_rag: "检索手册", resolve_sku: "关联商品",
  synthesize_answer: "生成答复", joint_facts: "核对数据", verify_evidence: "核查依据",
  render_joint: "合并依据", catalog_match: "匹配商品", run_erp_tools: "读取业务数据",
  "tool:session.audit": "上一轮记录", "tool:system.todos": "本人待办",
};

const taskState = {
  pending: "待核对", answered: "已完成", partial: "部分完成", clarify: "需补充",
  refused: "未执行", skipped: "已跳过", blocked: "待确认",
};

function verdict(value: boolean | null) {
  return value === null ? "待确认" : value ? "成立" : "不成立";
}

export function TaskPlan({ result }: { result: AIScenarioResponse }) {
  const tasks = result.copilot_plan;
  if (!tasks?.length) return null;
  return <section aria-label="任务计划" className="cp-plan">
    <header><strong>任务计划</strong>
      <span>完成 {tasks.filter(t => t.status === "answered").length} / {tasks.length}</span>
      {result.graph_trace.some(s => s.node === "replan") && <span>已调整计划</span>}
    </header>
    <ol>{tasks.map(t => <li key={t.id} data-state={t.status}>
      <b>{t.id}</b>
      <div>{t.title}
        {!!t.after.length && <small>依赖第 {t.after.join("、")} 项</small>}
        {t.note && <p>{t.note}</p>}
        {t.condition && <section className="cp-condition" aria-label="条件核对">
          <strong>{t.condition.subject}</strong>
          <p>{t.condition.expression}</p>
          {t.condition.checks.map((check, index) =>
            <div key={index} data-match={String(check.matched)}>
              <span>{check.metric} {check.operator} {check.threshold} {check.unit}</span>
              <span>{check.actual == null ? "缺少数据" : `实际 ${check.actual} ${check.unit}`}</span>
              <b>{verdict(check.matched)}</b>
            </div>)}
          <footer>组合判断　{verdict(t.condition.matched)}</footer>
        </section>}
      </div>
      <span>{taskState[t.status]}</span>
    </li>)}</ol>
  </section>;
}

function duration(ms: number) {
  return ms < 1000 ? ms + " 毫秒" : (ms / 1000).toFixed(2) + " 秒";
}

const callStates: Record<string, string> = {
  account_overdue: "模型服务账户受限，请联系管理员检查百炼费用状态",
  ok: "调用成功", timeout: "调用超时", connection: "连接失败", "429": "服务限流",
  "5xx": "服务端错误", empty: "返回内容为空", refused: "模型拒答",
  invalid_response: "响应异常", invalid_tool: "工具调用未通过校验", failed: "调用失败",
};

function stepSummary(step: GraphStepTrace, audit: AIScenarioResponse["model_audit"]) {
  if (step.node === "demo_intent" && step.summary === "unknown") {
    return "未确定业务类型，继续核对原问题";
  }
  // Old traces grouped transport and validation errors. Only report what the audit proves.
  if (step.node === "plan" && step.summary === "模型不可用或返回无效，按本地规则核对") {
    const selection = audit?.steps?.find(s => s.stage === "理解问题与选择工具");
    if (selection?.state === "ok" || (!selection && audit?.calls === 1 && audit.failures === 0)) {
      return "模型调用成功，未采用返回的工具选择，改用本地规则核对。";
    }
    if (selection && callStates[selection.state]) return callStates[selection.state] + "，改用本地规则核对。";
    return "未取得可用的工具选择，已按本地规则核对。";
  }
  return step.summary;
}

export function ExecutionDetails({ result }: { result: AIScenarioResponse }) {
  const audit = result.model_audit;
  if (!audit && !result.graph_trace?.length) return null;
  const sources = [...new Set(result.evidence.map(e => e.source_id))];
  const name = audit?.channel === "mock" ? "模拟调用" : "模型调用";
  const mode = !audit ? "历史记录" : !audit.calls ? "本地处理" : name + " " + audit.calls + " 次";
  return <details className="cp-execution" onToggle={e => {
    if (e.currentTarget.open) e.currentTarget.scrollIntoView({ block: "nearest" });
  }}>
    <summary>
      <ChevronDown size={14} />执行过程
      <span>{mode}</span>
      {audit && audit.calls > audit.failures && audit.adopted === false && <span>未采用模型输出</span>}
      {audit?.elapsed_ms != null && <span>{duration(audit.elapsed_ms)}</span>}
      {!!audit?.failures && <em>{audit.failures} 次失败</em>}
    </summary>
    <div className="cp-execution-body">
      {!!result.copilot_highlights?.length && <div className="cp-highlights">
        <strong>本轮选取的依据</strong>
        {result.copilot_highlights.map((line, i) => <p key={i}>{line.replace(/^- /, "")}</p>)}
      </div>}
      <ol>{result.graph_trace.map((s, i) => <li key={i}>
        <b>{labels[s.node] ?? (s.node.startsWith("tool:") ? "只读查询" : s.node)}</b>
        {s.status === "fallback" && s.node !== "plan" && s.node !== "demo_intent" && <em>已调整 </em>}
        {stepSummary(s, audit)}
        {s.node.startsWith("tool:") && !s.summary.includes(s.node.slice(5)) && <code>{s.node.slice(5)}</code>}
      </li>)}</ol>
      {!!sources.length && <p>数据来源　{sources.join("、")}</p>}
      {audit?.steps?.map(s => <div key={s.step} className="cp-model-step">
        <b>{s.step} · {s.stage}</b><span>{s.model}</span>
        <span>{duration(s.ms)}</span>
        {s.input_tokens != null && s.output_tokens != null &&
          <span>输入 {s.input_tokens} / 输出 {s.output_tokens} tokens</span>}
        {s.state !== "ok" ? <em>{callStates[s.state] ?? "调用未成功"}</em>
          : s.validation && s.validation.code !== "ok" ? <em>已返回，校验未通过。{s.validation.message}</em>
          : <span>{s.validation?.message ?? "调用成功"}</span>}
      </div>)}
      {!!audit?.calls && !audit.steps?.length && <p>历史模型记录　{result.model_used}</p>}
      {audit?.state === "budget" && <p>已达到模型调用上限</p>}
      {result.trace_id && <p>执行编号　{result.trace_id}</p>}
    </div>
  </details>;
}
