import { useEffect, useState } from "react";
import { Sparkles } from "lucide-react";
import { apiFetch, runAIScenario, type AIScenarioResponse } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

export function InventoryLogisticsPage({ mode, userVersion }: { mode: "inventory" | "logistics"; userVersion: number }) {
  const [balances, setBalances] = useState<any[]>([]);
  const [txns, setTxns] = useState<any[]>([]);
  const [shipments, setShipments] = useState<any[]>([]);
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (mode === "inventory") {
      Promise.all([
        apiFetch<{ items: any[] }>("/api/inventory/balances"),
        apiFetch<{ items: any[] }>("/api/inventory/transactions?limit=15"),
      ])
        .then(([b, t]) => {
          setBalances(b.items);
          setTxns(t.items);
        })
        .catch((e) => setErr(e instanceof Error ? e.message : String(e)));
    } else {
      apiFetch<{ items: any[] }>("/api/inventory/shipments")
        .then((s) => setShipments(s.items))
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
            {mode === "inventory" ? "库存仓储（五口径余额 & 幂等流水）" : "物流履约（FBA 头程模拟 & ETA 追踪）"}
          </h1>
          <p className="text-xs text-slate-500">
            负责人：成员 C · 维护全组唯一库存事务服务，负责 Agent 06（库存健康 P0）与 Agent 07（物流 ETA 风险）
          </p>
        </div>
        <Button size="sm" onClick={() => runAgent(mode === "inventory" ? "inventory_health" : "logistics_eta_risk")} disabled={loadingAi}>
          <Sparkles className="h-3.5 w-3.5" />
          {mode === "inventory" ? "运行 Agent 06 · 库存健康扫描 (P0)" : "运行 Agent 07 · 物流 ETA 延误分析"}
        </Button>
      </div>

      <AIPanel title="成员 C · 库存与物流 AI 风控面板" result={aiResult} loading={loadingAi} error={err} />

      {mode === "inventory" ? (
        <div className="space-y-4">
          <Card>
            <CardHeader className="flex items-center justify-between">
              <span className="text-sm font-semibold">五口径库存总览（按仓库权限过滤）</span>
              <Badge tone="indigo">available = on_hand - reserved - damaged - inspection_hold</Badge>
            </CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 text-slate-500">
                  <tr>
                    <th className="px-4 py-2">SKU</th>
                    <th className="px-4 py-2">仓库</th>
                    <th className="px-4 py-2">现有 on_hand</th>
                    <th className="px-4 py-2">锁定 reserved</th>
                    <th className="px-4 py-2">待检 / 次品</th>
                    <th className="px-4 py-2">在途 inbound</th>
                    <th className="px-4 py-2">可用 available</th>
                    <th className="px-4 py-2">库龄(天)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {balances.map((b) => (
                    <tr key={b.id}>
                      <td className="px-4 py-2 font-mono font-semibold">{b.sku_code}</td>
                      <td className="px-4 py-2">{b.warehouse_code}</td>
                      <td className="px-4 py-2">{b.on_hand}</td>
                      <td className="px-4 py-2">{b.reserved}</td>
                      <td className="px-4 py-2">{b.inspection_hold} / {b.damaged}</td>
                      <td className="px-4 py-2">{b.inbound}</td>
                      <td className="px-4 py-2 font-bold text-indigo-700">{b.available}</td>
                      <td className="px-4 py-2">
                        <Badge tone={b.avg_age_days >= 90 ? "rose" : "slate"}>{b.avg_age_days} 天</Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>

          <Card>
            <CardHeader><span className="text-sm font-semibold">最近库存事务流水（含 request_key 幂等追踪）</span></CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 text-slate-500">
                  <tr>
                    <th className="px-4 py-2">流水号</th>
                    <th className="px-4 py-2">类型</th>
                    <th className="px-4 py-2">SKU / 仓库</th>
                    <th className="px-4 py-2">数量变动</th>
                    <th className="px-4 py-2">来源单据</th>
                    <th className="px-4 py-2">幂等键 request_key</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {txns.map((t) => (
                    <tr key={t.id}>
                      <td className="px-4 py-2 font-mono">{t.txn_no}</td>
                      <td className="px-4 py-2"><Badge tone="sky">{t.txn_type}</Badge></td>
                      <td className="px-4 py-2 font-mono">{t.sku_id} @ {t.warehouse_id}</td>
                      <td className="px-4 py-2 font-semibold">{t.qty_delta > 0 ? `+${t.qty_delta}` : t.qty_delta}</td>
                      <td className="px-4 py-2">{t.ref_type}:{t.ref_id}</td>
                      <td className="px-4 py-2 font-mono text-slate-500">{t.request_key}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </div>
      ) : (
        <Card>
          <CardHeader><span className="text-sm font-semibold">FBA 头程与发货追踪（模拟数据）</span></CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-4 py-2">货件号</th>
                  <th className="px-4 py-2">SKU / 目标仓</th>
                  <th className="px-4 py-2">数量</th>
                  <th className="px-4 py-2">承运商 / 追踪号</th>
                  <th className="px-4 py-2">计划 ETA → 预计 ETA</th>
                  <th className="px-4 py-2">状态</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {shipments.map((s) => (
                  <tr key={s.id}>
                    <td className="px-4 py-2 font-mono font-semibold">{s.shipment_no}</td>
                    <td className="px-4 py-2 font-mono">{s.sku_id} → {s.warehouse_id}</td>
                    <td className="px-4 py-2">{s.qty}</td>
                    <td className="px-4 py-2">{s.carrier} / {s.tracking_no}</td>
                    <td className="px-4 py-2">{s.planned_eta || "-"} → <b>{s.estimated_eta || "-"}</b></td>
                    <td className="px-4 py-2">
                      <Badge tone={s.status === "delayed" ? "rose" : "emerald"}>{s.status}</Badge>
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
