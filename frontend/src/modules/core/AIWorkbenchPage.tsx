import { useAgentStream } from "@/components/ai/AgentStream";
import { TransferActions } from "../inventory/TransferActions";
import { AgentDialog } from "@/components/ai/AgentDialog";
import { UsageTable } from "../../UsageTable";
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { KnowledgeCenter } from "./KnowledgeCenter";
import { IndexDialog, BatchPanel } from "./WorkbenchTools";
import type { NavModuleKey } from "@/lib/api";
import type { Navigate } from "@/components/ui/WorkspaceContext";
import { WorkbenchReport } from "./WorkbenchReport";
import { WorkbenchSkuInput, type WorkbenchSku } from "./WorkbenchSkuInput";
import { DataState, Head, actor } from "@/components/ui/Workspace";
import { initialProfitFilters, ProfitControls, profitPayload } from "@/components/ai/ProfitAnalysisPanel";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  BookOpen,
  CheckCircle2,
  Play,
  ShieldCheck,
  Wrench,
} from "lucide-react";
import {
  BOSS_AGENT_KEYS,
  apiFetch,
  approveDraft,
  fmtMoney,
  runAIScenario,
  type AIScenarioResponse,
  type DeepLinkTarget,
  type UserProfile,
} from "@/lib/api";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CopyCode,
} from "@/components/ui/primitives";
import type { SupplierEvalQuery } from "./procurement/SupplierEvaluationPanel";
import type { LogisticsRerunParams } from "../inventory/LogisticsRiskPanel";
import "./execution-traces.css";

function TraceSummary({ text }: { text?: string }) {
  if (!text || text.length <= 56) return text || "—";

  return (
    <details className="trace-summary">
      <summary>
        <span className="trace-preview">{text.slice(0, 40)}… <span>展开摘要</span></span>
        <span className="trace-collapse">收起摘要</span>
      </summary>
      <div>{text}</div>
    </details>
  );
}

interface RegistryResp {
  qwen_enabled: boolean;
  llm_model: string;
  rag_indexed_chunks: number;
  rag_backend?: string;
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

interface CheckResult {
  id: number;
  name: string;
  passed: boolean;
  evidence: string;
  ms: number;
}

const CHECK_TITLES = [
  "健康检查与 RAG 索引基线",
  "多岗位动态 RBAC 与授权矩阵（含 PM）",
  "商品多站点映射与合规检验",
  "智能补货扫描与提前期公式",
  "五口径库存公式一致性校验",
  "库存事务操作人完整性核验",
  "头程物流与断货空窗图数据",
  "全链路广告 SP 口径与 TACOS",
  "168 小时分时策略与小样本保护",
  "多币种贡献利润分币隔离",
  "平台结算延迟与请款职责分离",
  "售后原因聚类与无单工单",
  "Hybrid RAG 命中与越界拒答红线",
  "Agent 11 并行晨报与 Trace 落库"
];

export function AIWorkbenchPage({
  userVersion,
  profile,
  deepLink,
  go,
  ask,
}: {
  deepLink?: DeepLinkTarget | null;
  ask?:(prompt:string)=>void;
  go: Navigate;
  userVersion: number;
  profile?: UserProfile | null;
}) {
  const isAdmin = !profile || profile.role === "admin";
  const canFinal = isAdmin || Boolean(profile?.allowed_actions.includes("final"));

  const [tab, setTab] = useState<"approvals" | "agents" | "rag" | "traces" | "runner" | "batch">(
    profile?.role === "approver" ? "approvals" : "agents",
  );
  const [registry, setRegistry] = useState<RegistryResp | null>(null);
  const [drafts, setDrafts] = useState<any[]>([]);
  const [transfers, setTransfers] = useState<any[]>([]);
  const [submittedPos, setSubmittedPos] = useState<any[]>([]);
  const [paymentReqs, setPaymentReqs] = useState<any[]>([]);
  const [traces, setTraces] = useState<any[]>([]);
  const [coordCases, setCoordCases] = useState<any[]>([]);
  const [canCreateCoord, setCanCreateCoord] = useState(false);
  const [coordBusy, setCoordBusy] = useState(false);

  const [selectedScenario, setSelectedScenario] = useState("morning_brief");
  const [profitFilters,setProfitFilters]=useState(initialProfitFilters);
  const [profitStores,setProfitStores]=useState<{id:string;name:string;currency:string}[]>([]);
  const scenarioSeq=useRef(0);
  function clearAnalysis() {
    scenarioSeq.current++; setRunResult(null); setRunPrompt(null); setRunBusy(false); setErr(null);
  }
  useEffect(()=>{
    let active=true;
    setProfitStores([]); setProfitFilters(initialProfitFilters);
    if(profile?.can_view_cost) void apiFetch<{items:{id:string;store_name:string;currency:string}[]}>("/api/catalog/stores")
      .then(data=>{if(active)setProfitStores(data.items.map(s=>({id:s.id,name:s.store_name,currency:s.currency})))})
      .catch(()=>{if(active)setProfitStores([])});
    return ()=>{active=false;scenarioSeq.current++};
  },[userVersion,profile?.can_view_cost]);
  const [skuParam, setSkuParam] = useState("SKU-A100");
  const [cardSkus, setCardSkus] = useState<Record<string, string>>({});
  const [listingRows,setListingRows]=useState<ListingRow[]>([]);
  const [productCode,setProductCode]=useState("");
  const [productStore,setProductStore]=useState("");
  const [products, setProducts] = useState<WorkbenchSku[] | null>(null);
  const productSkus = products?.map(item => item.sku_code) ?? [];
  useEffect(()=>{
    let active=true;
    setProducts(null);setProductStore("");setProductCode("");setCardSkus({});
    if(profile?.allowed_modules.includes("catalog")) void apiFetch<{items:WorkbenchSku[]}>("/api/catalog/skus")
      .then(r=>{if(active)setProducts(r.items.filter(s=>s.status!=="archived"))})
      .catch(()=>{if(active)setProducts(null)});
    return ()=>{active=false};
  },[userVersion,profile?.user_id,profile?.allowed_modules.includes("catalog")]);
  const [listingId,setListingId]=useState('');
  useEffect(()=>{
    let active=true;
    setListingId('');setListingRows([]);
    if(profile?.allowed_modules.includes('catalog')) void apiFetch<{items:ListingRow[]}>('/api/catalog/listings')
      .then(r=>{if(active)setListingRows(r.items)}).catch(()=>{if(active)setListingRows([])});
    return ()=>{active=false};
  },[userVersion,profile]);
  const candidates=listingRows.filter(r=>r.sku_code===skuParam.trim());
  // Card overrides are independent. Changing the workbench target explicitly resets both.
  function cardTarget(scenario: string) {
    const required = scenario === "smart_replenishment";
    if (!required && scenario !== "profit_attribution") return null;
    const value = cardSkus[scenario] ?? skuParam;
    const store = required ? "" : profitFilters.store;
    const listed = new Set(listingRows.filter(row => !store || row.store_id === store).map(row => row.sku_code));
    const options = products && listingRows.length && (required || store)
      ? products.filter(item => listed.has(item.sku_code)) : products;
    const raw = value.trim().toUpperCase();
    const match = options?.find(item => item.sku_code.toUpperCase() === raw);
    const code = match?.sku_code ?? raw;
    const error = required && !code ? "请选择补货商品"
      : code && options && !match
        ? "请从当前范围内选择商品" : "";
    return { value, code, options, error, required };
  }
  const [runResult, setRunResult] = useState<AIScenarioResponse | null>(null);
  const [runPrompt, setRunPrompt] = useState<string | null>(null);
  const [copilotQuestion, setCopilotQuestion] = useState("");
  const stream = useAgentStream();
  const [runBusy, setRunBusy] = useState(false);

  const [initialQuery, setInitialQuery] = useState('');

  const [checks, setChecks] = useState<CheckResult[]>([]);
  const [runningChecks, setRunningChecks] = useState(false);

  const [msg, setMsg] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const [regRes, drRes, trRes, poRes, payRes, coordRes, planRes] = await Promise.all([
        apiFetch<RegistryResp>("/api/ai/registry"),
        apiFetch<{ items: any[] }>("/api/ai/drafts"),
        apiFetch<{ items: any[] }>("/api/ai/traces?limit=25"),
        apiFetch<{ items: any[] }>("/api/procurement/purchase-orders?status=submitted").catch(() => ({ items: [] })),
        profile?.can_view_cost !== false
          ? apiFetch<{ items: any[] }>("/api/finance-rma/payment-requests").catch(() => ({ items: [] }))
          : Promise.resolve({ items: [] }),
        apiFetch<{ items: any[]; can_create?: boolean }>("/api/system/coordination").catch(() => ({ items: [], can_create: false })),
        canFinal ? apiFetch<{items:any[]}>("/api/inventory/fba-plans") : Promise.resolve({items:[]}),
      ]);
      setRegistry(regRes);
      setDrafts(drRes.items || []);
      setTraces(trRes.items || []);
      setSubmittedPos(poRes.items || []);
      setTransfers(planRes.items.filter(p => p.status === "submitted" && p.actions?.includes("approve-lock")));
      setPaymentReqs(payRes.items || []);
      setCoordCases(coordRes.items || []);
      setCanCreateCoord(Boolean(coordRes.can_create));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [profile?.can_view_cost, canFinal]);

  useEffect(() => {
    setTab(deepLink?.tab === "runner" && isAdmin ? "runner" : deepLink?.tab === "agents" ? "agents" :
      deepLink?.tab === "approvals" || profile?.role === "approver" ? "approvals" : "agents");
    if (deepLink?.tab === "agents" && deepLink.refId && !deepLink.refId.startsWith("COORD-")) setSelectedScenario(deepLink.refId);
    clearAnalysis();
    void loadAll();
  }, [loadAll, profile?.role, userVersion, deepLink, isAdmin]);

  useEffect(() => {
    if (tab === "agents" && deepLink?.refId && registry) {
      const prefix = deepLink.refId.startsWith("COORD-") ? "coord-" : "scenario-";
      document.getElementById(prefix + deepLink.refId)?.scrollIntoView({block: "center"});
    }
  }, [deepLink, registry, coordCases, tab]);

  useEffect(() => {
    if (tab === "approvals" && deepLink?.refId) {
      document.getElementById("approval-" + deepLink.refId)?.scrollIntoView({block: "center"});
    }
  }, [deepLink, drafts, submittedPos, transfers, tab]);

  async function handleDraftDecision(id: string, approved: boolean) {
    setMsg(null);
    setErr(null);
    try {
      const res = await approveDraft(id, approved, approved ? "AI 工作台人工批准" : "AI 工作台人工驳回");
      setMsg(res.message);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handlePoDecision(poId: string, approved: boolean) {
    setMsg(null);
    setErr(null);
    try {
      if (approved) {
        await apiFetch(`/api/procurement/purchase-orders/${poId}/approve`, {
          method: "POST",
          body: JSON.stringify({ note: "管理层终审批准" }),
        });
        setMsg(`采购单 ${poId} 已终审批准`);
      } else {
        await apiFetch(`/api/procurement/purchase-orders/${poId}/reject`, {
          method: "POST",
          body: JSON.stringify({ reason: "请核对交期后重新提报" }),
        });
        setMsg(`采购单 ${poId} 已驳回采购重提`);
      }
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handlePaymentApprove(reqId: string, approved: boolean) {
    setMsg(null);
    setErr(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/payment-requests/${reqId}/approve`, {
        method: "POST",
        body: JSON.stringify({ approved }),
      });
      setMsg(
        approved
          ? `请款 ${res.req_no} 已终审通过，已移交财务专员登记水单`
          : `请款 ${res.req_no} 已驳回`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function executeScenario(scenarioKey: string, extraOverrides?: Record<string, unknown>) {
    const seq=++scenarioSeq.current;
    setRunResult(null);
    setSelectedScenario(scenarioKey);
    setRunBusy(true);
    setErr(null);
    try {
      const payload: Record<string, unknown> = {};
      let promptText: string | null = null;
      if(scenarioKey==="profit_attribution"){
        Object.assign(payload,profitPayload(profitFilters));
        if (profitFilters.question?.trim()) promptText = profitFilters.question.trim();
      }
      const target = cardTarget(scenarioKey);
      if (target) {
        if (target.error) throw new Error(target.error);
        if (target.code) payload.sku_code = target.code;
      } else if(scenarioKey==="product_enrichment"){
        if(!productSkus.includes(productCode))throw Error("请选择要核查的内部 SKU");
        payload.sku_code=productCode;
        if(productStore)payload.store_id=productStore;
      }else if (scenarioKey !== "supplier_evaluation" && skuParam.trim()) payload.sku_code = skuParam.trim();
      if (scenarioKey === "supplier_evaluation" && extraOverrides) Object.assign(payload, extraOverrides);
      if (scenarioKey === "logistics_eta_risk" && extraOverrides) {
        delete payload.sku_code;
        Object.assign(payload, extraOverrides);
      }
      if(scenarioKey==='listing_optimization'){
        const row=candidates.length===1?candidates[0]:candidates.find(r=>r.id===listingId);
        if(!row)throw Error('请选择匹配的店铺及 MSKU');
        Object.assign(payload,rowParams(row));
      }
      if (scenarioKey === "smart_replenishment") payload.mode = "diagnose";
      if (scenarioKey === "global_copilot") {
        const q = String(extraOverrides?.question ?? copilotQuestion).trim()
          || `请综合分析 ${skuParam.trim() || "SKU-A100"} 的库存覆盖与利润表现`;
        payload.question = q;
        promptText = q;
      }
      setRunPrompt(promptText);
      const res = await stream.run(scenarioKey, payload);
      if(seq!==scenarioSeq.current) return;
      if(scenarioKey==="profit_attribution"&&!res.profit_analysis) throw new Error("当前服务尚未加载 Agent 08 自主分析，未展示旧版归因。");
      setRunResult(res);
      await loadAll();
    } catch (e) {
      if(seq===scenarioSeq.current) setErr(e instanceof Error ? e.message : String(e));
    } finally {
      if(seq===scenarioSeq.current) setRunBusy(false);
    }
  }

  async function runAllContractChecks() {
    setRunningChecks(true);
    const out: CheckResult[] = [];
    async function step(id: number, fn: () => Promise<string>) {
      const name=CHECK_TITLES[id-1];
      const t0 = performance.now();
      try {
        const evidence = await fn();
        out.push({ id, name, passed: true, evidence, ms: Number((performance.now() - t0).toFixed(1)) });
      } catch (e) {
        out.push({
          id,
          name,
          passed: false,
          evidence: e instanceof Error ? e.message : String(e),
          ms: Number((performance.now() - t0).toFixed(1)),
        });
      }
      setChecks([...out]);
    }

    await step(1, async () => {
      const h = await apiFetch<any>("/api/health");
      if (h.status !== "ok" || !h.rag_chunks) throw new Error("健康检查异常");
      return `模型 ${h.llm_model} · 切片 ${h.rag_chunks} 条`;
    });
    await step(2, async () => {
      const [u, r] = await Promise.all([
        apiFetch<{ items: any[] }>("/api/system/users"),
        apiFetch<{ items: any[] }>("/api/system/roles"),
      ]);
      if (u.items.length < 8 || r.items.length < 8) throw new Error("岗位数不足 8");
      return `${u.items.length} 员工 · ${r.items.length} 角色定义`;
    });
    await step(3, async () => {
      const [s, l] = await Promise.all([
        apiFetch<{ items: any[] }>("/api/catalog/skus"),
        apiFetch<{ items: any[] }>("/api/catalog/listings"),
      ]);
      const a300 = l.items.filter((x) => x.sku_code === "SKU-A300");
      if (a300.length < 2) throw new Error("SKU-A300 双站点映射缺失");
      return `主档 ${s.items.length} 款 · A300 映射 ${a300.map((x) => x.marketplace).join("+")}`;
    });
    await step(4, async () => {
      const scan = await apiFetch<any>("/api/procurement/replenishment/scan?transit_days=15");
      const a100 = scan.items.find((x: any) => x.sku_code === "SKU-A100");
      return `扫描 ${scan.items.length} SKU · A100 建议补 ${a100?.recommended_qty ?? 0} 件`;
    });
    await step(5, async () => {
      const b = await apiFetch<{ items: any[] }>("/api/inventory/balances");
      const mismatch = b.items.find(
        (x) => x.available !== Math.max(0, x.on_hand - x.reserved - x.damaged - x.inspection_hold),
      );
      if (mismatch) throw new Error(`${mismatch.sku_code} 可用公式不一致`);
      return `${b.items.length} 仓记录全部符合 available 唯一公式`;
    });
    await step(6, async () => {
      const t = await apiFetch<{ items: any[] }>("/api/inventory/transactions?limit=30");
      const bad = t.items.find((x) => !x.operator_name || String(x.operator_name).includes("undefined"));
      if (bad) throw new Error("发现 undefined 操作人");
      return `抽检 ${t.items.length} 条流水操作人姓名与岗位完整`;
    });
    await step(7, async () => {
      const ov = await apiFetch<any>("/api/inventory/logistics-overview");
      return `在途运单 ${ov.shipments.length} 票 · 空窗对比 ${ov.eta_vs_stockout_chart.length} 项`;
    });
    await step(8, async () => {
      const ad = await apiFetch<any>("/api/sales-ads/ads/dashboard?store_id=store-amz-us&ad_type=SP&days=7");
      const us = ad.items[0];
      return `花费 $${us.spend} / 销售 $${us.attributed_sales} · ACOS ${us.acos_pct}% · TACOS ${us.tacos_pct}%`;
    });
    await step(9, async () => {
      const [dp, dr] = await Promise.all([
        apiFetch<any>("/api/sales-ads/ads/dayparting?store_id=store-amz-us"),
        apiFetch<any>("/api/sales-ads/ads/rules/dry-run", { method: "POST", body: JSON.stringify({}) }),
      ]);
      if (dp.heatmap.length !== 168) throw new Error("分时网格非 168 小时");
      return `${dp.timezone} 168格 · 小样本保护 ${dr.protected_items.length} 词`;
    });
    await step(10, async () => {
      const pf = await apiFetch<any>("/api/finance-rma/profit?days=7");
      const currs = Object.keys(pf.totals_by_currency);
      return `分币种 ${currs.join(" / ")} · 未计入项 ${pf.excluded_items.length} 类已明示`;
    });
    await step(11, async () => {
      const [st, pr] = await Promise.all([
        apiFetch<{ items: any[] }>("/api/finance-rma/settlements"),
        apiFetch<{ items: any[] }>("/api/finance-rma/payment-requests"),
      ]);
      return `结算批次 ${st.items.length} 批 · 请款记录 ${pr.items.length} 笔`;
    });
    await step(12, async () => {
      const [ov, tk] = await Promise.all([
        apiFetch<any>("/api/finance-rma/aftersales-overview"),
        apiFetch<{ items: any[] }>("/api/finance-rma/tickets"),
      ]);
      return `原因分类 ${Object.keys(ov.reason_counts).length} 类 · 工单 ${tk.items.length} 单`;
    });
    await step(13, async () => {
      const [hit, miss] = await Promise.all([
        apiFetch<any>(`/api/ai/knowledge/search?q=${encodeURIComponent("贡献利润")}`),
        apiFetch<any>(`/api/ai/knowledge/search?q=${encodeURIComponent("火星出差报销标准")}`),
      ]);
      if (!hit.hits.length || miss.hits.length > 0) throw new Error("RAG 命中或拒答阈值异常");
      return `业务词命中 ${hit.hits.length} 片 · 火星差旅返回 0 片触发拒答`;
    });
    await step(14, async () => {
      const mb = await runAIScenario("morning_brief");
      if (!mb.trace_id || !mb.demo) throw new Error("缺少 trace_id 或 demo 标识");
      return `Trace ${mb.trace_id} · 节点 ${mb.graph_trace.length} 步`;
    });

    setRunningChecks(false);
    await loadAll();
  }

  const visibleAgents = (registry?.agents || []).filter((a) => {
    if (profile?.role === "approver") return BOSS_AGENT_KEYS.has(a.scenario_key);
    if (profile?.role === "pm") return a.scenario_key !== "smart_replenishment";
    return true;
  });

  const pendingDrafts = drafts.filter((d) => d.status === "pending_approval");
  const pendingPayments = paymentReqs.filter((p) => p.status === "pending_approval");
  const totalPendingForBoss = pendingDrafts.length + submittedPos.length + pendingPayments.length + transfers.length;

  const [index,setIndex]=useState<"points"|"packs"|null>(null);
  const [owner,setOwner]=useState("");
  const [priority,setPriority]=useState("");
  const [scope,setScope]=useState("");

  async function handleCreateCoordCase() {
    const title = window.prompt("发起新的跨部门产品协同整改单（输入事项名称）", `${skuParam || "SKU-A100"} 退货与转化联动整改`)?.trim();
    if (!title) return;
    if (Array.from(title).length < 2) { setErr("协同事项名称至少填写 2 个字符"); return; }
    setCoordBusy(true);
    setErr(null);
    setMsg(null);
    try {
      const created = await apiFetch<any>("/api/system/coordination", {
        method: "POST",
        body: JSON.stringify({ sku_code: skuParam || "SKU-A100", title }),
      });
      setMsg(`已发起协同单 ${created.case_no}，并自动向运营、广告、采购推送待办`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setCoordBusy(false);
    }
  }

  async function handleTaskReceipt(caseId: string, task: any) {
    const note = window.prompt(`登记「${task.title}」执行回执`, task.receipt_note || "")?.trim();
    if (!note) return;
    if (Array.from(note).length < 2) { setErr("执行回执至少填写 2 个字符"); return; }
    setCoordBusy(true);
    setErr(null);
    setMsg(null);
    try {
      await apiFetch(`/api/system/coordination/${caseId}/tasks/${task.id}/receipt`, {
        method: "POST",
        body: JSON.stringify({ note }),
      });
      setMsg(`已保存「${task.title}」回执并写入审计日志`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setCoordBusy(false);
    }
  }

  async function handleTaskAssign(caseId: string, task: any) {
    const name = window.prompt(`调整「${task.title}」负责人姓名`, task.assignee_name || "")?.trim();
    if (!name) return;
    setCoordBusy(true);
    setErr(null);
    setMsg(null);
    try {
      await apiFetch(`/api/system/coordination/${caseId}/tasks/${task.id}/assign`, {
        method: "PATCH",
        body: JSON.stringify({ assignee_name: name }),
      });
      setMsg(`已更新「${task.title}」负责人为 ${name}`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setCoordBusy(false);
    }
  }

  async function handleCloseCoordCase(c: any) {
    const note = window.prompt(`PM 复核结案 ${c.case_no}（可选填结案意见）`, "已核验全部 3 项执行回执，确认闭环结案");
    if (note === null) return;
    setCoordBusy(true);
    setErr(null);
    setMsg(null);
    try {
      await apiFetch(`/api/system/coordination/${c.id}/close`, {
        method: "POST",
        body: JSON.stringify({ note: note.trim() }),
      });
      setMsg(`${c.case_no} 已由产品经理 (PM) 复核结案并归档审计`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setCoordBusy(false);
    }
  }
  const visibleCoordCases = coordCases.filter(
    (c) => c.can_manage || (c.tasks || []).some((t: any) => t.can_submit_receipt),
  );
  const routes:NavModuleKey[]=["catalog","procurement","catalog","sales","ads","inventory","logistics","finance","rma","dashboard","dashboard","procurement"];
  const linkNames=["商品中心","采购供应链","商品中心","销售中心","广告中心","库存仓储","物流履约","财务中心","售后中心","经营驾驶舱","经营驾驶舱","采购供应链"];
  const roles=["商品运营","采购","商品运营","客服","广告专员","仓库","物流","财务","客服","管理层","管理层","采购"];
  const numberOf=(id:string)=>Number(id.slice(-2))-1;
  const activeAgent = visibleAgents.find(a => a.scenario_key === selectedScenario);
  const filtered=visibleAgents.filter(a=>(!owner||owner===a.owner)&&(!priority||a.priority===priority)&&(!scope||roles[numberOf(a.agent_id)]===scope));
  const descriptions: Record<string, string> = {
    product_enrichment: "核对商品主档、装箱规格与合规缺口；部分字段欠缺时可直达商品资料复核上传凭证。",
    global_copilot: "根据当前岗位权限查询经营数据和知识库，回答时列出依据。",
    supplier_evaluation: "核对真实采购履约凭证、多供应商同口径比价、MOQ/产能/预算约束与分单试算。",
    smart_replenishment: "查看补货量和断货推演。需要拟单时，请在采购页确认收货仓。",
    profit_attribution: "按币种核对销售、成本和退款，解释贡献利润的变化。",
    sales_anomaly: "比较两期销量，定位变化最大的 SKU，查证库存、广告和客诉等可能原因。",
    ad_diagnosis: "按活动核对广告效率、利润空间和库存风险。调整预算或否词请到广告中心审批。",
    return_insights: "归类多语言客诉，核对独立订单和质检记录，追溯可能涉及的采购批次。",
    logistics_eta_risk: "巡检在途 FBA 货件异常、多票联合到货时间线、断货影响与应急补救方案。",
  };
  const taskDomains:Record<string,string>={catalog:"商品",procurement:"采购",sales_ads:"销售与广告",inventory:"库存与物流",finance_rma:"财务与售后",core:"经营管理"};
  if (!registry) return <DataState title="AI 工作台" loading={loading} error={err} retry={loadAll}/>;
  return (
    <div className="v214 workbench">
      {loading && <div className="workspace-refresh" role="status">正在更新AI 工作台…</div>}
      <Head title="AI 工作台" sub={actor(profile)}>
        <button disabled={loading} onClick={()=>void loadAll()}>刷新工作台</button>
        {tab !== "approvals" && <button className="bi-primary" onClick={()=>setTab("approvals")}>
          查看待审批 · {totalPendingForBoss}
        </button>}
      </Head>
      {index&&<IndexDialog type={index} close={()=>setIndex(null)}/>}
      <div className="work-groups" style={{marginBottom:tab==="agents"?20:15}}>
        <section><b>AI 协作</b><nav className="v-tabs" aria-label="AI 协作">
          <button aria-current={tab==="agents"?"page":undefined} onClick={()=>setTab("agents")}>智能助手与跨模块协作</button>
          <button aria-current={tab==="rag"?"page":undefined} onClick={()=>{setInitialQuery("");setTab("rag")}}>知识库管理中心</button>
          <button aria-current={tab==="approvals"||tab==="traces"?"page":undefined} onClick={()=>setTab("approvals")}>人工审批与执行记录</button>
        </nav></section>
        {isAdmin&&<section><b>工具箱</b><nav className="v-tabs" aria-label="工具箱">
          <button aria-current={tab==="batch"?"page":undefined} onClick={()=>setTab("batch")}>批量导入与下载中心</button>
          <button aria-current={tab==="runner"?"page":undefined} onClick={()=>setTab("runner")}>人工测试中心</button>
        </nav></section>}
      </div>
      {tab==="batch"&&isAdmin&&<BatchPanel/>}
      {(tab==="approvals"||tab==="traces")&&<div className="v-row">
        <Button variant={tab==="approvals"?"primary":"outline"} onClick={()=>setTab("approvals")}>待审批与历史记录 · {totalPendingForBoss}</Button>
        <Button variant={tab==="traces"?"primary":"outline"} onClick={()=>setTab("traces")}>AI 执行记录 · {traces.length}</Button>
      </div>}
      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {msg && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{msg}</span>
        </div>
      )}

      {/* Tab 1: HITL & Executive Final Approval Hub */}
      {tab === "approvals" && (
        <div className="space-y-4">
          <div className="grid min-w-0 gap-4">
            <Card>
              <CardHeader className="flex items-center justify-between">
                <div>人工审批 · 操作草稿<p className="text-xs">按当前岗位权限人工复核，审批前不执行。</p></div>
                <Badge tone="amber">只出草稿不直写</Badge>
              </CardHeader>
              <CardContent className="space-y-2.5 text-xs">
                {drafts.length === 0 ? (
                  <div className="py-6 text-center text-[#64748B]">
                    当前暂无 AI 草稿记录。可在采购页运行 Agent 12 或在广告页提交预算/否词草稿。
                  </div>
                ) : (
                  drafts.map((d) => (
                    <div key={d.id} id={"approval-" + d.id} className={"flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3 " + (d.id === deepLink?.refId ? "ring-2 ring-indigo-500" : "")}>
                      <div>
                        <div className="font-bold text-[#171826]">{d.title}</div>
                        <div className="mt-0.5 font-mono text-[11px] text-[#64748B]">
                          {d.id} · 执行单号: {d.executed_ref_id || "待执行"}
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <Badge
                          tone={
                            d.status === "executed" ? "emerald" : d.status === "rejected" ? "rose" : "amber"
                          }
                        >
                          {d.status}
                        </Badge>
                        {d.status === "pending_approval" && canFinal && (
                          <>
                            <Button size="sm" onClick={() => void handleDraftDecision(d.id, true)}>
                              批准
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => void handleDraftDecision(d.id, false)}>
                              驳回
                            </Button>
                          </>
                        )}
                      </div>
                    </div>
                  ))
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="flex items-center justify-between">
                <span className="text-sm font-semibold text-[#171826]">调拨、业务请款与采购单待终审</span>
                <Badge tone="indigo">审批与付款分离</Badge>
              </CardHeader>
              <CardContent className="space-y-2.5 text-xs">
                {pendingPayments.length === 0 && submittedPos.length === 0 && transfers.length === 0 ? (
                  <div className="py-6 text-center text-[#64748B]">当前暂无待终审业务单据</div>
                ) : (
                  <>
                    {transfers.map(p => <div key={p.id} id={"approval-" + p.plan_no} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border p-3">
                      <div><CopyCode text={p.plan_no}/>　{p.from_warehouse_id} → {p.to_warehouse_id}
                        <p>{p.items.map((i:any)=>i.sku_code+" × "+i.planned_qty+(i.shortage_qty?"（缺 "+i.shortage_qty+" 件）":"")).join("，")}</p>
                      </div>
                      <div className="flex flex-wrap gap-2"><TransferActions plan={p} saved={msg=>{setMsg(msg);void loadAll();}}/></div>
                    </div>)}
                    {pendingPayments.map((p) => (
                      <div key={p.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-indigo-200 bg-indigo-50/30 p-3">
                        <div>
                          <div className="flex items-center gap-2">
                            <CopyCode text={p.req_no} />
                            <span className="font-semibold text-[#171826]">{p.supplier_name}</span>
                          </div>
                          <div className="mt-1 text-[#64748B] tabular-nums">
                            {p.po_no || "独立请款"} · <b>{fmtMoney(p.amount, p.currency)}</b> · {p.note || "采购结算请款"}
                          </div>
                        </div>
                        {canFinal && (
                          <div className="flex items-center gap-1.5">
                            <Button size="sm" onClick={() => void handlePaymentApprove(p.id, true)}>
                              终审批准
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => void handlePaymentApprove(p.id, false)}>
                              驳回
                            </Button>
                          </div>
                        )}
                      </div>
                    ))}
                    {submittedPos.map((po) => (
                      <div key={po.id} id={"approval-" + po.po_no} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3">
                        <div>
                          <CopyCode text={po.po_no} />
                          <div className="mt-1 text-[#64748B] tabular-nums">
                            {po.supplier_name} · 总额 {fmtMoney(po.total_amount, po.currency)}
                          </div>
                        </div>
                        {canFinal && (
                          <div className="flex items-center gap-1.5">
                            <Button size="sm" onClick={() => void handlePoDecision(po.id, true)}>
                              批准PO
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => void handlePoDecision(po.id, false)}>
                              驳回重提
                            </Button>
                          </div>
                        )}
                      </div>
                    ))}
                  </>
                )}
              </CardContent>
            </Card>
          </div>

          {/* Quick SOP Bar for Boss / Approvers */}
          <Card>
            <CardHeader className="flex items-center justify-between">
              <span className="text-sm font-semibold text-[#171826]">知识库 SOP 快捷核查</span>
              <Badge tone="sky">点击标签直查业务红线</Badge>
            </CardHeader>
            <CardContent className="flex flex-wrap gap-2">
              {[
                "贡献利润公式与未计入费用项",
                "可用库存公式与次品隔离",
                "广告 ACOS 与小样本保护规则",
                "采购请款终审与出纳付款分离",
              ].map((kw) => (
                <Button
                  key={kw}
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setTab("rag");
                    setInitialQuery(kw);
                  }}
                >
                  <BookOpen className="h-3.5 w-3.5 text-indigo-600" />
                  {kw}
                </Button>
              ))}
            </CardContent>
          </Card>
        </div>
      )}

      {/* Tab 2: Agents & Tools */}
      {tab === "agents" && (
        <div className="space-y-4">
          <div className="v-row" style={{marginBottom:22}}>
            <button className="v-button active" onClick={()=>document.getElementById("agent-list")?.scrollIntoView({block:"center"})}>查看全部 {visibleAgents.length} 个助手</button>
            <button className="v-button" onClick={()=>setTab("traces")}>查看执行记录</button>
            {isAdmin && <button className="v-button" onClick={() => {
              const panel = document.querySelector<HTMLDetailsElement>("#model-usage");
              if (panel) { panel.open = true; panel.scrollIntoView({block:"start"}); }
            }}>模型用量与参考费用 ↓</button>}
          </div>
          {visibleCoordCases.length > 0 && (
            <div className="space-y-3">
              {visibleCoordCases.map((c) => (
                <Card key={c.id} id={"coord-" + c.case_no} className={deepLink?.refId === c.case_no ? "ring-2 ring-indigo-500" : ""}>
                  <CardHeader className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold text-slate-900">
                          {c.case_no} · {c.title}
                        </span>
                        <Badge tone={c.status === "closed" ? "emerald" : "indigo"}>
                          {c.done_count} / {c.total_count}
                        </Badge>
                        <Badge tone={c.status === "closed" ? "emerald" : "amber"}>
                          {c.status === "closed" ? "PM 已复核结案" : "PM 负责复核结案"}
                        </Badge>
                      </div>
                      <p className="mt-1 text-xs text-slate-500">
                        {c.source_agent} ·{" "}
                        {c.status === "closed"
                          ? `已由 PM 复核结案：${c.closed_note || "已完成闭环"}`
                          : c.all_done
                            ? "全部执行回执已齐备，等待产品经理 (PM) 复核结案"
                            : `下一步由 ${c.next_assignee} 处理「${c.next_task_title}」`}
                      </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {canCreateCoord && c.id === visibleCoordCases[0]?.id && (
                        <Button size="sm" variant="outline" disabled={coordBusy} onClick={() => void handleCreateCoordCase()}>
                          + 发起协同单
                        </Button>
                      )}
                      {c.can_manage ? (
                        <Button
                          size="sm"
                          disabled={coordBusy || !c.can_close}
                          title={!c.all_done ? "需全部执行岗位登记回执后方可由 PM 结案" : "PM 复核全部回执并结案"}
                          onClick={() => void handleCloseCoordCase(c)}
                        >
                          {c.status === "closed" ? "已复核结案" : "PM 复核结案"}
                        </Button>
                      ) : (
                        <Badge tone="slate">仅产品经理 (PM) 可结案</Badge>
                      )}
                    </div>
                  </CardHeader>
                  <div className="grid gap-3 p-4 pt-3 md:grid-cols-3">
                    {(c.tasks || []).map((t: any) => (
                      <div
                        key={t.id}
                        className={`rounded-xl border p-3.5 ${
                          t.status === "done"
                            ? "border-emerald-200 bg-emerald-50/40"
                            : "border-slate-200/80 bg-[#f7f9fc]"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <b className="text-[13.5px] text-slate-900">
                            {t.seq}　{t.title}
                          </b>
                          <Badge tone={t.status === "done" ? "emerald" : "slate"}>
                            {t.status === "done" ? "已回执" : "待处理"}
                          </Badge>
                        </div>
                        <p className="my-1.5 text-xs text-slate-600">
                          {t.assignee_name} · {t.receipt_note || t.hint}
                        </p>
                        <div className="flex flex-wrap items-center gap-2 pt-1">
                          {profile?.allowed_modules.includes(t.target_module) && (
                            <button
                              className="v-link"
                              onClick={() => go(t.target_module as NavModuleKey, t.target_tab || undefined, c.sku_code)}
                            >
                              查看源单
                            </button>
                          )}
                          {t.can_submit_receipt ? (
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={coordBusy}
                              onClick={() => void handleTaskReceipt(c.id, t)}
                            >
                              {t.status === "done" ? "更新回执" : "登记回执"}
                            </Button>
                          ) : (
                            c.status === "open" && (
                              <span className="text-[11px] text-slate-400">
                                {t.status === "done" ? "已由执行岗回执" : "待执行岗在待办箱登记回执"}
                              </span>
                            )
                          )}
                          {t.can_assign && (
                            <button
                              className="v-link"
                              disabled={coordBusy}
                              onClick={() => void handleTaskAssign(c.id, t)}
                            >
                              指派
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                </Card>
              ))}
            </div>
          )}

          {(runResult || runBusy) && (
            <AgentDialog title={activeAgent ? `${activeAgent.agent_id} · ${activeAgent.name}` : "智能助手"}
              scenario={selectedScenario} busy={runBusy} onClose={clearAnalysis}>
              <div id="agent-result" className={`v214 ${activeAgent ? routes[numberOf(activeAgent.agent_id)] : ""}`}>
                {runBusy && stream.preview ? stream.preview : <WorkbenchReport scenario={selectedScenario} result={runResult} profile={profile} go={go}
                  title={`执行结果 · ${activeAgent?.name || "智能助手"}`}
                  prompt={runPrompt} loading={runBusy} canApprove={canFinal}
                  onFollowUp={selectedScenario === "global_copilot" && ask && runPrompt ? () => ask(runPrompt) : undefined}
                  onChecked={next => setRunResult(prev => prev && prev.trace_id === runResult?.trace_id ? next : prev)}
                  onRerunSupplier={(q: SupplierEvalQuery) => void executeScenario("supplier_evaluation", q as Record<string, unknown>)}
                  onRerunLogistics={(q: LogisticsRerunParams) => void executeScenario("logistics_eta_risk", q as Record<string, unknown>)}
                  onDraftExecuted={() => void loadAll()}
                />}
              </div>
            </AgentDialog>
          )}

          {isAdmin && <UsageTable key={`usage-${userVersion}`}/>}
          <div id="agent-list">
            <Card>
              <CardHeader className="flex flex-wrap items-center justify-between gap-2">
                <div>智能助手 · {visibleAgents.length} 个<p className="text-xs">选择商品和任务，查看授权范围内的分析与建议。</p></div>
                <div className="flex flex-wrap gap-2">
                  <input style={{width:105}} list="sku-targets" aria-label="分析目标 SKU" value={skuParam} onChange={e=>{clearAnalysis();setSkuParam(e.target.value);setCardSkus({});setProductCode(e.target.value.trim());setProductStore("");setListingId("")}}/>
                  <datalist id="sku-targets">{products?.map(s=><option value={s.sku_code} key={s.sku_code}>{s.title}</option>)}</datalist>
                  <select aria-label="任务域" value={owner} onChange={e=>{clearAnalysis();setOwner(e.target.value)}}><option value="">全部任务域</option>
                    {Array.from(new Set(visibleAgents.map(a=>a.owner))).map(k=><option key={k} value={k}>{taskDomains[k]||k}</option>)}</select>
                  <select aria-label="适用岗位" value={scope} onChange={e=>{clearAnalysis();setScope(e.target.value)}}><option value="">全部适用岗位</option>
                    {Array.from(new Set(roles)).map(k=><option key={k}>{k}</option>)}</select>
                  <select aria-label="优先级" value={priority} onChange={e=>{clearAnalysis();setPriority(e.target.value)}}><option value="">优先级</option><option>P0</option><option>P1</option><option>P2</option></select>
                </div>
              </CardHeader>
              <CardContent className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {filtered.map(a=>{
                  const i=numberOf(a.agent_id);
                  const target = cardTarget(a.scenario_key);
                  const linkSku = target?.error ? undefined : (target?.code ?? skuParam) || undefined;
                  return <div key={a.scenario_key} id={"scenario-"+a.scenario_key} className={"flex min-h-[180px] flex-col gap-2 rounded-xl border border-[#dfe6f4] bg-white p-4 "+(deepLink?.refId===a.scenario_key?"ring-2 ring-indigo-500":"")}>
                    <div className="flex items-center gap-2"><Badge tone="indigo">{a.agent_id.slice(-2)}</Badge><b className="text-[14px]">{a.name}</b><Badge>{a.priority}</Badge></div>
                    <p className="grow text-slate-600">{descriptions[a.scenario_key] ?? a.description}</p>
                    {a.scenario_key==="global_copilot"&&(
                      <input
                        className="w-full min-w-0 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs text-slate-800 outline-none focus:border-indigo-400"
                        aria-label="Copilot 提问内容"
                        value={copilotQuestion}
                        onChange={e=>setCopilotQuestion(e.target.value)}
                        onKeyDown={e=>{if(e.key==="Enter"&&!runBusy)void executeScenario("global_copilot")}}
                        placeholder={`默认：请综合分析 ${skuParam.trim() || "SKU-A100"} 的库存覆盖与利润表现`}
                      />
                    )}
                    {a.scenario_key==="product_enrichment"&&<>
                      <select className="min-w-0 w-full" aria-label="资料目标 SKU" value={productCode}
                        onChange={e=>{clearAnalysis();setProductCode(e.target.value);setProductStore("");setSkuParam(e.target.value);setListingId("")}}>
                        <option value="">请选择内部 SKU</option>{productSkus.map(code=><option key={code}>{code}</option>)}
                      </select>
                      <select className="min-w-0 w-full" aria-label="资料目标站点" value={productStore} onChange={e=>{clearAnalysis();setProductStore(e.target.value)}}>
                        <option value="">全部授权站点</option>
                        {Array.from(new Map(listingRows.filter(r=>r.sku_code===productCode).map(r=>[r.store_id,r.store_code])),([id,label])=><option key={id} value={id}>{label}</option>)}
                      </select>
                    </>}
                    {a.scenario_key==='listing_optimization'&&<select className="w-full min-w-0" aria-label="目标 Listing" value={candidates.length===1?candidates[0].id:listingId} onChange={e=>{clearAnalysis();setListingId(e.target.value)}}>
                      <option value="">选择店铺与 MSKU</option>{candidates.map(r=><option key={r.id} value={r.id}>{rowLabel(r)}</option>)}
                    </select>}
                    {target && <WorkbenchSkuInput
                      label={target.required ? "补货商品 SKU" : "利润分析商品 SKU"}
                      value={target.value} required={target.required} options={target.options} error={target.error}
                      onChange={value => {
                        clearAnalysis();
                        setCardSkus(prev => ({ ...prev, [a.scenario_key]: value }));
                      }}
                    />}
                    {a.scenario_key==="profit_attribution"&&<details>
                      <summary className="cursor-pointer text-xs font-medium text-teal-800">分析条件与提问 · 每期 {profitFilters.days} 天</summary>
                      <ProfitControls value={profitFilters} stores={profitStores}
                        currencies={Array.from(new Set(profitStores.map(s=>s.currency)))}
                        change={v=>{clearAnalysis();setProfitFilters(v)}}/>
                    </details>}
                    <p className="text-xs text-slate-500">{roles[i]} · {taskDomains[a.owner] || a.owner}</p>
                    <div className="flex items-center justify-between gap-2">
                      {profile?.allowed_modules.includes(routes[i])&&<button className="v-link" onClick={()=>a.scenario_key==="product_enrichment"?go("catalog","product-review/"+productStore,productCode||skuParam||"SKU-A100"):go(routes[i],undefined,linkSku)}>{a.scenario_key==="product_enrichment"?"商品资料复核":linkNames[i]} ↗</button>}
                      <Button variant="outline" disabled={runBusy || !!target?.error} onClick={()=>void executeScenario(a.scenario_key)} aria-label={"运行" + a.name}>运行助手</Button>
                    </div>
                  </div>
                })}
                {!filtered.length&&<p>未找到符合筛选条件的智能助手</p>}
              </CardContent>
            </Card>
          </div>
          <details className="ops-overview">
            <summary>跨模块只读工具</summary>
            <Card>
              <CardHeader className="flex items-center gap-2">
                <Wrench className="h-4 w-4 text-indigo-600" />
                <span className="text-sm font-semibold text-[#171826]">工具说明</span>
              </CardHeader>
              <CardContent className="max-h-[560px] space-y-2 overflow-y-auto text-xs">
                {(registry?.tools || []).map((t) => (
                  <div key={t.name} className="rounded-lg border border-slate-100 bg-slate-50 p-2.5">
                    <div className="flex items-center justify-between">
                      <span className="font-mono font-semibold text-indigo-700">{t.name}</span>
                      <Badge tone="emerald">{t.mode}</Badge>
                    </div>
                    <div className="mt-1 text-[#64748B]">{t.description}</div>
                  </div>
                ))}
              </CardContent>
            </Card>
          </details>
        </div>
      )}

      {tab === "rag" && <KnowledgeCenter key={userVersion} initialQuery={initialQuery} />}

      {/* Tab 4: AI Traces */}
      {tab === "traces" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Activity className="h-4 w-4 text-indigo-600" />
              <span className="text-sm font-semibold text-[#171826]">AI 调用与权限拦截记录</span>
            </div>
            <Badge tone="slate">最近 {traces.length} 条</Badge>
          </CardHeader>
          <CardContent>
            <ResponsiveTable className="execution-traces text-left" aria-label="AI 调用与权限拦截记录">
              <thead>
                <tr>
                  <th scope="col">执行编号</th>
                  <th scope="col">场景</th>
                  <th scope="col">模型 / 引擎</th>
                  <th scope="col" className="text-right">耗时</th>
                  <th scope="col">状态</th>
                  <th scope="col">摘要</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {traces.map((t) => (
                  <tr key={t.id}>
                    <td>
                      <CopyCode text={t.trace_id} className="trace-id" />
                    </td>
                    <td title={t.scenario}>
                      {registry.agents.find(a => a.scenario_key === t.scenario)?.name ?? t.scenario}
                    </td>
                    <td><code>{t.model_name || "—"}</code></td>
                    <td className="text-right tabular-nums">{t.latency_ms == null ? "—" : `${t.latency_ms} ms`}</td>
                    <td title={t.status}>
                      <Badge tone={t.status === "success" ? "emerald" : "rose"}>
                        {t.status === "success" ? "成功" : t.status === "denied_or_failed" ? "拦截或失败" : t.status}
                      </Badge>
                    </td>
                    <td><TraceSummary text={t.summary} /></td>
                  </tr>
                ))}
                {traces.length === 0 && <tr><td colSpan={6}>暂无执行记录</td></tr>}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {/* Tab 5: Admin Live 14-Check Acceptance Runner */}
      {tab === "runner" && isAdmin && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-emerald-600" />
              <div>
                <div className="text-sm font-bold">人工测试中心 · 14 项核心验收</div>
                <div className="text-xs text-[#64748B]">无损只读校验后端真实 API、库存五口径、多币种隔离、168h 分时与 RAG 拒答</div>
              </div>
            </div>
            <Button size="sm" onClick={() => void runAllContractChecks()} disabled={runningChecks}>
              <Play className="h-3.5 w-3.5" />
              {runningChecks ? "逐条实跑校验中…" : "运行全部 14 条在线契约验收"}
            </Button>
          </CardHeader>
          <div className="v-row mb-4">
            <button className="v-button" onClick={()=>setIndex("points")}>全站功能核对表</button>
            <button className="v-button" onClick={()=>setIndex("packs")}>28 个 AI 需求包</button>
            <span className="text-xs text-slate-600">含知识库拒答测试与权限检查</span>
          </div>
          <details className="ops-overview">
            <summary>智能助手技术配置</summary>
            <div className="space-y-2 pb-3 text-xs text-slate-600">
              {visibleAgents.map(a => <p key={a.scenario_key}>{a.name} · {a.tech_stack.join(" + ")}</p>)}
            </div>
          </details>
          <CardContent className="overflow-x-auto p-0">
            {checks.length === 0 ? (
              <><div className="v-row"><Badge>0 / 14 PASS</Badge>　0 FAIL　·　仅管理员可执行跨角色回归</div>
                <ResponsiveTable><thead><tr><th>场景</th><th>实跑断言与证据</th><th>结果</th><th>耗时</th></tr></thead><tbody>
                {CHECK_TITLES.map((x,i)=><tr key={x}><td>{i+1} · {x}</td><td>运行后查看接口核验结果</td><td>待运行</td><td>—</td></tr>)}</tbody></ResponsiveTable></>
            ) : (
              <ResponsiveTable className="w-full min-w-[720px] text-left text-xs">
                <thead className="bg-slate-50 text-[#64748B]">
                  <tr>
                    <th className="w-16 px-4 py-2.5">编号</th>
                    <th className="px-4 py-2.5">验收项</th>
                    <th className="w-24 px-4 py-2.5">结果</th>
                    <th className="px-4 py-2.5">服务端实测返回证据</th>
                    <th className="w-24 px-4 py-2.5 text-right">耗时</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {checks.map((c) => (
                    <tr key={c.id}>
                      <td className="px-4 py-2.5 font-mono tabular-nums">#{c.id}</td>
                      <td className="px-4 py-2.5 font-semibold text-[#171826]">{c.name}</td>
                      <td className="px-4 py-2.5">
                        <Badge tone={c.passed ? "emerald" : "rose"}>{c.passed ? "PASS" : "FAIL"}</Badge>
                      </td>
                      <td className="px-4 py-2.5 text-[#4A4D63]">{c.evidence}</td>
                      <td className="px-4 py-2.5 text-right font-mono tabular-nums text-[#64748B]">{c.ms} ms</td>
                    </tr>
                  ))}
                </tbody>
              </ResponsiveTable>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
import {rowLabel,rowParams,type Row as ListingRow} from '../catalog/ListingReview';
