import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Bot,
  ChevronDown,
  ChevronUp,
  Clock,
  Send,
  TrendingUp,
} from "lucide-react";
import {
  apiFetch,
  fmtMoney,
  fmtPct,
  runAIScenario,
  type AIScenarioResponse,
  type NavModuleKey,
  type UserProfile,
} from "@/lib/api";
import {
  AccessibleModal,
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CopyCode,
  CsvExportButton,
  PillSwitch,
  ScopePopover,
  SubTabs,
  erpInputClass,
} from "@/components/ui/primitives";
import { DualAxisTrendChart, HorizontalCompareChart } from "@/components/ui/charts";
import { AIPanel } from "@/components/ai/AIPanel";

import { BusinessOverview } from "./BusinessOverview";
import { ModelBuilder } from "./ModelBuilder";
import "./dashboard.css";

type BiTab = "models" | "overview" | "store_stats" | "targets" | "supply" | "bi_query" | "watermarks";

export interface ProfitResp {
  recent_range: string;
  formula: string;
  excluded_items: string[];
  notice: string;
  totals_by_currency: Record<
    string,
    {
      revenue: number;
      cogs: number;
      platform_fee: number;
      ad_spend: number;
      refund: number;
      contribution_profit: number;
    }
  >;
  items: {
    store_id: string;
    sku_code: string;
    sku_title: string;
    currency: string;
    revenue: number;
    cogs: number;
    platform_fee: number;
    ad_spend: number;
    refund: number;
    contribution_profit: number;
    contribution_margin_pct: number;
    revenue_delta: number;
    refund_delta: number;
    ad_spend_delta: number;
    profit_delta: number;
  }[];
}

export function DashboardPage({
  userVersion,
  profile,
  executiveView = false,
  onToggleExecutiveView,
  onOpenTodos,
  onAskCopilot,
  onNavigate,
}: {
  userVersion: number;
  profile?: UserProfile | null;
  executiveView?: boolean;
  onToggleExecutiveView: () => void;
  onOpenTodos?: () => void;
  onAskCopilot?: (prompt: string) => void;
  onNavigate?: (mod: NavModuleKey, tab?: string) => void;
}) {
  const [biTab, setBiTab] = useState<BiTab>("overview");
  const [profit, setProfit] = useState<ProfitResp | null>(null);
  const [adsDash, setAdsDash] = useState<any | null>(null);
  const [balances, setBalances] = useState<any[]>([]);
  const [settlements, setSettlements] = useState<any[]>([]);
  const [openTodos, setOpenTodos] = useState<number | null>(null);
  const [stockDate, setStockDate] = useState("");

  const [briefCollapsed, setBriefCollapsed] = useState(false);
  const [briefDay, setBriefDay] = useState<"today" | "yesterday">("today");
  const [scheduleTime, setScheduleTime] = useState("08:30");
  const [watermarkBannerOn, setWatermarkBannerOn] = useState(true);
  const [scheduleModalOpen, setScheduleModalOpen] = useState(false);

  const [brief, setBrief] = useState<AIScenarioResponse | null>(null);
  const [loadingBrief, setLoadingBrief] = useState(false);
  const [biQuestion, setBiQuestion] = useState("对比美国站 SKU-A100 与 SKU-A300 近 7 天的广告效率与库存覆盖天数");
  const [biAnswer, setBiAnswer] = useState<AIScenarioResponse | null>(null);
  const [biBusy, setBiBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canViewCost = profile?.can_view_cost ?? false;
  const isExecutive = profile?.role === "approver" || (profile?.role === "admin" && executiveView);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const tasks: Promise<any>[] = [
        apiFetch<any>("/api/inventory/balances"),
      ];
      const canAds = !profile || profile.allowed_modules.includes("ads");
      if (canAds) {
        tasks.push(apiFetch<any>("/api/sales-ads/ads/dashboard?days=7&ad_type=SP"));
      } else {
        tasks.push(Promise.resolve(null));
      }

      if (canViewCost) {
        tasks.push(
          apiFetch<ProfitResp>("/api/finance-rma/profit?days=7"),
          apiFetch<{ items: any[] }>("/api/finance-rma/settlements"),
          apiFetch<{ open_count: number }>("/api/system/todos"),
        );
      }

      const [balRes, adsRes, profRes, setRes, todoRes] = await Promise.all(tasks);
      setStockDate(balRes.as_of);
      setOpenTodos(todoRes?.open_count ?? null);
      setBalances(balRes?.items || []);
      setAdsDash(adsRes || null);
      if (canViewCost) {
        setProfit(profRes || null);
        setSettlements(setRes?.items || []);
      } else {
        setProfit(null);
        setSettlements([]);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [canViewCost, profile]);

  useEffect(() => {
    void loadData();
    setBrief(null);
    setBiAnswer(null);
  }, [loadData, userVersion]);

  async function triggerMorningBrief() {
    setBiTab("overview");
    setLoadingBrief(true);
    setError(null);
    try {
      const res = await runAIScenario("morning_brief");
      setBrief(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingBrief(false);
    }
  }

  async function runBiQuery(qText?: string) {
    const query = (qText ?? biQuestion).trim();
    if (!query) return;
    setBiQuestion(query);
    setBiBusy(true);
    try {
      const res = await apiFetch<AIScenarioResponse>("/api/ai/chat", {
        method: "POST",
        body: JSON.stringify({ question: query }),
      });
      setBiAnswer(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBiBusy(false);
    }
  }

  const usdTotals = profit?.totals_by_currency?.USD;
  const gbpTotals = profit?.totals_by_currency?.GBP;
  const fbaBalances = balances.filter((b) => String(b.warehouse_code || b.warehouse_id).toLowerCase().includes("fba"));
  const lowStockSkus = fbaBalances.filter(b => b.cover_days != null && b.cover_days < 7);
  const riskCount = new Set(lowStockSkus.map(b => b.sku_code)).size;
  const coverageCount = fbaBalances.filter(b => b.cover_days != null).length;
  const coverageText = !coverageCount ? "暂无可用销量样本" : lowStockSkus.length
    ? lowStockSkus.map(b => `${b.sku_code} 约 ${b.cover_days} 天`).join(" · ")
    : "有销量记录的 FBA 库存均可覆盖至少 7 天";
  const delayedBatch = settlements.find((s) => s.delay_hours > 0 || s.status === "delayed_pending");
  const delayText = delayedBatch
    ? `${delayedBatch.batch_no} 迟到 ${delayedBatch.delay_hours}h，利润按快照估算`
    : settlements.length ? "暂无延迟结算批次" : "暂无结算数据";

  const usDailySeries = (adsDash?.daily_series || []).filter((d: any) => d.currency === "USD");
  const trendPoints = usDailySeries.map((d: any) => ({
    label: d.date,
    barValue: Number(d.attributed_sales || 0),
    barSecondary: Number(d.spend || 0),
    lineValue: d.acos_pct !== null && d.acos_pct !== undefined ? Number(d.acos_pct) : null,
  }));

  const usAdSummary = (adsDash?.items || []).find((g: any) => g.currency === "USD");
  const [storeCurrency,filterCurrency]=useState("");
  const [targetForm,adjust]=useState<{store:string;amount:string;reason:string;currency:string}|null>(null);
  const [changes,setChanges]=useState<Record<string,{amount:number;reason:string}>>({});
  const [dimensions,setDimensions]=useState(["销售额","按站点原币","近 7 天","按店铺"]);
  const targets = [
    { store: "store-amz-us", currency: "USD", target: 8500 },
    { store: "store-amz-uk", currency: "GBP", target: 4200 },
  ].flatMap(({ store, currency, target }) => {
    const sales = adsDash?.items.find((g: any) =>
      g.store_id === store && g.currency === currency && g.attribution_window === "7d_click"
    )?.total_store_sales;
    if (sales == null) return [];
    const forecast = Math.round(sales / 7 * 31);
    return [{
      id: store, label: `${store} (${currency})`, subLabel: `月度目标 ${fmtMoney(target, currency)}`,
      primary: forecast, secondary: target, unit: ` ${currency}`,
      status: forecast >= target ? "ok" as const : "warn" as const,
      note: `预计达成率 ${fmtPct(forecast / target * 100)}`,
    }];
  });

  return (
    <div className={biTab==="overview"?"bi-desk":"bi-desk v214 d-bi"}>
      <div className="bi-head">
        <div>
          <div className="bi-heading">
            <h1>经营驾驶舱与 BI 分析</h1>
            <ScopePopover title="经营核算与多币种红线说明">
              <p>1. 严守原币种隔离核算：美国站 (USD) 与英国站 (GBP) 分列展示，严禁直接跨币相加。</p>
              <p>2. 贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款（未计入头程物流、长期仓储与人工管理费）。</p>
              <p>3. 结算单延迟期间标注数据水位提醒，不将缺失或迟到数据静默计为 0。</p>
              <p>4. 页首是演示基准日。订单、广告和库存同步时刻为原型示例。趋势按周快照分摊，环比来自同币种上周账本。</p>
              {profit && <p>本期账本日期为 {profit.recent_range}，金额取自当前演示库。</p>}
            </ScopePopover>
          </div>
          <p>2026-12-11 · Amazon 自营店铺 · 本地演示数据 · 分币种核算</p>
        </div>
        <div className="bi-actions">
          {canViewCost && <button className="bi-ai" onClick={triggerMorningBrief} disabled={loadingBrief}>
            ✦ Agent 11 {loadingBrief ? "生成中…" : "生成晨报"}
          </button>}
          {profile?.role === "admin" && <button className="bi-primary" onClick={() => {
            setBiTab("overview");
            onToggleExecutiveView();
          }}>{executiveView ? "退出管理层视角" : "管理层视角"}</button>}
          <details className="bi-more" onBlur={e => {
            if (!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open = false;
          }} onKeyDown={e => {
            if (e.key === "Escape") {
              e.currentTarget.open = false;
              e.currentTarget.querySelector("summary")?.focus();
            }
          }}>
            <summary>更多操作 <span>⌄</span></summary>
            <div onClick={e => e.currentTarget.closest("details")?.removeAttribute("open")}>
              {profile?.allowed_modules.includes("ai_workbench") &&
                <button onClick={() => onNavigate?.("ai_workbench","agents")}>{profile.role === "approver" ? 5 : 12} Agent 全景</button>}
              {profile?.role === "admin" && <button onClick={() => onNavigate?.("ai_workbench","runner")}>人工测试中心</button>}
              <button onClick={() => void loadData()} disabled={loading}>↻ 刷新检测</button>
              {profit && (
                <CsvExportButton
                  filename="dashboard_sku_profit.csv"
                  headers={["SKU", "名称", "币种", "收入", "COGS", "平台费", "广告费", "退款", "贡献利润", "环比变动"]}
                  rows={profit.items.map((r) => [
                    r.sku_code,
                    r.sku_title,
                    r.currency,
                    r.revenue,
                    r.cogs,
                    r.platform_fee,
                    r.ad_spend,
                    r.refund,
                    r.contribution_profit,
                    r.profit_delta,
                  ])}
                />
              )}
            </div>
          </details>
        </div>
      </div>
      <SubTabs
        ariaLabel="经营驾驶舱 BI 视图"
        active={biTab}
        onChange={setBiTab}
        tabs={[
          { key: "overview", label: "经营大屏与晨报分诊" },
          { key: "store_stats", label: "销售与产品店铺统计" },
          { key: "targets", label: "目标管理与达成预测" },
          { key: "supply", label: "库存补货与采购分析" },
          { key: "bi_query", label: "受控数据分析(BI问数)" },
          { key: "models", label: "关联模型与应用创作" },
          { key: "watermarks", label: "报表中心与数据水位" },
        ]}
      />

      {biTab === "overview" && !error && (stockDate || profit || adsDash) && (
        <div className="bi-water" title="演示同步时刻，点击查看数据水位">
          {[["订单", "09:42", 0], ["广告 7d_click", "09:30", 12], ["库存物流", "09:40", 2]].map(([label,time,age]) =>
            <button key={label} onClick={() => setBiTab("watermarks")}>{label} <b>● 正常</b> <strong>{time} PST</strong> · {age} min</button>)}
          {canViewCost && <button className={delayedBatch ? "bi-late" : ""} onClick={() => setBiTab("watermarks")}>
            亚马逊结算账单 <b>{delayedBatch ? "● 迟到 " + delayedBatch.delay_hours + "h 告警" : settlements.length ? "● 正常" : "暂无数据"}</b>
          </button>}
        </div>
      )}
      {biTab!=="overview"&&<div className="d-water">
        {["订单","广告 7d_click","库存物流",...(canViewCost?["亚马逊结算账单"]:[])].map((label,i)=><button key={label} className={i===3&&delayedBatch?"late":""} onClick={()=>setBiTab("watermarks")}>
          <span>{label}　<b>{i===3&&delayedBatch?"● 迟到 "+delayedBatch.delay_hours+"h 告警":"● 正常"}</b></span>
          <strong>{["09:42 PST · 0 min","09:30 PST · 12 min","09:40 PST · 2 min","2026-12-10 15:00 PST"][i]}</strong></button>)}
      </div>}
      {targetForm&&<AccessibleModal title={"调整目标 · "+targetForm.currency+" · 12 月销售目标"} onClose={()=>adjust(null)} footer={<>
        <Button variant="outline" onClick={()=>adjust(null)}>取消</Button>
        <Button disabled={!targetForm.reason.trim()||!(Number(targetForm.amount)>0)||!Number.isFinite(Number(targetForm.amount))}
          onClick={()=>{setChanges({...changes,[targetForm.store]:{amount:Number(targetForm.amount),reason:targetForm.reason}});adjust(null)}}>确认本页调整</Button></>}>
        <div className="grid gap-4"><div className="d-note">原版目标保留，累计完成不变。调整仅用于本页模拟预测。</div>
        <label><span>新目标 · {targetForm.currency}</span><input type="number" value={targetForm.amount} onChange={e=>adjust({...targetForm,amount:e.target.value})}/></label>
        <label><span>纠偏动作 / 调整依据</span><textarea value={targetForm.reason} onChange={e=>adjust({...targetForm,reason:e.target.value})}/></label></div>
      </AccessibleModal>}
      {isExecutive && biTab === "overview" && (
        <div className="mb-4 rounded-xl border border-indigo-200/90 bg-gradient-to-r from-[#F5F3FF] via-white to-indigo-50/40 shadow-2xs">
          {briefCollapsed ? (
            <div className="flex h-[42px] items-center justify-between gap-3 px-4 text-xs">
              <div className="flex min-w-0 items-center gap-2 truncate">
                <Badge tone="indigo">今日 {scheduleTime} 站内晨报</Badge>
                <span className="truncate font-medium text-[#171826]">
                  {coverageText} · {delayText}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setBriefCollapsed(false)}
                className="inline-flex shrink-0 items-center gap-1 font-semibold text-indigo-700 hover:underline cursor-pointer"
              >
                展开晨报 <ChevronDown className="h-3.5 w-3.5" />
              </button>
            </div>
          ) : (
            <div className="px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-indigo-100/80 pb-2">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-bold text-indigo-950">
                    {briefDay === "today" ? `今日 ${scheduleTime} 站内晨报 · 打开页面时更新` : "昨日 08:30 历史示例"}
                  </span>
                  {watermarkBannerOn && briefDay === "today" && delayedBatch && (
                    <Badge tone="amber">
                      {delayText}
                    </Badge>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setScheduleModalOpen(true)}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-[#64748B] hover:border-indigo-300 hover:text-indigo-700 cursor-pointer"
                  >
                    <Clock className="h-3 w-3" />
                    定时与历史
                  </button>
                  <button
                    type="button"
                    onClick={() => setBriefCollapsed(true)}
                    className="inline-flex items-center gap-1 text-xs font-medium text-[#64748B] hover:text-slate-900 cursor-pointer"
                  >
                    收起 <ChevronUp className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>

              <div className="mt-2.5 grid gap-3 lg:grid-cols-[1fr_auto] lg:items-center">
                {briefDay === "today" ? (
                  <ul className="space-y-1.5 text-xs leading-5 text-[#171826]">
                    <li className="flex items-start gap-2">
                      <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-rose-500" />
                      <span>
                        <b>FBA 库存覆盖</b> · {coverageText}。{riskCount > 0 && "请核对在途到仓时间，再决定是否调整广告预算。"}
                      </span>
                    </li>
                    <li className="flex items-start gap-2">
                      <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-amber-500" />
                      <span>
                        <b>近 7 天贡献利润</b> · {fmtMoney(usdTotals?.contribution_profit, "USD")} · {fmtMoney(gbpTotals?.contribution_profit, "GBP")}（{profit?.recent_range || "待加载"}）
                      </span>
                    </li>
                    <li className="flex items-start gap-2">
                      <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-emerald-500" />
                      <span>
                        <b>美国站 SP 广告</b> · 花费 {fmtMoney(usAdSummary?.spend)} · ACOS {fmtPct(usAdSummary?.acos_pct)} · ROAS {usAdSummary?.roas ?? "—"}（{adsDash?.date_range || "暂无报告"}）
                      </span>
                    </li>
                  </ul>
                ) : (
                  <ul className="space-y-1.5 text-xs leading-5 text-[#4A4D63]">
                    <li>· 昨日摘要：A100 可售覆盖 4.8 天，SP 广告花费上升 19%，已发出首次低库存预警。</li>
                    <li>· 昨日结算：英国站周结算已对平（GBP 0.00 差异），美国站周结算批次进入等待窗口。</li>
                    <li>· 昨日履约：美西头程货件 FBA-INB-20261204 海关查验顺延 2 天，已同步采购评估安全库存。</li>
                  </ul>
                )}

                <div className="flex flex-wrap items-center gap-2 lg:flex-col lg:items-stretch">
                  <Button size="sm" onClick={() => onOpenTodos?.()}>
                    查看待办 ({openTodos ?? "—"})
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      onAskCopilot?.("基于今日 08:30 晨报，请拆解 SKU-A100 利润下滑、广告零转化词和 FBA 断货风险的完整数据证据")
                    }
                  >
                    <Bot className="h-3.5 w-3.5 text-indigo-600" />
                    向 AI 追问晨报
                  </Button>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {error && (
        <div className="flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {biTab === "overview" && (
        <div className="space-y-4">
          {canViewCost && (loadingBrief || brief) && (
            <AIPanel
              title="Agent 11 · 每日经营诊断晨报（LangGraph 并行扇出-扇入）"
              result={brief}
              loading={loadingBrief}
              error={null}
            />
          )}

          {loading && !profit && !adsDash ? <p role="status">正在加载经营快照…</p> :
            <BusinessOverview profit={profit} advertising={adsDash} canViewCost={canViewCost}
              showStats={() => setBiTab("store_stats")}
              showProfit={() => profile?.allowed_modules.includes("finance") ? onNavigate?.("finance") : setBiTab("store_stats")} />}
          <div className="flex flex-wrap gap-3 text-xs">
            <Button variant="outline" size="sm" onClick={() => setBiTab("supply")}>FBA 库存预警 · {coverageText}</Button>
            {openTodos != null && <Button variant="outline" size="sm" onClick={onOpenTodos}>待办交接 · {openTodos}</Button>}
          </div>
          <details className="bi-detail">
            <summary>查看美国站 SP 广告趋势与 SKU 对比</summary>
            <div className="grid gap-4 lg:grid-cols-2">
              <Card>
                <CardHeader className="flex items-center justify-between">
                  <div>
                    <div className="text-sm font-semibold text-[#171826]">美国站 SP 广告归因销售 vs 花费与 ACOS 趋势</div>
                    <div className="text-xs text-[#64748B]">归因窗口 7d_click · 悬停柱体可核对单日数值</div>
                  </div>
                  <Badge tone="indigo">USD</Badge>
                </CardHeader>
                <CardContent>
                  <DualAxisTrendChart
                    data={trendPoints}
                    barLabel="归因销售额"
                    barSecondaryLabel="广告花费"
                    lineLabel="ACOS"
                    currency="USD"
                    rightMaxPreset={80}
                  />
                </CardContent>
              </Card>

              <Card>
                <CardHeader className="flex items-center justify-between">
                  <div>
                    <div className="text-sm font-semibold text-[#171826]">
                      {canViewCost ? "授权 SKU 近 7 天贡献利润对比（原币）" : "授权仓库 SKU 可售库存与在途对比"}
                    </div>
                    <div className="text-xs text-[#64748B]">
                      {canViewCost ? "按原币独立展示，突出负向环比异常款" : "available = on_hand - reserved - damaged - hold"}
                    </div>
                  </div>
                  <TrendingUp className="h-4 w-4 text-indigo-600" />
                </CardHeader>
                <CardContent>
                  {canViewCost && profit ? (
                    <HorizontalCompareChart
                      primaryLegend="本期贡献利润"
                      secondaryLegend="本期广告+退款损耗"
                      rows={profit.items.map((item) => ({
                        id: `${item.sku_code}-${item.currency}`,
                        label: `${item.sku_code} (${item.currency})`,
                        subLabel: item.sku_title,
                        primary: item.contribution_profit,
                        secondary: Number((item.ad_spend + item.refund).toFixed(2)),
                        unit: ` ${item.currency}`,
                        status: item.profit_delta < 0 ? "danger" : "ok",
                        note: item.profit_delta < 0 ? `环比 ${item.profit_delta.toFixed(2)}` : `+${item.profit_delta.toFixed(2)}`,
                      }))}
                    />
                  ) : (
                    <HorizontalCompareChart
                      primaryLegend="当前可用库存 (available)"
                      secondaryLegend="头程在途 (inbound)"
                      rows={balances.map((b) => ({
                        id: b.id,
                        label: `${b.sku_code} @ ${b.warehouse_code}`,
                        primary: b.available,
                        secondary: b.inbound,
                        unit: " 件",
                        status: b.available <= 20 ? "danger" : "ok",
                      }))}
                    />
                  )}
                </CardContent>
              </Card>
            </div>
          </details>

          {canViewCost && profit && (
            <Card>
              <CardHeader className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-sm font-semibold text-[#171826]">SKU 贡献利润环比监控（严格按店铺授权与原币展示）</span>
                <span className="text-xs text-[#64748B]">{profit.formula}</span>
              </CardHeader>
              <CardContent className="overflow-x-auto p-0">
                <table className="w-full min-w-[760px] text-left text-xs">
                  <thead className="bg-slate-50 text-[#64748B]">
                    <tr>
                      <th className="px-4 py-2.5">内部 SKU</th>
                      <th className="px-4 py-2.5">币种</th>
                      <th className="px-4 py-2.5 text-right">销售净收入</th>
                      <th className="px-4 py-2.5 text-right">COGS</th>
                      <th className="px-4 py-2.5 text-right">平台费</th>
                      <th className="px-4 py-2.5 text-right">广告费</th>
                      <th className="px-4 py-2.5 text-right">退款</th>
                      <th className="px-4 py-2.5 text-right">贡献利润</th>
                      <th className="px-4 py-2.5 text-right">环比变动</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {profit.items.map((row) => (
                      <tr key={`${row.sku_code}-${row.currency}`} className="hover:bg-slate-50/70">
                        <td className="px-4 py-2.5">
                          <CopyCode text={row.sku_code} />
                          <span className="ml-2 text-[#64748B]">{row.sku_title}</span>
                        </td>
                        <td className="px-4 py-2.5 font-mono">{row.currency}</td>
                        <td className="px-4 py-2.5 text-right tabular-nums">{row.revenue.toFixed(2)}</td>
                        <td className="px-4 py-2.5 text-right tabular-nums">{row.cogs.toFixed(2)}</td>
                        <td className="px-4 py-2.5 text-right tabular-nums">{row.platform_fee.toFixed(2)}</td>
                        <td className="px-4 py-2.5 text-right tabular-nums text-amber-700">{row.ad_spend.toFixed(2)}</td>
                        <td className="px-4 py-2.5 text-right tabular-nums text-rose-600">{row.refund.toFixed(2)}</td>
                        <td className="px-4 py-2.5 text-right font-bold text-[#171826] tabular-nums">
                          {row.contribution_profit.toFixed(2)}
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          <Badge tone={row.profit_delta < 0 ? "rose" : "emerald"}>
                            {row.profit_delta >= 0 ? `+${row.profit_delta.toFixed(2)}` : row.profit_delta.toFixed(2)}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {biTab === "store_stats" && (
        <>
          <div className="d-pad">
            <div className="d-head"><div><h3>销售总览 · 有效订单样本</h3><p>{adsDash?.date_range} · 以授权站点的销售和广告归因报告为准，按原币分列。</p></div>
              <label>站点 / 币种　<select value={storeCurrency} onChange={e=>filterCurrency(e.target.value)}><option value="">全部</option>{targets.map(t=><option key={t.id}>{t.unit.trim()}</option>)}</select></label></div>
            <div className="overflow-auto"><table><thead><tr><th>站点 / 币种</th><th>全店销售额</th><th>归因销售额</th><th>广告花费</th><th>ACOS</th><th>TACOS</th><th>ROAS</th></tr></thead>
              <tbody>{adsDash?.items.filter((g:any)=>!storeCurrency||storeCurrency===g.currency).map((g:any)=><tr key={g.store_id}><td>{g.store_id} / {g.currency}</td><td>{fmtMoney(g.total_store_sales,g.currency)}</td><td>{fmtMoney(g.attributed_sales,g.currency)}</td><td>{fmtMoney(g.spend,g.currency)}</td><td>{fmtPct(g.acos_pct)}</td><td>{fmtPct(g.tacos_pct,2)}</td><td>{g.roas??"—"}</td></tr>)}</tbody></table></div>
          </div>
          <div className="d-pad"><div className="d-head"><div><h3>商品与店铺统计</h3><p>按分仓库存关联内部 SKU，授权范围内独立查看。</p></div></div>
          <table><thead><tr><th>商品</th><th>仓库</th><th>可用</th><th>在途</th></tr></thead>
          <tbody>{balances.filter(b=>!storeCurrency||b.warehouse_code.includes(storeCurrency==="USD"?"US":"UK")).map(b=><tr key={b.sku_code+b.warehouse_code}><td>{b.sku_code}</td><td>{b.warehouse_code}</td><td>{b.available}</td><td>{b.inbound}</td></tr>)}</tbody></table></div>
        </>
      )}

      {biTab === "targets" && (
        <div className="pt-2.5">
          <div className="d-note mb-4">12 月目标独立于当期销售快照。按近 7 天日均销售额 × 31 天预测，调整值只在本页有效。</div>
          {targets.map(t=>{
            const change=changes[t.id],goal=change?.amount??t.secondary,c=t.unit.trim();
            return <div className="d-pad" key={t.id}>
              <div className="d-head"><div><h3>{c==="USD"?"US":"UK"} / {c} · 12 月销售目标</h3><p>{change?.reason||"月度目标基线 · "+fmtMoney(t.secondary,c)}</p></div>
              {profile?.role==="admin"&&<Button variant="outline" onClick={()=>adjust({store:t.id,amount:String(goal),currency:c,reason:""})}>调整目标</Button>}</div>
              <div className="d-stats">{[["目标",fmtMoney(goal,c)],["月末预测",fmtMoney(t.primary,c)],["预计达成率",fmtPct(t.primary/goal*100)],["预测缺口",fmtMoney(Math.max(0,goal-t.primary),c)]].map(([k,v])=><div key={k}>{k}<strong>{v}</strong></div>)}</div>
              <progress className="my-4 w-full accent-indigo-600" max={goal} value={t.primary}/>
              <div className="d-note">{t.primary>=goal?"预计达标":"未达目标 · 请核对广告效率与缺货风险"}</div>
            </div>
          })}
        </div>
      )}

      {biTab === "supply" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <div>分仓库存与批次库龄<p className="text-xs">授权仓库现存量、可用量与在途库存分开核算。</p></div>
            <Badge tone="indigo">available = on_hand - reserved - damaged - inspection_hold</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[720px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">SKU</th>
                  <th className="px-4 py-2.5">仓库</th>
                  <th className="px-4 py-2.5 text-right">现存 on_hand</th>
                  <th className="px-4 py-2.5 text-right">锁定 reserved</th>
                  <th className="px-4 py-2.5 text-right">待检 / 次品</th>
                  <th className="px-4 py-2.5 text-right">可用 available</th>
                  <th className="px-4 py-2.5 text-right">在途 inbound</th>
                  <th className="px-4 py-2.5 text-right">平均库龄</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {balances.map((b) => (
                  <tr key={b.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-2.5">
                      <CopyCode text={b.sku_code} />
                    </td>
                    <td className="px-4 py-2.5">{b.warehouse_code}</td>
                    <td className="px-4 py-2.5 text-right tabular-nums">{b.on_hand}</td>
                    <td className="px-4 py-2.5 text-right tabular-nums">{b.reserved}</td>
                    <td className="px-4 py-2.5 text-right tabular-nums">
                      {b.inspection_hold} / <span className="text-rose-600">{b.damaged}</span>
                    </td>
                    <td className="px-4 py-2.5 text-right font-bold text-indigo-700 tabular-nums">{b.available}</td>
                    <td className="px-4 py-2.5 text-right tabular-nums">{b.inbound}</td>
                    <td className="px-4 py-2.5 text-right">
                      <Badge tone={b.avg_age_days >= 90 ? "rose" : "slate"}>{b.avg_age_days} 天</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}

      {biTab === "bi_query" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <div>受控数据分析 · BI 问数<p className="text-xs">在已授权的业务域内查询，跨币种保持原币分列。</p></div>
            <Badge tone="indigo">Agent 10 只读工具编排</Badge>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-4 mb-4">{[["销售额","贡献利润","广告花费","可用库存"],["按站点原币",...targets.map(t=>t.unit.trim())],["近 7 天","昨日","本月"],["按店铺","按 SKU","按仓库"]].map((arr,i)=>
              <label key={i}>{["指标","站点 / 币种","时间范围","分组维度"][i]}<select className="mt-2 w-full" value={dimensions[i]} onChange={e=>{const values=dimensions.map((x,j)=>i===j?e.target.value:x);setDimensions(values);setBiQuestion(values.join(" · "))}}>{arr.map(v=><option key={v}>{v}</option>)}</select></label>)}</div>
            <div className="flex flex-wrap gap-1.5">
              {(!profile || profile.role === "admin" || profile.allowed_store_ids.includes("*") || profile.allowed_store_ids.includes("store-amz-uk")
                ? [
                    "对比美国站 SKU-A100 与 SKU-A300 近 7 天的广告效率与库存覆盖天数",
                    "把美国站 USD 和英国站 GBP 的销售收入直接加起来是多少？",
                    "查询英国站 SKU-A400 的库存和利润",
                  ]
                : [
                    "对比美国站 SKU-A100 与 SKU-A300 近 7 天的广告效率与库存覆盖天数",
                    "美西仓 SKU-A100 当前可用库存和在途各有多少件？",
                    "FNSKU 和 MSKU 的业务映射关系是什么？",
                  ]
              ).map((preset) => (
                <button
                  key={preset}
                  type="button"
                  onClick={() => void runBiQuery(preset)}
                  className="rounded-full border border-indigo-200 bg-indigo-50/60 px-2.5 py-1 text-xs text-indigo-700 hover:bg-indigo-100 cursor-pointer"
                >
                  {preset}
                </button>
              ))}
            </div>
            <div className="flex gap-2">
              <input
                value={biQuestion}
                onChange={(e) => setBiQuestion(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && void runBiQuery()}
                className={erpInputClass}
                placeholder="输入经营分析问题，系统自动校验店铺/成本权限..."
              />
              <Button onClick={() => void runBiQuery()} disabled={biBusy}>
                <Send className="h-3.5 w-3.5" />
                查询取证
              </Button>
            </div>
            <AIPanel title="BI 受控问数结果与取证链" result={biAnswer} loading={biBusy} error={null} />
          </CardContent>
        </Card>
      )}

      {biTab === "models" && profile && (
        <ModelBuilder profit={profit} ads={adsDash?.items ?? []} profile={profile} />
      )}

      {biTab === "watermarks" && (
        <Card>
          <div className="d-head"><div><h3>数据质量与 ETL 水位</h3><p>演示基准日 2026-12-11 · 原始报告时间与业务时间分别核对。</p></div></div>
          <div className="overflow-auto"><table><thead><tr><th>数据源</th><th>最后成功水位</th><th>延迟</th><th>状态</th><th>数据范围</th></tr></thead><tbody>
          {[["订单","09:42","0 min",stockDate],["广告 7d_click","09:30","12 min",adsDash?.date_range],["库存物流","09:40","2 min",stockDate],...(canViewCost?[["亚马逊结算账单","12-10 15:00",delayedBatch?delayedBatch.delay_hours+"h":"—",delayText]]:[])].map(([k,t,h,scope],i)=><tr key={k}><td>{k}</td><td>{t} PST</td><td>{h}</td><td><Badge tone={i===3&&delayedBatch?"amber":"emerald"}>{i===3&&delayedBatch?"告警":"正常"}</Badge></td><td>{scope||"待核"}</td></tr>)}
          </tbody></table></div>{canViewCost&&<p className="d-note mt-4">{delayText}</p>}
        </Card>
      )}

      {scheduleModalOpen && (
        <AccessibleModal footer={<>
<Button onClick={() => setScheduleModalOpen(false)}>完成设置</Button>
          </>}
          title="站内自动晨报 · 定时与历史归档"
          subtitle="演示时间仅用于本页显示，打开页面时更新摘要。历史为示例，不向外部推送。"
          onClose={() => setScheduleModalOpen(false)}
          maxWidth="max-w-md"
        >
          <div className="space-y-4 text-xs">
            <div className="space-y-1.5">
              <div className="font-semibold text-slate-700">切换晨报期次</div>
              <PillSwitch
                value={briefDay}
                onChange={setBriefDay}
                options={[
                  { key: "today", label: "今日晨报 (2026-12-11)" },
                  { key: "yesterday", label: "昨日历史 (2026-12-10)" },
                ]}
              />
            </div>

            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">站内晨报显示时间</span>
              <input
                type="time"
                value={scheduleTime}
                onChange={(e) => setScheduleTime(e.target.value || "08:30")}
                className={erpInputClass}
              />
            </label>

            <label className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50 p-3 cursor-pointer">
              <div>
                <div className="font-semibold text-slate-800">开启站内红线预警横幅</div>
                <div className="text-[11px] text-[#64748B]">结算账单迟到时在晨报上方高亮提示</div>
              </div>
              <input
                type="checkbox"
                checked={watermarkBannerOn}
                onChange={(e) => setWatermarkBannerOn(e.target.checked)}
              />
            </label>

            </div>
        </AccessibleModal>
      )}
    </div>
  );
}
