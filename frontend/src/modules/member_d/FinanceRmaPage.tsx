import { useEffect, useState } from "react";
import { Sparkles } from "lucide-react";
import { apiFetch, runAIScenario, type AIScenarioResponse } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

export function FinanceRmaPage({ mode, userVersion }: { mode: "finance" | "rma"; userVersion: number }) {
  const [profit, setProfit] = useState<any | null>(null);
  const [returns, setReturns] = useState<any[]>([]);
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (mode === "finance") {
      apiFetch<any>("/api/finance-rma/profit?days=7")
        .then(setProfit)
        .catch((e) => setErr(e instanceof Error ? e.message : String(e)));
    } else {
      apiFetch<{ items: any[] }>("/api/finance-rma/returns")
        .then((d) => setReturns(d.items))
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
            {mode === "finance" ? "财务中心（多币种 SKU 贡献利润核算）" : "售后中心（RMA 退货质检 & 退款追踪）"}
          </h1>
          <p className="text-xs text-slate-500">
            负责人：成员 D · 负责贡献利润口径、退货退款及 Agent 08（利润归因 P0）与 Agent 09（售后退货洞察）
          </p>
        </div>
        <Button size="sm" onClick={() => runAgent(mode === "finance" ? "profit_attribution" : "return_insights")} disabled={loadingAi}>
          <Sparkles className="h-3.5 w-3.5" />
          {mode === "finance" ? "运行 Agent 08 · 利润下降归因 (P0)" : "运行 Agent 09 · 退货原因聚类洞察"}
        </Button>
      </div>

      <AIPanel title="成员 D · 财务与售后 AI 洞察面板" result={aiResult} loading={loadingAi} error={err} />

      {mode === "finance" && profit && (
        <Card>
          <CardHeader className="space-y-1">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-semibold">SKU 贡献利润明细（{profit.recent_range}）</span>
              <Badge tone="amber">未计入：{profit.excluded_items.join("、")}</Badge>
            </div>
            <div className="text-xs text-slate-500">{profit.formula} · {profit.notice}</div>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-4 py-2">SKU</th>
                  <th className="px-4 py-2">币种</th>
                  <th className="px-4 py-2">收入</th>
                  <th className="px-4 py-2">COGS</th>
                  <th className="px-4 py-2">平台费</th>
                  <th className="px-4 py-2">广告费</th>
                  <th className="px-4 py-2">退款</th>
                  <th className="px-4 py-2">贡献利润 (环比)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {profit.items.map((x: any) => (
                  <tr key={`${x.sku_code}-${x.currency}`}>
                    <td className="px-4 py-2 font-mono font-semibold">{x.sku_code}</td>
                    <td className="px-4 py-2">{x.currency}</td>
                    <td className="px-4 py-2">{x.revenue}</td>
                    <td className="px-4 py-2">{x.cogs}</td>
                    <td className="px-4 py-2">{x.platform_fee}</td>
                    <td className="px-4 py-2">{x.ad_spend}</td>
                    <td className="px-4 py-2">{x.refund}</td>
                    <td className="px-4 py-2 font-semibold">
                      {x.contribution_profit}{" "}
                      <Badge tone={x.profit_delta < 0 ? "rose" : "emerald"}>
                        {x.profit_delta >= 0 ? `+${x.profit_delta}` : x.profit_delta}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}

      {mode === "rma" && (
        <Card>
          <CardHeader><span className="text-sm font-semibold">退货单列表（次品严格隔离，不入可用库存）</span></CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-4 py-2">退货单号</th>
                  <th className="px-4 py-2">SKU</th>
                  <th className="px-4 py-2">良品 / 次品</th>
                  <th className="px-4 py-2">原因分类</th>
                  <th className="px-4 py-2">买家原话</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {returns.map((r) => (
                  <tr key={r.id}>
                    <td className="px-4 py-2 font-mono font-semibold">{r.return_no}</td>
                    <td className="px-4 py-2 font-mono">{r.sku_code}</td>
                    <td className="px-4 py-2">{r.qc_sellable_qty} / <span className="text-rose-600">{r.qc_damaged_qty}</span></td>
                    <td className="px-4 py-2"><Badge tone="amber">{r.reason_category}</Badge></td>
                    <td className="px-4 py-2 text-slate-600">{r.customer_comment}</td>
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
