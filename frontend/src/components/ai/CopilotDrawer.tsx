import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  ArrowDown, ArrowLeft, ArrowUpRight, BookOpen, ChevronDown, ChevronsUpDown, FileSearch, History,
  LoaderCircle, MessageSquarePlus, PackageSearch, RefreshCw, RotateCcw, Send, Sparkles, TrendingDown,
} from "lucide-react";
import { apiFetch, streamAnswer, type AgentProgress, type AIScenarioResponse, type UserProfile } from "@/lib/api";
import { StreamPreview } from "./AgentStream";
import { Badge, Button } from "@/components/ui/primitives";
import { AgentDialog } from "./AgentDialog";
import { AIMarkdownReport } from "./AIMarkdownReport";
import { JointReply, jointView, QueryActions } from "./CopilotEvidence";
import { AIPanel, CopySummaryButton } from "./AIPanel";
import { SqlResult } from "./SqlQuery";
import { CopilotRecords } from "./CopilotRecords";
import { DiagnosticCard } from "./DiagnosticCard";
import { WorkspaceContext, type Navigate } from "@/components/ui/WorkspaceContext";
import { ExecutionDetails, TaskPlan } from "./ExecutionDetails";
import "./copilot.css";

const modeTitles = {
  direct: "确定性查询", query: "复杂查询", decision: "业务诊断与决策", knowledge: "业务知识与咨询",
} as const;

type Starter = { icon: typeof BookOpen; question: string; mode?: keyof typeof modeTitles };

function starterQuestions(profile: UserProfile | null): Starter[] {
  const modules = profile?.allowed_modules ?? [];
  const stores = profile?.allowed_store_ids ?? [];
  const warehouses = profile?.allowed_warehouse_ids ?? [];
  const canSee = (store: string) => stores.includes("*") || stores.includes(store);
  const exampleSku = canSee("store-amz-us") ? "SKU-A100" : canSee("store-amz-uk") ? "SKU-A400" : "";
  const questions: { icon: typeof BookOpen; question: string }[] = [];
  const inventory = modules.includes("inventory") && warehouses.length > 0;
  if (profile?.demo && profile.role === "admin" && inventory && canSee("store-amz-us")
      && profile.can_view_money && profile.can_view_cost
      && modules.includes("sales") && modules.includes("ads") && modules.includes("finance")) {
    return [
      { mode: "direct", icon: PackageSearch, question: "SKU-A100 美西仓还有多少可用库存？" },
      { mode: "query", icon: FileSearch, question: "美国站近7天按 SKU 汇总销量，降序取前3名" },
      { mode: "decision", icon: TrendingDown, question: "SKU-A100 现在适合提高广告预算吗？" },
      { mode: "knowledge", icon: BookOpen, question: "FNSKU 和 MSKU 的区别是什么？" },
    ];
  }
  const local = warehouses.length === 1 && warehouses[0] === "wh-sz-cn";
  const warehouse = local ? "深圳仓" : "授权仓库";
  const stock = () => {
    if (!inventory) return;
    if (exampleSku && (!local || exampleSku === "SKU-A100")) {
      questions.push({ icon: PackageSearch, question: `${warehouse} ${exampleSku} 还有多少可用库存？` });
    }
    questions.push({ icon: PackageSearch, question: `${warehouse}哪些商品有断货风险？` });
    questions.push({ icon: FileSearch, question: `${warehouse}各商品的库存和库龄是多少？` });
  };
  if (profile?.role === "buyer" && inventory) {
    if (exampleSku) questions.push({ icon: BookOpen, question: `${exampleSku} 还能卖几天？按补货 SOP 下一步该核对什么？` });
    questions.push({ icon: PackageSearch, question: "哪些商品库存不足 7 天，需要优先补货？" });
    if (modules.includes("logistics")) questions.push({ icon: FileSearch, question: "在途货件延误会影响哪些商品的库存？" });
  }
  if (profile?.role === "pm" && modules.includes("rma") && exampleSku) {
    questions.push({ icon: FileSearch, question: `${exampleSku} 的退货集中在哪些原因？` });
  }
  if (["warehouse", "buyer", "pm"].includes(profile?.role ?? "")) stock();
  if (profile?.can_view_cost && profile.can_view_money && modules.includes("finance")) {
    if (profile.role === "finance" && canSee("store-amz-us")) {
      questions.push({ icon: FileSearch, question: "美国站 SKU-A100 近 7 天贡献利润变化多少？按口径扣过头程了吗？" });
    }
    if (canSee("store-amz-us")) questions.push({ icon: TrendingDown, question: "为什么 SKU-A100 近期利润下降？" });
    if (profile.role === "finance") {
      questions.push({ icon: FileSearch, question: "哪些请款单待付款？" });
    }
    if (inventory && canSee("store-amz-uk") && warehouses.some(w => w === "*" || w === "wh-fba-uk")) {
      questions.push({ icon: PackageSearch, question: "查询英国站 SKU-A400 的库存和利润" });
    } else if (canSee("store-amz-uk")) {
      questions.push({ icon: TrendingDown, question: "查询英国站 SKU-A400 的贡献利润" });
    }
  }
  if (modules.includes("ads") && profile?.can_view_money && exampleSku) {
    if (canSee("store-amz-us")) {
      questions.push({ icon: FileSearch, question: "美国站 SKU-A100 近 7 天 ACOS 是多少？按规范能直接调预算吗？" });
      questions.push({ icon: BookOpen, question: "美国站 SKU-A100 近7天汇总 ACOS 多少，怎么算的？" });
    }
    questions.push({ icon: TrendingDown, question: `${exampleSku} 近期的广告 ACOS 有什么变化？` });
  }
  if (modules.includes("rma")) {
    questions.push({ icon: FileSearch, question: "近期退货的主要原因有哪些？" });
    if (exampleSku) questions.push({ icon: PackageSearch, question: `${exampleSku} 的退货原因分布如何？` });
  }
  if (questions.length < 3 && inventory && !["warehouse", "buyer", "pm"].includes(profile?.role ?? "")) stock();
  return [
    ...questions.slice(0, 3),
    { icon: BookOpen, question: "FNSKU 和 MSKU 的区别是什么？" },
  ];
}

type Turn = {
  question: string;
  sentAt: number;
  followUpSku?: string;
} & (
  | { status: "pending"; progress?: AgentProgress }
  | { status: "answered"; result: AIScenarioResponse }
  | { status: "failed"; error: string }
);

type SessionSummary = {
  session_id: string;
  title: string;
  turn_count: number;
  updated_at: string;
};

type SessionDetail = {
  session_id: string;
  turns: { trace_id: string; question: string; sent_at: string; result: AIScenarioResponse }[];
};

const clock = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
const historyClock = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
});

function historyTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : historyClock.format(date);
}

function newSessionId() {
  return "copilot-" + crypto.getRandomValues(new Uint32Array(4)).join("-");
}

// Older gateways only accept an explicit SKU. Never replay prior answers as prompt text.
function briefScope(question:string){
  const match=/^晨报 ([\w.-]+) ([\w.-]+) 近(7|14|30)天：/.exec(question);
  return match ? {store_id:match[1],sku_code:match[2],sales_window_days:Number(match[3])} : {};
}
function legacyFollowUpSku(question: string, turns: Turn[]) {
  if (/sku-|\bA\d{3}\b|全[部局店站]|所有|其他|其它|定义|区别|公式|是什么|政策|制度|知识库|流程|什么意思/i.test(question)) return;
  if (!/它|这款|上面|刚才|这个|该商品|那|呢|还[能剩有]|再看|继续/.test(question)) return;
  const last = turns.slice(-6).reverse().find(turn => turn.status !== "failed");
  if (last?.status !== "answered" || !last.result.success) return;
  if (!last.result.evidence.some(item => item.source_type === "domain_tool")) return;
  const codes = new Set(last.question.toUpperCase().match(/SKU-[A-Z0-9]+/g));
  return codes.size === 1 ? [...codes][0] : last.followUpSku;
}

function Starters({ profile, onAsk }: { profile: UserProfile | null; onAsk: (question: string) => void }) {
  return (
    <div className="cp-starters">
      <div className="cp-mark"><Sparkles size={24} /></div>
      <h3>想了解哪项业务？</h3>
      <p>{profile?.job_title || "当前岗位"} · 选择问题开始对话，也可以输入问题连续追问</p>
      <div className="cp-examples" aria-label="示例问题">
        {starterQuestions(profile).map(({ icon: Icon, question, mode }) => (
          <button key={question} type="button" onClick={() => onAsk(question)}>
            <Icon size={17} />
            <span data-mode={mode ? modeTitles[mode] : undefined}>{question}</span>
            <ArrowUpRight size={15} />
          </button>
        ))}
      </div>
    </div>
  );
}

export type AnswerProps = {
  result: AIScenarioResponse;
  latest: boolean;
  onAsk?: (question: string) => void;
  edit: () => void;
  requery?: () => void;
};

const statusText = { partial: "部分结果", denied: "无访问权限", refused: "未执行", clarify: "需要补充信息" };

function AnswerStatus({ result }: { result: AIScenarioResponse }) {
  const status = result.answer_status;
  if (!status || status === "answered" || result.route === "joint") return null;
  return <span className="cp-answer-status" data-status={status}>{statusText[status]}</span>;
}

function AnswerMode({ result }: { result: AIScenarioResponse }) {
  const mode = result.answer_mode;
  const audit = result.model_audit;
  if (!mode || !modeTitles[mode]) return null;
  const source = !audit ? "" : audit.calls === 0 ? "代码处理"
    : (audit.channel === "mock" ? "模拟调用 " : "模型调用 ") + audit.calls + " 次";
  return <span className="cp-mode">{modeTitles[mode]}{source && " · " + source}
    {audit && audit.calls > 0 && !audit.adopted && " · 采用本地结果"}</span>;
}

function SpecialistBadge({ result }: { result: AIScenarioResponse }) {
  const step = result.graph_trace?.find(entry => /^specialist:Agent \d+$/.test(entry.node));
  if (!step) return null;
  const agent = step.node.slice("specialist:".length);
  const name = step.summary?.split(agent)[1]?.match(/^\s*[（(]([^）)]+)[）)]/)?.[1];
  return <div className="cp-specialist">
    <Badge tone="indigo"><Sparkles size={13} />专员调度 · {agent}{name && " " + name}</Badge>
  </div>;
}

function RelatedRecords({ result }: { result: AIScenarioResponse }) {
  const list = result.record_list;
  if (!list?.items.length) return null;
  return <details className="cp-related">
    <summary>{list.heading} · {list.items.length} 条<ChevronDown size={14} /></summary>
    <CopilotRecords list={list} />
  </details>;
}

function ReportBody({ result }: { result: AIScenarioResponse }) {
  const text = result.summary.replace(/^(?:【演示数据】\s*)+/, "");
  const marker = "演示数据｜知识库依据";
  const index = text.indexOf(marker);
  if (result.route === "knowledge_rag" && index > 0 && result.evidence.some(item => item.source_type === "rag_document")) {
    return <div>
      <AIMarkdownReport content={text.slice(0, index).trim()} />
      <details className="cp-related">
        <summary>查看引用原文和适用条件<ChevronDown size={14} /></summary>
        <AIMarkdownReport content={text.slice(index + marker.length).trim()} />
      </details>
    </div>;
  }
  return <AIMarkdownReport content={text} />;
}

function Answer(props: AnswerProps) {
  if (props.result.copilot_parts?.length) {
    return <>{props.result.copilot_parts.map((part, i) =>
      <section className="cp-part" key={i}>
        {props.result.copilot_plan?.filter(t => t.result_index === i).map(t =>
          <h4 className="cp-part-title" key={t.id}>第 {t.id} 项 · {t.title}</h4>)}
        <AnswerStatus result={part} />
        <Answer {...props} result={part} />
      </section>)}</>;
  }
  if (props.result.route === "conversation" || props.result.route === "execution_history") {
    return <div className="cp-bubble">{props.result.summary.replace(/^(?:【演示数据】\s*)+/, "")}</div>;
  }
  if (props.result.route === "nl2sql") return <>
    <div className="cp-bubble cp-stats"><SqlResult result={props.result}/></div>
    <div className="cp-tools">
      <CopySummaryButton text={props.result.summary} />
      {props.result.answer_status !== "answered" && <QueryActions edit={props.edit} requery={props.requery} />}
    </div>
  </>;
  const view = jointView(props.result);
  if (view) return <>
    <JointReply {...props} view={view} />
    <RelatedRecords result={props.result} />
  </>;
  if (props.result.model_used === "history-redacted") {
    return <>
      <div className="cp-bubble">{props.result.summary}</div>
      <div className="cp-tools"><QueryActions edit={props.edit} requery={props.requery} /></div>
    </>;
  }
  if (props.result.route === "diagnostic" && props.result.diagnostic_view) {
    return <DiagnosticCard key={props.result.trace_id} {...props} />;
  }
  return <ReportAnswer {...props} />;
}

const ReportAnswer = memo(function ReportAnswer({ result, latest, edit, requery }: AnswerProps) {
  const [expanded, setExpanded] = useState(false);
  const [showFull, setShowFull] = useState<boolean>();
  const [long, setLong] = useState(false);
  const bubble = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const folded = long && !(showFull ?? latest);

  useLayoutEffect(() => {
    const content = bubble.current?.firstElementChild;
    if (!content) return;
    const measure = () => setLong(!result.record_list && content.clientHeight > 230);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(content);
    return () => observer.disconnect();
  }, [result.record_list]);

  useLayoutEffect(() => {
    if (expanded) toggle.current?.scrollIntoView({ block: "start" });
  }, [expanded]);

  function toggleFull() {
    setShowFull(folded);
    bubble.current?.scrollIntoView({ block: "start" });
  }

  return (
    <>
      {result.route === "specialist" && <SpecialistBadge result={result} />}
      <div ref={bubble} className="cp-bubble" data-folded={folded}>
        {result.record_list?.items.length && !result.record_list.supplement
          ? <CopilotRecords list={result.record_list} />
          : <ReportBody result={result} />}
        {result.record_list?.supplement && <RelatedRecords result={result} />}
      </div>
      <div className="cp-tools">
        {long && (
          <button type="button" aria-expanded={!folded} onClick={toggleFull}>
            <ChevronsUpDown size={14} />{folded ? "展开全文" : "收起正文"}
          </button>
        )}
        <button ref={toggle} type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          <FileSearch size={15} />
          {expanded ? "收起分析" : "分析与依据"}
          {result.evidence.length > 0 && <span>{result.evidence.length}</span>}
          <ChevronDown size={14} />
        </button>
        <CopySummaryButton text={result.summary} />
        {(result.answer_status === "partial" || result.answer_status === "refused" || result.answer_status === "denied") &&
          <QueryActions edit={edit} requery={result.answer_status === "denied" ? undefined : requery} />}
        {result.answer_status === "clarify" && <QueryActions edit={edit}
          requery={result.graph_trace.some(step => step.node === "replan" && step.status === "fallback")
            ? requery : undefined} />}
        {result.requires_approval && <Badge tone="amber">建议需人工复核</Badge>}
      </div>
      {expanded && (
        <div className="copilot-panel">
          <AIPanel title="本轮分析与依据" result={result} showReport={false} canApprove={false} />
        </div>
      )}
    </>
  );
});

function NextQuestions({ result, latest, onAsk }: {
  result: AIScenarioResponse; latest: boolean; onAsk: (text: string) => void;
}) {
  const questions = result.follow_up_questions;
  if (!questions?.length) return null;
  const offer = result.route === "conversation" && result.graph_trace?.some(step => step.node === "offer");
  if (!latest) {
    return offer ? <ol className="cp-past-options">{questions.map(text => <li key={text}>{text}</li>)}</ol> : null;
  }
  return <div className="cp-next" role="group" aria-label={offer ? "选择只读查询" : "你可能还想了解"}>
    {questions.map((text, index) => <button key={text} type="button" onClick={() => onAsk(text)}>
      {offer && questions.length > 1 && <span className="cp-choice-number">{index + 1}</span>}
      {text}<ArrowUpRight size={14} />
    </button>)}
    {offer && questions.length > 1 && <button type="button" onClick={() => onAsk("都查一下")}>都查一下</button>}
    {offer && <button type="button" onClick={() => onAsk("不用了")}>不用了</button>}
  </div>;
}

const ChatLog = memo(function ChatLog({ turns, onEdit, onAsk }: {
  turns: Turn[]; onEdit: (question: string) => void; onAsk: (question: string, retry?: boolean) => void;
}) {
  const log = useRef<HTMLDivElement>(null);
  const [showJump, setShowJump] = useState(false);
  const readingHistory = useRef(false);
  const latest = turns.at(-1)!;

  function checkPosition() {
    const el = log.current;
    if (!el) return;
    const lastTurn = el.lastElementChild as HTMLElement;
    readingHistory.current = el.scrollHeight - el.scrollTop - el.clientHeight > 64;
    setShowJump(latest.status === "pending" ? readingHistory.current : lastTurn.offsetTop > el.scrollTop + el.clientHeight - 50);
  }

  function revealLatest() {
    const el = log.current!;
    const lastTurn = el.lastElementChild as HTMLElement;
    const reply = lastTurn.lastElementChild as HTMLElement;
    // A pasted question can be taller than the entire viewport.
    const answerStart = reply.offsetTop - Math.min(110, el.clientHeight / 3);
    el.scrollTop = latest.status === "pending" ? el.scrollHeight : Math.max(lastTurn.offsetTop - 16, answerStart);
    checkPosition();
  }

  useLayoutEffect(() => {
    // Keep the start of a long answer visible, unless the reader scrolled up while waiting.
    if ((latest.status === "pending" && !latest.progress) || !readingHistory.current) revealLatest();
    else checkPosition();
  }, [latest]);

  return (
    <>
      <div ref={log} className="cp-log" role="log" aria-label="Copilot 对话记录" onScroll={checkPosition}>
        {turns.map((turn, index) => (
          <article key={index} className="cp-turn" aria-label={`第 ${index + 1} 轮对话`}>
            <div className="cp-user">
              <div className="cp-byline">
                {turn.followUpSku && <span>追问 {turn.followUpSku}</span>}
                <time>{clock.format(turn.sentAt)}</time>我
              </div>
              <p>{turn.question}</p>
            </div>
            <div className="cp-reply">
              <div className="cp-byline">
                <Sparkles size={16} /> Copilot
                {turn.status === "answered" && <>
                  <Badge tone="amber">演示数据</Badge>
                  <AnswerMode result={turn.result} />
                  <AnswerStatus result={turn.result} />
                </>}
              </div>
              {turn.status === "pending" && (
                <div className="cp-bubble">
                  <StreamPreview progress={turn.progress ?? {status: "正在整理回答", text: ""}} />
                </div>
              )}
              {turn.status === "failed" && (
                <div role="alert" className="cp-bubble cp-failed">
                  <span>本次查询未完成。{turn.error}</span>
                  {turn === latest && <button type="button" onClick={() => onAsk(turn.question, true)}><RotateCcw size={14} />重试</button>}
                </div>
              )}
              {turn.status === "answered" && <>
                <Answer result={turn.result} latest={turn === latest} onAsk={onAsk}
                edit={() => onEdit(turn.question === turn.result.summary ? "" : turn.question)}
                requery={turn === latest && turn.question !== turn.result.summary
                  ? () => onAsk(turn.question) : undefined} />
                {turn.result.answer_status === "partial" && turn.result.route !== "joint" &&
                  !(turn.result.route === "diagnostic" && turn.result.diagnostic_view) &&
                  !!turn.result.missing_items?.length && <p className="cp-execution">
                    尚未核对　{turn.result.missing_items.join("、")}
                  </p>}
                <NextQuestions result={turn.result} latest={turn === latest} onAsk={onAsk} />
                <TaskPlan result={turn.result} />
                <ExecutionDetails result={turn.result} />
              </>}
            </div>
          </article>
        ))}
      </div>
      {showJump && (
        <button type="button" className="cp-latest" onClick={revealLatest}>
          <ArrowDown size={14} />最新消息
        </button>
      )}
    </>
  );
});

function HistoryPanel({ sessions, loading, error, current, restoring, onBack, onRefresh, onOpen }: {
  sessions: SessionSummary[];
  loading: boolean;
  error: string;
  current: string;
  restoring: string | null;
  onBack: () => void;
  onRefresh: () => void;
  onOpen: (sessionId: string) => void;
}) {
  return <div className="cp-history-panel" role="region" aria-label="历史对话">
    <div className="cp-history-bar">
      <button type="button" className="cp-history-back" onClick={onBack}>
        <ArrowLeft size={15} />返回对话
      </button>
      <h3>历史对话</h3>
      <button type="button" className="cp-history-refresh" onClick={onRefresh} disabled={loading} aria-label="刷新历史对话">
        <RefreshCw size={15} className={loading ? "animate-spin" : ""} />
      </button>
    </div>
    {error && <p role="alert" className="cp-history-error">{error}</p>}
    {loading && !sessions.length && <p role="status" className="cp-history-empty"><LoaderCircle className="animate-spin" size={16} />正在读取历史对话…</p>}
    {!loading && !error && !sessions.length && <p className="cp-history-empty">暂无历史对话。完成一次提问后会保存在这里，且仅当前岗位可见。</p>}
    {!!sessions.length && <div className="cp-history-list">
      {sessions.map(session => <button key={session.session_id} type="button" className="cp-history-item"
        aria-current={session.session_id === current ? "true" : undefined}
        aria-label={`打开历史对话：${session.title}`}
        disabled={!!restoring}
        onClick={() => onOpen(session.session_id)}>
        <span className="cp-history-title">{session.title}</span>
        <span className="cp-history-meta">
          {session.turn_count} 轮 · {historyTime(session.updated_at)}
          {restoring === session.session_id && <LoaderCircle className="animate-spin" size={13} />}
        </span>
      </button>)}
    </div>}
  </div>;
}

export function CopilotDrawer({
  profile,
  open,
  onClose,
  onNavigate,
  initialPrompt,
  hasServerMemory,
}: {
  profile: UserProfile | null;
  open: boolean;
  onClose: () => void;
  onNavigate: Navigate;
  initialPrompt?: string | null;
  hasServerMemory: boolean;
}) {
  const [question, setQuestion] = useState("");
  const [sessionId, setSessionId] = useState(newSessionId);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [showHistory, setShowHistory] = useState(false);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState("");
  const [restoring, setRestoring] = useState<string | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const request = useRef<AbortController | null>(null);
  const historyRequest = useRef(0);
  const identity = profile ? JSON.stringify([
    profile.user_id, profile.role, profile.can_view_cost, profile.can_view_money,
    ...[profile.allowed_store_ids, profile.allowed_warehouse_ids, profile.allowed_modules, profile.allowed_actions]
      .map(values => [...(values ?? [])].sort()),
  ]) : "";
  const identityRef = useRef(identity);
  const loading = turns.at(-1)?.status === "pending";

  const loadSessions = useCallback(async () => {
    const sequence = ++historyRequest.current;
    setHistoryLoading(true);
    setHistoryError("");
    try {
      const result = await apiFetch<{ items: SessionSummary[] }>("/api/ai/chat/sessions?limit=30");
      if (sequence === historyRequest.current) setSessions(result.items || []);
    } catch (e) {
      if (sequence === historyRequest.current) setHistoryError(e instanceof Error ? e.message : String(e));
    } finally {
      if (sequence === historyRequest.current) setHistoryLoading(false);
    }
  }, []);

  const ask = useCallback(async (text: string, retry = false) => {
    const query = text.trim();
    if (!query || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    const followUpSku = hasServerMemory ? undefined : legacyFollowUpSku(query, turns);
    const turn = { question: query, sentAt: Date.now(), followUpSku };
    setTurns(prev => [...(retry ? prev.slice(0, -1) : prev), { ...turn, status: "pending" }]);
    input.current?.focus({ preventScroll: true });
    try {
      const result = await streamAnswer("/api/ai/chat", {
        question: query, session_id: sessionId, sku_code: followUpSku, ...briefScope(query),
      }, {
        signal: controller.signal,
        update: progress => {
          if (request.current === controller && !controller.signal.aborted) {
            setTurns(prev => [...prev.slice(0, -1), { ...turn, status: "pending", progress }]);
          }
        },
      });
      if (!result?.summary?.trim() || !Array.isArray(result.evidence)) {
        throw new Error("未收到完整回答，请重试。");
      }
      if (!controller.signal.aborted) {
        setTurns(prev => [...prev.slice(0, -1), { ...turn, status: "answered", result }]);
      }
    } catch (e) {
      if (!controller.signal.aborted) {
        const error = e instanceof Error ? e.message : String(e);
        setTurns(prev => [...prev.slice(0, -1), { ...turn, status: "failed", error }]);
      }
    } finally {
      if (request.current === controller) request.current = null;
    }
  }, [sessionId, hasServerMemory, turns]);

  // A dashboard prompt is a one-shot action, including when the same prompt is opened again.
  const openedPrompt = useRef<string | null>(null);
  useEffect(() => {
    if (!open || !initialPrompt) {
      openedPrompt.current = null;
    } else if (openedPrompt.current !== initialPrompt && !request.current) {
      openedPrompt.current = initialPrompt;
      void ask(initialPrompt);
    }
  }, [open, initialPrompt, ask]);

  useEffect(() => () => request.current?.abort(), []);

  function send() {
    if (!question.trim() || request.current) return;
    setShowHistory(false);
    void ask(question);
    setQuestion("");
  }

  const editQuestion = useCallback((original: string) => {
    setQuestion(draft => draft.trim() ? draft : original);
    input.current?.focus();
    requestAnimationFrame(() => {
      const field = input.current;
      if (field) field.setSelectionRange(field.value.length, field.value.length);
    });
  }, []);

  function reset() {
    request.current?.abort();
    request.current = null;
    historyRequest.current += 1;
    openedPrompt.current = initialPrompt ?? null;
    setSessionId(newSessionId());
    setTurns([]);
    setQuestion("");
    setShowHistory(false);
    setSessions([]);
    setHistoryError("");
    setRestoring(null);
    input.current?.focus({ preventScroll: true });
  }

  function toggleHistory() {
    if (request.current) return;
    if (showHistory) {
      setShowHistory(false);
      return;
    }
    setShowHistory(true);
    void loadSessions();
  }

  async function openSession(id: string) {
    if (request.current) return;
    const sequence = ++historyRequest.current;
    setRestoring(id);
    setHistoryError("");
    try {
      const detail = await apiFetch<SessionDetail>(`/api/ai/chat/sessions/${encodeURIComponent(id)}`);
      if (sequence !== historyRequest.current) return;
      const restored = (detail.turns || []).filter(turn => turn.result && typeof turn.result.summary === "string")
        .map(turn => {
          const sentAt = new Date(turn.sent_at).getTime();
          return {
            question: turn.question,
            sentAt: Number.isNaN(sentAt) ? Date.now() : sentAt,
            status: "answered" as const,
            result: {
              ...turn.result,
              evidence: turn.result.evidence ?? [],
              graph_trace: turn.result.graph_trace ?? [],
              limitations: turn.result.limitations ?? [],
              findings: turn.result.findings ?? [],
              recommendations: turn.result.recommendations ?? [],
            },
          };
        });
      setSessionId(detail.session_id || id);
      setTurns(restored);
      setQuestion("");
      setShowHistory(false);
    } catch (e) {
      if (sequence === historyRequest.current) setHistoryError(e instanceof Error ? e.message : String(e));
    } finally {
      if (sequence === historyRequest.current) setRestoring(null);
    }
  }

  useEffect(() => {
    if (identityRef.current === identity) return;
    identityRef.current = identity;
    request.current?.abort();
    request.current = null;
    historyRequest.current += 1;
    openedPrompt.current = null;
    setSessionId(newSessionId());
    setTurns([]);
    setQuestion("");
    setShowHistory(false);
    setSessions([]);
    setHistoryError("");
    setRestoring(null);
  }, [identity]);

  useEffect(() => {
    if (!open) setShowHistory(false);
  }, [open]);

  if (!open) return null;

  return (
    <AgentDialog busy={loading}
      dialogClassName="copilot-dialog"
      title="Agent 10 · 全局 ERP Copilot"
      subtitle={`演示数据 · 只读查询${turns.length ? ` · ${turns.length} 轮对话` : ""}`}
      onClose={onClose}
      headerActions={
        <div className="cp-head-actions">
          <button className="cp-new" type="button" onClick={toggleHistory} disabled={loading}
            aria-pressed={showHistory} title="查看并恢复当前岗位的历史对话" aria-label="历史对话">
            <History size={16} /><span>历史对话</span>
          </button>
          <button className="cp-new" type="button" onClick={reset} disabled={!turns.length && !question}
            title="新对话可接着聊以前的话题，业务查询条件会重置。输入“查看长期记忆”可回顾或管理记忆" aria-label="新对话">
            <MessageSquarePlus size={16} /><span>新对话</span>
          </button>
        </div>
      }
      footer={
        <div className="flex w-full min-w-0 items-end gap-2 sm:gap-3">
          <textarea
            ref={input}
            rows={1}
            aria-label="向 Copilot 提问"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
              e.preventDefault();
              if (!e.repeat) send();
            }}
            placeholder={turns.length ? "继续追问，Shift + Enter 换行" : "输入经营问题或跨境业务术语，Shift + Enter 换行"}
            className="min-h-11 min-w-0 flex-1 field-sizing-content resize-none rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm leading-[22px] focus:border-indigo-500 focus:ring-2 focus:ring-indigo-500/15 focus:outline-none"
          />
          <Button className="shrink-0 whitespace-nowrap" onClick={send} disabled={loading || !question.trim()}>
            <Send className="h-4 w-4" />
            提问
          </Button>
        </div>
      }
    >
      {showHistory
        ? <HistoryPanel sessions={sessions} loading={historyLoading} error={historyError} current={sessionId}
            restoring={restoring} onBack={() => setShowHistory(false)} onRefresh={() => void loadSessions()}
            onOpen={(id) => void openSession(id)} />
        : turns.length
        ? <WorkspaceContext.Provider value={{ user: profile, go: (module, tab, ref, scope) => {
            onNavigate(module, tab, ref, scope);
            onClose();
          } }}>
            <ChatLog turns={turns} onEdit={editQuestion} onAsk={ask} />
          </WorkspaceContext.Provider>
        : <Starters profile={profile} onAsk={ask} />}
    </AgentDialog>
  );
}
