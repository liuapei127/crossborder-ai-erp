import { useEffect, useState } from "react";
import { Sparkles } from "lucide-react";
import { apiFetch, runAIScenario, type AIScenarioResponse } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

export function SalesAdsPage({ mode, userVersion }: { mode: "sales" | "ads"; userVersion: number }) {
  const [orders, setOrders] = useState<any[]>([]);
  const [ads, setAds] = useState<any[]>([]);
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (mode === "sales") {
      apiFetch<{ items: any[] }>("/api/sales-ads/orders?limit=15")
        .then((d) => setOrders(d.items))
        .catch((e) => setErr(e instanceof Error ? e.message : String(e)));
    } else {
      apiFetch<{ items: any[] }>("/api/sales-ads/ads/summary?days=7")
        .then((d) => setAds(d.items))
        .catch((e) => setErr(e instanceof Error ? e.message : String(e)));
    }
  }, [mode, userVersion]);

  async function runAgent(key: string) {
    setLoadingAi(true);
    setErr(null);
    try {
      setAiResult(await runAIScenario(key));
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
          <h1 className="text-xl font-bold text-slate-900">
            {mode === "sales" ? "销售中心（订单管理）" : "广告中心（日事实与 ACOS/ROAS 诊断）"}
          </h1>
          <p className="text-xs text-slate-500">
            负责人：成员 B · 负责销售订单、广告投放以及 Agent 04（销售异常诊断）与 Agent 05（广告投放诊断）
          </p>
        </div>
        <div className="flex gap-2">
          <Button size="sm" onClick={() => runAgent(mode === "sales" ? "sales_anomaly" : "ad_diagnosis")} disabled={loadingAi}>
            <Sparkles className="h-3.5 w-3.5" />
            {mode === "sales" ? "运行 Agent 04 · 销售异常诊断" : "运行 Agent 05 · 广告投放诊断"}
          </Button>
        </div>
      </div>

      <AIPanel title="成员 B · 销售与广告 AI 诊断面板" result={aiResult} loading={loadingAi} error={err} />

      {mode === "sales" ? (
        <Card>
          <CardHeader><span className="text-sm font-semibold">最近销售订单（按店铺权限过滤）</span></CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-4 py-2">内部订单号</th>
                  <th className="px-4 py-2">平台订单号</th>
                  <th className="px-4 py-2">店铺</th>
                  <th className="px-4 py-2">日期</th>
                  <th className="px-4 py-2">SKU × 数量</th>
                  <th className="px-4 py-2">状态</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {orders.map((o) => (
                  <tr key={o.id}>
                    <td className="px-4 py-2 font-mono font-semibold">{o.order_no}</td>
                    <td className="px-4 py-2 font-mono text-slate-500">{o.platform_order_no}</td>
                    <td className="px-4 py-2">{o.store_code}</td>
                    <td className="px-4 py-2">{o.order_date}</td>
                    <td className="px-4 py-2">
                      {o.items.map((i: any) => `${i.sku_code} × ${i.ordered_qty} (${i.unit_price} ${o.currency})`).join(", ")}
                    </td>
                    <td className="px-4 py-2">
                      <Badge tone={o.status === "paid" ? "amber" : "emerald"}>{o.status}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      ) : (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold">近 7 天广告聚合汇总（按店铺 / 币种 / 归因窗口隔离）</span>
            <Badge tone="slate">ACOS = SUM(spend) / SUM(attributed_sales)</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-4 py-2">活动名称</th>
                  <th className="px-4 py-2">SKU</th>
                  <th className="px-4 py-2">归因窗口</th>
                  <th className="px-4 py-2">花费</th>
                  <th className="px-4 py-2">归因销售额</th>
                  <th className="px-4 py-2">ACOS / ROAS</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {ads.map((a) => (
                  <tr key={`${a.campaign_id}-${a.currency}`}>
                    <td className="px-4 py-2 font-medium">{a.campaign_name}</td>
                    <td className="px-4 py-2 font-mono font-semibold">{a.sku_code}</td>
                    <td className="px-4 py-2">{a.attribution_window}</td>
                    <td className="px-4 py-2">{a.spend} {a.currency}</td>
                    <td className="px-4 py-2">{a.attributed_sales} {a.currency}</td>
                    <td className="px-4 py-2">
                      <Badge tone={a.flag === "high_acos" ? "rose" : "emerald"}>
                        ACOS {a.acos_pct}% · ROAS {a.roas}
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
  );
}
