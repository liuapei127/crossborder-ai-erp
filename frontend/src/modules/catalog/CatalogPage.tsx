import {Media} from './Media';
import {ProductThumb} from './ProductThumb';
import {ProductReview} from "./ProductReview";
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { Competitors } from "./Competitors";
import {ListingReview, Measurements} from './ListingReview';
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { Head, actor, Metrics, DataState } from "@/components/ui/Workspace";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  Archive,
  Calculator,
  CheckCircle2,
  Eye,
  Layers,
  Plus,
  RefreshCw,
  Sparkles,
  Star,
} from "lucide-react";
import {
  apiFetch,
  fmtMoney,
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
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";

type CatalogTab = "media" | "master" | "specs" | "listings" | "quotes" | "pricing" | "reviews" | "archive";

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
  const [review,setReview]=useState<{code:string;id?:string}>();
  const [stores, setStores] = useState<any[]>([]);
  const [suppliers, setSuppliers] = useState<any[]>([]);
  const [quotes, setQuotes] = useState<any[]>([]);
  const [reviews, setReviews] = useState<any[]>([]);

  const [filter, setFilter] = useState("");
  const [selection, setSelection] = useState("");
  const [ready, setReady] = useState(false);
  const [product,setProduct]=useState<{code:string;store?:string}>();
  const [explicit,setExplicit]=useState("");
  const [loadError, setLoadError] = useState<string | null>(null);
  const masterRow = useRef<HTMLTableRowElement>(null);
  const jumpTo = useRef<string | null>(null);
  const loadVersion = useRef(0);
  const pricingVersion = useRef(0);
  const archiveVersion = useRef(0);
  const search = filter.trim().toLowerCase();
  const matches = skus.filter(s =>
    [s.sku_code, s.title, s.barcode, s.category, s.brand].join(" ").toLowerCase().includes(search));
  const eligible = tab === "master" ? matches : skus;
  const current = eligible.find(s => s.sku_code === selection) ?? eligible[0];
  const selectedSkuCode: string = current?.sku_code ?? "";
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [drawerListing, setDrawerListing] = useState<any | null>(null);
  const [editListingForm, setEditListingForm] = useState({
    title: "",
    bullet_points: "",
    keywords: "",
    listing_status: "active",
  });

  const [sourceText,setSourceText]=useState("");
  const [newSkuOpen, setNewSkuOpen] = useState(false);
  const [skuForm, setSkuForm] = useState({
    sku_code: "",
    barcode: "",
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
    barcode: "",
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
    sku_code: "",
    target_price: "29.99",
    est_acos_pct: "25",
    platform_fee_pct: "15",
    fulfillment_fee: "4.50",
    head_haul_cost: "1.20",
  });
  const [pricingRes, setPricingRes] = useState<any | null>(null);
  const [archiveCheck, setArchiveCheck] = useState<any | null>(null);

  const loadAll = useCallback(async () => {
    const version = ++loadVersion.current;
    setLoading(true);
    setLoadError(null);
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
      if (version !== loadVersion.current) return;
      setSkus(sRes.items || []);
      setListings(lRes.items || []);
      setStores(stRes.items || []);
      setReviews(revRes?.items || []);
      setQuotes(qRes?.items || []);
      setSuppliers(supRes?.items || []);

      setReady(true);
    } catch (e) {
      if (version === loadVersion.current) setLoadError(e instanceof Error ? e.message : String(e));
    } finally {
      if (version === loadVersion.current) setLoading(false);
    }
  }, [canViewCost]);

  useEffect(() => {
    setTab(isAdsRole ? "listings" : "master");
    setProduct(undefined);setExplicit("");setReview(undefined);setDrawerListing(null);
    setPricingRes(null);
    setArchiveCheck(null);
    void loadAll();
    return () => { loadVersion.current++; };
  }, [userVersion, isAdsRole, loadAll]);

  useEffect(() => {
    if (!deepLink || deepLink.module !== "catalog") return;
    if(deepLink.tab?.startsWith("product-review/")){
      setProduct({code:deepLink.refId||"",store:deepLink.tab.slice("product-review/".length)});
      setSelection(deepLink.refId||"");
      setTab("master");
      setFilter(deepLink.refId||"");
      return;
    }
    if (deepLink.tab==="pricing" && !isAdsRole) setTab("pricing");
    else if (deepLink.refId?.startsWith("REV-")) {
      setTab("reviews");
    } else if (deepLink.refId?.startsWith("SKU-")) {
      jumpTo.current = deepLink.refId;
      setSelection(deepLink.refId);
      setFilter(deepLink.refId);
      const next = deepLink.tab;
      if (next === "listings" || (next === "quotes" && canViewCost && !isAdsRole)
          || (!isAdsRole && (next === "media" || next === "reviews" || next === "archive" || next === "specs"))) {
        setTab(next);
      } else setTab("master");
    }
  }, [deepLink]);

  function openProduct() {
    setProduct({code:explicit===selectedSkuCode || (search && matches.length===1) ? selectedSkuCode : ""});
  }

  function openListingDrawer(lst: any) {
    chooseSku(skus.find(s => s.id === lst.sku_id));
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
      if (skuForm.barcode.trim()) payload.barcode = skuForm.barcode.trim();
      if (skuForm.store_id) payload.store_id = skuForm.store_id;
      if (canViewCost) payload.unit_cost = Number(skuForm.unit_cost);
      const created = await apiFetch<any>("/api/catalog/skus", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setNewSkuOpen(false);
      setSkuForm(prev => ({ ...prev, sku_code: "", barcode: "", title: "" }));
      setFilter(created.sku_code);
      setSelection(created.sku_code);
      jumpTo.current = created.sku_code;
      setTab("master");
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
        barcode: skuPatchForm.barcode.trim() || null,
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
      const updated = await apiFetch<any>(`/api/catalog/listings/${drawerListing.id}?version=${encodeURIComponent(drawerListing.version_label)}`, {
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
      setQuoteOpen(false);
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
    if (!current || pricingForm.sku_code !== selectedSkuCode) return;
    const version = ++pricingVersion.current;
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
      if (version === pricingVersion.current) setPricingRes(res);
    } catch (e) {
      if (version === pricingVersion.current) setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function checkArchive(skuCode: string) {
    if (!skuCode) return;
    const version = ++archiveVersion.current;
    setErr(null);
    try {
      const res = await apiFetch<any>(`/api/catalog/skus/${encodeURIComponent(skuCode)}/archive-precheck`);
      if (version === archiveVersion.current) setArchiveCheck(res);
    } catch (e) {
      if (version === archiveVersion.current) setErr(e instanceof Error ? e.message : String(e));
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
        { key: "media", label: "商品素材中心" },
        { key: "specs", label: "属性分类与品牌标签" },
        { key: "listings", label: "多站点Listing与文案", badge: listings.length },
        ...(canViewCost ? [{ key: "quotes" as CatalogTab, label: "供应商报价版本", badge: quotes.length }] : []),
        { key: "pricing", label: "促销活动试算" },
        { key: "reviews", label: "竞品监控快照", badge: reviews.length, alert: reviews.some((r) => r.rating <= 2) },
        { key: "archive", label: "归档与操作日志" },
      ];

  const {go}=useWorkspace();
  const [quoteOpen,setQuoteOpen]=useState(false);
  function chooseSku(s: any) {
    if (!s) return;
    if (tab !== "master") setFilter("");
    setSelection(s.sku_code);
    setExplicit(s.sku_code);
  }
  // Keep the visible row, tools, and pricing form on the same authorized SKU.
  useEffect(() => {
    if (current) {
      setSelection(current.sku_code);
      setPricingForm(p => p.sku_code === current.sku_code ? p : {
        ...p, sku_code: current.sku_code, target_price: String(current.sale_price ?? ""),
      });
    }
    pricingVersion.current++;
    archiveVersion.current++;
    setPricingRes(null);
    setArchiveCheck(null);
  }, [selectedSkuCode]);
  useEffect(() => {
    if (tab !== "master" || !ready || loading || !jumpTo.current || !masterRow.current) return;
    if (jumpTo.current !== selectedSkuCode) return;
    const frame = requestAnimationFrame(() => {
      masterRow.current?.scrollIntoView({block: "center", inline: "nearest"});
      jumpTo.current = null;
    });
    return () => cancelAnimationFrame(frame);
  }, [deepLink, ready, loading, tab, selectedSkuCode]);
  useEffect(() => {
    if (tab === "archive" && selectedSkuCode) void checkArchive(selectedSkuCode);
    return () => { archiveVersion.current++; };
  }, [tab, selectedSkuCode]);

  const pending=listings.filter(x=>["draft","pending","pending_approval"].includes(x.listing_status));
  const quality=(x:any)=>Math.round(100*[x.title,x.brand,x.category,x.sku_code,x.sale_price,x.specs?.material,x.specs?.weight_g,x.specs?.box_cm?.length===3].filter(Boolean).length/8);
  const createSku=()=>{
    setErr(null);
    setSkuForm(prev=>({...prev,store_id:stores[0]?.id||"",currency:stores[0]?.currency||"USD"}));
    setSourceText("");
    setNewSkuOpen(true);
  };
  if (!ready) return <DataState title="商品中心" loading={loading} error={loadError} retry={loadAll}/>;
  return (
    <div className="v214 catalog">
      <Head title="商品中心 & 多站点 Listing"
        sub={<>演示数据 · {actor(profile)}{loading && <span role="status"> · 正在更新…</span>}</>}
        info={<>
              <p>1. 内部 SKU (`skus.sku_code`) 为全站唯一业务主粒度；Amazon ASIN / MSKU 经 `listings` 表独立映射与版本迭代。</p>
              <p>2. 非成本授权岗位（运营、广告）自动隐藏采购底价与供应商报价页签，仅展示授权站点商品。</p>
              <p>3. 归档预检校验全局在售 Listing、库存余额与未结采购单，未授权依赖脱敏提示但不放行误归档。</p>
        </>}
        more={<>
          <CsvExportButton
            filename="catalog_skus.csv"
            headers={["SKU", "商品条码", "名称", "分类", "售价", "币种", ...(canViewCost ? ["采购成本"] : []), "安全库存", "MOQ"]}
            rows={skus.map((s) => [
              s.sku_code,
              s.barcode || "",
              s.title,
              s.category,
              s.sale_price,
              s.currency,
              ...(canViewCost ? [s.unit_cost] : []),
              s.safety_stock,
              s.moq,
            ])}
          />
          <Button size="sm" variant="outline" onClick={() => setReview({code:selectedSkuCode})} disabled={!selectedSkuCode}>
            优化 Listing（{selectedSkuCode || "请选择商品"}）
          </Button>

          <Button size="sm" onClick={() => openProduct()} disabled={!selectedSkuCode}>
            <Sparkles className="h-3.5 w-3.5" />
            资料复核 · Agent 01
          </Button>
              <Button size="sm" variant="outline" onClick={() => void loadAll()} disabled={loading}>
                <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
                刷新
              </Button>
        </>}>
        {!isAdsRole && <button onClick={()=>setTab("pricing")}>定价与贡献利润测算</button>}
        {canEditSku && !isAdsRole && <button className="bi-primary" aria-label="添加产品（建档查重）" onClick={createSku}>＋ 添加产品</button>}
      </Head>
      {loadError && <div role="alert" className="data-error">更新失败，仍显示上次结果。{loadError}<button onClick={() => void loadAll()}>重试</button></div>}
      <Metrics plain items={[
        {label:"授权 SKU 数",value:skus.length+" 个",sub:"含已归档 "+skus.filter(x=>x.status==="archived").length+" 个 · "+stores.map(x=>x.marketplace||x.currency).sort().reverse().join(" / "),data:skus.map(x=>Number(x.status==="active"))},
        {label:"属性完整度均分",value:skus.length?Math.round(skus.reduce((n,x)=>n+quality(x),0)/skus.length)+"%":"—",sub:"未知尺寸/净重保持空值不编造",data:skus.map(quality),hint:"按标题、品牌、类目、编码、售价、材质、净重和包装尺寸核对"},
        {label:"已映射 Listing 数",value:listings.length+" 条",sub:"按 SKU × 店铺独立维护版本",data:skus.map(x=>listingsBySku[x.id]?.length||0)},
        {label:"待审 Listing 草稿",value:pending.length+" 条",sub:"审核通过后更新对应站点版本",data:skus.map(x=>pending.filter(y=>y.sku_id===x.id).length)}
      ]}/>

      {product&&<ProductReview key={userVersion} skus={skus} rows={listings} initial={product} reload={loadAll}
        close={()=>setProduct(undefined)} listing={(code,id)=>{setProduct(undefined);setReview({code,id})}}/>}

      <SubTabs active={tab} onChange={setTab} tabs={visibleTabs} ariaLabel="商品中心子页签" />

      {tab!=="master"&&tab!=="listings"&&<div className="d-chips sku-chips">
        {skus.map(s=><button key={s.id} aria-pressed={selectedSkuCode===s.sku_code} title={s.title} onClick={()=>chooseSku(s)}>{s.sku_code} · {s.title.slice(0,7)}</button>)}
      </div>}
      {tab==='media'&&current&&<Media key={current.id} sku={current} stores={stores} listings={listings.filter(l=>l.sku_id===current.id)}/>}
      {tab==="listings"&&<div className="d-note">多站点完全隔离　同一内部 SKU 在不同站点拥有独立的 ASIN、MSKU、语言、售价与文案版本。修改时请先核对目标店铺，审批通过后仅更新对应站点的本地版本。</div>}
      {tab==="quotes"&&<div className="d-note">报价排序与历史保护　按供应商、币种与版本记录新报价，选用后更新主档成本。新报价仅作为未来比价和采购草稿参考，不会回写已创建的采购订单或历史结算记录。</div>}
      {tab==="pricing"&&<div className="d-note">原售价保护　促销试算采用独立参数，不会覆盖商品原始售价或修改平台 Listing。</div>}
      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {tab === "master" && (
        <Card>
          <CardHeader className="catalog-toolbar">
            <div><span>商品主档</span><span className="current-sku" aria-live="polite">
              {current ? "当前商品 · " + selectedSkuCode : "未选中商品"}
            </span></div>
            <div className="catalog-query">
              <input aria-label="搜索商品" placeholder="搜索 SKU / 商品名 / 条码 / 类目" value={filter}
                onChange={e => { jumpTo.current = null; setFilter(e.target.value); }} />
              {filter && <button type="button" onClick={() => setFilter("")}>清除筛选</button>}
            </div>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="sku-table text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th>SKU / 条码</th><th>商品名称 / 类目</th><th>站点 / 币种</th>
                  <th className="text-right">{canViewCost?"成本 / ":""}售价</th>
                  <th>属性完整度</th><th>多站点 Listing</th><th>状态</th><th>操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {matches.map((s) => {
                  const selected = s.sku_code === selectedSkuCode;
                  const mapped = listingsBySku[s.id] || [];
                  return (
                    <tr
                      key={s.id}
                      ref={selected ? masterRow : undefined}
                      aria-selected={selected}
                      onClick={() => chooseSku(s)}
                      className={`cursor-pointer transition ${
                        selected ? "border-l-[3px] border-l-indigo-600 bg-indigo-50/60" : "hover:bg-slate-50/70"
                      }`}
                    >
                      <td className="px-4 py-3">
                        <ProductThumb code={s.sku_code}/>
                        <CopyCode text={s.sku_code} className="text-indigo-700" />
                        <small className="block font-mono text-slate-500">{s.barcode||"暂无条码"}</small>
                      </td>
                      <td className="px-4 py-3">
                        <button className="sku-name" type="button" onClick={e => {e.stopPropagation(); chooseSku(s)}}
                          aria-label={"选择 " + s.sku_code} aria-pressed={selected}>{s.title}</button>
                        <div className="mt-0.5 text-[11px] text-[#64748B]">
                          {s.brand} · {s.category}
                        </div>
                      </td>
                      <td>
                        <div>{mapped.map(m=>m.marketplace).join(" / ")||"—"} · {s.currency}</div>
                        {Object.entries(s.visible_compliance||{}).slice(0,2).map(([site,text])=>
                          <div key={site} className="mt-1"><Badge tone={String(text).includes("已")?"emerald":"amber"}>{site} {String(text||"待核实")}</Badge></div>)}
                      </td>
                      <td className="text-right">
                        {canViewCost && <>{s.unit_cost??"待核价"} / </>}<b>{s.sale_price??"—"}</b>
                        <div className="text-slate-500">MOQ {s.moq} · 安全 {s.safety_stock}</div>
                      </td>
                      <td><progress className="block w-20 accent-indigo-600" max={100} value={quality(s)}/>{quality(s)}%</td>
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
                                {m.store_code.replace("-MAIN","")} {m.version_label || "v1.0"}
                              </button>
                            ))
                          ) : (
                            <span className="text-[11px] text-[#64748B]">未映射站点</span>
                          )}
                        </div>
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
                        <td className="px-4 py-3 text-left" onClick={(e) => e.stopPropagation()}>
                        <div className="sku-actions">
                          {canEditSku && !isAdsRole && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              chooseSku(s);
                              setErr(null);
                              setEditingSku(s);
                              setSkuPatchForm({
                                title: s.title,
                                barcode: s.barcode || "",
                                sale_price: String(s.sale_price ?? ""),
                                unit_cost: s.unit_cost !== null ? String(s.unit_cost) : "",
                                safety_stock: String(s.safety_stock ?? 20),
                                moq: String(s.moq ?? 100),
                              });
                            }}
                          >
                            校订属性
                          </Button>)}
                          <Button size="sm" variant="outline" aria-label={"复核资料 "+s.sku_code}
                            onClick={()=>{chooseSku(s);setProduct({code:s.sku_code})}}>资料复核</Button>
                          {mapped[0] && <Button size="sm" variant="outline" onClick={()=>openListingDrawer(mapped[0])}>看 Listing</Button>}
                          {profile?.allowed_modules.includes("inventory") && <Button size="sm" variant="outline" onClick={()=>go("inventory","balances",s.sku_code)}>库存/经营</Button>}
                        </div></td>
                    </tr>
                  );
                })}
              </tbody>
            </ResponsiveTable>
            {!matches.length && <div className="list-empty" role="status">
              {search ? "没有匹配的商品，请更换关键词或清除筛选。" : "当前权限范围内暂无商品。"}
            </div>}
          </CardContent>
        </Card>
      )}

      {tab === "specs" && (
        <Card>
          <div className="d-head"><div><h3>{selectedSkuCode} · 属性校订与完整度</h3><p>商品原文　{current?.title} · 未提供的规格保留为空，认证范围按岗位授权展示。</p></div>
            <Button variant="outline" onClick={()=>openProduct()} disabled={!selectedSkuCode}>核对商品资料 · 01</Button>
            {canEditSku&&current&&<Button onClick={()=>{const s=current;
                              chooseSku(s);
                              setErr(null);
                              setEditingSku(s);
                              setSkuPatchForm({
                                title: s.title,
                                barcode: s.barcode || "",
                                sale_price: String(s.sale_price ?? ""),
                                unit_cost: s.unit_cost !== null ? String(s.unit_cost) : "",
                                safety_stock: String(s.safety_stock ?? 20),
                                moq: String(s.moq ?? 100),
                              });
            }}>校订属性</Button>}</div>
          {current&&canEditSku&&<Measurements key={current.id} sku={current} reload={loadAll}/>}
          {current&&<><ResponsiveTable><thead><tr><th>属性项</th><th>当前主档值</th><th>数据来源</th><th>完整度</th></tr></thead><tbody>
            {[["内部 SKU",current.sku_code],["商品条码 (EAN/UPC)",current.barcode],["商品名称",current.title],["品牌",current.brand],["类目",current.category],["单件包装尺寸 (cm)",current.specs?.box_cm?.join(" × ")],["单件毛重 (g)",current.specs?.weight_g],["净重 (g)",current.specs?.net_weight_g],["主材质",current.specs?.material],...Object.entries(current.visible_compliance||{})].map(([key,value])=>
              <tr key={key}><td>{key}</td><td>{String(value??"—")}</td><td>商品主档</td><td><Badge tone={value?"emerald":"amber"}>{value?"已填":"待补充"}</Badge></td></tr>)}
          </tbody></ResponsiveTable><div className="d-note mt-3">当前属性完整度 {quality(current)}% · 以名称、品牌、类目、编码、售价、材质、毛重和箱规八项为准。</div></>}
        </Card>
      )}

      {tab === "listings" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold">多站点 Listing 与文案版本</div>
              <div className="text-xs text-[#64748B]">点击「查看详情」可审阅五点卖点、后台关键词与对应站点合规状态</div>
            </div>
            {canEditListing && (
              <Button
                size="sm"
                onClick={() => {
                  setNewListingForm({
                    store_id: stores[0]?.id || "",
                    sku_id: current?.id || skus[0]?.id || "",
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
                新增多站点独立 Listing
              </Button>
            )}
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[780px] text-left text-xs">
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
                      <ProductThumb code={l.sku_code}/>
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
                      <Button size="sm" variant="outline" onClick={()=>setReview({code:l.sku_code,id:l.id})}>诊断与版本</Button>
                      <Button size="sm" variant="outline" onClick={() => openListingDrawer(l)}>
                        <Eye className="h-3.5 w-3.5" />
                        {canEditListing ? "查看 / 编辑文案" : "查看 Listing 详情"}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {tab === "quotes" && canViewCost && (
        <>
          {quoteOpen&&<AccessibleModal title={"新增供应商报价版本 · "+selectedSkuCode} onClose={()=>setQuoteOpen(false)}
            footer={<><Button variant="outline" onClick={()=>setQuoteOpen(false)}>取消</Button>
              <Button disabled={!canPurchase} onClick={()=>void handleCreateQuote()}>保存新报价版本</Button></>}>
            <div className="d-note mb-4">新增报价仅作为未来比价与新建采购草稿参考，不会修改已创建的历史采购单价格。</div>
            <div className="grid gap-4">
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
            {err&&<p role="alert">{err}</p>}
            </div></AccessibleModal>}

          <Card>
            <CardHeader className="flex flex-wrap items-center justify-between gap-2">
              <div>{selectedSkuCode} · 供应商报价版本<p className="text-xs">选用报价后同步更新主档采购成本，历史订单保留原价。</p></div>
              {canPurchase&&<Button onClick={()=>{setQuoteForm({...quoteForm,sku_id:current?.id||""});setQuoteOpen(true)}}>新增报价版本</Button>}
            </CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <ResponsiveTable className="w-full min-w-[660px] text-left text-xs">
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
                  {quotes.filter(q=>q.sku_code===selectedSkuCode).map((q) => (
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
              </ResponsiveTable>
            </CardContent>
          </Card>
        </>
      )}

      {tab === "pricing" && (
        <div className="grid gap-4">
          <Card>
            <CardHeader>
              <div>{selectedSkuCode} · 促销活动试算<p className="text-xs">根据目标售价、广告费率、平台费和履约成本测算贡献利润。</p></div>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <label className="space-y-1">
                  <span className="text-[#64748B]">试算 SKU</span>
                  <select
                    value={pricingForm.sku_code}
                    onChange={e=>chooseSku(skus.find(s=>s.sku_code===e.target.value))}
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
              <Button onClick={() => void runPricingCalc()} disabled={!current || pricingForm.sku_code !== selectedSkuCode} className="w-full">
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
        <>
          {current && <Competitors key={current.id} sku={current} edit={canEditListing}
            stores={stores.filter(s=>listings.some(l=>l.sku_id===current.id && l.store_id===s.id))} />}
          <details className="d-pad"><summary>授权站点买家评论与差评文案联动修复</summary>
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
                    disabled={!skus.some(s => s.sku_code === r.sku_code)}
                    onClick={() => {
                      chooseSku(skus.find(s => s.sku_code === r.sku_code));
                      setReview({code:r.sku_code});
                    }}
                  >
                    <Sparkles className="h-3.5 w-3.5 text-indigo-600" />
                    调用 Agent 03 生成文案修订建议
                  </Button>
                </div>
              ))
            )}
          </CardContent>
          </details>
        </>
      )}

      {tab === "archive" && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div>产品归档影响预检 · {selectedSkuCode}</div>
              <div className="text-xs text-[#64748B]">已发生业务关联的单据严禁物理删除，仅在零阻塞时允许归档</div>
            </div>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" disabled={!selectedSkuCode} onClick={() => void checkArchive(selectedSkuCode)}>
                <Layers className="h-3.5 w-3.5" />
                预检 {selectedSkuCode}
              </Button>
              {archiveCheck?.sku_code===selectedSkuCode && archiveCheck?.can_archive && canEditSku && (
                <Button size="sm" variant="danger" onClick={() => void confirmArchive(selectedSkuCode)}>
                  <Archive className="h-3.5 w-3.5" />
                  确认归档 {selectedSkuCode}
                </Button>
              )}
            </div>
          </CardHeader>
          <CardContent className="text-xs">
            <div className="d-grid">{[["活动 Listing",listings.filter(l=>l.sku_id===current?.id).length],["商品完整度",current?quality(current)+"%":"—"],["依赖阻塞",archiveCheck?.blocker_count??"—"],["归档状态",archiveCheck?(archiveCheck.can_archive?"可归档":"已拦截"):"核对中"]].map(([k,v])=><div key={k}>{k}<strong>{v}</strong></div>)}</div>
            {!archiveCheck ? (
              <div className="py-8 text-center text-[#64748B]">
                选择上方目标 SKU 后点击「预检 {selectedSkuCode}」，核查全仓现存、在途、未结 PO 与在售 Listing 依赖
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
              <Badge tone="emerald">合规状态：{drawerListing.compliance || "待核实"}</Badge>
              <Badge tone="indigo">版本：{drawerListing.version_label || "v1.0"}</Badge>
            </div>

            <Button variant="outline" onClick={()=>{
              setProduct({code:drawerListing.sku_code,store:drawerListing.store_id});setDrawerListing(null);
            }}>用本站证据复核商品资料</Button>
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
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setNewSkuOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateSku()}>提交建档</Button>
          </>}
          title={canViewCost ? "添加产品 · 建档查重" : "提交新商品建档申请（运营免填采购底价）"}
          subtitle="系统自动拦截重复 SKU 编码与商品条码；无成本权限岗位提交后自动生成管理员核价待办"
          onClose={() => setNewSkuOpen(false)}
        >
          <div className="grid gap-3 text-xs sm:grid-cols-2">
            <details className="sm:col-span-2 sku-extract">
              <summary>粘贴供应商资料自动填写</summary>
              <label><span>供应商资料原文</span>
                <textarea value={sourceText} onChange={e=>setSourceText(e.target.value)} placeholder="SKU：A600　商品名称：折叠置物架　品牌：DemoBrand　条码：EAN-6900001006006"/></label>
              <Button variant="outline" disabled={!sourceText.trim()} onClick={()=>{
                const sku = sourceText.match(/(?:SKU[：: -]*)?\b([A-Z]\d{3,})\b/i)?.[1];
                const title = sourceText.match(/(?:商品名称|品名)[：:]\s*([^，,；;　\n]+)/)?.[1];
                const brand = sourceText.match(/品牌[：:]\s*([^，,；;　\n]+)/)?.[1];
                const barcode = sourceText.match(/条码[：:]\s*([A-Z0-9-]+)/i)?.[1] || sourceText.match(/\b((?:EAN|UPC)-[A-Z0-9-]+)\b/i)?.[1];
                setSkuForm(prev => ({...prev, sku_code:sku ? "SKU-"+sku.toUpperCase() : prev.sku_code,
                  barcode:barcode ? barcode.trim().toUpperCase() : prev.barcode,
                  title:title?.trim()||prev.title, brand:brand?.trim()||prev.brand}));
              }}>提取并填写</Button>
              <details className="mt-2"><summary>演示样例与查重测试</summary>
                <div className="flex flex-wrap gap-2">
                  <Button variant="ghost" onClick={()=>setSourceText("SKU：A600　商品名称：折叠置物架　品牌：DemoBrand　条码：EAN-6900001006006")}>填入示例资料</Button>
                  <Button variant="ghost" onClick={()=>setSkuForm({...skuForm,sku_code:"SKU-A100",barcode:"EAN-6900001001001"})}>填入 A100 测试查重</Button>
                </div>
              </details>
            </details>
            {skus.some(s=>s.sku_code===skuForm.sku_code.trim().toUpperCase())&&<p className="sm:col-span-2 text-rose-700" role="alert">当前授权范围已有该 SKU，请核对编码。</p>}
            {skuForm.barcode.trim()&&skus.some(s=>(s.barcode||"").toUpperCase()===skuForm.barcode.trim().toUpperCase())&&<p className="sm:col-span-2 text-rose-700" role="alert">当前授权范围已有该商品条码，请核对条码。</p>}
            {err&&<p className="sm:col-span-2 text-rose-700" role="alert">{err}</p>}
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
              <span className="font-medium text-slate-700">商品条码 (EAN / UPC)</span>
              <input
                value={skuForm.barcode}
                onChange={(e) => setSkuForm({ ...skuForm, barcode: e.target.value })}
                placeholder="如 EAN-6900001006006（全局查重）"
                className={`${erpInputClass} font-mono`}
              />
            </label>
            <label className="space-y-1 sm:col-span-2">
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

            <label><span>类目</span><input value={skuForm.category} onChange={e=>setSkuForm({...skuForm,category:e.target.value})}/></label>
            <label><span>品牌</span><input value={skuForm.brand} onChange={e=>setSkuForm({...skuForm,brand:e.target.value})}/></label>
          </div>
        </AccessibleModal>
      )}

      {/* Edit SKU Modal */}
      {editingSku && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setEditingSku(null)}>
                取消
              </Button>
              <Button onClick={() => void handlePatchSku()}>保存主档</Button>
          </>}
          title={`编辑主档 · ${editingSku.sku_code}`}
          onClose={() => setEditingSku(null)}
          maxWidth="max-w-lg"
        >
          <div className="space-y-3 text-xs">
            {skuPatchForm.barcode.trim()&&skus.some(s=>s.id!==editingSku.id&&(s.barcode||"").toUpperCase()===skuPatchForm.barcode.trim().toUpperCase())&&<p className="text-rose-700" role="alert">当前授权范围已有该商品条码，请核对条码。</p>}
            {err&&<p className="text-rose-700" role="alert">{err}</p>}
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">商品名称</span>
              <input
                value={skuPatchForm.title}
                onChange={(e) => setSkuPatchForm({ ...skuPatchForm, title: e.target.value })}
                className={erpInputClass}
              />
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">商品条码 (EAN / UPC)</span>
              <input
                value={skuPatchForm.barcode}
                onChange={(e) => setSkuPatchForm({ ...skuPatchForm, barcode: e.target.value })}
                placeholder="如 EAN-6900001001001（留空清除）"
                className={`${erpInputClass} font-mono`}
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
            </div>
        </AccessibleModal>
      )}

      {review&&<ListingReview rows={listings.filter(l=>l.sku_code===review.code)} initial={review.id} close={()=>setReview(undefined)} reload={loadAll}/>}
      {/* New Listing Modal */}
      {newListingOpen && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setNewListingOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateListing()}>创建映射</Button>
          </>} title="新增多站点独立 Listing" onClose={() => setNewListingOpen(false)}>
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
            </div>
        </AccessibleModal>
      )}
    </div>
  );
}
