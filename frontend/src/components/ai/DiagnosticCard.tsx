import { useEffect, useId, useRef, useState } from "react";
import { ArrowUpRight, ChevronDown, FileSearch, RefreshCw, ShieldCheck } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import {
  fetchCopilotEffectReviews, safeText, submitCopilotFeedback, verifyCopilotHandoff,
  type AIScenarioResponse, type CopilotEffectReviewItem, type CopilotEffectReviewResponse,
  type CopilotFeedbackResponse, type DiagnosticView, type FeedbackIssueStage, type HandoffVerifyResponse,
} from "@/lib/api";
import { AIMarkdownReport } from "./AIMarkdownReport";
import { AIPanel, CopySummaryButton } from "./AIPanel";
import type { AnswerProps } from "./CopilotDrawer";
import { QueryActions } from "./CopilotEvidence";
import "./diagnostic-card.css";

const priorityTone = { P0: "rose", P1: "amber", info: "indigo" } as const;
const severityTone = { high: "rose", medium: "amber", low: "slate", info: "indigo" } as const;
const specialistNames: Record<string, string> = { sales: "销售", logistics: "物流", returns: "售后" };

function Verdict({ view, result }: { view: DiagnosticView; result: AIScenarioResponse }) {
  const { subject, verdict, specialists_triggered } = view;
  const report = <AIMarkdownReport content={result.summary.trimStart().replace(/^(?:【演示数据】\s*)+/, "")} />;
  return <section className="dc-section" aria-label="结论与风险">
    <div className="dc-verdict" data-priority={verdict.priority}>
      <div className="dc-row">
        <Badge tone={priorityTone[verdict.priority]}>{verdict.priority === "info" ? "提示" : verdict.priority}</Badge>
        <h4>{verdict.headline}</h4>
      </div>
      <p>{subject.sku_code} · {subject.store_id}{subject.warehouse_id && ` · ${subject.warehouse_id}`} · 近 {subject.days} 天 · 截至 {subject.data_as_of}</p>
    </div>
    {result.findings.map((finding, index) => <div className="dc-row" key={index}>
      <Badge tone={severityTone[finding.severity]}>{finding.title}</Badge>
      <p className="dc-detail">{finding.detail} {finding.evidence_ids?.map(id => `[${id}]`).join(" ")}</p>
    </div>)}
    {!!specialists_triggered.length && <details className="dc-fold">
      <summary>专员联动
        {specialists_triggered.map(agent =>
          <Badge key={agent.agent_id} tone={agent.status === "ok" ? "emerald" : "slate"}>
            {agent.agent_id} {specialistNames[agent.domain] ?? agent.domain} · {agent.status === "ok" ? "已核查" : "已跳过"}
          </Badge>)}
        <ChevronDown size={14} />
      </summary>
      {specialists_triggered.map(agent => <p key={agent.agent_id}>{agent.agent_id} · {agent.summary}</p>)}
    </details>}
    {view.what_if
      ? <details className="dc-fold"><summary>查看试算原文<ChevronDown size={14} /></summary>{report}</details>
      : report}
    {!!result.missing_items?.length && <p className="dc-warning">尚未核实　{result.missing_items.join("、")}</p>}
  </section>;
}

function Evidence({ result }: { result: AIScenarioResponse }) {
  return <details className="dc-section dc-fold">
    <summary>可核验依据 <Badge tone="indigo">{result.evidence.length} 条</Badge>
      {!!result.limitations.length && <span className="dc-meta">业务边界 {result.limitations.length} 条</span>}
      <ChevronDown size={16} />
    </summary>
    {!result.evidence.length && <p className="dc-meta">本轮暂无可核验的指标。</p>}
    <ol className="dc-evidence">
      {result.evidence.map((item, index) => {
        const id = item.evidence_id || `E${index + 1}`;
        const unit = item.unit === "金额" ? "" : item.unit;
        return <li key={id}>
          <b>[{id}]</b>
          <div>
            <div className="dc-row"><strong>{item.metric}</strong>
              <strong>{safeText(item.value)} {unit} {item.currency || (item.unit === "金额" && "币种待核")}</strong>
            </div>
            <p className="dc-meta">{item.scope || "范围待核"} · 业务日 {item.as_of || "待核"} · {item.time_range || "周期待核"}</p>
            <p>{item.calculation_note || "暂无计算说明"}</p>
          </div>
        </li>;
      })}
    </ol>
    {!!result.limitations.length && <div className="dc-warning">
      <strong>业务边界</strong>
      {result.limitations.map((note, i) => <p key={i}>{note}</p>)}
    </div>}
  </details>;
}

function AssumptionEditor({ onAsk }: { onAsk: (question: string) => void }) {
  const [input, setInput] = useState("");
  const field = useId();
  const val = Number(input);
  const valid = /^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$/.test(input.trim()) && val >= -85 && val <= 200;
  const invalid = !!input && !valid;
  return <div className="dc-editor">
    <div className="dc-row" role="group" aria-label="快捷试算">
      <Button size="sm" variant="outline" onClick={() => onAsk("如果预算增加 20% 呢？")}>预算 +20%</Button>
      <Button size="sm" variant="outline" onClick={() => onAsk("对比日销涨 10% 和 25%")}>日销 +10% / +25%</Button>
      <Button size="sm" variant="outline" onClick={() => onAsk("把日销假设改成降 15%")}>日销 -15%</Button>
    </div>
    <form className="dc-row" onSubmit={event => {
      event.preventDefault();
      if (valid) onAsk(`把日销假设改成${val >= 0 ? "涨" : "降"} ${Math.abs(val)}%`);
    }}>
      <label htmlFor={field}>日销变动（%）</label>
      <input id={field} type="text" inputMode="decimal" placeholder="如 -12.5" value={input}
        aria-invalid={invalid} aria-describedby={field + "-range"} onChange={event => setInput(event.target.value)} />
      <Button size="sm" type="submit" disabled={!valid}>按假设重算</Button>
      <span id={field + "-range"} className={invalid ? "dc-error" : "dc-meta"}>请输入 -85 至 +200 的整数或小数</span>
    </form>
  </div>;
}

function Assumptions({ view, latest, onAsk }: Pick<AnswerProps, "latest" | "onAsk"> & { view: DiagnosticView }) {
  const trial = view.what_if;
  return <section className="dc-section">
    <h4>情景假设与试算</h4>
    {trial ? <>
      <div className="dc-row">
        <strong>{trial.warehouse}</strong>
        <span>可用 {trial.available} 件</span>
        <span>基准日销 {trial.base_daily} 件/天</span>
        {trial.budget_change_pct != null && <Badge tone="indigo">
          预算假设 {trial.budget_change_pct > 0 && "+"}{trial.budget_change_pct}%
        </Badge>}
      </div>
      <div className="dc-scroll" tabIndex={0} role="region" aria-label="日销与库存覆盖试算">
        <table>
          <thead><tr>{["日销假设", "日销（件）", "覆盖（天）", "较基准（天）", "依据编号"].map(text =>
            <th key={text} scope="col">{text}</th>)}</tr></thead>
          <tbody>{trial.rows.map(row => <tr key={row.evidence_id}>
            <th scope="row">{row.label}</th>
            <td>{row.daily.toFixed(2)}</td><td><strong>{row.cover_days.toFixed(2)}</strong></td>
            <td>{row.delta_days > 0 && "+"}{row.delta_days.toFixed(2)}</td>
            <td>[{row.evidence_id}]</td>
          </tr>)}</tbody>
        </table>
      </div>
      <p className="dc-meta">{trial.note}</p>
    </> : <p className="dc-meta">{view.kind === "what_if" ? "依据不足，本轮未生成覆盖天数试算。" :
      "可按假设重算库存覆盖天数。预算变化不代表日销同比例变化。"}</p>}
    {latest && onAsk && <AssumptionEditor onAsk={onAsk} />}
  </section>;
}

// Each disclosure owns its request. Never leave a previous verification actionable during a retry.
function useRead<T>() {
  const request = useRef<AbortController | null>(null);
  const [data, setData] = useState<T>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => () => request.current?.abort(), []);

  async function load(read: (signal: AbortSignal) => Promise<T>) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setData(undefined);
    setError("");
    setBusy(true);
    try {
      const value = await read(controller.signal);
      if (!controller.signal.aborted) setData(value);
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "请求未完成，请重试。");
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return { data, error, busy, load };
}

function Comparison({ check }: { check: HandoffVerifyResponse }) {
  const incomplete = !check.expected_plan_hash || !check.live_plan_hash || check.expected_qty == null;
  const review = check.changed || check.blocks.length > 0 || check.requires_reconfirm || incomplete;
  const amount = check.estimated_amount != null && check.currency
    ? `${check.estimated_amount.toFixed(2)} ${check.currency}` : "金额待核";
  const original = check.expected_qty == null ? "待核" : `${check.expected_qty} 件`;
  const quantity = `原建议 ${original} → 最新 ${check.live_qty} 件`;
  const quantityNote = check.diff_notes.find(note => note.startsWith(quantity));
  const blocks = check.blocks.map(block => `阻塞项 · ${block}`);
  const notes = check.diff_notes.filter(note => note !== quantityNote && !blocks.includes(note));
  return <div role="status" className="dc-comparison" data-state={check.blocks.length ? "blocked" : review ? "review" : "same"}>
    {review ? <>
      <strong>{check.blocks.length ? "存在阻塞项" : check.changed ? "方案已变化" : "方案需复核"}，请在采购页面重新确认。</strong>
      <p>{quantityNote ?? quantity} · {amount}</p>
      {incomplete && <p>缺少可比的方案指纹或原建议量，无法确认方案一致。</p>}
      {notes.map((note, i) => <p key={i}>{note}</p>)}
      {blocks.map((block, i) => <p key={i}><strong>{block}</strong></p>)}
    </> : <strong>方案未变化（{check.live_qty} 件 · {amount}），可前往采购工作台确认拟单。</strong>}
    <p>销量窗口 {check.sales_window_days} 天 · 目标覆盖 {check.target_cover_days} 天 · 头程 {check.transit_days} 天
      {check.data_as_of && ` · 截至 ${check.data_as_of}`}</p>
  </div>;
}

function RestockCheck({ handoff }: { handoff: NonNullable<DiagnosticView["handoff"]> }) {
  const { go } = useWorkspace();
  const { data, error, busy, load } = useRead<HandoffVerifyResponse>();
  const { sku_code, store_id, warehouse_id, sales_window_days, target_cover_days } = handoff;
  function verify() {
    void load(async signal => {
      const check = await verifyCopilotHandoff({
        sku_code, store_id, warehouse_id, sales_window_days, target_cover_days,
        expected_plan_hash: handoff.plan_hash, expected_qty: handoff.recommended_qty,
      }, signal);
      if (check.read_only !== true || check.sku_code !== sku_code || check.store_id !== store_id ||
          check.warehouse_id !== warehouse_id || check.sales_window_days !== sales_window_days ||
          check.target_cover_days !== target_cover_days || check.expected_plan_hash !== handoff.plan_hash ||
          check.expected_qty !== handoff.recommended_qty || !Number.isFinite(check.live_qty) ||
          typeof check.changed !== "boolean" || !Array.isArray(check.blocks) || !Array.isArray(check.diff_notes)) {
        throw new Error("核对结果不完整或与本轮方案不匹配，请重新查询。");
      }
      return check;
    });
  }
  return <div className="dc-restock">
    <div className="dc-row">
      <Button size="sm" variant={data ? "outline" : "primary"} onClick={verify} disabled={busy}>
        <ShieldCheck size={15} />{busy ? "正在核对最新方案…" : data ? "重新核对" : "核对最新方案并去采购复核"}
      </Button>
      {handoff.recommended_qty != null && <span>原建议 {handoff.recommended_qty} 件</span>}
    </div>
    {error && <p role="alert" className="dc-error">核对失败　{error}</p>}
    {data && <>
      <Comparison check={data} />
      <Button size="sm" onClick={() => go("procurement", "restock", handoff.sku_code, { store_id: handoff.store_id })}>
        前往采购工作台复核<ArrowUpRight size={15} />
      </Button>
    </>}
  </div>;
}

const reviewStatus = {
  comparable: "可对比", observing: "观察中", pending_receipt: "待收货", insufficient_data: "数据不足",
};
const metricNames: Record<string, string> = {
  date_range: "统计周期", days_with_data: "有数据天数", spend: "花费", attributed_sales: "归因销售额",
  avg_daily_spend: "日均花费", clicks: "点击量", orders: "订单数", acos_pct: "ACOS", roas: "ROAS",
  po_no: "采购单号", po_status: "订单状态", ordered_qty: "订购件数", received_qty: "收货件数",
  passed_qty: "合格件数", current_available: "当前可用件数",
};

function ReviewItem({ item }: { item: CopilotEffectReviewItem }) {
  const { before_metrics: before, after_metrics: after } = item;
  const keys = [...new Set([...Object.keys(before), ...Object.keys(after)])];
  function show(key: string, value: unknown) {
    if (value == null) return "—";
    if (key === "acos_pct") return safeText(value) + "%";
    if (["spend", "attributed_sales", "avg_daily_spend"].includes(key)) {
      return safeText(value) + " " + (item.currency || "币种待核");
    }
    return safeText(value);
  }
  return <article className="dc-review">
    <div className="dc-row">
      <Badge tone="indigo">{item.domain === "ads" ? "广告" : "采购"}</Badge>
      <strong>{item.title}</strong>
      <Badge tone={item.status === "comparable" ? "emerald" : "amber"}>{reviewStatus[item.status]}</Badge>
    </div>
    <p className="dc-meta">{item.effective_date} 生效 · 审批人 {item.approved_by || "待核"}
      {item.executed_ref_id && ` · 执行单号 ${item.executed_ref_id}`}{item.warehouse_id && ` · ${item.warehouse_id}`}</p>
    <p>{item.change_summary}</p>
    <p>{item.observation_note}</p>
    {item.delta_notes.map((note, i) => <p key={i}>{note}</p>)}
    {!!keys.length && <details className="dc-fold">
      <summary>生效前后指标<ChevronDown size={14} /></summary>
      <table>
        <thead><tr><th scope="col">指标</th><th scope="col">生效前</th><th scope="col">生效后</th></tr></thead>
        <tbody>{keys.map(key => <tr key={key}>
          <th scope="row">{metricNames[key] ?? key}</th>
          <td>{show(key, before[key])}</td><td>{show(key, after[key])}</td>
        </tr>)}</tbody>
      </table>
      <p className="dc-meta">“—” 表示缺少该项数据。</p>
    </details>}
    {!!item.confounders.length && <p className="dc-warning"><strong>干扰因素　</strong>{item.confounders.join(" ")}</p>}
  </article>;
}

function EffectReviews({ subject }: { subject: DiagnosticView["subject"] }) {
  const { data, error, busy, load } = useRead<CopilotEffectReviewResponse>();
  function refresh() {
    void load(async signal => {
      const response = await fetchCopilotEffectReviews({
        sku_code: subject.sku_code, store_id: subject.store_id, limit: 8,
      }, signal);
      if (!Array.isArray(response.items) || !response.counts || !Array.isArray(response.caveats)) {
        throw new Error("复盘数据不完整，请刷新后重试。");
      }
      return response;
    });
  }
  return <details className="dc-fold dc-reviews" onToggle={event => {
    if (event.currentTarget.open && !data && !error && !busy) refresh();
  }}>
    <summary>查看执行后效果复盘{data && <Badge tone="indigo">{data.counts.total} 条</Badge>}<ChevronDown size={16} /></summary>
    <div className="dc-row">
      <Button size="sm" variant="outline" onClick={refresh} disabled={busy}>
        <RefreshCw size={14} className={busy ? "animate-spin" : ""} />刷新复盘
      </Button>
      {busy && <span role="status">正在读取审批执行记录…</span>}
      {data && <span className="dc-meta">截至 {data.as_of} · 采购 {data.counts.procurement} 条 · 广告 {data.counts.ads} 条</span>}
    </div>
    {error && <p className="dc-error" role="alert">复盘读取失败　{error}</p>}
    {data && <>
      {data.caveats.map((note, i) => <p key={i} className="dc-meta">{note}</p>)}
      {!data.items.length && <p>当前权限下，该店铺与 SKU 暂无已审批生效的采购或广告记录。</p>}
      {data.items.map(item => <ReviewItem key={item.draft_id} item={item} />)}
    </>}
  </details>;
}

function ReviewActions({ view, records }: { view: DiagnosticView; records: AIScenarioResponse["record_list"] }) {
  const { user, go } = useWorkspace();
  const { handoff } = view;
  const canVerify = handoff?.can_verify_restock && user?.allowed_modules.includes("procurement");
  return <section className="dc-section">
    <h4>人工复核与效果复盘</h4>
    <p className="dc-meta">本对话不直接创建草稿或下单，也不调整预算。请在业务工作台确认并审批。</p>
    {handoff && canVerify && <RestockCheck handoff={handoff} />}
    {!!records?.items.length && <div className="dc-row" role="group" aria-label={records.heading}>
      {records.items.map((row, index) => {
        const allowed = user?.allowed_modules.includes(row.module);
        // The generic procurement link must not bypass comparison of the referenced plan.
        const restock = row.module === "procurement" && row.tab === "restock";
        if (restock && canVerify) return null;
        const blocked = !allowed ? "无页面权限" : restock ? "暂无可核对方案" : null;
        const { store_id, warehouse_code, currency } = row;
        return <Button key={index} size="sm" variant="outline" title={blocked || row.detail} disabled={!!blocked}
          onClick={() => go(row.module, row.tab, row.ref_id, { store_id, warehouse_code, currency })}>
          {row.title}{blocked ? " · " + blocked : <ArrowUpRight size={14} />}
        </Button>;
      })}
    </div>}
    {records?.notes.map((note, index) => <p key={index} className="dc-meta">{note}</p>)}
    <EffectReviews subject={view.subject} />
  </section>;
}

const feedbackStages: [FeedbackIssueStage, string][] = [
  ["understanding", "意图理解"], ["retrieval", "数据取数"], ["metric", "指标口径"], ["explanation", "结论解释"],
];

function FeedbackForm({ view, result }: { view: DiagnosticView; result: AIScenarioResponse }) {
  const panel = useId();
  const [open, setOpen] = useState(false);
  const [stage, setStage] = useState<FeedbackIssueStage>();
  const [comment, setComment] = useState("");
  const { data, busy, error, load } = useRead<CopilotFeedbackResponse>();

  if (data) return <span className="dc-feedback-success" role="status">
    已提交脱敏线索（待人工复核，不直接改动模型或数据）
  </span>;
  return <>
    <button type="button" aria-expanded={open} aria-controls={panel} onClick={() => setOpen(!open)}>
      纠错反馈<ChevronDown size={14} />
    </button>
    {open && <form id={panel} className="dc-feedback dc-row" onSubmit={event => {
      event.preventDefault();
      if (!stage || busy) return;
      void load(async signal => {
        const response = await submitCopilotFeedback({
          question: Array.from([view.subject.sku_code, view.verdict.headline].join(" ")).slice(0, 500).join(""),
          issue_stage: stage, trace_id: result.trace_id, predicted_route: result.route, comment: comment.trim(),
        }, signal);
        if (!response.feedback?.feedback_id || response.feedback.status !== "pending_review") {
          throw new Error("未收到待复核回执");
        }
        return response;
      });
    }}>
      <fieldset className="dc-row" disabled={busy}>
        <legend>哪个环节有误？</legend>
        {feedbackStages.map(([value, label]) => <label key={value}>
          <input type="radio" name={panel} value={value} required checked={stage === value}
            onChange={() => setStage(value)} />{label}
        </label>)}
      </fieldset>
      <input type="text" aria-label="纠错说明（选填）" placeholder="选填说明，请勿填写敏感信息"
        value={comment} maxLength={400} disabled={busy} onChange={event => setComment(event.target.value)} />
      <button type="submit" disabled={!stage || busy}>{busy ? "正在提交…" : "提交脱敏线索"}</button>
      {error && <p className="dc-error" role="alert">提交未确认，请检查网络和登录状态后重试。</p>}
    </form>}
  </>;
}

export function DiagnosticCard({ result, latest, onAsk, edit, requery }: AnswerProps) {
  const [expanded, setExpanded] = useState(false);
  const panel = useId();
  const view = result.diagnostic_view;
  if (!view) return null;
  return <>
    <div className="cp-bubble dc-card">
      <Verdict view={view} result={result} />
      <Evidence result={result} />
      <Assumptions view={view} latest={latest} onAsk={onAsk} />
      <ReviewActions view={view} records={result.record_list} />
    </div>
    <div className="cp-tools">
      <button type="button" aria-expanded={expanded} aria-controls={panel} onClick={() => setExpanded(!expanded)}>
        <FileSearch size={15} />{expanded ? "收起分析" : "分析与依据"}
        {!!result.evidence.length && <span>{result.evidence.length}</span>}<ChevronDown size={14} />
      </button>
      <CopySummaryButton text={result.summary} />
      <QueryActions edit={edit} requery={result.answer_status === "denied" ? undefined : requery} />
      {result.requires_approval && <Badge tone="amber">建议需人工复核</Badge>}
      <FeedbackForm key={result.trace_id} view={view} result={result} />
    </div>
    {expanded && <div className="copilot-panel" id={panel}>
      <AIPanel title="本轮分析与依据" result={result} showReport={false} canApprove={false} />
    </div>}
  </>;
}
