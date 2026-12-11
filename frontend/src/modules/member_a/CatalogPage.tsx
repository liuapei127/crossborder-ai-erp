import { useEffect, useState } from "react";
import { Sparkles } from "lucide-react";
import { apiFetch, runAIScenario, type AIScenarioResponse } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

export function CatalogPage({ userVersion }: { userVersion: number }) {
  const [skus, setSkus] = useState<any[]>([]);
  const [listings, setListings] = useState<any[]>([]);
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([
      apiFetch<{ items: any[] }>("/api/catalog/skus"),
      apiFetch<{ items: any[] }>("/api/catalog/listings"),
    ])
      .then(([s, l]) => {
        setSkus(s.items);
        setListings(l.items);
      })
      .catch((e) => setErr(e instanceof Error ? e.message : String(e)));
  }, [userVersion]);

  async function runAgent(key: string) {
    setLoadingAi(true);
    setErr(null);
    try {
      setAiResult(await runAIScenario(key, { sku_code: "SKU-A100" }));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-900">商品中心 & 多平台 Listing 映射</h1>
          <p className="text-xs text-slate-500">负责人：成员 A · 内部 SKU 为唯一主粒度，负责 Agent 01（商品资料生成）与 Agent 03（Listing 优化）</p>
        </div>
        <div className="flex gap-2">
          <Button size="sm" onClick={() => runAgent("product_enrichment")} disabled={loadingAi}>
            <Sparkles className="h-3.5 w-3.5" />
            运行 Agent 01 · 商品资料生成
          </Button>
          <Button size="sm" variant="outline" onClick={() => runAgent("listing_optimization")} disabled={loadingAi}>
            运行 Agent 03 · Listing 优化
          </Button>
        </div>
      </div>

      <AIPanel title="成员 A · 商品与 Listing AI 面板" result={aiResult} loading={loadingAi} error={err} />

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader><span className="text-sm font-semibold">内部 SKU 主档 ({skus.length})</span></CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-4 py-2">SKU</th>
                  <th className="px-4 py-2">名称</th>
                  <th className="px-4 py-2">成本 / 售价</th>
                  <th className="px-4 py-2">安全库存 / MOQ</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {skus.map((s) => (
                  <tr key={s.id}>
                    <td className="px-4 py-2 font-mono font-semibold text-indigo-700">{s.sku_code}</td>
                    <td className="px-4 py-2">{s.title}</td>
                    <td className="px-4 py-2">{s.unit_cost} / {s.sale_price} {s.currency}</td>
                    <td className="px-4 py-2">{s.safety_stock} / {s.moq}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><span className="text-sm font-semibold">店铺 Listing 映射（受店铺数据权限过滤）</span></CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-4 py-2">店铺 / 站点</th>
                  <th className="px-4 py-2">内部 SKU</th>
                  <th className="px-4 py-2">ASIN / MSKU</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {listings.map((l) => (
                  <tr key={l.id}>
                    <td className="px-4 py-2"><Badge tone="sky">{l.store_code} ({l.marketplace})</Badge></td>
                    <td className="px-4 py-2 font-mono font-semibold">{l.sku_code}</td>
                    <td className="px-4 py-2 font-mono text-slate-600">{l.asin} / {l.msku}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
