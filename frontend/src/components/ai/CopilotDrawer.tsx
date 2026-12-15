import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  ArrowDown, ArrowUpRight, BookOpen, ChevronDown, ChevronsUpDown, FileSearch, LoaderCircle,
  MessageSquarePlus, PackageSearch, RotateCcw, Send, Sparkles, TrendingDown,
} from "lucide-react";
import { apiFetch, type AIScenarioResponse, type UserProfile } from "@/lib/api";
import { AccessibleModal, Badge, Button } from "@/components/ui/primitives";
import { AIMarkdownReport } from "./AIMarkdownReport";
import { AIPanel, CopySummaryButton } from "./AIPanel";
import "./copilot.css";

function starterQuestions(profile: UserProfile | null) {
  const modules = profile?.allowed_modules ?? [];
  const stores = profile?.allowed_store_ids ?? [];
  const warehouses = profile?.allowed_warehouse_ids ?? [];
  const canSee = (store: string) => stores.includes("*") || stores.includes(store);
  const exampleSku = canSee("store-amz-us") ? "SKU-A100" : canSee("store-amz-uk") ? "SKU-A400" : "";
  const questions: { icon: typeof BookOpen; question: string }[] = [];
  const inventory = modules.includes("inventory") && warehouses.length > 0;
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
    questions.push({ icon: PackageSearch, question: "哪些商品库存不足 7 天，需要优先补货？" });
    if (modules.includes("logistics")) questions.push({ icon: FileSearch, question: "在途货件延误会影响哪些商品的库存？" });
  }
  if (profile?.role === "pm" && modules.includes("rma") && exampleSku) {
    questions.push({ icon: FileSearch, question: `${exampleSku} 的退货集中在哪些原因？` });
  }
  if (["warehouse", "buyer", "pm"].includes(profile?.role ?? "")) stock();
  if (profile?.can_view_cost && profile.can_view_money && modules.includes("finance")) {
    if (canSee("store-amz-us")) questions.push({ icon: TrendingDown, question: "为什么 SKU-A100 近期利润下降？" });
    if (canSee("store-amz-uk") && warehouses.some(w => w === "*" || w === "wh-fba-uk")) {
      questions.push({ icon: PackageSearch, question: "查询英国站 SKU-A400 的库存和利润" });
    }
  }
  if (modules.includes("ads") && profile?.can_view_money && exampleSku) {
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
  | { status: "pending" }
  | { status: "answered"; result: AIScenarioResponse }
  | { status: "failed"; error: string }
);

const clock = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });

function newSessionId() {
  return "copilot-" + crypto.getRandomValues(new Uint32Array(4)).join("-");
}

// Older gateways only accept an explicit SKU. Never replay prior answers as prompt text.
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
        {starterQuestions(profile).map(({ icon: Icon, question }) => (
          <button key={question} type="button" onClick={() => onAsk(question)}>
            <Icon size={17} />
            <span>{question}</span>
            <ArrowUpRight size={15} />
          </button>
        ))}
      </div>
    </div>
  );
}

const Answer = memo(function Answer({ result, latest }: { result: AIScenarioResponse; latest: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const [showFull, setShowFull] = useState<boolean>();
  const [long, setLong] = useState(false);
  const bubble = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const folded = long && !(showFull ?? latest);

  useLayoutEffect(() => {
    const content = bubble.current!.firstElementChild!;
    const measure = () => setLong(content.clientHeight > 230);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(content);
    return () => observer.disconnect();
  }, []);

  useLayoutEffect(() => {
    if (expanded) toggle.current?.scrollIntoView({ block: "start" });
  }, [expanded]);

  function toggleFull() {
    setShowFull(folded);
    bubble.current?.scrollIntoView({ block: "start" });
  }

  return (
    <>
      <div ref={bubble} className="cp-bubble" data-folded={folded}>
        <AIMarkdownReport content={result.summary} />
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
        {result.requires_approval && <Badge tone="amber">需人工复核</Badge>}
      </div>
      {expanded && (
        <div className="copilot-panel">
          <AIPanel title="本轮分析与依据" result={result} showReport={false} canApprove={false} />
        </div>
      )}
    </>
  );
});

function ChatLog({ turns, onRetry }: { turns: Turn[]; onRetry: () => void }) {
  const log = useRef<HTMLDivElement>(null);
  const [showJump, setShowJump] = useState(false);
  const readingHistory = useRef(false);
  const latest = turns.at(-1)!;

  function checkPosition() {
    const el = log.current;
    if (!el) return;
    const lastTurn = el.lastElementChild as HTMLElement;
    readingHistory.current = el.scrollHeight - el.scrollTop - el.clientHeight > 64;
    setShowJump(lastTurn.offsetTop > el.scrollTop + el.clientHeight - 50);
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
    if (latest.status === "pending" || !readingHistory.current) revealLatest();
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
                {turn.status === "answered" && !turn.result.summary.includes("演示数据") && <Badge tone="amber">演示数据</Badge>}
              </div>
              {turn.status === "pending" && (
                <div role="status" className="cp-bubble cp-pending">
                  <LoaderCircle className="animate-spin" size={16} />正在核对数据…
                </div>
              )}
              {turn.status === "failed" && (
                <div role="alert" className="cp-bubble cp-failed">
                  <span>回答失败，{turn.error}</span>
                  {turn === latest && <button type="button" onClick={onRetry}><RotateCcw size={14} />重试</button>}
                </div>
              )}
              {turn.status === "answered" && <Answer result={turn.result} latest={turn === latest} />}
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
}

export function CopilotDrawer({
  profile,
  open,
  onClose,
  initialPrompt,
  hasServerMemory,
}: {
  profile: UserProfile | null;
  open: boolean;
  onClose: () => void;
  initialPrompt?: string | null;
  hasServerMemory: boolean;
}) {
  const [question, setQuestion] = useState("");
  const [sessionId, setSessionId] = useState(newSessionId);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [cleanupFailed, setCleanupFailed] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const request = useRef<AbortController | null>(null);
  const loading = turns.at(-1)?.status === "pending";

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
      const result = await apiFetch<AIScenarioResponse>("/api/ai/chat", {
        method: "POST",
        body: JSON.stringify({ question: query, session_id: sessionId, sku_code: followUpSku }),
        signal: controller.signal,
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
    void ask(question);
    setQuestion("");
  }

  function reset() {
    request.current?.abort();
    request.current = null;
    openedPrompt.current = initialPrompt ?? null;
    setSessionId(newSessionId());
    setCleanupFailed(false);
    setTurns([]);
    setQuestion("");
    input.current?.focus({ preventScroll: true });
    // The new session never reuses the old ID, even if server cleanup is unavailable.
    if (hasServerMemory && turns.length) {
      void apiFetch(`/api/ai/chat/session/${encodeURIComponent(sessionId)}`, { method: "DELETE" })
        .catch(() => setCleanupFailed(true));
    }
  }

  if (!open) return null;

  return (
    <AccessibleModal
      dialogClassName="copilot-dialog"
      title="Agent 10 · 全局 ERP Copilot"
      subtitle={`演示数据 · 只读查询${turns.length ? ` · ${turns.length} 轮对话` : ""}`}
      onClose={onClose}
      headerActions={
        <button className="cp-new" type="button" onClick={reset} disabled={!turns.length && !question}
          title="清空本次对话并开始新会话" aria-label="新对话">
          <MessageSquarePlus size={16} /><span>新对话</span>
        </button>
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
      {cleanupFailed && !turns.length && (
        <p role="status" className="px-4 pt-3 text-center text-xs text-amber-800">
          已开始独立对话，服务端暂未确认旧会话已清理。
        </p>
      )}
      {turns.length
        ? <ChatLog turns={turns} onRetry={() => void ask(turns.at(-1)!.question, true)} />
        : <Starters profile={profile} onAsk={ask} />}
    </AccessibleModal>
  );
}
