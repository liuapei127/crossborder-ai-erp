import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  Eye,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import {
  apiFetch,
  approveDraft,
  fmtMoney,
  fmtPct,
  runAIScenario,
  type AIScenarioResponse,
  type DeepLinkTarget,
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
  KpiCard,
  PillSwitch,
  ScopePopover,
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { DonutBreakdownChart, DualAxisTrendChart } from "@/components/ui/charts";
import { AIPanel } from "@/components/ai/AIPanel";

type AdsTab =
  | "dashboard"
  | "campaigns"
  | "keywords"
  | "dayparting"
  | "rules"
  | "assets"
  | "offsite"
  | "billing";

type KwSubPill = "keyword" | "search_term" | "expander";

export function AdsWorkspace({
  userVersion,
  profile,
  deepLink,
}: {
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  const canWriteAds = !profile || profile.role === "admin" || profile.allowed_actions.includes("ads");
  const canApproveDraft = profile?.allowed_actions.includes("final") && ["admin", "approver"].includes(profile.role);
  const canConfirmBilling = profile?.allowed_actions.includes("refund") && ["admin", "finance"].includes(profile.role);

  const [tab, setTab] = useState<AdsTab>("dashboard");
  const [storeId, setStoreId] = useState<string>("store-amz-us");
  const [adType, setAdType] = useState<"SP" | "SB" | "SD" | "ALL">("SP");
  const [days, setDays] = useState<7 | 14 | 30>(7);
  const [rightAxis, setRightAxis] = useState<"ACOS" | "TACOS">("ACOS");

  const [stores, setStores] = useState<any[]>([]);
  const [skus, setSkus] = useState<any[]>([]);
  const [listings, setListings] = useState<any[]>([]);
  const [dashData, setDashData] = useState<any | null>(null);
  const [campaigns, setCampaigns] = useState<any[]>([]);
  const [selectedCampId, setSelectedCampId] = useState<string>("cmp-a100");

  const [kwPill, setKwPill] = useState<KwSubPill>("keyword");
  const [kwSkuFilter, setKwSkuFilter] = useState<string>("");
  const [kwRows, setKwRows] = useState<any[]>([]);
  const [kwMissingMsg, setKwMissingMsg] = useState<string | null>(null);
  const [selectedKwIds, setSelectedKwIds] = useState<string[]>([]);
  const [expanderRows, setExpanderRows] = useState<any[]>([]);
  const [readonlyListing, setReadonlyListing] = useState<any | null>(null);

  const [daypartData, setDaypartData] = useState<any | null>(null);
  const [rules, setRules] = useState<any[]>([]);
  const [dryRunRes, setDryRunRes] = useState<any | null>(null);
  const [assetsData, setAssetsData] = useState<any | null>(null);
  const [offsiteData, setOffsiteData] = useState<any | null>(null);
  const [billingData, setBillingData] = useState<{ drafts: any[]; batches: any[] }>({ drafts: [], batches: [] });

  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [newCampOpen, setNewCampOpen] = useState(false);
  const [campForm, setCampForm] = useState({
    store_id: "store-amz-us",
    sku_id: "sku-a100",
    ad_type: "SB" as "SP" | "SB" | "SD",
    campaign_name: "SB-US-BrandStory-Q4",
    daily_budget: "30",
    bidding_strategy: "dynamic_down_only",
  });

  const [budgetModalCamp, setBudgetModalCamp] = useState<any | null>(null);
  const [newBudgetVal, setNewBudgetVal] = useState("42");
  const [budgetReason, setBudgetReason] = useState("FBA 低库存控流止损，待补货到仓后恢复");

  const [newAssetOpen, setNewAssetOpen] = useState(false);
  const [assetForm, setAssetForm] = useState({
    sku_id: "sku-a100",
    ad_type: "SB" as "SP" | "SB" | "SD",
    title: "桌面双层收纳高清实拍横版视频",
    version_label: "v1.1",
  });

  const [newOffsiteOpen, setNewOffsiteOpen] = useState(false);
  const [offsiteForm, setOffsiteForm] = useState({
    sku_id: "sku-a100",
    channel: "TikTok Shop" as "TikTok Shop" | "Meta" | "KOL",
    campaign_or_creator: "Creator-HomeSetup",
    attribution_code: "TT-DEC11",
    sample_status: "delivered",
    spend: "95",
    clicks: "210",
    attributed_sales: "318.50",
  });

  const loadBase = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const stRes = await apiFetch<{ items: any[] }>("/api/catalog/stores");
      const allowedStores = stRes.items || [];
      setStores(allowedStores);
      const effectiveStore =
        allowedStores.some((s) => s.id === storeId) ? storeId : allowedStores[0]?.id || "store-amz-us";
      if (effectiveStore !== storeId) setStoreId(effectiveStore);

      const [skuRes, lstRes, dRes, cRes, bRes] = await Promise.all([
        apiFetch<{ items: any[] }>("/api/catalog/skus").catch(() => ({ items: [] })),
        apiFetch<{ items: any[] }>(`/api/catalog/listings?store_id=${effectiveStore}`).catch(() => ({ items: [] })),
        apiFetch<any>(`/api/sales-ads/ads/dashboard?store_id=${effectiveStore}&ad_type=${adType}&days=${days}`),
        apiFetch<{ items: any[] }>(`/api/sales-ads/ads/campaigns?store_id=${effectiveStore}&ad_type=ALL`),
        apiFetch<{ drafts: any[]; batches: any[] }>(`/api/sales-ads/ads/billing?store_id=${effectiveStore}`),
      ]);
      setSkus(skuRes.items || []);
      setListings(lstRes.items || []);
      setDashData(dRes);
      setCampaigns(cRes.items || []);
      setSelectedCampId(id => cRes.items.some(c => c.id === id) ? id : cRes.items[0]?.id ?? "");
      setBillingData(bRes);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [adType, days, storeId]);

  const loadTabSpecific = useCallback(async () => {
    if (!storeId) return;
    try {
      if (tab === "keywords") {
        const qs = new URLSearchParams({ store_id: storeId });
        if (kwSkuFilter) qs.set("sku_code", kwSkuFilter);
        if (kwPill !== "expander") qs.set("term_type", kwPill);
        const [kRes, exRes] = await Promise.all([
          apiFetch<any>(`/api/sales-ads/ads/keywords?${qs.toString()}`),
          apiFetch<{ items: any[] }>(`/api/sales-ads/ads/keyword-expander?store_id=${storeId}`),
        ]);
        setKwRows(kRes.items || []);
        setKwMissingMsg(kRes.missing_search_term_report ? kRes.message : null);
        setExpanderRows(exRes.items || []);
      } else if (tab === "dayparting") {
        setDaypartData(await apiFetch<any>(`/api/sales-ads/ads/dayparting?store_id=${storeId}`));
      } else if (tab === "rules") {
        if (canWriteAds) {
          const rRes = await apiFetch<{ items: any[] }>("/api/sales-ads/ads/rules");
          setRules(rRes.items || []);
        }
        setDryRunRes(
          await apiFetch<any>("/api/sales-ads/ads/rules/dry-run", {
            method: "POST",
            body: JSON.stringify({ store_id: storeId, create_drafts: false }),
          }),
        );
      } else if (tab === "assets") {
        setAssetsData(await apiFetch<any>(`/api/sales-ads/ads/placements-assets?store_id=${storeId}&ad_type=ALL`));
      } else if (tab === "offsite") {
        setOffsiteData(await apiFetch<any>(`/api/sales-ads/ads/offsite?store_id=${storeId}`));
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }, [canWriteAds, kwPill, kwSkuFilter, storeId, tab]);

  useEffect(() => {
    setAiResult(null);
    void loadBase();
  }, [loadBase, userVersion]);

  useEffect(() => {
    void loadTabSpecific();
  }, [loadTabSpecific, userVersion]);

  useEffect(() => {
    if (!deepLink || deepLink.module !== "ads") return;
    if (deepLink.tab === "keywords") {
      setTab("keywords");
      setKwPill("search_term");
    } else if (deepLink.tab === "billing") {
      setTab("billing");
    }
  }, [deepLink]);

  async function runAdAgent() {
    setLoadingAi(true);
    setErr(null);
    try {
      setAiResult(await runAIScenario("ad_diagnosis", { store_id: storeId }));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  async function handleCreateCampaign() {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/sales-ads/ads/campaigns", {
        method: "POST",
        body: JSON.stringify({
          ...campForm,
          store_id: storeId,
          daily_budget: Number(campForm.daily_budget),
        }),
      });
      setNewCampOpen(false);
      setNotice(`已创建 ${res.campaign.ad_type} 广告活动 ${res.campaign.campaign_name}`);
      await loadBase();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleToggleCampaignStatus(c: any) {
    setErr(null);
    setNotice(null);
    try {
      const next = c.status === "enabled" ? "paused" : "enabled";
      await apiFetch(`/api/sales-ads/ads/campaigns/${c.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: next }),
      });
      setNotice(`活动 ${c.campaign_name} 已切换为 ${next}`);
      await loadBase();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleSubmitBudgetDraft() {
    if (!budgetModalCamp) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/sales-ads/ads/campaigns/${budgetModalCamp.id}/budget-draft`, {
        method: "POST",
        body: JSON.stringify({ new_budget: Number(newBudgetVal), reason: budgetReason }),
      });
      setBudgetModalCamp(null);
      setNotice(`已提交预算调整草稿 ${res.draft_id}，等待老板或管理员终审后生效`);
      await loadBase();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleSubmitNegativeDraft() {
    if (!selectedKwIds.length) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/sales-ads/ads/keywords/negative-draft", {
        method: "POST",
        body: JSON.stringify({ keyword_ids: selectedKwIds, reason: "7天高耗零转化搜索词止损否词" }),
      });
      setSelectedKwIds([]);
      setNotice(`已提交批量否词草稿 ${res.draft_id}，并推送终审交接箱`);
      await loadBase();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleBindDayparting(policyId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/sales-ads/ads/dayparting/bind-draft", {
        method: "POST",
        body: JSON.stringify({ campaign_id: selectedCampId, policy_id: policyId, store_id: storeId }),
      });
      setNotice(`已提交分时策略绑定草稿 ${res.draft_id}（活动 ${selectedCampId}）`);
      await loadBase();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleDryRun(createDrafts: boolean) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/sales-ads/ads/rules/dry-run", {
        method: "POST",
        body: JSON.stringify({ store_id: storeId, create_drafts: createDrafts }),
      });
      setDryRunRes(res);
      if (createDrafts) {
        setNotice(`已将 ${res.drafts?.length || 0} 条规则命中项生成待审批草稿，小样本词已自动跳过保护`);
        await loadBase();
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleToggleRule(r: any) {
    setErr(null);
    try {
      await apiFetch(`/api/sales-ads/ads/rules/${r.id}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: !r.enabled }),
      });
      await loadTabSpecific();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleCreateAsset() {
    setErr(null);
    setNotice(null);
    try {
      await apiFetch("/api/sales-ads/ads/assets", {
        method: "POST",
        body: JSON.stringify({ ...assetForm, store_id: storeId }),
      });
      setNewAssetOpen(false);
      setNotice("已登记新广告创意素材");
      await loadTabSpecific();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleCreateOffsite() {
    setErr(null);
    setNotice(null);
    try {
      await apiFetch("/api/sales-ads/ads/offsite", {
        method: "POST",
        body: JSON.stringify({
          store_id: storeId,
          sku_id: offsiteForm.sku_id,
          channel: offsiteForm.channel,
          campaign_or_creator: offsiteForm.campaign_or_creator,
          attribution_code: offsiteForm.attribution_code,
          sample_status: offsiteForm.sample_status,
          spend: Number(offsiteForm.spend),
          clicks: Number(offsiteForm.clicks),
          attributed_sales: Number(offsiteForm.attributed_sales),
        }),
      });
      setNewOffsiteOpen(false);
      setNotice("已新增站外推广与红人归因记录");
      await loadTabSpecific();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleDraftDecision(draftId: string, approved: boolean) {
    setErr(null);
    setNotice(null);
    try {
      const res = await approveDraft(draftId, approved, approved ? "广告治理审批通过" : "暂缓调整");
      setNotice(res.message);
      await loadBase();
      await loadTabSpecific();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleConfirmAdBatch(batchId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/sales-ads/ads/billing/${batchId}/confirm`, { method: "POST" });
      setNotice(`广告账单 ${res.batch.batch_no} 已对账确认（差异已核销说明，不篡改历史投放事实）`);
      await loadBase();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  const group = (dashData?.items || [])[0] || null;
  const currency = group?.currency || "USD";
  const dailySeries = (dashData?.daily_series || []).filter((d: any) => !group || d.currency === group.currency);

  const chartPoints = dailySeries.map((d: any) => ({
    label: d.date,
    barValue: Number(d.attributed_sales || 0),
    barSecondary: Number(d.spend || 0),
    lineValue:
      rightAxis === "ACOS"
        ? d.acos_pct !== null && d.acos_pct !== undefined
          ? Number(d.acos_pct)
          : null
        : d.tacos_pct !== null && d.tacos_pct !== undefined
          ? Number(d.tacos_pct)
          : null,
  }));

  const pendingDraftCount = billingData.drafts.filter((d) => d.status === "pending_approval").length;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-bold text-[#171826]">全链路广告中心（8 维治理工作台）</h1>
            <Badge tone="amber">演示数据</Badge>
            <ScopePopover title="广告指标聚合与防误判红线">
              <p>1. ACOS = SUM(spend) / SUM(attributed_sales)，ROAS = SUM(attributed_sales) / SUM(spend)，必须先按同店铺、同币种、同归因窗口聚合再求比。</p>
              <p>2. 小样本保护红线：点击不足 10 次的词禁止批量否词或自动降价。</p>
              <p>3. 广告预算、否词、分时绑定均只出 AIActionDraft 草稿，经终审批准后落库。</p>
            </ScopePopover>
          </div>
          <p className="mt-1 text-xs text-[#64748B]">
            覆盖 SP/SB/SD 投放总览、库存联动规则、三胶囊词表、168 小时分时热力图、素材库、站外归因与账单对账
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="选择广告店铺"
            value={storeId}
            onChange={(e) => {
              setStoreId(e.target.value);
              setKwSkuFilter("");
              setSelectedKwIds([]);
              setKwRows([]);
              setCampaigns([]);
              setDaypartData(null);
              setBillingData({ drafts: [], batches: [] });
              setNotice(null);
            }}
            className={erpSelectClass}
          >
            {stores.map((s) => (
              <option key={s.id} value={s.id}>
                {s.store_code} ({s.marketplace} · {s.currency})
              </option>
            ))}
          </select>

          <select
            aria-label="选择广告类型"
            value={adType}
            onChange={(e) => setAdType(e.target.value as "SP" | "SB" | "SD" | "ALL")}
            className={erpSelectClass}
          >
            <option value="SP">SP 商品推广</option>
            <option value="SB">SB 品牌推广</option>
            <option value="SD">SD 展示型推广</option>
            <option value="ALL">全类型汇总 (ALL)</option>
          </select>

          <select
            aria-label="统计周期"
            value={days}
            onChange={(e) => setDays(Number(e.target.value) as 7 | 14 | 30)}
            className={erpSelectClass}
          >
            <option value={7}>近 7 天 (7d_click)</option>
            <option value={14}>近 14 天</option>
            <option value={30}>近 30 天</option>
          </select>

          <CsvExportButton
            filename="ads_campaigns.csv"
            headers={["活动名称", "类型", "SKU", "日预算", "花费", "归因销售额", "ACOS(%)", "ROAS", "FBA可售天数"]}
            rows={campaigns.map((c) => [
              c.campaign_name,
              c.ad_type,
              c.sku_code,
              c.daily_budget,
              c.spend,
              c.attributed_sales,
              c.acos_pct,
              c.roas,
              c.fba_cover_days,
            ])}
          />

          <Button size="sm" onClick={() => void runAdAgent()} disabled={loadingAi}>
            <Sparkles className="h-3.5 w-3.5" />
            运行 Agent 05 · 广告投放诊断
          </Button>
        </div>
      </div>

      {(aiResult || loadingAi) && (
        <AIPanel title="Agent 05 · 广告词效与库存联动诊断" result={aiResult} loading={loadingAi} error={null} />
      )}

      <SubTabs
        active={tab}
        onChange={setTab}
        ariaLabel="广告中心 8 页签"
        tabs={[
          { key: "dashboard", label: "投放总览与趋势" },
          { key: "campaigns", label: "广告活动管理", badge: campaigns.length },
          { key: "keywords", label: "关键词与搜索词" },
          { key: "dayparting", label: "分时策略 (168h)" },
          { key: "rules", label: "自动化规则引擎" },
          { key: "assets", label: "广告位与创意素材" },
          { key: "offsite", label: "站外推广与红人" },
          {
            key: "billing",
            label: "账单对账与草稿审批",
            badge: pendingDraftCount || undefined,
            alert: pendingDraftCount > 0,
          },
        ]}
      />

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {tab === "dashboard" && (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <KpiCard
              label="广告总花费 (Spend)"
              value={group ? fmtMoney(group.spend, currency) : "—"}
              sub={dashData?.date_range || "—"}
              badge={`${adType} · ${group?.attribution_window || "7d_click"}`}
              badgeTone="indigo"
            />
            <KpiCard
              label="广告归因销售额 (Sales)"
              value={group ? fmtMoney(group.attributed_sales, currency) : "—"}
              sub={`广告出单 ${group?.orders ?? 0} 单`}
              badge={currency}
              badgeTone="sky"
            />
            <KpiCard
              label="综合 ACOS"
              value={group ? fmtPct(group.acos_pct) : "—"}
              sub="SUM(spend) / SUM(attributed_sales)"
              badge={group && (group.acos_pct ?? 0) > 40 ? "高于40%警戒线" : "健康区间"}
              badgeTone={group && (group.acos_pct ?? 0) > 40 ? "rose" : "emerald"}
              accent={group && (group.acos_pct ?? 0) > 40 ? "rose" : "emerald"}
            />
            <KpiCard
              label="综合 TACOS（占全店销售比）"
              value={group ? fmtPct(group.tacos_pct, 2) : "—"}
              sub={group ? `自然销售额 ${fmtMoney(group.organic_sales, currency)}` : "—"}
              badge="自然流协同"
              badgeTone="emerald"
            />
          </div>

          {/* V2.14 §四.4: 6-Column Equal Grid Secondary Metrics Bar with Fine Vertical Dividers */}
          <Card>
            <CardContent className="grid grid-cols-2 divide-y divide-slate-100 p-0 text-xs sm:grid-cols-3 sm:divide-y-0 lg:grid-cols-6 lg:divide-x">
              {[
                { k: "ROAS (投产比)", v: group?.roas !== null && group?.roas !== undefined ? String(group.roas) : "—" },
                { k: "CPC (单次点击成本)", v: group?.cpc !== null && group?.cpc !== undefined ? fmtMoney(group.cpc, currency) : "—" },
                { k: "CTR (点击率)", v: fmtPct(group?.ctr_pct, 2) },
                { k: "CVR (广告转化率)", v: fmtPct(group?.cvr_pct, 2) },
                { k: "CPA (单均获客成本)", v: group?.cpa !== null && group?.cpa !== undefined ? fmtMoney(group.cpa, currency) : "—" },
                { k: "全店总销售额", v: group ? fmtMoney(group.total_store_sales, currency) : "—" },
              ].map((m) => (
                <div key={m.k} className="px-4 py-3">
                  <div className="text-[11px] text-[#64748B]">{m.k}</div>
                  <div className="mt-1 text-sm font-bold text-[#171826] tabular-nums">{m.v}</div>
                </div>
              ))}
            </CardContent>
          </Card>

          {/* V2.14 §四.5: Dual-Axis Trend Chart with Right-Axis ACOS (0-60%) / TACOS (0-3%) Toggle */}
          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-sm font-semibold text-[#171826]">投放效率趋势（双轴联动 · 支持小数值 TACOS 独立放大刻度）</div>
                <div className="text-xs text-[#64748B]">
                  右轴支持在 ACOS（基准 0–60%）与 TACOS（基准 0–3%，超范围自动扩轴）间独立切换
                </div>
              </div>
              <PillSwitch
                ariaLabel="趋势图右轴指标切换"
                value={rightAxis}
                onChange={setRightAxis}
                options={[
                  { key: "ACOS", label: "右轴：ACOS (0–60%)" },
                  { key: "TACOS", label: "右轴：TACOS (0–3%)" },
                ]}
              />
            </CardHeader>
            <CardContent>
              <DualAxisTrendChart
                data={chartPoints}
                barLabel="归因销售额"
                barSecondaryLabel="广告花费"
                lineLabel={rightAxis}
                currency={currency}
                rightMaxPreset={rightAxis === "ACOS" ? 60 : 3}
              />
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "campaigns" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold text-[#171826]">广告活动列表（SP / SB / SD · 实时联动 FBA 可售覆盖天数）</div>
              <div className="text-xs text-[#64748B]">点击行切换当前选中活动；预算变更进入人工审批草稿队列</div>
            </div>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" onClick={() => void loadBase()} disabled={loading}>
                <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
                刷新
              </Button>
              {canWriteAds && (
                <Button size="sm" onClick={() => setNewCampOpen(true)}>
                  <Plus className="h-3.5 w-3.5" />
                  新建广告活动
                </Button>
              )}
            </div>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[880px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">活动名称</th>
                  <th className="px-4 py-2.5">类型 / SKU</th>
                  <th className="px-4 py-2.5 text-right">当前日预算</th>
                  <th className="px-4 py-2.5 text-right">7天花费 / 销售</th>
                  <th className="px-4 py-2.5 text-right">ACOS / ROAS</th>
                  <th className="px-4 py-2.5 text-right">FBA 可售覆盖</th>
                  <th className="px-4 py-2.5">状态 / 分时</th>
                  {canWriteAds && <th className="px-4 py-2.5 text-right">治理操作</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {campaigns.map((c) => {
                  const isSelected = c.id === selectedCampId;
                  return (
                    <tr
                      key={`${c.id}-${c.attribution_window}`}
                      onClick={() => setSelectedCampId(c.id)}
                      className={`cursor-pointer transition ${
                        isSelected ? "border-l-[3px] border-l-indigo-600 bg-indigo-50/70" : "hover:bg-slate-50/70"
                      }`}
                    >
                      <td className="px-4 py-3 font-semibold text-[#171826]">{c.campaign_name}</td>
                      <td className="px-4 py-3">
                        <Badge tone="indigo">{c.ad_type}</Badge>
                        <span className="ml-1.5 font-mono font-semibold text-slate-700">{c.sku_code}</span>
                      </td>
                      <td className="px-4 py-3 text-right font-semibold tabular-nums">
                        {fmtMoney(c.daily_budget, c.currency)}
                      </td>
                      <td className="px-4 py-3 text-right tabular-nums">
                        {fmtMoney(c.spend, c.currency)} / {fmtMoney(c.attributed_sales, c.currency)}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <Badge tone={c.is_anomalous ? "rose" : "emerald"}>
                          {fmtPct(c.acos_pct)} · {c.roas ?? "—"}
                        </Badge>
                      </td>
                      <td className="px-4 py-3 text-right tabular-nums">
                        <span className={c.low_stock_risk ? "font-bold text-rose-600" : "font-medium text-slate-800"}>
                          {c.fba_cover_days !== null ? `${c.fba_cover_days} 天` : "—"}
                        </span>
                        {c.low_stock_risk && <div className="text-[10px] text-rose-600">低库存防冲断</div>}
                      </td>
                      <td className="px-4 py-3">
                        <Badge tone={c.status === "enabled" ? "emerald" : "slate"}>{c.status}</Badge>
                        {c.dayparting_policy_id && (
                          <div className="mt-1 text-[10px] text-indigo-700">已绑分时: {c.dayparting_policy_id}</div>
                        )}
                      </td>
                      {canWriteAds && (
                        <td className="px-4 py-3 text-right" onClick={(e) => e.stopPropagation()}>
                          <div className="inline-flex items-center gap-1.5">
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => {
                                setBudgetModalCamp(c);
                                setNewBudgetVal(String(Math.max(10, Math.round(c.daily_budget * 0.7))));
                              }}
                            >
                              调预算草稿
                            </Button>
                            <Button size="sm" variant="ghost" onClick={() => void handleToggleCampaignStatus(c)}>
                              {c.status === "enabled" ? "暂停" : "启用"}
                            </Button>
                          </div>
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}

      {/* V2.14 §四.4: 3-Pill Switcher for Keywords & Search Terms */}
      {tab === "keywords" && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <PillSwitch
              ariaLabel="关键词与拓词切换"
              value={kwPill}
              onChange={(v) => {
                setKwPill(v);
                setSelectedKwIds([]);
              }}
              options={[
                { key: "keyword", label: "投放关键词竞价" },
                { key: "search_term", label: "买家搜索词报告" },
                { key: "expander", label: "跨源拓词工具", count: expanderRows.length },
              ]}
            />

            <div className="flex flex-wrap items-center gap-2">
              <select
                aria-label="按 SKU 过滤词表"
                value={kwSkuFilter}
                onChange={(e) => {
                  setKwSkuFilter(e.target.value);
                  setSelectedKwIds([]);
                }}
                className={erpSelectClass}
              >
                <option value="">全部授权 SKU</option>
                {skus.map((s) => (
                  <option key={s.id} value={s.sku_code}>
                    {s.sku_code}
                  </option>
                ))}
              </select>

              {kwPill === "search_term" && canWriteAds && (
                <Button
                  size="sm"
                  disabled={selectedKwIds.length === 0}
                  onClick={() => void handleSubmitNegativeDraft()}
                >
                  提交批量否词草稿 ({selectedKwIds.length})
                </Button>
              )}
            </div>
          </div>

          {kwMissingMsg && (
            <div className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
              <ShieldAlert className="h-4 w-4 shrink-0 text-amber-600" />
              <span>{kwMissingMsg}</span>
            </div>
          )}

          {kwPill !== "expander" ? (
            <Card>
              <CardHeader className="flex items-center justify-between">
                <span className="text-sm font-semibold text-[#171826]">
                  {kwPill === "keyword" ? "投放关键词竞价与样本状态" : "买家真实搜索词报告（勾选烧钱词提交否词审批）"}
                </span>
                <Badge tone="amber">点击 &lt; 10 次触发小样本保护</Badge>
              </CardHeader>
              <CardContent className="overflow-x-auto p-0">
                <table className="w-full min-w-[780px] text-left text-xs">
                  <thead className="bg-slate-50 text-[#64748B]">
                    <tr>
                      {kwPill === "search_term" && canWriteAds && <th className="w-10 px-4 py-2.5">选</th>}
                      <th className="px-4 py-2.5">词项 / 匹配方式</th>
                      <th className="px-4 py-2.5">关联 SKU</th>
                      <th className="px-4 py-2.5 text-right">出价 Bid</th>
                      <th className="px-4 py-2.5 text-right">点击 Clicks</th>
                      <th className="px-4 py-2.5 text-right">花费 Spend</th>
                      <th className="px-4 py-2.5 text-right">订单 / 归因销售</th>
                      <th className="px-4 py-2.5">样本与否词状态</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {kwRows.map((k) => {
                      const checked = selectedKwIds.includes(k.id);
                      const protectedSmall = k.sample_status === "small_sample_protected";
                      return (
                        <tr key={k.id} className="hover:bg-slate-50/70">
                          {kwPill === "search_term" && canWriteAds && (
                            <td className="px-4 py-2.5">
                              <input
                                type="checkbox"
                                checked={checked}
                                disabled={k.status === "negated"}
                                onChange={(e) =>
                                  setSelectedKwIds((prev) =>
                                    e.target.checked ? [...prev, k.id] : prev.filter((x) => x !== k.id),
                                  )
                                }
                              />
                            </td>
                          )}
                          <td className="px-4 py-2.5">
                            <span className="font-mono font-semibold text-[#171826]">{k.keyword_text}</span>
                            <Badge tone="slate" className="ml-2">
                              {k.match_type}
                            </Badge>
                          </td>
                          <td className="px-4 py-2.5 font-mono">{k.sku_code}</td>
                          <td className="px-4 py-2.5 text-right tabular-nums">{fmtMoney(k.bid, k.currency)}</td>
                          <td className="px-4 py-2.5 text-right tabular-nums">{k.clicks}</td>
                          <td className="px-4 py-2.5 text-right font-semibold text-rose-600 tabular-nums">
                            {fmtMoney(k.spend, k.currency)}
                          </td>
                          <td className="px-4 py-2.5 text-right tabular-nums">
                            {k.orders} 单 / {fmtMoney(k.attributed_sales, k.currency)}
                          </td>
                          <td className="px-4 py-2.5">
                            {k.status === "negated" ? (
                              <Badge tone="rose">已否词生效</Badge>
                            ) : protectedSmall ? (
                              <Badge tone="amber">小样本保护 (&lt;10次)</Badge>
                            ) : k.orders === 0 && k.spend >= 30 ? (
                              <Badge tone="rose">高耗零转化建议否词</Badge>
                            ) : (
                              <Badge tone="emerald">样本充足正常</Badge>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </CardContent>
            </Card>
          ) : (
            <Card>
              <CardHeader className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-sm font-semibold text-[#171826]">跨源拓词候选池（自动提取授权站点 Listing 标题/五点/后台词）</span>
                <div className="flex flex-wrap gap-1.5">
                  {listings.map((l) => (
                    <Button key={l.id} size="sm" variant="outline" onClick={() => setReadonlyListing(l)}>
                      <Eye className="h-3.5 w-3.5" />
                      只读查看 {l.sku_code} Listing
                    </Button>
                  ))}
                </div>
              </CardHeader>
              <CardContent className="flex flex-wrap gap-2">
                {expanderRows.slice(0, 48).map((item, idx) => (
                  <div
                    key={`${item.listing_id}-${item.source}-${item.keyword_text}-${idx}`}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs"
                  >
                    <span className="font-mono font-semibold text-indigo-700">{item.keyword_text}</span>
                    <span className="text-[10px] text-[#64748B]">
                      {item.sku_code} · {item.source}
                    </span>
                  </div>
                ))}
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {tab === "dayparting" && daypartData && (
        <div className="space-y-4">
          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-sm font-semibold text-[#171826]">7 × 24（168 小时）站点本地时区转化热力图</div>
                <div className="text-xs text-[#64748B]">
                  站点时区：<b className="font-mono text-indigo-700">{daypartData.timezone}</b> · 高转化晚高峰 18:00–22:00 深色标记
                </div>
              </div>
              <Badge tone="sky">168 小时完整网格</Badge>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <div className="min-w-[680px] space-y-1.5 text-[11px]">
                <div className="grid grid-cols-[48px_repeat(24,1fr)] gap-1 text-center text-[#64748B] tabular-nums">
                  <span>星期</span>
                  {Array.from({ length: 24 }, (_, h) => (
                    <span key={h}>{h}</span>
                  ))}
                </div>
                {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((day) => {
                  const cells = (daypartData.heatmap || []).filter((x: any) => x.day === day);
                  return (
                    <div key={day} className="grid grid-cols-[48px_repeat(24,1fr)] items-center gap-1">
                      <span className="font-mono font-semibold text-slate-700">{day}</span>
                      {cells.map((cell: any) => {
                        const cvr = Number(cell.cvr_pct || 0);
                        const bg =
                          cvr >= 10
                            ? "bg-indigo-600 text-white"
                            : cvr >= 7
                              ? "bg-indigo-300 text-indigo-950"
                              : "bg-indigo-50 text-slate-600";
                        return (
                          <div
                            key={cell.hour}
                            title={`${day} ${cell.hour}:00 · 花费 ${daypartData.currency} ${cell.spend} · CVR ${cell.cvr_pct}%`}
                            className={`h-6 rounded-xs flex items-center justify-center text-[9px] tabular-nums ${bg}`}
                          >
                            {Math.round(cvr)}
                          </div>
                        );
                      })}
                    </div>
                  );
                })}
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-semibold text-[#171826]">可选分时竞价策略（提交绑定草稿）</span>
              <div className="flex items-center gap-2 text-xs">
                <span className="text-[#64748B]">绑定目标活动:</span>
                <select
                  value={selectedCampId}
                  onChange={(e) => setSelectedCampId(e.target.value)}
                  className={erpSelectClass}
                >
                  {campaigns.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.campaign_name}
                    </option>
                  ))}
                </select>
              </div>
            </CardHeader>
            <CardContent className="space-y-2.5 text-xs">
              {(daypartData.policies || []).map((p: any) => (
                <div key={p.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 p-3.5">
                  <div>
                    <div className="font-bold text-[#171826]">{p.name}</div>
                    <div className="mt-1 text-[#64748B]">
                      时区 {p.timezone} · 预计周省费用 <b>{fmtMoney(p.est_weekly_saving, p.currency)}</b>
                    </div>
                  </div>
                  {canWriteAds && (
                    <Button size="sm" onClick={() => void handleBindDayparting(p.id)}>
                      提交绑定策略草稿
                    </Button>
                  )}
                </div>
              ))}
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "rules" && (
        <div className="space-y-4">
          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-sm font-semibold text-[#171826]">库存与投产联动自动化规则引擎</div>
                <div className="text-xs text-[#64748B]">试跑仅评估命中与小样本保护项；生成草稿后仍由人工终审拍板</div>
              </div>
              <div className="flex items-center gap-2">
                <Button size="sm" variant="outline" onClick={() => void handleDryRun(false)}>
                  <Play className="h-3.5 w-3.5" />
                  规则试跑 (Dry-Run)
                </Button>
                {canWriteAds && (
                  <Button size="sm" onClick={() => void handleDryRun(true)}>
                    一键生成待批草稿
                  </Button>
                )}
              </div>
            </CardHeader>
            {rules.length > 0 && (
              <CardContent className="grid gap-2.5 md:grid-cols-2 text-xs">
                {rules.map((r) => (
                  <div key={r.id} className="flex items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50/60 p-3">
                    <div>
                      <div className="flex items-center gap-1.5">
                        <span className="font-mono font-bold text-indigo-700">{r.rule_code}</span>
                        <span className="font-semibold text-[#171826]">{r.name}</span>
                      </div>
                      <div className="mt-1 text-[#64748B]">{r.condition_text}</div>
                    </div>
                    {canWriteAds && (
                      <Button size="sm" variant="outline" onClick={() => void handleToggleRule(r)}>
                        {r.enabled ? "已启用" : "已停用"}
                      </Button>
                    )}
                  </div>
                ))}
              </CardContent>
            )}
          </Card>

          {dryRunRes && (
            <div className="grid gap-4 lg:grid-cols-2">
              <Card>
                <CardHeader>
                  <span className="text-sm font-semibold text-[#171826]">
                    试跑命中建议 ({dryRunRes.hits?.length || 0} 条)
                  </span>
                </CardHeader>
                <CardContent className="space-y-2 text-xs">
                  {(dryRunRes.hits || []).map((h: any, idx: number) => (
                    <div key={idx} className="rounded-lg border border-indigo-200 bg-indigo-50/40 p-3">
                      <div className="flex items-center justify-between">
                        <span className="font-mono font-bold text-indigo-800">{h.rule_code}</span>
                        <Badge tone="indigo">{h.sku_code}</Badge>
                      </div>
                      <div className="mt-1 text-slate-700">
                        {h.keyword_text
                          ? `搜索词「${h.keyword_text}」花费 ${fmtMoney(h.spend, h.currency)} · 0 单 → 建议否词`
                          : `活动 ${h.campaign_name} 预算 ${fmtMoney(h.daily_budget, h.currency)} → 建议调至 ${fmtMoney(h.new_budget, h.currency)}（可售 ${h.cover_used_days} 天）`}
                      </div>
                    </div>
                  ))}
                </CardContent>
              </Card>

              <Card>
                <CardHeader>
                  <span className="text-sm font-semibold text-[#171826]">
                    小样本保护自动跳过 ({dryRunRes.protected_items?.length || 0} 条)
                  </span>
                </CardHeader>
                <CardContent className="space-y-2 text-xs">
                  {(dryRunRes.protected_items || []).map((p: any, idx: number) => (
                    <div key={idx} className="rounded-lg border border-amber-200 bg-amber-50/50 p-3">
                      <div className="font-mono font-semibold text-amber-900">{p.keyword_text}</div>
                      <div className="mt-1 text-amber-800">
                        点击仅 {p.clicks} 次 (&lt;10 次底线)，系统强制跳过降价与否词，防止误杀潜力词。
                      </div>
                    </div>
                  ))}
                </CardContent>
              </Card>
            </div>
          )}
        </div>
      )}

      {tab === "assets" && assetsData && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[360px_minmax(0,1fr)]">
          <Card>
            <CardHeader>
              <span className="text-sm font-semibold text-[#171826]">广告版位花费分布</span>
            </CardHeader>
            <CardContent>
              <DonutBreakdownChart
                centerTitle="版位总花费"
                slices={(assetsData.placements || []).map((p: any, i: number) => ({
                  label: p.placement,
                  value: Number(p.spend || 0),
                  color: ["#4F46E5", "#0EA5E9", "#F59E0B"][i % 3],
                }))}
              />
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex items-center justify-between">
              <span className="text-sm font-semibold text-[#171826]">SP / SB / SD 创意素材库</span>
              {canWriteAds && (
                <Button size="sm" onClick={() => setNewAssetOpen(true)}>
                  <Plus className="h-3.5 w-3.5" />
                  登记新素材
                </Button>
              )}
            </CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 text-[#64748B]">
                  <tr>
                    <th className="px-4 py-2.5">素材编号</th>
                    <th className="px-4 py-2.5">标题 / 类型</th>
                    <th className="px-4 py-2.5 text-right">曝光</th>
                    <th className="px-4 py-2.5 text-right">CTR / CVR</th>
                    <th className="px-4 py-2.5">状态</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {(assetsData.assets || []).map((a: any) => (
                    <tr key={a.id}>
                      <td className="px-4 py-2.5 font-mono font-semibold">{a.asset_code}</td>
                      <td className="px-4 py-2.5">
                        <span className="font-medium text-[#171826]">{a.title}</span>
                        <Badge tone="indigo" className="ml-2">
                          {a.ad_type} {a.version_label}
                        </Badge>
                      </td>
                      <td className="px-4 py-2.5 text-right tabular-nums">{a.impressions}</td>
                      <td className="px-4 py-2.5 text-right tabular-nums">
                        {a.ctr_pct}% / {a.cvr_pct}%
                      </td>
                      <td className="px-4 py-2.5">
                        <Badge tone={a.review_status === "approved" ? "emerald" : "amber"}>{a.review_status}</Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "offsite" && offsiteData && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold text-[#171826]">站外推广与红人寄样归因（TikTok Shop / Meta / KOL）</div>
              <div className="text-xs text-[#64748B]">按币种独立计算站外引流 ROI，不混入站内 SP/SB/SD 广告分子分母</div>
            </div>
            {canWriteAds && (
              <Button size="sm" onClick={() => setNewOffsiteOpen(true)}>
                <Plus className="h-3.5 w-3.5" />
                登记站外记录
              </Button>
            )}
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[720px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">编号 / 渠道</th>
                  <th className="px-4 py-2.5">红人或活动</th>
                  <th className="px-4 py-2.5">归因码 / 寄样状态</th>
                  <th className="px-4 py-2.5 text-right">投入花费</th>
                  <th className="px-4 py-2.5 text-right">点击 / 引流成交</th>
                  <th className="px-4 py-2.5 text-right">ROI</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {(offsiteData.items || []).map((r: any) => (
                  <tr key={r.id}>
                    <td className="px-4 py-2.5">
                      <span className="font-mono font-semibold">{r.record_code}</span>
                      <Badge tone="sky" className="ml-2">
                        {r.channel}
                      </Badge>
                    </td>
                    <td className="px-4 py-2.5 font-medium text-[#171826]">{r.campaign_or_creator}</td>
                    <td className="px-4 py-2.5 font-mono text-[#64748B]">
                      {r.attribution_code || "—"} · {r.sample_status}
                    </td>
                    <td className="px-4 py-2.5 text-right tabular-nums">{fmtMoney(r.spend, r.currency)}</td>
                    <td className="px-4 py-2.5 text-right tabular-nums">
                      {r.clicks} 次 / {fmtMoney(r.attributed_sales, r.currency)}
                    </td>
                    <td className="px-4 py-2.5 text-right font-bold text-indigo-700 tabular-nums">
                      {r.roi ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}

      {tab === "billing" && (
        <div className="space-y-4">
          <Card>
            <CardHeader className="flex items-center justify-between">
              <span className="text-sm font-semibold text-[#171826]">广告动作草稿审批台（预算 / 否词 / 分时绑定）</span>
              <Badge tone="indigo">批准后实时写回本地广告活动与词表</Badge>
            </CardHeader>
            <CardContent className="space-y-2.5 text-xs">
              {billingData.drafts.length === 0 ? (
                <div className="py-6 text-center text-[#64748B]">当前站点暂无广告调整草稿</div>
              ) : (
                billingData.drafts.map((d) => (
                  <div key={d.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 p-3.5">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="font-bold text-[#171826]">{d.title}</span>
                        <Badge tone={d.status === "executed" ? "emerald" : d.status === "rejected" ? "rose" : "amber"}>
                          {d.status}
                        </Badge>
                      </div>
                      <div className="mt-1 font-mono text-[11px] text-[#64748B]">
                        {d.id} · 类型 {d.action_type}
                        {d.payload?.old_budget !== undefined &&
                          ` · 原预算 ${d.payload.currency} ${d.payload.old_budget} → 建议 ${d.payload.currency} ${d.payload.new_budget}`}
                      </div>
                    </div>
                    {d.status === "pending_approval" && canApproveDraft && (
                      <div className="flex items-center gap-2">
                        <Button size="sm" onClick={() => void handleDraftDecision(d.id, true)}>
                          批准并生效
                        </Button>
                        <Button size="sm" variant="outline" onClick={() => void handleDraftDecision(d.id, false)}>
                          驳回
                        </Button>
                      </div>
                    )}
                  </div>
                ))
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex items-center justify-between">
              <span className="text-sm font-semibold text-[#171826]">广告扣款发票与结算批次对账</span>
              <Badge tone="amber">仅财务专员或管理员可确认核销</Badge>
            </CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <table className="w-full min-w-[740px] text-left text-xs">
                <thead className="bg-slate-50 text-[#64748B]">
                  <tr>
                    <th className="px-4 py-2.5">账单批次号</th>
                    <th className="px-4 py-2.5">期间</th>
                    <th className="px-4 py-2.5 text-right">广告报告应扣</th>
                    <th className="px-4 py-2.5 text-right">结算实扣</th>
                    <th className="px-4 py-2.5 text-right">跨期差异</th>
                    <th className="px-4 py-2.5">原因与状态</th>
                    <th className="px-4 py-2.5 text-right">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {billingData.batches.map((b) => (
                    <tr key={b.id}>
                      <td className="px-4 py-3">
                        <CopyCode text={b.batch_no} />
                      </td>
                      <td className="px-4 py-3">{b.period_label}</td>
                      <td className="px-4 py-3 text-right tabular-nums">{fmtMoney(b.expected_amount, b.currency)}</td>
                      <td className="px-4 py-3 text-right tabular-nums">{fmtMoney(b.settled_amount, b.currency)}</td>
                      <td className="px-4 py-3 text-right font-bold text-amber-700 tabular-nums">
                        {fmtMoney(b.diff_amount, b.currency)}
                      </td>
                      <td className="px-4 py-3">
                        <Badge tone={b.status === "reconciled" ? "emerald" : "amber"}>{b.status}</Badge>
                        <div className="mt-0.5 text-[11px] text-[#64748B]">{b.diff_reason}</div>
                      </td>
                      <td className="px-4 py-3 text-right">
                        {b.status !== "reconciled" && canConfirmBilling && (
                          <Button size="sm" onClick={() => void handleConfirmAdBatch(b.id)}>
                            财务确认对账
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Modals */}
      {budgetModalCamp && (
        <AccessibleModal
          title={`提交预算调整草稿 · ${budgetModalCamp.campaign_name}`}
          subtitle="提交后进入待审批队列，不直接改写线上预算"
          onClose={() => setBudgetModalCamp(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <div className="rounded-lg bg-slate-50 p-3 tabular-nums">
              当前日预算：<b>{fmtMoney(budgetModalCamp.daily_budget, budgetModalCamp.currency)}</b> · 建议新预算：
              <b className="ml-1 text-indigo-700">{fmtMoney(Number(newBudgetVal || 0), budgetModalCamp.currency)}</b>（差额{" "}
              {(Number(newBudgetVal || 0) - budgetModalCamp.daily_budget).toFixed(2)} {budgetModalCamp.currency}）
            </div>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">申请新日预算 ({budgetModalCamp.currency}) *</span>
              <input
                type="number"
                step="0.5"
                value={newBudgetVal}
                onChange={(e) => setNewBudgetVal(e.target.value)}
                className={erpInputClass}
              />
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">调整依据</span>
              <input
                value={budgetReason}
                onChange={(e) => setBudgetReason(e.target.value)}
                className={erpInputClass}
              />
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setBudgetModalCamp(null)}>
                取消
              </Button>
              <Button onClick={() => void handleSubmitBudgetDraft()}>提交审批草稿</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {newCampOpen && (
        <AccessibleModal title="新建广告活动" onClose={() => setNewCampOpen(false)} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">广告类型</span>
              <select
                value={campForm.ad_type}
                onChange={(e) => setCampForm({ ...campForm, ad_type: e.target.value as "SP" | "SB" | "SD" })}
                className={`${erpSelectClass} w-full`}
              >
                <option value="SP">SP 商品推广</option>
                <option value="SB">SB 品牌推广</option>
                <option value="SD">SD 展示型推广</option>
              </select>
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">推广内部 SKU</span>
              <select
                value={campForm.sku_id}
                onChange={(e) => setCampForm({ ...campForm, sku_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {skus.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.sku_code} · {s.title}
                  </option>
                ))}
              </select>
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">活动名称 *</span>
              <input
                value={campForm.campaign_name}
                onChange={(e) => setCampForm({ ...campForm, campaign_name: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">日预算 *</span>
              <input
                type="number"
                value={campForm.daily_budget}
                onChange={(e) => setCampForm({ ...campForm, daily_budget: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setNewCampOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateCampaign()}>创建活动</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {newAssetOpen && (
        <AccessibleModal title="登记新创意素材" onClose={() => setNewAssetOpen(false)} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">关联 SKU</span>
              <select
                value={assetForm.sku_id}
                onChange={(e) => setAssetForm({ ...assetForm, sku_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {skus.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.sku_code}
                  </option>
                ))}
              </select>
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">素材广告类型</span>
              <select
                value={assetForm.ad_type}
                onChange={(e) => setAssetForm({ ...assetForm, ad_type: e.target.value as "SP" | "SB" | "SD" })}
                className={`${erpSelectClass} w-full`}
              >
                <option value="SB">SB 视频/横幅</option>
                <option value="SD">SD 场景展示图</option>
                <option value="SP">SP 主图测试</option>
              </select>
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">素材标题 *</span>
              <input
                value={assetForm.title}
                onChange={(e) => setAssetForm({ ...assetForm, title: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setNewAssetOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateAsset()}>保存素材</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {newOffsiteOpen && (
        <AccessibleModal title="新增站外推广归因记录" onClose={() => setNewOffsiteOpen(false)} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">渠道</span>
                <select
                  value={offsiteForm.channel}
                  onChange={(e) =>
                    setOffsiteForm({ ...offsiteForm, channel: e.target.value as "TikTok Shop" | "Meta" | "KOL" })
                  }
                  className={`${erpSelectClass} w-full`}
                >
                  <option value="TikTok Shop">TikTok Shop</option>
                  <option value="Meta">Meta</option>
                  <option value="KOL">KOL 红人</option>
                </select>
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">关联 SKU</span>
                <select
                  value={offsiteForm.sku_id}
                  onChange={(e) => setOffsiteForm({ ...offsiteForm, sku_id: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  {skus.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.sku_code}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">达人 / 活动名称 *</span>
              <input
                value={offsiteForm.campaign_or_creator}
                onChange={(e) => setOffsiteForm({ ...offsiteForm, campaign_or_creator: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">花费</span>
                <input
                  type="number"
                  value={offsiteForm.spend}
                  onChange={(e) => setOffsiteForm({ ...offsiteForm, spend: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">归因销售额</span>
                <input
                  type="number"
                  value={offsiteForm.attributed_sales}
                  onChange={(e) => setOffsiteForm({ ...offsiteForm, attributed_sales: e.target.value })}
                  className={erpInputClass}
                />
              </label>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setNewOffsiteOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateOffsite()}>保存记录</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {readonlyListing && (
        <AccessibleModal
          title={`只读 Listing 抽屉 · ${readonlyListing.msku}`}
          subtitle={`${readonlyListing.store_code} · ${readonlyListing.sku_code} · 供广告投手核对卖点与后台词`}
          onClose={() => setReadonlyListing(null)}
          drawer
        >
          <div className="space-y-3 text-xs">
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <div className="font-semibold text-[#64748B]">前台标题</div>
              <div className="mt-1 font-medium text-[#171826]">{readonlyListing.title}</div>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <div className="font-semibold text-[#64748B]">五点描述卖点</div>
              <div className="mt-1 text-slate-700">{readonlyListing.bullet_points || "—"}</div>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <div className="font-semibold text-[#64748B]">后台 Search Terms</div>
              <div className="mt-1 font-mono text-indigo-700">{readonlyListing.keywords || "—"}</div>
            </div>
            <div className="rounded-lg border border-emerald-200 bg-emerald-50/50 p-3 text-emerald-900">
              站点合规状态：{readonlyListing.compliance || "已核验"}（采购底价与未授权站点信息已严格隔离）
            </div>
          </div>
        </AccessibleModal>
      )}
    </div>
  );
}
