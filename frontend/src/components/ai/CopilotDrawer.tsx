import { useEffect, useState } from "react";
import { Send } from "lucide-react";
import { apiFetch, type AIScenarioResponse } from "@/lib/api";
import { AccessibleModal, Button } from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

const PRESET_QUESTIONS = [
  "为什么 SKU-A100 近期利润下降？",
  "查询英国站 SKU-A400 的库存和利润",
  "FNSKU 和 MSKU 的区别是什么？",
  "公司员工去火星出差的差旅报销标准是多少？",
];

export function CopilotDrawer({
  open,
  onClose,
  initialPrompt,
}: {
  open: boolean;
  onClose: () => void;
  initialPrompt?: string | null;
}) {
  const [sessionId] = useState(() => crypto.randomUUID());
  const [question, setQuestion] = useState(PRESET_QUESTIONS[0]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<AIScenarioResponse | null>(null);

  useEffect(() => {
    if (open && initialPrompt) {
      setQuestion(initialPrompt);
      void handleAsk(initialPrompt);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialPrompt]);

  if (!open) return null;

  async function handleAsk(qText?: string) {
    const query = (qText ?? question).trim();
    if (!query) return;
    setQuestion(query);
    setLoading(true);
    setError(null);
    try {
      const resp = await apiFetch<AIScenarioResponse>("/api/ai/chat", {
        method: "POST",
        body: JSON.stringify({ question: query, session_id: sessionId }),
      });
      setResult(resp);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }

  return (
    <AccessibleModal drawer title="Agent 10 · 全局 ERP Copilot" subtitle="演示数据 · 只读工具白名单" onClose={onClose} footer={
          <div className="flex gap-2">
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && handleAsk()}
              placeholder="输入经营问题或跨境业务术语..."
              className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
            />
            <Button onClick={() => handleAsk()} disabled={loading}>
              <Send className="h-4 w-4" />
              提问
            </Button>
          </div>
      }>
        <div className="grid gap-4">
          <p className="d-note">L1 知识问答　 /　 L2 数据分析　 /　 L3 决策辅助　 /　 L4 受控执行</p>
          <div>
            <div className="mb-2 text-xs font-medium text-slate-500">一键演示问题（含越权与拒答反例）：</div>
            <div className="flex flex-wrap gap-2">
              {PRESET_QUESTIONS.map((q) => (
                <button
                  key={q}
                  onClick={() => handleAsk(q)}
                  className="rounded-full border border-indigo-200 bg-indigo-50/70 px-3 py-1 text-xs text-indigo-700 hover:bg-indigo-100 cursor-pointer"
                >
                  {q}
                </button>
              ))}
            </div>
          </div>


          <AIPanel title="Copilot 回答与取证" result={result} loading={loading} error={error} />
        </div>
    </AccessibleModal>
  );
}
