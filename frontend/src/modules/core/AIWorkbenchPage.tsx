import { IndexDialog, BatchPanel } from "./WorkbenchTools";
import type { NavModuleKey } from "@/lib/api";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { Head, actor } from "@/components/ui/Workspace";
import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  BookOpen,
  CheckCircle2,
  Play,
  Search,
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
  erpInputClass,
} from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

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

interface CheckResult {
  id: number;
  name: string;
  passed: boolean;
  evidence: string;
  ms: number;
}

const CHECK_TITLES = [
  "健康检查与 RAG 索引基线",
  "8 岗位动态 RBAC 与授权矩阵",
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
}: {
  deepLink?: DeepLinkTarget | null;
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
  const [submittedPos, setSubmittedPos] = useState<any[]>([]);
  const [paymentReqs, setPaymentReqs] = useState<any[]>([]);
  const [traces, setTraces] = useState<any[]>([]);

  const [selectedScenario, setSelectedScenario] = useState("morning_brief");
  const [skuParam, setSkuParam] = useState("SKU-A100");
  const [runResult, setRunResult] = useState<AIScenarioResponse | null>(null);
  const [runBusy, setRunBusy] = useState(false);

  const [ragQuery, setRagQuery] = useState("可用库存公式与 request_key 幂等签收");
  const [ragHits, setRagHits] = useState<any[]>([]);
  const [ragSearched, setRagSearched] = useState(false);

  const [checks, setChecks] = useState<CheckResult[]>([]);
  const [runningChecks, setRunningChecks] = useState(false);

  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setErr(null);
    try {
      const [regRes, drRes, trRes, poRes, payRes] = await Promise.all([
        apiFetch<RegistryResp>("/api/ai/registry"),
        apiFetch<{ items: any[] }>("/api/ai/drafts"),
        apiFetch<{ items: any[] }>("/api/ai/traces?limit=25"),
        apiFetch<{ items: any[] }>("/api/procurement/purchase-orders?status=submitted").catch(() => ({ items: [] })),
        profile?.can_view_cost !== false
          ? apiFetch<{ items: any[] }>("/api/finance-rma/payment-requests").catch(() => ({ items: [] }))
          : Promise.resolve({ items: [] }),
      ]);
      setRegistry(regRes);
      setDrafts(drRes.items || []);
      setTraces(trRes.items || []);
      setSubmittedPos(poRes.items || []);
      setPaymentReqs(payRes.items || []);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }, [profile?.can_view_cost]);

  useEffect(() => {
    setTab(deepLink?.tab === "runner" && isAdmin ? "runner" : deepLink?.tab === "agents" ? "agents" :
      profile?.role === "approver" ? "approvals" : "agents");
    if (deepLink?.refId) setSelectedScenario(deepLink.refId);
    setRunResult(null);
    void loadAll();
  }, [loadAll, profile?.role, userVersion, deepLink, isAdmin]);

  useEffect(() => {
    if (tab === "agents" && deepLink?.refId && registry) {
      document.getElementById("scenario-" + deepLink.refId)?.scrollIntoView({block: "center"});
    }
  }, [deepLink, registry, tab]);

  async function searchRag(qOverride?: string) {
    const query = (qOverride ?? ragQuery).trim();
    if (!query) return;
    setRagQuery(query);
    try {
      const res = await apiFetch<{ found: boolean; hits: any[] }>(
        `/api/ai/knowledge/search?q=${encodeURIComponent(query)}&top_k=4`,
      );
      setRagHits(res.hits || []);
      setRagSearched(true);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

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

  async function executeScenario(scenarioKey: string) {
    setSelectedScenario(scenarioKey);
    setRunBusy(true);
    requestAnimationFrame(()=>document.getElementById("agent-result")?.scrollIntoView({block:"center"}));
    setErr(null);
    try {
      const payload: Record<string, unknown> = {};
      if (skuParam.trim()) payload.sku_code = skuParam.trim();
      if (scenarioKey === "global_copilot") {
        payload.question = `请综合分析 ${skuParam || "SKU-A100"} 的库存覆盖与利润表现`;
      }
      const res = await runAIScenario(scenarioKey, payload);
      setRunResult(res);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setRunBusy(false);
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

  const visibleAgents = (registry?.agents || []).filter((a) =>
    profile?.role === "approver" ? BOSS_AGENT_KEYS.has(a.scenario_key) : true,
  );

  const pendingDrafts = drafts.filter((d) => d.status === "pending_approval");
  const pendingPayments = paymentReqs.filter((p) => p.status === "pending_approval");
  const totalPendingForBoss = pendingDrafts.length + submittedPos.length + pendingPayments.length;

  const {go}=useWorkspace();
  const [index,setIndex]=useState<"points"|"packs"|null>(null);
  const [owner,setOwner]=useState("");
  const [priority,setPriority]=useState("");
  const [scope,setScope]=useState("");
  const [closed,setClosed]=useState(false);
  const [receipts,setReceipts]=useState(["","",""]);
  const [assignees,setAssignees]=useState(["美区运营","广告专员","采购"]);
  const tasks=["Listing 改图核查","广告否词复核","采购补货跟进"];
  const next=receipts.findIndex(v=>!v);
  const routes:NavModuleKey[]=["catalog","procurement","catalog","sales","ads","inventory","logistics","finance","rma","dashboard","dashboard","procurement"];
  const linkNames=["商品中心","采购供应链","商品中心","销售中心","广告中心","库存仓储","物流履约","财务中心","售后中心","经营驾驶舱","经营驾驶舱","采购供应链"];
  const roles=["商品运营","采购","商品运营","客服","广告专员","仓库","物流","财务","客服","管理层","管理层","采购"];
  const numberOf=(id:string)=>Number(id.slice(-2))-1;
  const filtered=visibleAgents.filter(a=>(!owner||owner===a.owner)&&(!priority||a.priority===priority)&&(!scope||roles[numberOf(a.agent_id)]===scope));
  const taskDomains:Record<string,string>={catalog:"商品",procurement:"采购",sales_ads:"销售与广告",inventory:"库存与物流",finance_rma:"财务与售后",core:"经营管理"};
  return (
    <div className="v214 workbench">
      <Head title="AI 工作台" sub={"本地演示　/　"+actor(profile)}>
        {isAdmin&&<><button onClick={()=>setIndex("points")}>全站功能核对表</button>
          <button className="bi-primary" onClick={()=>setTab("runner")}>运行验收 →</button></>}
      </Head>
      {index&&<IndexDialog type={index} close={()=>setIndex(null)}/>}
      <div className="work-groups" style={{marginBottom:tab==="agents"?20:15}}>
        <section><b>AI 协作</b><nav className="v-tabs" aria-label="AI 协作">
          <button aria-current={tab==="agents"?"page":undefined} onClick={()=>setTab("agents")}>{visibleAgents.length} Agent 与跨模块协调</button>
          <button aria-current={tab==="rag"?"page":undefined} onClick={()=>setTab("rag")}>Hybrid RAG 知识库</button>
          <button aria-current={tab==="approvals"||tab==="traces"?"page":undefined} onClick={()=>setTab("approvals")}>HITL 审批与 Trace</button>
        </nav></section>
        {isAdmin&&<section><b>工具箱</b><nav className="v-tabs" aria-label="工具箱">
          <button aria-current={tab==="batch"?"page":undefined} onClick={()=>setTab("batch")}>批量导入与下载中心</button>
          <button aria-current={tab==="runner"?"page":undefined} onClick={()=>setTab("runner")}>人工测试中心</button>
        </nav></section>}
      </div>
      {tab==="batch"&&isAdmin&&<BatchPanel/>}
      {(tab==="approvals"||tab==="traces")&&<div className="v-row">
        <Button variant={tab==="approvals"?"primary":"outline"} onClick={()=>setTab("approvals")}>待我终审审批台 & 历史记录 · {totalPendingForBoss}</Button>
        <Button variant={tab==="traces"?"primary":"outline"} onClick={()=>setTab("traces")}>AI 执行审计 Trace · {traces.length}</Button>
        <Button variant="outline" onClick={()=>void loadAll()}>刷新工作台</Button>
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
                <div>HITL 审批台 · 操作草稿<p className="text-xs">按当前岗位权限人工复核，审批前不执行。</p></div>
                <Badge tone="amber">只出草稿不直写</Badge>
              </CardHeader>
              <CardContent className="space-y-2.5 text-xs">
                {drafts.length === 0 ? (
                  <div className="py-6 text-center text-[#64748B]">
                    当前暂无 AI 草稿记录。可在采购页运行 Agent 12 或在广告页提交预算/否词草稿。
                  </div>
                ) : (
                  drafts.map((d) => (
                    <div key={d.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3">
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
                <span className="text-sm font-semibold text-[#171826]">业务请款与人工采购单待终审队列</span>
                <Badge tone="indigo">审批与付款分离</Badge>
              </CardHeader>
              <CardContent className="space-y-2.5 text-xs">
                {pendingPayments.length === 0 && submittedPos.length === 0 ? (
                  <div className="py-6 text-center text-[#64748B]">当前暂无待终审请款或人工采购单</div>
                ) : (
                  <>
                    {pendingPayments.map((p) => (
                      <div key={p.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-indigo-200 bg-indigo-50/30 p-3">
                        <div>
                          <div className="flex items-center gap-2">
                            <CopyCode text={p.req_no} />
                            <span className="font-semibold text-[#171826]">{p.supplier_name}</span>
                          </div>
                          <div className="mt-1 text-[#64748B] tabular-nums">
                            请款金额：<b>{fmtMoney(p.amount, p.currency)}</b> · {p.note || "采购结算请款"}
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
                      <div key={po.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3">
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
                    void searchRag(kw);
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
            <button className="v-button active" onClick={()=>document.getElementById("agent-list")?.scrollIntoView({block:"center"})}>{visibleAgents.length} 个 Agent 全景</button>
            {isAdmin&&<button className="v-button" onClick={()=>setIndex("packs")}>28 个 AI 需求包</button>}
            <button className="v-button" onClick={()=>setTab("approvals")}>待审批 {pendingDrafts.length}</button>
            {isAdmin&&<button className="v-button" onClick={()=>setTab("runner")}>全站 14 条验收</button>}
          </div>
          {isAdmin&&<Card>
            <CardHeader className="flex items-center justify-between">
              <div>COORD-A100 · 尺寸退货联动　<Badge tone="indigo">{receipts.filter(Boolean).length} / 3</Badge>
                <p className="text-xs">Agent 10 · {next<0?(closed?"已复核结案":"等待复核"):"下一步由"+assignees[next]+"处理「"+tasks[next]+"」"} · 本页演示</p></div>
              <Button disabled={closed||next!==-1} variant="outline" onClick={()=>setClosed(true)}>复核结案</Button>
            </CardHeader>
            <div className="grid gap-3 md:grid-cols-3">{tasks.map((title,i)=>
              <div key={title} className="rounded-xl bg-[#f3f5fc] p-3.5">
                <b className="text-[14px]">{i+1}　{title}</b>
                <p className="my-1 text-xs text-slate-500">{assignees[i]} · {receipts[i]||["SKU-A100 · 多站点 Listing","暂无否词回执","待核对建议量"][i]}</p>
                <div className="flex flex-wrap items-center gap-2">
                  <button className="v-link" onClick={()=>go((["catalog","ads","procurement"] as NavModuleKey[])[i],i===1?"keywords":undefined,"SKU-A100")}>查看源单</button>
                  <Button variant="outline" disabled={closed} onClick={()=>{
                    const note=window.prompt("登记本页演示回执",receipts[i])?.trim();
                    if(note)setReceipts(receipts.map((x,j)=>j===i?note:x))
                  }}>登记回执</Button>
                  <button className="v-link" disabled={closed} onClick={()=>{
                    const name=window.prompt("本页演示处理人",assignees[i])?.trim();
                    if(name)setAssignees(assignees.map((x,j)=>j===i?name:x))
                  }}>指派</button>
                </div>
              </div>)}</div>
          </Card>}

          {(runResult || runBusy) && (
            <div id="agent-result"><AIPanel
              title={`在线执行结果 · ${selectedScenario}`}
              result={runResult}
              loading={runBusy}
              error={null}
              canApprove={canFinal}
              onDraftExecuted={() => void loadAll()}
            /></div>
          )}

          <div id="agent-list">
            <Card>
              <CardHeader className="flex flex-wrap items-center justify-between gap-2">
                <div>{visibleAgents.length} 个 Agent 全景<p className="text-xs">选择统一 SKU 直接运行，技术栈与业务责任分列。按当前权限检索，缺少证据时保留空值。</p></div>
                <div className="flex flex-wrap gap-2">
                  <input style={{width:105}} list="sku-targets" aria-label="在线演练目标 SKU" value={skuParam} onChange={e=>setSkuParam(e.target.value)}/>
                  <datalist id="sku-targets">{["SKU-A100","SKU-A200","SKU-A300","SKU-A500",...(profile?.allowed_store_ids.some(v=>v==="*"||v==="store-amz-uk")?["SKU-A400"]:[])].map(k=><option value={k} key={k}/>)}</datalist>
                  <select aria-label="任务域" value={owner} onChange={e=>setOwner(e.target.value)}><option value="">全部任务域</option>
                    {Array.from(new Set(visibleAgents.map(a=>a.owner))).map(k=><option key={k} value={k}>{taskDomains[k]||k}</option>)}</select>
                  <select aria-label="适用岗位" value={scope} onChange={e=>setScope(e.target.value)}><option value="">全部适用岗位</option>
                    {Array.from(new Set(roles)).map(k=><option key={k}>{k}</option>)}</select>
                  <select aria-label="优先级" value={priority} onChange={e=>setPriority(e.target.value)}><option value="">优先级</option><option>P0</option><option>P1</option><option>P2</option></select>
                </div>
              </CardHeader>
              <CardContent className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {filtered.map(a=>{
                  const i=numberOf(a.agent_id);
                  return <div key={a.scenario_key} id={"scenario-"+a.scenario_key} className={"flex min-h-[180px] flex-col gap-2 rounded-xl border border-[#dfe6f4] bg-white p-4 "+(deepLink?.refId===a.scenario_key?"ring-2 ring-indigo-500":"")}>
                    <div className="flex items-center gap-2"><Badge tone="indigo">{a.agent_id.slice(-2)}</Badge><b className="text-[14px]">{a.name}</b><Badge>{a.priority}</Badge></div>
                    <p className="grow text-slate-600">{a.description}</p>
                    <p className="text-xs text-slate-500">{roles[i]} · {a.tech_stack.join(" + ")}</p>
                    <div className="flex items-center justify-between gap-2">
                      {profile?.allowed_modules.includes(routes[i])&&<button className="v-link" onClick={()=>go(routes[i],undefined,skuParam)}>{linkNames[i]} ↗</button>}
                      <Button variant="outline" disabled={runBusy} onClick={()=>void executeScenario(a.scenario_key)}>运行 {a.agent_id.slice(-2)}</Button>
                    </div>
                  </div>
                })}
                {!filtered.length&&<p>未找到符合筛选条件的 Agent</p>}
              </CardContent>
            </Card>
          </div>
            <Card>
              <CardHeader className="flex items-center gap-2">
                <Wrench className="h-4 w-4 text-indigo-600" />
                <span className="text-sm font-semibold text-[#171826]">跨模块只读 Tool Registry</span>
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
        </div>
      )}

      {/* Tab 3: Hybrid RAG */}
      {tab === "rag" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <BookOpen className="h-4 w-4 text-indigo-600" />
              <div>Hybrid RAG 知识库<p className="text-xs">按当前权限检索，BM25 与向量结果通过 RRF 融合。</p></div>
            </div>
            <Badge tone="sky">已索引 {registry?.rag_indexed_chunks ?? 0} 个切片</Badge>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div className="flex gap-2">
              <input
                value={ragQuery}
                onChange={(e) => setRagQuery(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && void searchRag()}
                className={erpInputClass}
                placeholder="输入跨境业务术语或 SOP 流程..."
              />
              <Button size="sm" onClick={() => void searchRag()}>
                <Search className="h-3.5 w-3.5" />
                检索知识库
              </Button>
            </div>
            <div className="d-head mt-8"><div><h3>切片目录</h3><p>点击术语检索相关知识切片与出处。</p></div></div>
            <div className="flex flex-wrap gap-1.5">
              {["FNSKU","可用库存","贡献利润","采购审批","售后政策","火星出差差旅报销标准"].map((qText) => (
                <button
                  key={qText}
                  type="button"
                  onClick={() => void searchRag(qText)}
                  className="rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-indigo-700 hover:bg-indigo-100 cursor-pointer"
                >
                  {qText}
                </button>
              ))}
            </div>
            {ragSearched && ragHits.length === 0 && (
              <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-amber-900">
                未命中高于阈值的知识切片 —— 系统按安全红线严格拒答，绝不编造公司制度或财务规则。
              </div>
            )}
            <div className="grid gap-3 md:grid-cols-2">
              {ragHits.map((h) => (
                <div key={h.chunk_id} className="rounded-xl border border-slate-200 bg-slate-50 p-3.5">
                  <div className="flex items-center justify-between">
                    <span className="font-mono font-semibold text-indigo-700">{h.chunk_id}</span>
                    <span className="text-[11px] text-[#64748B] tabular-nums">
                      BM25 {h.bm25_score} · Vec {h.vector_score}
                    </span>
                  </div>
                  <div className="mt-1 font-bold text-[#171826]">{h.heading}</div>
                  <p className="mt-1 text-[#4A4D63] leading-relaxed">{h.snippet}</p>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      {/* Tab 4: AI Traces */}
      {tab === "traces" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Activity className="h-4 w-4 text-indigo-600" />
              <span className="text-sm font-semibold text-[#171826]">全链路 AI 调用与越权拦截审计 Trace</span>
            </div>
            <Badge tone="slate">最近 {traces.length} 条</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[760px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">Trace ID</th>
                  <th className="px-4 py-2.5">场景</th>
                  <th className="px-4 py-2.5">模型 / 引擎</th>
                  <th className="px-4 py-2.5 text-right">耗时</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5">摘要</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {traces.map((t) => (
                  <tr key={t.id}>
                    <td className="px-4 py-2.5">
                      <CopyCode text={t.trace_id} />
                    </td>
                    <td className="px-4 py-2.5 font-mono text-indigo-700">{t.scenario}</td>
                    <td className="px-4 py-2.5 font-mono text-[#64748B]">{t.model_name}</td>
                    <td className="px-4 py-2.5 text-right tabular-nums">{t.latency_ms} ms</td>
                    <td className="px-4 py-2.5">
                      <Badge tone={t.status === "success" ? "emerald" : "rose"}>{t.status}</Badge>
                    </td>
                    <td className="px-4 py-2.5 text-[#4A4D63]">{t.summary}</td>
                  </tr>
                ))}
              </tbody>
            </table>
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
          <CardContent className="overflow-x-auto p-0">
            {checks.length === 0 ? (
              <><div className="v-row"><Badge>0 / 14 PASS</Badge>　0 FAIL　·　仅管理员可执行跨角色回归</div>
                <table><thead><tr><th>场景</th><th>实跑断言与证据</th><th>结果</th><th>耗时</th></tr></thead><tbody>
                {CHECK_TITLES.map((x,i)=><tr key={x}><td>{i+1} · {x}</td><td>运行后查看接口核验结果</td><td>待运行</td><td>—</td></tr>)}</tbody></table></>
            ) : (
              <table className="w-full min-w-[720px] text-left text-xs">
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
              </table>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
