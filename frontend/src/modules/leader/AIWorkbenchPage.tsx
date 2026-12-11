import { useEffect, useState } from "react";
import { BookOpen, CheckCircle2, Cpu, Search, Wrench } from "lucide-react";
import { apiFetch, approveDraft } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";

interface RegistryResp {
  qwen_enabled: boolean;
  llm_model: string;
  rag_indexed_chunks: number;
  agents: {
    scenario_key: string;
    agent_id: string;
    name: string;
    owner: string;
    priority: string;
    tech_stack: string[];
    description: string;
  }[];
  tools: { name: string; owner: string; domain: string; mode: string; description: string }[];
}

interface DraftItem {
  id: string;
  title: string;
  status: string;
  request_key: string;
  graph_thread_id: string | null;
  executed_ref_id: string | null;
  created_by: string;
  approved_by: string | null;
}

interface RagHit {
  chunk_id: string;
  source_file: string;
  heading: string;
  snippet: string;
  bm25_score: number;
  vector_score: number;
  rrf_score: number;
}

export function AIWorkbenchPage({ userVersion }: { userVersion: number }) {
  const [registry, setRegistry] = useState<RegistryResp | null>(null);
  const [drafts, setDrafts] = useState<DraftItem[]>([]);
  const [ragQuery, setRagQuery] = useState("可用库存公式与 request_key 幂等签收");
  const [ragHits, setRagHits] = useState<RagHit[]>([]);
  const [ragSearched, setRagSearched] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  function loadAll() {
    apiFetch<RegistryResp>("/api/ai/registry").then(setRegistry).catch(console.error);
    apiFetch<{ items: DraftItem[] }>("/api/ai/drafts").then((d) => setDrafts(d.items)).catch(console.error);
  }

  useEffect(() => {
    loadAll();
  }, [userVersion]);

  async function searchRag() {
    const res = await apiFetch<{ found: boolean; hits: RagHit[] }>(
      `/api/ai/knowledge/search?q=${encodeURIComponent(ragQuery)}&top_k=4`,
    );
    setRagHits(res.hits);
    setRagSearched(true);
  }

  async function handleDecision(id: string, approved: boolean) {
    setMsg(null);
    try {
      const res = await approveDraft(id, approved);
      setMsg(res.message);
      loadAll();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-slate-900">AI 工作台 · 12 Agent 注册表 / Hybrid RAG / HITL 审批中心</h1>
        <p className="text-xs text-slate-500">
          负责人：组长 · 集中展示 LangChain + LangGraph + Hybrid RAG (BM25+向量 RRF) + 5 人白名单工具治理底座
        </p>
      </div>

      {/* Hybrid RAG Playground */}
      <Card>
        <CardHeader className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <BookOpen className="h-4 w-4 text-indigo-600" />
            <span className="text-sm font-semibold">Hybrid RAG 混合检索实验室（BM25 + 向量 RRF）</span>
          </div>
          <Badge tone="sky">已索引 {registry?.rag_indexed_chunks ?? 0} 个业务知识切片</Badge>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex gap-2">
            <input
              value={ragQuery}
              onChange={(e) => setRagQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && searchRag()}
              className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-xs"
              placeholder="输入跨境名词或业务流程（如 FNSKU、贡献利润、RMA 退货、火星差旅）..."
            />
            <Button size="sm" onClick={searchRag}>
              <Search className="h-3.5 w-3.5" />
              混合检索
            </Button>
          </div>
          {ragSearched && ragHits.length === 0 && (
            <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
              未命中高于阈值的知识切片 —— 系统按安全红线执行拒答，绝不编造规则。
            </div>
          )}
          <div className="grid gap-2 md:grid-cols-2">
            {ragHits.map((h) => (
              <div key={h.chunk_id} className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono font-semibold text-indigo-700">{h.chunk_id}</span>
                  <span className="text-[11px] text-slate-500">
                    BM25 {h.bm25_score} · Vec {h.vector_score}
                  </span>
                </div>
                <div className="mt-1 font-semibold text-slate-800">{h.heading}</div>
                <p className="mt-1 line-clamp-4 text-slate-600">{h.snippet}</p>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>

      {/* HITL Draft Approval Center */}
      <Card>
        <CardHeader className="flex items-center justify-between">
          <span className="text-sm font-semibold">AI 操作草稿审批中心（Human-in-the-Loop）</span>
          <Badge tone="amber">AI 写操作只出草稿，人工批准后恢复 LangGraph 并落库</Badge>
        </CardHeader>
        <CardContent className="space-y-3">
          {msg && <div className="rounded-lg bg-indigo-50 px-3 py-2 text-xs font-medium text-indigo-800">{msg}</div>}
          {drafts.length === 0 ? (
            <div className="text-xs text-slate-500">
              暂无待审批草稿。可前往「采购供应链 & 补货」点击运行 Agent 12 生成智能补货 PO 草稿。
            </div>
          ) : (
            <div className="space-y-2">
              {drafts.map((d) => (
                <div key={d.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 p-3 text-xs">
                  <div>
                    <div className="font-semibold text-slate-900">{d.title}</div>
                    <div className="mt-0.5 text-slate-500">
                      ID: {d.id} · Thread: {d.graph_thread_id || "-"} · 执行单号: {d.executed_ref_id || "未执行"}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge tone={d.status === "executed" ? "emerald" : d.status === "rejected" ? "rose" : "amber"}>
                      {d.status}
                    </Badge>
                    {d.status === "pending_approval" && (
                      <>
                        <Button size="sm" onClick={() => handleDecision(d.id, true)}>
                          <CheckCircle2 className="h-3.5 w-3.5" />
                          批准
                        </Button>
                        <Button size="sm" variant="outline" onClick={() => handleDecision(d.id, false)}>
                          驳回
                        </Button>
                      </>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* 12 Agents & Tool Registry */}
      {registry && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader className="flex items-center gap-2">
              <Cpu className="h-4 w-4 text-indigo-600" />
              <span className="text-sm font-semibold">12 个业务 Agent 注册表（V1.3 4+2+2+2+2）</span>
            </CardHeader>
            <CardContent className="space-y-2 text-xs">
              {registry.agents.map((a) => (
                <div key={a.scenario_key} className="rounded-lg border border-slate-100 bg-slate-50 p-2.5">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-slate-900">
                      {a.agent_id} · {a.name}
                    </span>
                    <div className="flex gap-1">
                      <Badge tone={a.owner === "leader" ? "indigo" : "slate"}>{a.owner}</Badge>
                      <Badge tone={a.priority === "P0" ? "rose" : "sky"}>{a.priority}</Badge>
                    </div>
                  </div>
                  <div className="mt-1 text-slate-600">{a.description}</div>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {a.tech_stack.map((t) => (
                      <span key={t} className="rounded bg-white px-1.5 py-0.5 text-[10px] text-indigo-700 border border-indigo-100">
                        {t}
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex items-center gap-2">
              <Wrench className="h-4 w-4 text-indigo-600" />
              <span className="text-sm font-semibold">白名单 Tool Registry（全组只读工具）</span>
            </CardHeader>
            <CardContent className="space-y-2 text-xs">
              {registry.tools.map((t) => (
                <div key={t.name} className="rounded-lg border border-slate-100 bg-slate-50 p-2.5">
                  <div className="flex items-center justify-between">
                    <span className="font-mono font-semibold text-indigo-700">{t.name}</span>
                    <div className="flex gap-1">
                      <Badge tone="slate">归属: {t.owner}</Badge>
                      <Badge tone="emerald">{t.mode}</Badge>
                    </div>
                  </div>
                  <div className="mt-1 text-slate-600">{t.description}</div>
                </div>
              ))}
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  );
}
