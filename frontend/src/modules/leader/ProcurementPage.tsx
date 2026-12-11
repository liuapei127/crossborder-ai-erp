import { useEffect, useState } from "react";
import { PackageCheck, Sparkles } from "lucide-react";
import { apiFetch, runAIScenario, type AIScenarioResponse } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

interface POItem {
  id: string;
  sku_code: string;
  ordered_qty: number;
  received_qty: number;
  remaining_qty: number;
  unit_cost: number;
}

interface PO {
  id: string;
  po_no: string;
  supplier_name: string;
  warehouse_id: string;
  order_date: string;
  expected_date: string | null;
  currency: string;
  status: string;
  source_draft_id: string | null;
  items: POItem[];
}

export function ProcurementPage({ userVersion }: { userVersion: number }) {
  const [pos, setPos] = useState<PO[]>([]);
  const [skuCode, setSkuCode] = useState("SKU-A100");
  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [aiErr, setAiErr] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);

  function loadPOs() {
    apiFetch<{ items: PO[] }>("/api/procurement/purchase-orders")
      .then((d) => setPos(d.items))
      .catch((e) => setAiErr(e instanceof Error ? e.message : String(e)));
  }

  useEffect(() => {
    loadPOs();
  }, [userVersion]);

  async function runReplenishment() {
    setLoadingAi(true);
    setAiErr(null);
    try {
      const res = await runAIScenario("smart_replenishment", { sku_code: skuCode, target_cover_days: 30 });
      setAiResult(res);
    } catch (e) {
      setAiErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  async function runSupplierEval() {
    setLoadingAi(true);
    setAiErr(null);
    try {
      const res = await runAIScenario("supplier_evaluation");
      setAiResult(res);
    } catch (e) {
      setAiErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  async function handleQuickReceive(po: PO, item: POItem, qty: number) {
    setActionMsg(null);
    try {
      const res = await apiFetch<{ receipt_no: string; po_status: string; inventory_txn_no: string }>(
        `/api/procurement/purchase-orders/${po.id}/receive`,
        {
          method: "POST",
          body: JSON.stringify({
            po_item_id: item.id,
            received_qty: qty,
            qc_status: "passed",
            request_key: `ui-rcv-${po.id}-${Date.now()}`,
          }),
        },
      );
      setActionMsg(`收货过账成功！收货单 ${res.receipt_no}，已调用 C 的库存服务生成流水 ${res.inventory_txn_no}，PO 状态 → ${res.po_status}`);
      loadPOs();
    } catch (e) {
      setActionMsg(`收货失败：${e instanceof Error ? e.message : String(e)}`);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-900">采购供应链 & 智能补货全闭环</h1>
          <p className="text-xs text-slate-500">
            负责人：组长 · Agent 12 使用 LangGraph interrupt() 挂起生成 PO 草稿，人工审批后生成正式 PO 并可收货入库（调用 C 的统一库存服务）
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={skuCode}
            onChange={(e) => setSkuCode(e.target.value)}
            className="h-9 rounded-lg border border-slate-300 bg-white px-3 text-xs font-medium"
          >
            <option value="SKU-A100">SKU-A100（库存覆盖不足）</option>
            <option value="SKU-A400">SKU-A400（英国站断货风险）</option>
            <option value="SKU-A300">SKU-A300（正常）</option>
            <option value="SKU-A500">SKU-A500（滞销无需补货）</option>
          </select>
          <Button onClick={runReplenishment} disabled={loadingAi}>
            <Sparkles className="h-4 w-4" />
            运行 Agent 12 · 智能补货 (LangGraph HITL)
          </Button>
          <Button variant="outline" onClick={runSupplierEval} disabled={loadingAi}>
            运行 Agent 02 · 供应商评估
          </Button>
        </div>
      </div>

      <AIPanel
        title="采购 AI 决策与审批工作区（Agent 12 / Agent 02）"
        result={aiResult}
        loading={loadingAi}
        error={aiErr}
        onDraftExecuted={loadPOs}
      />

      {actionMsg && (
        <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-4 py-3 text-xs font-medium text-indigo-800">
          {actionMsg}
        </div>
      )}

      <Card>
        <CardHeader className="flex items-center justify-between">
          <span className="text-sm font-semibold">采购订单列表（PO）</span>
          <Badge tone="slate">收货过账强校验未收量 + request_key 幂等</Badge>
        </CardHeader>
        <CardContent className="overflow-x-auto p-0">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 text-slate-500">
              <tr>
                <th className="px-4 py-2.5">PO 单号</th>
                <th className="px-4 py-2.5">供应商</th>
                <th className="px-4 py-2.5">目标仓</th>
                <th className="px-4 py-2.5">SKU / 进度</th>
                <th className="px-4 py-2.5">状态</th>
                <th className="px-4 py-2.5">演示收货动作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {pos.map((po) =>
                po.items.map((it) => (
                  <tr key={it.id}>
                    <td className="px-4 py-2.5 font-mono font-semibold text-slate-900">
                      {po.po_no}
                      {po.source_draft_id && (
                        <div className="mt-0.5 text-[10px] text-indigo-600">AI 草稿转单：{po.source_draft_id}</div>
                      )}
                    </td>
                    <td className="px-4 py-2.5">{po.supplier_name}</td>
                    <td className="px-4 py-2.5 font-mono">{po.warehouse_id}</td>
                    <td className="px-4 py-2.5">
                      <b>{it.sku_code}</b> · 已收 {it.received_qty} / 订购 {it.ordered_qty}（剩余 {it.remaining_qty}）
                    </td>
                    <td className="px-4 py-2.5">
                      <Badge tone={po.status === "received" ? "emerald" : "indigo"}>{po.status}</Badge>
                    </td>
                    <td className="px-4 py-2.5">
                      {it.remaining_qty > 0 ? (
                        <div className="flex gap-1.5">
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => handleQuickReceive(po, it, Math.min(20, it.remaining_qty))}
                          >
                            <PackageCheck className="h-3.5 w-3.5" />
                            部分收货 {Math.min(20, it.remaining_qty)}
                          </Button>
                        </div>
                      ) : (
                        <span className="text-slate-400">已全部入库</span>
                      )}
                    </td>
                  </tr>
                )),
              )}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </div>
  );
}
