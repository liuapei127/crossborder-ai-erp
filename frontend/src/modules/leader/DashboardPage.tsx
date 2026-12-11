import { useEffect, useState } from "react";
import { Sparkles, TrendingDown } from "lucide-react";
import { apiFetch, runAIScenario, type AIScenarioResponse } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

interface ProfitResp {
  recent_range: string;
  formula: string;
  notice: string;
  totals_by_currency: Record<
    string,
    { revenue: number; cogs: number; platform_fee: number; ad_spend: number; refund: number; contribution_profit: number }
  >;
  items: {
    sku_code: string;
    sku_title: string;
    currency: string;
    revenue: number;
    ad_spend: number;
    refund: number;
    contribution_profit: number;
    profit_delta: number;
  }[];
}

export function DashboardPage({ userVersion }: { userVersion: number }) {
  const [profit, setProfit] = useState<ProfitResp | null>(null);
  const [brief, setBrief] = useState<AIScenarioResponse | null>(null);
  const [loadingBrief, setLoadingBrief] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<ProfitResp>("/api/finance-rma/profit?days=7")
      .then(setProfit)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [userVersion]);

  async function triggerMorningBrief() {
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

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-900">经营驾驶舱 & 每日 AI 晨报</h1>
          <p className="text-xs text-slate-500">
            负责人：组长 · 严守分币种核算（USD/GBP 绝不混加），Agent 11 采用 LangGraph 并行扇出-扇入工作流
          </p>
        </div>
        <Button onClick={triggerMorningBrief} disabled={loadingBrief}>
          <Sparkles className="h-4 w-4" />
          运行 Agent 11 · 生成今日 AI 晨报（LangGraph 并行图）
        </Button>
      </div>

      {/* Multi-currency KPI Cards */}
      {profit && (
        <div className="grid gap-4 md:grid-cols-2">
          {Object.entries(profit.totals_by_currency).map(([curr, t]) => (
            <Card key={curr}>
              <CardHeader className="flex items-center justify-between">
                <span className="text-sm font-semibold text-slate-800">近 7 天经营汇总（{curr}）</span>
                <Badge tone="sky">{profit.recent_range}</Badge>
              </CardHeader>
              <CardContent className="grid grid-cols-3 gap-3 text-xs">
                <div className="rounded-lg bg-slate-50 p-3">
                  <div className="text-slate-500">销售收入</div>
                  <div className="mt-1 text-lg font-bold text-slate-900">
                    {t.revenue.toFixed(2)} {curr}
                  </div>
                </div>
                <div className="rounded-lg bg-slate-50 p-3">
                  <div className="text-slate-500">广告费 + 退款</div>
                  <div className="mt-1 text-lg font-bold text-rose-600">
                    {(t.ad_spend + t.refund).toFixed(2)} {curr}
                  </div>
                </div>
                <div className="rounded-lg bg-indigo-50 p-3">
                  <div className="text-indigo-700">贡献利润（非净利）</div>
                  <div className="mt-1 text-lg font-bold text-indigo-800">
                    {t.contribution_profit.toFixed(2)} {curr}
                  </div>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {/* AI Morning Brief Panel */}
      <AIPanel
        title="Agent 11 · 每日经营诊断晨报（LangGraph Fan-out / Fan-in）"
        result={brief}
        loading={loadingBrief}
        error={error}
      />

      {/* SKU Profit Snapshot */}
      {profit && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <TrendingDown className="h-4 w-4 text-rose-600" />
              <span className="text-sm font-semibold">SKU 贡献利润环比监控（按权限过滤）</span>
            </div>
            <span className="text-xs text-slate-500">{profit.formula}</span>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-4 py-2.5">SKU</th>
                  <th className="px-4 py-2.5">币种</th>
                  <th className="px-4 py-2.5">收入</th>
                  <th className="px-4 py-2.5">广告费</th>
                  <th className="px-4 py-2.5">退款</th>
                  <th className="px-4 py-2.5">贡献利润</th>
                  <th className="px-4 py-2.5">环比变动</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {profit.items.map((row) => (
                  <tr key={`${row.sku_code}-${row.currency}`}>
                    <td className="px-4 py-2.5 font-medium text-slate-900">
                      {row.sku_code} <span className="text-slate-400">· {row.sku_title}</span>
                    </td>
                    <td className="px-4 py-2.5">{row.currency}</td>
                    <td className="px-4 py-2.5">{row.revenue.toFixed(2)}</td>
                    <td className="px-4 py-2.5">{row.ad_spend.toFixed(2)}</td>
                    <td className="px-4 py-2.5">{row.refund.toFixed(2)}</td>
                    <td className="px-4 py-2.5 font-semibold">{row.contribution_profit.toFixed(2)}</td>
                    <td className="px-4 py-2.5">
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
  );
}
