import { useCallback, useEffect, useState } from "react";
import {
  Archive,
  Calculator,
  CheckCircle2,
  Eye,
  FilePlus,
  Layers,
  Plus,
  RefreshCw,
  Sparkles,
  Star,
} from "lucide-react";
import {
  apiFetch,
  fmtMoney,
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
  ScopePopover,
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

type CatalogTab = "master" | "specs" | "listings" | "quotes" | "pricing" | "reviews" | "archive";

export function CatalogPage({
  userVersion,
  profile,
  deepLink,
}: {
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  const canViewCost = profile ? profile.can_view_cost : true;
  const canEditListing = !profile || profile.role === "admin" || profile.allowed_actions.includes("listing");
  const canPurchase = !profile || profile.role === "admin" || profile.allowed_actions.includes("purchase");
  const canEditSku = canEditListing || canPurchase;
  const isAdsRole = profile?.role === "ads_specialist";

  const [tab, setTab] = useState<CatalogTab>(isAdsRole ? "listings" : "master");
  const [skus, setSkus] = useState<any[]>([]);
  const [listings, setListings] = useState<any[]>([]);
  const [stores, setStores] = useState<any[]>([]);
  const [suppliers, setSuppliers] = useState<any[]>([]);
  const [quotes, setQuotes] = useState<any[]>([]);
  const [reviews, setReviews] = useState<any[]>([]);

  const [selectedSkuCode, setSelectedSkuCode] = useState<string>("SKU-A100");
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [drawerListing, setDrawerListing] = useState<any | null>(null);
  const [editListingForm, setEditListingForm] = useState({
    title: "",
    bullet_points: "",
    keywords: "",
    listing_status: "active",
  });

  const [newSkuOpen, setNewSkuOpen] = useState(false);
  const [skuForm, setSkuForm] = useState({
    sku_code: "",
    title: "",
    category: "家居收纳",
    brand: "DemoBrand",
    sale_price: "29.99",
    unit_cost: "6.50",
    currency: "USD",
    store_id: "",
    moq: "100",
    safety_stock: "30",
  });

  const [editingSku, setEditingSku] = useState<any | null>(null);
  const [skuPatchForm, setSkuPatchForm] = useState({
    title: "",
    sale_price: "",
    unit_cost: "",
    safety_stock: "",
    moq: "",
  });

  const [newListingOpen, setNewListingOpen] = useState(false);
  const [newListingForm, setNewListingForm] = useState({
    store_id: "",
    sku_id: "",
    asin: "",
    msku: "",
    title: "",
    bullet_points: "",
    keywords: "",
  });

  const [quoteForm, setQuoteForm] = useState({
    sku_id: "",
    supplier_id: "",
    unit_cost: "5.80",
    moq: "120",
    lead_time_days: "14",
    note: "阶梯议价新报价",
  });

  const [pricingForm, setPricingForm] = useState({
    sku_code: "SKU-A100",
    target_price: "29.99",
    est_acos_pct: "25",
    platform_fee_pct: "15",
    fulfillment_fee: "4.50",
    head_haul_cost: "1.20",
  });
  const [pricingRes, setPricingRes] = useState<any | null>(null);
  const [archiveCheck, setArchiveCheck] = useState<any | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const basePromises: Promise<any>[] = [
        apiFetch<{ items: any[] }>("/api/catalog/skus"),
        apiFetch<{ items: any[] }>("/api/catalog/listings"),
        apiFetch<{ items: any[] }>("/api/catalog/stores"),
        apiFetch<{ items: any[] }>("/api/finance-rma/reviews").catch(() => ({ items: [] })),
      ];
      if (canViewCost) {
        basePromises.push(
          apiFetch<{ items: any[] }>("/api/catalog/quotes").catch(() => ({ items: [] })),
          apiFetch<{ items: any[] }>("/api/procurement/suppliers").catch(() => ({ items: [] })),
        );
      }
      const [sRes, lRes, stRes, revRes, qRes, supRes] = await Promise.all(basePromises);
      const skuItems = sRes.items || [];
      setSkus(skuItems);
      setListings(lRes.items || []);
      setStores(stRes.items || []);
      setReviews(revRes?.items || []);
      setQuotes(qRes?.items || []);
      setSuppliers(supRes?.items || []);

      if (skuItems.length > 0 && !skuItems.some((x: any) => x.sku_code === selectedSkuCode)) {
        setSelectedSkuCode(skuItems[0].sku_code);
        setPricingForm((prev) => ({
          ...prev,
          sku_code: skuItems[0].sku_code,
          target_price: String(skuItems[0].sale_price ?? 29.99),
        }));
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [canViewCost, selectedSkuCode]);

  useEffect(() => {
    setTab(isAdsRole ? "listings" : "master");
    setAiResult(null);
    setPricingRes(null);
    setArchiveCheck(null);
    void loadAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [userVersion, isAdsRole]);

  useEffect(() => {
    if (!deepLink || deepLink.module !== "catalog") return;
    if (deepLink.refId?.startsWith("REV-")) {
      setTab("reviews");
    } else if (deepLink.refId?.startsWith("SKU-")) {
      setSelectedSkuCode(deepLink.refId);
      setTab("master");
    }
  }, [deepLink]);

  async function runAgent(key: "product_enrichment" | "listing_optimization", codeOverride?: string) {
    const code = codeOverride || selectedSkuCode;
    if (!code) return;
    setLoadingAi(true);
    setErr(null);
    try {
      const res = await runAIScenario(key, { sku_code: code });
      setAiResult(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  function openListingDrawer(lst: any) {
    setDrawerListing(lst);
    setEditListingForm({
      title: lst.title || "",
      bullet_points: lst.bullet_points || "",
      keywords: lst.keywords || "",
      listing_status: lst.listing_status || "active",
    });
  }

  async function handleCreateSku() {
    setErr(null);
    setNotice(null);
    try {
      const payload: Record<string, unknown> = {
        sku_code: skuForm.sku_code.trim(),
        title: skuForm.title.trim(),
        category: skuForm.category.trim() || "未分类",
        brand: skuForm.brand.trim() || "DemoBrand",
        sale_price: Number(skuForm.sale_price),
        currency: skuForm.currency,
        moq: Number(skuForm.moq),
        safety_stock: Number(skuForm.safety_stock),
      };
      if (skuForm.store_id) payload.store_id = skuForm.store_id;
      if (canViewCost) payload.unit_cost = Number(skuForm.unit_cost);
      const created = await apiFetch<any>("/api/catalog/skus", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setNewSkuOpen(false);
      setSelectedSkuCode(created.sku_code);
      setNotice(
        created.status === "pending_cost"
          ? `已提交建档草稿 ${created.sku_code}（待核价），系统已自动向管理员发送补齐成本交接项。`
          : `已创建内部 SKU 主档 ${created.sku_code}。`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handlePatchSku() {
    if (!editingSku) return;
    setErr(null);
    setNotice(null);
    try {
      const payload: Record<string, unknown> = {
        title: skuPatchForm.title.trim(),
        sale_price: Number(skuPatchForm.sale_price),
        safety_stock: Number(skuPatchForm.safety_stock),
        moq: Number(skuPatchForm.moq),
      };
      if (canViewCost && skuPatchForm.unit_cost !== "") {
        payload.unit_cost = Number(skuPatchForm.unit_cost);
      }
      await apiFetch(`/api/catalog/skus/${editingSku.id}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      setNotice(`已更新主档 ${editingSku.sku_code}`);
      setEditingSku(null);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleSaveListing() {
    if (!drawerListing) return;
    setErr(null);
    setNotice(null);
    try {
      const updated = await apiFetch<any>(`/api/catalog/listings/${drawerListing.id}`, {
        method: "PATCH",
        body: JSON.stringify(editListingForm),
      });
      setDrawerListing(updated);
      setNotice(`Listing ${updated.msku} 已更新至版本 ${updated.version_label}`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleCreateListing() {
    setErr(null);
    setNotice(null);
    try {
      const created = await apiFetch<any>("/api/catalog/listings", {
        method: "POST",
        body: JSON.stringify(newListingForm),
      });
      setNewListingOpen(false);
      setNotice(`已新增店铺 Listing 映射 ${created.msku} (${created.version_label})`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleCreateQuote() {
    setErr(null);
    setNotice(null);
    try {
      const targetSku = skus.find((s) => s.id === quoteForm.sku_id) || skus[0];
      if (!targetSku) return;
      const supId = quoteForm.supplier_id || suppliers[0]?.id;
      const created = await apiFetch<any>("/api/catalog/quotes", {
        method: "POST",
        body: JSON.stringify({
          sku_id: targetSku.id,
          supplier_id: supId,
          unit_cost: Number(quoteForm.unit_cost),
          moq: Number(quoteForm.moq),
          lead_time_days: Number(quoteForm.lead_time_days),
          note: quoteForm.note,
        }),
      });
      setNotice(`已保存 ${created.sku_code} 报价 v${created.version_no}`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleSelectQuote(quoteId: string) {
    setErr(null);
    setNotice(null);
    try {
      const selected = await apiFetch<any>(`/api/catalog/quotes/${quoteId}/select`, { method: "POST" });
      setNotice(`已选用 ${selected.supplier_name} v${selected.version_no} 报价，主档采购成本已同步更新为 ${selected.currency} ${selected.unit_cost}`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function runPricingCalc() {
    setErr(null);
    try {
      const res = await apiFetch<any>("/api/catalog/pricing-calc", {
        method: "POST",
        body: JSON.stringify({
          sku_code: pricingForm.sku_code,
          target_price: Number(pricingForm.target_price),
          est_acos_pct: Number(pricingForm.est_acos_pct),
          platform_fee_pct: Number(pricingForm.platform_fee_pct),
          fulfillment_fee: Number(pricingForm.fulfillment_fee),
          head_haul_cost: Number(pricingForm.head_haul_cost),
        }),
      });
      setPricingRes(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function checkArchive(skuCode: string) {
    setErr(null);
    try {
      const res = await apiFetch<any>(`/api/catalog/skus/${skuCode}/archive-precheck`);
      setArchiveCheck(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function confirmArchive(skuCode: string) {
    setErr(null);
    setNotice(null);
    try {
      await apiFetch(`/api/catalog/skus/${skuCode}/archive`, { method: "POST" });
      setNotice(`SKU ${skuCode} 已安全归档`);
      await checkArchive(skuCode);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  const listingsBySku = skus.reduce<Record<string, any[]>>((acc, s) => {
    acc[s.id] = listings.filter((l) => l.sku_id === s.id);
    return acc;
  }, {});

  const visibleTabs: { key: CatalogTab; label: string; badge?: number; alert?: boolean }[] = isAdsRole
    ? [
        { key: "listings", label: "多站点 Listing 与关键词 (只读)", badge: listings.length },
        { key: "master", label: "授权商品主档", badge: skus.length },
      ]
    : [
        { key: "master", label: "商品主档与建档", badge: skus.length },
        { key: "specs", label: "属性规格与站点合规" },
        { key: "listings", label: "多站点 Listing 与文案", badge: listings.length },
        ...(canViewCost ? [{ key: "quotes" as CatalogTab, label: "供应商报价版本", badge: quotes.length }] : []),
        { key: "pricing", label: "促销与毛利试算" },
        { key: "reviews", label: "差评与竞品快照", badge: reviews.length, alert: reviews.some((r) => r.rating <= 2) },
        { key: "archive", label: "归档预检与状态" },
      ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-bold text-[#171826]">商品中心 & 多站点 Listing 映射</h1>
            <Badge tone="amber">演示数据</Badge>
            <ScopePopover title="主档与多平台映射口径说明">
              <p>1. 内部 SKU (`skus.sku_code`) 为全站唯一业务主粒度；Amazon ASIN / MSKU 经 `listings` 表独立映射与版本迭代。</p>
              <p>2. 非成本授权岗位（运营、广告）自动隐藏采购底价与供应商报价页签，仅展示授权站点商品。</p>
              <p>3. 归档预检校验全局在售 Listing、库存余额与未结采购单，未授权依赖脱敏提示但不放行误归档。</p>
            </ScopePopover>
          </div>
          <p className="mt-1 text-xs text-[#64748B]">
            切换目标 SKU 可联动调用 Agent 01（资料生成）与 Agent 03（Listing 诊断优化），严格隔离各站点版本与成本权限
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs">
            <span className="text-[#64748B]">当前选中 SKU:</span>
            <select
              aria-label="选择目标 SKU"
              value={selectedSkuCode}
              onChange={(e) => {
                setSelectedSkuCode(e.target.value);
                setPricingForm((p) => ({ ...p, sku_code: e.target.value }));
              }}
              className="font-mono font-semibold text-indigo-700 focus:outline-none cursor-pointer"
            >
              {skus.map((s) => (
                <option key={s.id} value={s.sku_code}>
                  {s.sku_code}
                </option>
              ))}
            </select>
          </div>

          <CsvExportButton
            filename="catalog_skus.csv"
            headers={["SKU", "名称", "分类", "售价", "币种", ...(canViewCost ? ["采购成本"] : []), "安全库存", "MOQ"]}
            rows={skus.map((s) => [
              s.sku_code,
              s.title,
              s.category,
              s.sale_price,
              s.currency,
              ...(canViewCost ? [s.unit_cost] : []),
              s.safety_stock,
              s.moq,
            ])}
          />

          {!isAdsRole && (
            <Button size="sm" variant="outline" onClick={() => setTab("pricing")}>
              <Calculator className="h-3.5 w-3.5" />
              定价与贡献利润测算
            </Button>
          )}

          <Button size="sm" variant="outline" onClick={() => void runAgent("listing_optimization")} disabled={loadingAi || !selectedSkuCode}>
            Agent 03 · Listing 优化 ({selectedSkuCode})
          </Button>

          <Button size="sm" onClick={() => void runAgent("product_enrichment")} disabled={loadingAi || !selectedSkuCode}>
            <Sparkles className="h-3.5 w-3.5" />
            Agent 01 · 资料生成 ({selectedSkuCode})
          </Button>
        </div>
      </div>

      {/* V2.13/V2.14 Unified KPI Row */}
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard
          label="可见内部 SKU 主档"
          value={`${skus.length} 款`}
          sub={`活跃 ${skus.filter((s) => s.status === "active").length} · 待核价 ${skus.filter((s) => s.status === "pending_cost").length}`}
          badge="唯一主粒度"
          badgeTone="indigo"
        />
        <KpiCard
          label="已映射站点 Listing"
          value={`${listings.length} 条`}
          sub={`覆盖店铺：${stores.map((s) => s.store_code).join(", ") || "—"}`}
          badge="独立版本"
          badgeTone="sky"
        />
        <KpiCard
          label={canViewCost ? "已选用供应商报价" : "成本隔离状态"}
          value={canViewCost ? `${quotes.filter((q) => q.is_selected).length} 份生效` : "已脱敏保护"}
          sub={canViewCost ? `历史报价共 ${quotes.length} 个版本` : "当前岗位仅展示销售价与运营字段"}
          badge={canViewCost ? "采购核价" : "RBAC 字段级防护"}
          badgeTone={canViewCost ? "emerald" : "amber"}
        />
        <KpiCard
          label="授权站点买家评论"
          value={`${reviews.length} 条`}
          sub={`低星预警 (≤2★)：${reviews.filter((r) => r.rating <= 2).length} 条`}
          badge={reviews.some((r) => r.rating <= 2) ? "需核查文案" : "正常"}
          badgeTone={reviews.some((r) => r.rating <= 2) ? "rose" : "emerald"}
        />
      </div>

      {(aiResult || loadingAi) && (
        <AIPanel title={`商品与 Listing AI 诊断（目标：${selectedSkuCode}）`} result={aiResult} loading={loadingAi} error={null} />
      )}

      <SubTabs active={tab} onChange={setTab} tabs={visibleTabs} ariaLabel="商品中心子页签" />

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {tab === "master" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-sm font-semibold text-[#171826]">内部 SKU 商品主档（点击行可切换当前 AI 目标 SKU）</span>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" onClick={() => void loadAll()} disabled={loading}>
                <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
                刷新
              </Button>
              {canEditSku && !isAdsRole && (
                <Button
                  size="sm"
                  onClick={() => {
                    setSkuForm((prev) => ({
                      ...prev,
                      store_id: stores[0]?.id || "",
                      currency: stores[0]?.currency || "USD",
                    }));
                    setNewSkuOpen(true);
                  }}
                >
                  <FilePlus className="h-3.5 w-3.5" />
                  {canViewCost ? "新建 SKU 主档" : "提交新商品建档申请"}
                </Button>
              )}
            </div>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[820px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">内部 SKU</th>
                  <th className="px-4 py-2.5">商品名称 / 分类</th>
                  <th className="px-4 py-2.5">已映射多站点 Listing</th>
                  {canViewCost && <th className="px-4 py-2.5 text-right">采购成本</th>}
                  <th className="px-4 py-2.5 text-right">基准售价</th>
                  <th className="px-4 py-2.5 text-right">安全库存 / MOQ</th>
                  <th className="px-4 py-2.5">状态</th>
                  {canEditSku && !isAdsRole && <th className="px-4 py-2.5 text-right">操作</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {skus.map((s) => {
                  const selected = s.sku_code === selectedSkuCode;
                  const mapped = listingsBySku[s.id] || [];
                  return (
                    <tr
                      key={s.id}
                      onClick={() => setSelectedSkuCode(s.sku_code)}
                      className={`cursor-pointer transition ${
                        selected ? "border-l-[3px] border-l-indigo-600 bg-indigo-50/60" : "hover:bg-slate-50/70"
                      }`}
                    >
                      <td className="px-4 py-3">
                        <CopyCode text={s.sku_code} className="text-indigo-700" />
                      </td>
                      <td className="px-4 py-3">
                        <div className="font-medium text-[#171826]">{s.title}</div>
                        <div className="mt-0.5 text-[11px] text-[#64748B]">
                          {s.brand} · {s.category}
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap gap-1.5">
                          {mapped.length > 0 ? (
                            mapped.map((m) => (
                              <button
                                key={m.id}
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  openListingDrawer(m);
                                }}
                                className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-md border border-sky-200 bg-sky-50 px-2 py-0.5 text-[11px] font-medium text-sky-800 hover:border-indigo-300 hover:bg-indigo-50 cursor-pointer"
                              >
                                {m.store_code} {m.version_label || "v1.0"}
                              </button>
                            ))
                          ) : (
                            <span className="text-[11px] text-[#64748B]">未映射站点</span>
                          )}
                        </div>
                      </td>
                      {canViewCost && (
                        <td className="px-4 py-3 text-right font-medium text-slate-800 tabular-nums">
                          {s.unit_cost !== null ? fmtMoney(s.unit_cost, s.currency || "USD") : "待核价"}
                        </td>
                      )}
                      <td className="px-4 py-3 text-right font-semibold text-[#171826] tabular-nums">
                        {s.sale_price !== null ? fmtMoney(s.sale_price, s.currency || "USD") : "—"}
                      </td>
                      <td className="px-4 py-3 text-right tabular-nums">
                        {s.safety_stock} / {s.moq}
                      </td>
                      <td className="px-4 py-3">
                        <Badge
                          tone={
                            s.status === "active" ? "emerald" : s.status === "pending_cost" ? "amber" : "slate"
                          }
                        >
                          {s.status === "active" ? "在售活跃" : s.status === "pending_cost" ? "待补成本" : "已归档"}
                        </Badge>
                      </td>
                      {canEditSku && !isAdsRole && (
                        <td className="px-4 py-3 text-right" onClick={(e) => e.stopPropagation()}>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              setEditingSku(s);
                              setSkuPatchForm({
                                title: s.title,
                                sale_price: String(s.sale_price ?? ""),
                                unit_cost: s.unit_cost !== null ? String(s.unit_cost) : "",
                                safety_stock: String(s.safety_stock ?? 20),
                                moq: String(s.moq ?? 100),
                              });
                            }}
                          >
                            编辑
                          </Button>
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

      {tab === "specs" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">包装物理规格与授权站点合规认证</span>
            <Badge tone="sky">自动收敛展示当前账号授权站点合规项</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[700px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">SKU</th>
                  <th className="px-4 py-2.5">商品名称</th>
                  <th className="px-4 py-2.5">外箱尺寸 (cm) / 重量</th>
                  <th className="px-4 py-2.5">主材质</th>
                  <th className="px-4 py-2.5">授权站点合规状态</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {skus.map((s) => {
                  const box = s.specs?.box_cm ? s.specs.box_cm.join(" × ") : "—";
                  const entries = Object.entries((s.visible_compliance || {}) as Record<string, string | null>);
                  return (
                    <tr key={s.id} className="hover:bg-slate-50/70">
                      <td className="px-4 py-3">
                        <CopyCode text={s.sku_code} />
                      </td>
                      <td className="px-4 py-3 font-medium text-[#171826]">{s.title}</td>
                      <td className="px-4 py-3 tabular-nums">
                        {box} cm · {s.specs?.weight_g ? `${s.specs.weight_g} g` : "—"}
                      </td>
                      <td className="px-4 py-3">{s.specs?.material || "—"}</td>
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap gap-1.5">
                          {entries.map(([mkt, val]) => (
                            <Badge
                              key={mkt}
                              tone={String(val || "").includes("待补齐") ? "amber" : "emerald"}
                            >
                              {mkt} · {val || "未配置"}
                            </Badge>
                          ))}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}

      {tab === "listings" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold text-[#171826]">店铺 Listing 映射与文案版本管理</div>
              <div className="text-xs text-[#64748B]">点击「查看详情」可审阅五点卖点、后台关键词与对应站点合规状态</div>
            </div>
            {canEditListing && (
              <Button
                size="sm"
                onClick={() => {
                  setNewListingForm({
                    store_id: stores[0]?.id || "",
                    sku_id: skus[0]?.id || "",
                    asin: "B0DEMO9901",
                    msku: "",
                    title: "",
                    bullet_points: "",
                    keywords: "",
                  });
                  setNewListingOpen(true);
                }}
              >
                <Plus className="h-3.5 w-3.5" />
                新增站点 Listing 映射
              </Button>
            )}
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full min-w-[780px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">店铺 / 站点</th>
                  <th className="px-4 py-2.5">内部 SKU</th>
                  <th className="px-4 py-2.5">ASIN / MSKU</th>
                  <th className="px-4 py-2.5">前台标题与版本</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {listings.map((l) => (
                  <tr key={l.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <Badge tone="sky">
                        {l.store_code} ({l.marketplace})
                      </Badge>
                    </td>
                    <td className="px-4 py-3">
                      <CopyCode text={l.sku_code} />
                    </td>
                    <td className="px-4 py-3 font-mono text-slate-700">
                      {l.asin} / <span className="font-semibold">{l.msku}</span>
                    </td>
                    <td className="px-4 py-3">
                      <div className="font-medium text-[#171826]">{l.title}</div>
                      <div className="mt-0.5 text-[11px] text-[#64748B]">
                        版本 {l.version_label || "v1.0"} · 合规: {l.compliance || "已核验"}
                      </div>
                    </td>
                    <td className="px-4 py-3">
                      <Badge tone={l.listing_status === "active" ? "emerald" : "slate"}>{l.listing_status}</Badge>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <Button size="sm" variant="outline" onClick={() => openListingDrawer(l)}>
                        <Eye className="h-3.5 w-3.5" />
                        {canEditListing ? "查看 / 编辑文案" : "查看 Listing 详情"}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}

      {tab === "quotes" && canViewCost && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[340px_minmax(0,1fr)]">
          <Card>
            <CardHeader>
              <span className="text-sm font-semibold text-[#171826]">登记新供应商报价版本</span>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <label className="block space-y-1">
                <span className="text-[#64748B]">内部 SKU</span>
                <select
                  value={quoteForm.sku_id || skus[0]?.id || ""}
                  onChange={(e) => setQuoteForm({ ...quoteForm, sku_id: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  {skus.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.sku_code} ({s.currency})
                    </option>
                  ))}
                </select>
              </label>
              <label className="block space-y-1">
                <span className="text-[#64748B]">供应商</span>
                <select
                  value={quoteForm.supplier_id || suppliers[0]?.id || ""}
                  onChange={(e) => setQuoteForm({ ...quoteForm, supplier_id: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  {suppliers.map((sup) => (
                    <option key={sup.id} value={sup.id}>
                      {sup.name} ({sup.code})
                    </option>
                  ))}
                </select>
              </label>
              <div className="grid grid-cols-2 gap-2">
                <label className="block space-y-1">
                  <span className="text-[#64748B]">含税单价</span>
                  <input
                    type="number"
                    step="0.01"
                    value={quoteForm.unit_cost}
                    onChange={(e) => setQuoteForm({ ...quoteForm, unit_cost: e.target.value })}
                    className={erpInputClass}
                  />
                </label>
                <label className="block space-y-1">
                  <span className="text-[#64748B]">MOQ (件)</span>
                  <input
                    type="number"
                    value={quoteForm.moq}
                    onChange={(e) => setQuoteForm({ ...quoteForm, moq: e.target.value })}
                    className={erpInputClass}
                  />
                </label>
              </div>
              <label className="block space-y-1">
                <span className="text-[#64748B]">标准交期 (天)</span>
                <input
                  type="number"
                  value={quoteForm.lead_time_days}
                  onChange={(e) => setQuoteForm({ ...quoteForm, lead_time_days: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="block space-y-1">
                <span className="text-[#64748B]">议价备注</span>
                <input
                  value={quoteForm.note}
                  onChange={(e) => setQuoteForm({ ...quoteForm, note: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <Button disabled={!canPurchase} onClick={() => void handleCreateQuote()} className="w-full">
                保存新报价版本
              </Button>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-semibold text-[#171826]">历史供应商报价与当前选用状态</span>
              <Badge tone="indigo">点击「选用此报价」实时联动更新主档成本</Badge>
            </CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <table className="w-full min-w-[660px] text-left text-xs">
                <thead className="bg-slate-50 text-[#64748B]">
                  <tr>
                    <th className="px-4 py-2.5">SKU / 版本</th>
                    <th className="px-4 py-2.5">供应商</th>
                    <th className="px-4 py-2.5 text-right">报价单价</th>
                    <th className="px-4 py-2.5 text-right">MOQ / 交期</th>
                    <th className="px-4 py-2.5">状态</th>
                    <th className="px-4 py-2.5 text-right">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {quotes.map((q) => (
                    <tr key={q.id} className="hover:bg-slate-50/70">
                      <td className="px-4 py-3">
                        <CopyCode text={q.sku_code} />
                        <span className="ml-1.5 font-mono text-[11px] text-[#64748B]">v{q.version_no}</span>
                      </td>
                      <td className="px-4 py-3">
                        <div className="font-medium text-[#171826]">{q.supplier_name}</div>
                        <div className="text-[11px] text-[#64748B]">{q.note || "—"}</div>
                      </td>
                      <td className="px-4 py-3 text-right font-semibold text-[#171826] tabular-nums">
                        {fmtMoney(q.unit_cost, q.currency)}
                      </td>
                      <td className="px-4 py-3 text-right tabular-nums">
                        {q.moq} 件 / {q.lead_time_days} 天
                      </td>
                      <td className="px-4 py-3">
                        <Badge tone={q.is_selected ? "emerald" : "slate"}>
                          {q.is_selected ? "当前选用" : "历史候选"}
                        </Badge>
                      </td>
                      <td className="px-4 py-3 text-right">
                        {!q.is_selected && canPurchase && (
                          <Button size="sm" variant="outline" onClick={() => void handleSelectQuote(q.id)}>
                            选用此报价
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

      {tab === "pricing" && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader>
              <span className="text-sm font-semibold text-[#171826]">促销定价与站点合规毛利试算器</span>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <div className="grid grid-cols-2 gap-3">
                <label className="space-y-1">
                  <span className="text-[#64748B]">试算 SKU</span>
                  <select
                    value={pricingForm.sku_code}
                    onChange={(e) => setPricingForm({ ...pricingForm, sku_code: e.target.value })}
                    className={`${erpSelectClass} w-full`}
                  >
                    {skus.map((s) => (
                      <option key={s.id} value={s.sku_code}>
                        {s.sku_code} ({s.currency})
                      </option>
                    ))}
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="text-[#64748B]">目标促销售价</span>
                  <input
                    type="number"
                    step="0.01"
                    value={pricingForm.target_price}
                    onChange={(e) => setPricingForm({ ...pricingForm, target_price: e.target.value })}
                    className={erpInputClass}
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[#64748B]">预估 ACOS (%)</span>
                  <input
                    type="number"
                    value={pricingForm.est_acos_pct}
                    onChange={(e) => setPricingForm({ ...pricingForm, est_acos_pct: e.target.value })}
                    className={erpInputClass}
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[#64748B]">平台佣金率 (%)</span>
                  <input
                    type="number"
                    value={pricingForm.platform_fee_pct}
                    onChange={(e) => setPricingForm({ ...pricingForm, platform_fee_pct: e.target.value })}
                    className={erpInputClass}
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[#64748B]">FBA 配送费 (原币/件)</span>
                  <input
                    type="number"
                    step="0.1"
                    value={pricingForm.fulfillment_fee}
                    onChange={(e) => setPricingForm({ ...pricingForm, fulfillment_fee: e.target.value })}
                    className={erpInputClass}
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[#64748B]">头程分摊估算 (原币/件)</span>
                  <input
                    type="number"
                    step="0.1"
                    value={pricingForm.head_haul_cost}
                    onChange={(e) => setPricingForm({ ...pricingForm, head_haul_cost: e.target.value })}
                    className={erpInputClass}
                  />
                </label>
              </div>
              <Button onClick={() => void runPricingCalc()} className="w-full">
                <Calculator className="h-3.5 w-3.5" />
                执行定价与合规测算
              </Button>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <span className="text-sm font-semibold text-[#171826]">测算结果与字段级脱敏反馈</span>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              {!pricingRes ? (
                <div className="py-10 text-center text-[#64748B]">点击左侧「执行定价与合规测算」查看各项费用拆解</div>
              ) : (
                <>
                  {pricingRes.compliance_risk && (
                    <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-rose-800">
                      合规风险预警：{pricingRes.compliance_warning}
                    </div>
                  )}
                  {pricingRes.notice && (
                    <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-amber-800">
                      {pricingRes.notice}
                    </div>
                  )}
                  <div className="grid grid-cols-2 gap-3">
                    <div className="rounded-lg bg-slate-50 p-3">
                      <div className="text-[#64748B]">目标售价 ({pricingRes.marketplace || "默认站"})</div>
                      <div className="mt-1 text-base font-bold text-[#171826] tabular-nums">
                        {fmtMoney(pricingRes.target_price, pricingRes.currency)}
                      </div>
                    </div>
                    <div className="rounded-lg bg-slate-50 p-3">
                      <div className="text-[#64748B]">扣费后未扣 COGS 余额</div>
                      <div className="mt-1 text-base font-bold text-indigo-700 tabular-nums">
                        {fmtMoney(pricingRes.gross_margin_before_cogs, pricingRes.currency)}
                      </div>
                    </div>
                    <div className="rounded-lg bg-slate-50 p-3">
                      <div className="text-[#64748B]">采购底价 (COGS)</div>
                      <div className="mt-1 font-semibold text-[#171826] tabular-nums">
                        {pricingRes.cost_masked ? "已脱敏隐藏" : fmtMoney(pricingRes.unit_cost, pricingRes.currency)}
                      </div>
                    </div>
                    <div className="rounded-lg bg-indigo-50/70 p-3">
                      <div className="text-indigo-800">单件预估贡献利润 / 利润率</div>
                      <div className="mt-1 text-base font-bold text-indigo-900 tabular-nums">
                        {pricingRes.cost_masked
                          ? "无成本查看权"
                          : `${fmtMoney(pricingRes.contribution_profit, pricingRes.currency)} (${pricingRes.margin_pct}%)`}
                      </div>
                    </div>
                  </div>
                </>
              )}
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "reviews" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">授权站点买家评论与差评文案联动修复</span>
            <Badge tone="sky">严格按授权店铺隔离</Badge>
          </CardHeader>
          <CardContent className="space-y-2.5">
            {reviews.length === 0 ? (
              <div className="py-8 text-center text-xs text-[#64748B]">当前授权站点暂无评论记录</div>
            ) : (
              reviews.map((r) => (
                <div key={r.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 p-3.5 text-xs">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <CopyCode text={r.review_no} />
                      <Badge tone={r.rating <= 2 ? "rose" : "emerald"}>
                        <Star className="mr-0.5 inline h-3 w-3" />
                        {r.rating} 星 · {r.topic}
                      </Badge>
                      <span className="font-mono font-semibold text-indigo-700">{r.sku_code}</span>
                    </div>
                    <p className="text-slate-700">{r.content}</p>
                  </div>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setSelectedSkuCode(r.sku_code);
                      void runAgent("listing_optimization", r.sku_code);
                    }}
                  >
                    <Sparkles className="h-3.5 w-3.5 text-indigo-600" />
                    调用 Agent 03 生成文案修订建议
                  </Button>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {tab === "archive" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold text-[#171826]">SKU 归档依赖预检（防止带库存/在途/在售 Listing 误删）</div>
              <div className="text-xs text-[#64748B]">已发生业务关联的单据严禁物理删除，仅在零阻塞时允许归档</div>
            </div>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" onClick={() => void checkArchive(selectedSkuCode)}>
                <Layers className="h-3.5 w-3.5" />
                预检 {selectedSkuCode}
              </Button>
              {archiveCheck?.can_archive && canEditSku && (
                <Button size="sm" variant="danger" onClick={() => void confirmArchive(selectedSkuCode)}>
                  <Archive className="h-3.5 w-3.5" />
                  确认归档 {selectedSkuCode}
                </Button>
              )}
            </div>
          </CardHeader>
          <CardContent className="text-xs">
            {!archiveCheck ? (
              <div className="py-8 text-center text-[#64748B]">
                选择右上角目标 SKU 后点击「预检 {selectedSkuCode}」，核查全仓现存、在途、未结 PO 与在售 Listing 依赖
              </div>
            ) : (
              <div className="space-y-3">
                <div className="flex items-center gap-2">
                  <Badge tone={archiveCheck.can_archive ? "emerald" : "rose"}>
                    {archiveCheck.can_archive ? "可安全归档 (0 阻塞)" : `禁止归档 · 存在 ${archiveCheck.blocker_count} 项活跃依赖`}
                  </Badge>
                  <span className="font-mono font-semibold">{archiveCheck.sku_code}</span>
                </div>
                {archiveCheck.blockers?.length > 0 && (
                  <ul className="space-y-1.5 rounded-xl border border-slate-200 bg-slate-50 p-3">
                    {archiveCheck.blockers.map((b: any, i: number) => (
                      <li key={i} className="flex items-center justify-between gap-2">
                        <span className={b.restricted ? "text-amber-800" : "text-slate-700"}>· {b.summary}</span>
                        <Badge tone={b.restricted ? "amber" : "slate"}>{b.restricted ? "跨站点脱敏依赖" : b.type}</Badge>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* Listing Detail / Edit Drawer */}
      {drawerListing && (
        <AccessibleModal
          title={`Listing 详情 · ${drawerListing.msku} (${drawerListing.version_label || "v1.0"})`}
          subtitle={`店铺 ${drawerListing.store_code} · 内部主档 ${drawerListing.sku_code} · ASIN ${drawerListing.asin}`}
          onClose={() => setDrawerListing(null)}
          drawer
          maxWidth="max-w-xl"
        >
          <div className="space-y-4 text-xs">
            <div className="flex flex-wrap gap-2">
              <Badge tone="sky">{drawerListing.marketplace} 站点</Badge>
              <Badge tone="emerald">合规状态：{drawerListing.compliance || "已核验"}</Badge>
              <Badge tone="indigo">版本：{drawerListing.version_label || "v1.0"}</Badge>
            </div>

            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">前台商品标题 (Title)</span>
              <input
                disabled={!canEditListing}
                value={editListingForm.title}
                onChange={(e) => setEditListingForm({ ...editListingForm, title: e.target.value })}
                className={erpInputClass}
              />
            </label>

            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">五点描述卖点 (Bullet Points · 分号分隔)</span>
              <textarea
                rows={4}
                disabled={!canEditListing}
                value={editListingForm.bullet_points}
                onChange={(e) => setEditListingForm({ ...editListingForm, bullet_points: e.target.value })}
                className="w-full rounded-lg border border-slate-300 bg-white p-2.5 text-xs outline-none focus:border-indigo-500 disabled:bg-slate-100"
              />
            </label>

            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">后台搜索词 (Search Terms / Keywords)</span>
              <textarea
                rows={3}
                disabled={!canEditListing}
                value={editListingForm.keywords}
                onChange={(e) => setEditListingForm({ ...editListingForm, keywords: e.target.value })}
                className="w-full rounded-lg border border-slate-300 bg-white p-2.5 text-xs font-mono outline-none focus:border-indigo-500 disabled:bg-slate-100"
              />
            </label>

            {canEditListing ? (
              <div className="flex justify-end gap-2 pt-2">
                <Button variant="outline" onClick={() => setDrawerListing(null)}>
                  关闭
                </Button>
                <Button onClick={() => void handleSaveListing()}>保存并递增版本号</Button>
              </div>
            ) : (
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-[#64748B]">
                当前岗位为只读查阅模式（便于广告拓词与供应链核对），如需修改文案请交接店铺运营处理。
              </div>
            )}
          </div>
        </AccessibleModal>
      )}

      {/* New SKU Modal */}
      {newSkuOpen && (
        <AccessibleModal
          title={canViewCost ? "新建内部 SKU 主档" : "提交新商品建档申请（运营免填采购底价）"}
          subtitle="系统自动拦截重复 SKU 编码；无成本权限岗位提交后自动生成管理员核价待办"
          onClose={() => setNewSkuOpen(false)}
        >
          <div className="grid gap-3 text-xs sm:grid-cols-2">
            <label className="space-y-1">
              <span className="font-medium text-slate-700">内部 SKU 编码 *</span>
              <input
                value={skuForm.sku_code}
                onChange={(e) => setSkuForm({ ...skuForm, sku_code: e.target.value })}
                placeholder="如 SKU-A600"
                className={erpInputClass}
              />
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">首发店铺与币种</span>
              <select
                value={skuForm.store_id}
                onChange={(e) => {
                  const st = stores.find((x) => x.id === e.target.value);
                  setSkuForm({ ...skuForm, store_id: e.target.value, currency: st?.currency || "USD" });
                }}
                className={`${erpSelectClass} w-full`}
              >
                {stores.map((st) => (
                  <option key={st.id} value={st.id}>
                    {st.store_code} ({st.currency})
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1 sm:col-span-2">
              <span className="font-medium text-slate-700">商品中文/英文标准名称 *</span>
              <input
                value={skuForm.title}
                onChange={(e) => setSkuForm({ ...skuForm, title: e.target.value })}
                placeholder="如 折叠便携笔记本支架"
                className={erpInputClass}
              />
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">基准售价 ({skuForm.currency}) *</span>
              <input
                type="number"
                step="0.01"
                value={skuForm.sale_price}
                onChange={(e) => setSkuForm({ ...skuForm, sale_price: e.target.value })}
                className={erpInputClass}
              />
            </label>
            {canViewCost && (
              <label className="space-y-1">
                <span className="font-medium text-slate-700">采购单价 ({skuForm.currency}) *</span>
                <input
                  type="number"
                  step="0.01"
                  value={skuForm.unit_cost}
                  onChange={(e) => setSkuForm({ ...skuForm, unit_cost: e.target.value })}
                  className={erpInputClass}
                />
              </label>
            )}
            <label className="space-y-1">
              <span className="font-medium text-slate-700">安全库存 (件)</span>
              <input
                type="number"
                value={skuForm.safety_stock}
                onChange={(e) => setSkuForm({ ...skuForm, safety_stock: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">最小起订量 MOQ</span>
              <input
                type="number"
                value={skuForm.moq}
                onChange={(e) => setSkuForm({ ...skuForm, moq: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <div className="flex justify-end gap-2 pt-2 sm:col-span-2">
              <Button variant="outline" onClick={() => setNewSkuOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateSku()}>提交建档</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {/* Edit SKU Modal */}
      {editingSku && (
        <AccessibleModal
          title={`编辑主档 · ${editingSku.sku_code}`}
          onClose={() => setEditingSku(null)}
          maxWidth="max-w-lg"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">商品名称</span>
              <input
                value={skuPatchForm.title}
                onChange={(e) => setSkuPatchForm({ ...skuPatchForm, title: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">售价 ({editingSku.currency})</span>
                <input
                  type="number"
                  step="0.01"
                  value={skuPatchForm.sale_price}
                  onChange={(e) => setSkuPatchForm({ ...skuPatchForm, sale_price: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              {canViewCost && (
                <label className="space-y-1">
                  <span className="font-medium text-slate-700">采购成本 ({editingSku.currency})</span>
                  <input
                    type="number"
                    step="0.01"
                    value={skuPatchForm.unit_cost}
                    onChange={(e) => setSkuPatchForm({ ...skuPatchForm, unit_cost: e.target.value })}
                    className={erpInputClass}
                  />
                </label>
              )}
              <label className="space-y-1">
                <span className="font-medium text-slate-700">安全库存</span>
                <input
                  type="number"
                  value={skuPatchForm.safety_stock}
                  onChange={(e) => setSkuPatchForm({ ...skuPatchForm, safety_stock: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">MOQ</span>
                <input
                  type="number"
                  value={skuPatchForm.moq}
                  onChange={(e) => setSkuPatchForm({ ...skuPatchForm, moq: e.target.value })}
                  className={erpInputClass}
                />
              </label>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setEditingSku(null)}>
                取消
              </Button>
              <Button onClick={() => void handlePatchSku()}>保存主档</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {/* New Listing Modal */}
      {newListingOpen && (
        <AccessibleModal title="新增站点 Listing 映射" onClose={() => setNewListingOpen(false)}>
          <div className="grid gap-3 text-xs sm:grid-cols-2">
            <label className="space-y-1">
              <span className="font-medium text-slate-700">目标授权店铺</span>
              <select
                value={newListingForm.store_id}
                onChange={(e) => setNewListingForm({ ...newListingForm, store_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {stores.map((st) => (
                  <option key={st.id} value={st.id}>
                    {st.store_code} ({st.marketplace})
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">绑定内部 SKU</span>
              <select
                value={newListingForm.sku_id}
                onChange={(e) => setNewListingForm({ ...newListingForm, sku_id: e.target.value })}
                className={`${erpSelectClass} w-full`}
              >
                {skus
                  .filter((s) => s.status !== "archived")
                  .map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.sku_code} · {s.title}
                    </option>
                  ))}
              </select>
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">平台 ASIN</span>
              <input
                value={newListingForm.asin}
                onChange={(e) => setNewListingForm({ ...newListingForm, asin: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <label className="space-y-1">
              <span className="font-medium text-slate-700">店铺唯一 MSKU *</span>
              <input
                value={newListingForm.msku}
                onChange={(e) => setNewListingForm({ ...newListingForm, msku: e.target.value })}
                placeholder="如 US-A600-STD"
                className={erpInputClass}
              />
            </label>
            <label className="space-y-1 sm:col-span-2">
              <span className="font-medium text-slate-700">Listing 标题 *</span>
              <input
                value={newListingForm.title}
                onChange={(e) => setNewListingForm({ ...newListingForm, title: e.target.value })}
                placeholder="输入站点前台商品标题"
                className={erpInputClass}
              />
            </label>
            <div className="flex justify-end gap-2 pt-2 sm:col-span-2">
              <Button variant="outline" onClick={() => setNewListingOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateListing()}>创建映射</Button>
            </div>
          </div>
        </AccessibleModal>
      )}
    </div>
  );
}
