import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Check, CheckCircle2, Copy, ShieldAlert, Sparkles } from "lucide-react";
import {
  apiFetch,
  fmtMoney,
  fmtPct,
  type ProcurementMeta,
  type SupplierEvaluationAnalysis,
  type SupplierHandoffCheckResp,
  type SupplierScheme,
} from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { errorText, inputClass } from "./ui";

export interface SupplierEvalQuery {
  sku_code?: string;
  supplier_id?: string;
  warehouse_id?: string;
  receiving_warehouse_id?: string;
  store_id?: string;
  recommendation_id?: string;
  from_replenishment?: boolean;
  required_qty?: number;
  required_days?: number;
  target_stage?: "supplier_delivery" | "domestic_arrival" | "overseas_sellable";
  transit_days?: number;
  currency?: string;
  budget?: number;
  freight_per_unit?: number;
  period_days?: number;
  analysis_mode?: "auto" | "quick" | "rules";
  question?: string;
}

const BUCKET_LABELS: Record<string, string> = {
  on_time_full: "按时足量",
  partial_on_time: "部分按时",
  late_full: "延迟到货",
  overdue_unreceived: "到期未收",
  not_due_yet: "尚未到期",
  short_closed: "短装结案",
  missing_expected_date: "缺承诺交期",
  uncommitted: "草稿/待批",
  cancelled: "已取消/驳回",
  missing_receipt_detail: "收货明细缺失",
};

const RISK_TONE: Record<string, "emerald" | "amber" | "rose" | "slate"> = {
  healthy: "emerald",
  watch: "amber",
  high: "rose",
  disabled: "slate",
};

const RISK_TEXT: Record<string, string> = {
  healthy: "表现正常",
  watch: "需关注",
  high: "高风险",
  disabled: "已停用",
};

const TREND_TEXT: Record<string, string> = {
  improving: "改善中",
  stable: "基本稳定",
  deteriorating: "走弱/恶化",
  insufficient_samples: "样本不足",
};

function CopyDraftButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  }
  return (
    <Button size="sm" variant="outline" onClick={copy}>
      {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
      {copied ? "已复制草案" : "复制草案"}
    </Button>
  );
}

export function SupplierEvaluationPanel({
  data,
  meta,
  missingItems = [],
  busy = false,
  onRerun,
  onOpenPO,
  onHandoffAgent12,
}: {
  data: SupplierEvaluationAnalysis;
  meta?: ProcurementMeta;
  missingItems?: string[];
  busy?: boolean;
  onRerun?: (params: SupplierEvalQuery) => void;
  onOpenPO?: (poId: string) => void;
  onHandoffAgent12?: (check: SupplierHandoffCheckResp) => void;
}) {
  const qc = data.quote_comparison;
  const [skuCode, setSkuCode] = useState(qc?.sku_code || "");
  const [requiredQty, setRequiredQty] = useState(qc?.required_qty ? String(qc.required_qty) : "");
  const [requiredDays, setRequiredDays] = useState(qc?.required_days != null ? String(qc.required_days) : "");
  const [targetStage, setTargetStage] = useState<"supplier_delivery" | "domestic_arrival" | "overseas_sellable">(
    (qc?.target_stage as "supplier_delivery" | "domestic_arrival" | "overseas_sellable") || "overseas_sellable",
  );
  const [transitDays, setTransitDays] = useState(qc?.transit_days != null ? String(qc.transit_days) : "15");
  const [receivingWh, setReceivingWh] = useState(qc?.warehouse_budget?.warehouse_id || "");
  const [currency, setCurrency] = useState(qc?.target_currency || "");
  const [budgetText, setBudgetText] = useState(qc?.user_budget != null ? String(qc.user_budget) : "");
  const [freightText, setFreightText] = useState("");
  const [periodDays, setPeriodDays] = useState("");
  const [question, setQuestion] = useState("");
  const [handoffBusy, setHandoffBusy] = useState<string | null>(null);
  const [handoffResult, setHandoffResult] = useState<{ schemeCode: string; resp: SupplierHandoffCheckResp } | null>(null);
  const [handoffErr, setHandoffErr] = useState<string | null>(null);
  const handoffSeq = useRef(0);

  useEffect(() => {
    setSkuCode(qc?.sku_code || "");
    setRequiredQty(qc?.required_qty ? String(qc.required_qty) : "");
    setRequiredDays(qc?.required_days != null ? String(qc.required_days) : "");
    setTargetStage((qc?.target_stage as "supplier_delivery" | "domestic_arrival" | "overseas_sellable") || "overseas_sellable");
    setTransitDays(qc?.transit_days != null ? String(qc.transit_days) : "15");
    setReceivingWh(qc?.warehouse_budget?.warehouse_id || "");
    setCurrency(qc?.target_currency || "");
    setBudgetText(qc?.user_budget != null ? String(qc.user_budget) : "");
    setHandoffResult(null);
    setHandoffErr(null);
    handoffSeq.current += 1;
  }, [data]);

  function submitTrial(useReplenishment = false) {
    if (!onRerun || busy) return;
    const next: SupplierEvalQuery = {
      target_stage: targetStage,
      analysis_mode: "auto",
    };
    if (skuCode.trim()) next.sku_code = skuCode.trim().toUpperCase();
    if (useReplenishment) {
      next.from_replenishment = true;
    } else if (requiredQty.trim() && Number(requiredQty) > 0) {
      next.required_qty = Math.floor(Number(requiredQty));
    }
    if (requiredDays.trim() && Number(requiredDays) > 0) {
      next.required_days = Math.floor(Number(requiredDays));
    }
    if (transitDays.trim() !== "" && Number(transitDays) >= 0) {
      next.transit_days = Math.floor(Number(transitDays));
    }
    if (receivingWh) next.receiving_warehouse_id = receivingWh;
    if (currency.trim()) next.currency = currency.trim().toUpperCase();
    if (budgetText.trim() !== "" && Number(budgetText) >= 0) next.budget = Number(budgetText);
    if (freightText.trim() !== "" && Number(freightText) >= 0) next.freight_per_unit = Number(freightText);
    if (periodDays.trim() !== "" && Number(periodDays) >= 7) next.period_days = Math.floor(Number(periodDays));
    if (question.trim()) next.question = question.trim();
    onRerun(next);
  }

  async function verifyHandoff(scheme: SupplierScheme) {
    if (!qc || !scheme.allocations.length) return;
    const alloc = scheme.allocations[0];
    const seq = ++handoffSeq.current;
    setHandoffBusy(scheme.scheme_code);
    setHandoffErr(null);
    try {
      const resp = await apiFetch<SupplierHandoffCheckResp>("/api/procurement/supplier-evaluation/handoff-check", {
        method: "POST",
        body: JSON.stringify({
          sku_code: qc.sku_code,
          supplier_id: alloc.supplier_id,
          quote_id: alloc.quote_id,
          quote_version: alloc.quote_version,
          qty: alloc.qty,
          unit_cost: alloc.unit_cost,
          currency: alloc.currency,
          scheme_code: scheme.scheme_code,
          receiving_warehouse_id: qc.warehouse_budget?.warehouse_id || (receivingWh || undefined),
          recommendation_id: undefined,
          transit_days: qc.transit_days ?? 15,
          budget: qc.user_budget ?? undefined,
          plan_hash: scheme.agent12_link?.plan_hash || undefined,
          choice_id: scheme.agent12_link?.choice_id || undefined,
        }),
      });
      if (seq === handoffSeq.current) {
        setHandoffResult({ schemeCode: scheme.scheme_code, resp });
      }
    } catch (e) {
      if (seq === handoffSeq.current) setHandoffErr(errorText(e));
    } finally {
      if (seq === handoffSeq.current) setHandoffBusy(null);
    }
  }

  return (
    <div className="min-w-0 space-y-4 text-xs leading-5 text-slate-700" data-agent02-panel="true">
      {/* 1. Interactive Trial & Re-evaluation Bar */}
      {onRerun && (
        <Card className="border-indigo-200/80 bg-indigo-50/30">
          <CardHeader className="flex flex-wrap items-center justify-between gap-2 pb-2">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-indigo-600" />
              <span className="text-sm font-semibold text-slate-900">供应商评估与采购择案试算（仅试算，不自动建单）</span>
            </div>
            <Badge tone="indigo">
              {{ overview: "履约概览模式", sku_partial: "待补齐需求参数", comparison: "多方案比选模式" }[data.entry_mode]}
            </Badge>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
              <label className="min-w-0 text-slate-600">
                内部 SKU
                {meta?.skus?.length ? (
                  <select
                    aria-label="比选 SKU"
                    className={`${inputClass} mt-1 block w-full`}
                    value={skuCode}
                    onChange={(e) => {
                      const code = e.target.value;
                      setSkuCode(code);
                      const picked = meta.skus.find((s) => s.sku_code === code);
                      if (picked) setCurrency(picked.currency);
                    }}
                  >
                    <option value="">全部供应商概览（不限 SKU）</option>
                    {meta.skus.map((s) => (
                      <option key={s.id} value={s.sku_code}>
                        {s.sku_code} · {s.currency} · {s.title}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    aria-label="比选 SKU"
                    className={`${inputClass} mt-1 block w-full`}
                    placeholder="如 SKU-A100（留空查全厂概览）"
                    value={skuCode}
                    onChange={(e) => setSkuCode(e.target.value)}
                  />
                )}
              </label>
              <label className="min-w-0 text-slate-600">
                采购需求数量（件）
                <input
                  aria-label="采购需求数量"
                  type="number"
                  min="1"
                  className={`${inputClass} mt-1 block w-full`}
                  placeholder="留空可从补货建议带入"
                  value={requiredQty}
                  onChange={(e) => setRequiredQty(e.target.value)}
                />
              </label>
              <label className="min-w-0 text-slate-600">
                目标交付阶段
                <select
                  aria-label="目标交付阶段"
                  className={`${inputClass} mt-1 block w-full`}
                  value={targetStage}
                  onChange={(e) => setTargetStage(e.target.value as "supplier_delivery" | "domestic_arrival" | "overseas_sellable")}
                >
                  <option value="overseas_sellable">海外可售日（工厂+头程）</option>
                  <option value="domestic_arrival">国内仓到货日</option>
                  <option value="supplier_delivery">供应商交货日</option>
                </select>
              </label>
              <label className="min-w-0 text-slate-600">
                期望交付天数（天）
                <input
                  aria-label="期望交付天数"
                  type="number"
                  min="1"
                  max="365"
                  className={`${inputClass} mt-1 block w-full`}
                  placeholder="如 30"
                  value={requiredDays}
                  onChange={(e) => setRequiredDays(e.target.value)}
                />
              </label>
              <label className="min-w-0 text-slate-600">
                头程天数（天）
                <input
                  aria-label="头程天数"
                  type="number"
                  min="0"
                  max="90"
                  className={`${inputClass} mt-1 block w-full`}
                  value={transitDays}
                  onChange={(e) => setTransitDays(e.target.value)}
                />
              </label>
              <label className="min-w-0 text-slate-600">
                收货仓（校验月度预算）
                {meta?.warehouses?.length ? (
                  <select
                    aria-label="目标收货仓"
                    className={`${inputClass} mt-1 block w-full`}
                    value={receivingWh}
                    onChange={(e) => setReceivingWh(e.target.value)}
                  >
                    <option value="">不指定收货仓</option>
                    {meta.warehouses.map((w) => (
                      <option key={w.id} value={w.id}>
                        {w.code} · {w.name}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    aria-label="目标收货仓"
                    className={`${inputClass} mt-1 block w-full`}
                    placeholder="如 wh-sz-cn"
                    value={receivingWh}
                    onChange={(e) => setReceivingWh(e.target.value)}
                  />
                )}
              </label>
              <label className="min-w-0 text-slate-600">
                试算预算上限（{currency || "原币"}）
                <input
                  aria-label="试算预算上限"
                  type="number"
                  min="0"
                  step="0.01"
                  className={`${inputClass} mt-1 block w-full`}
                  placeholder="可选"
                  value={budgetText}
                  onChange={(e) => setBudgetText(e.target.value)}
                />
              </label>
              <label className="min-w-0 text-slate-600">
                单件运费假设（可选）
                <input
                  aria-label="单件运费假设"
                  type="number"
                  min="0"
                  step="0.01"
                  className={`${inputClass} mt-1 block w-full`}
                  placeholder="缺运费时不自动当 0"
                  value={freightText}
                  onChange={(e) => setFreightText(e.target.value)}
                />
              </label>
            </div>
            <div className="flex flex-wrap items-end gap-2">
              <label className="min-w-0 flex-1 basis-48 text-slate-600">
                回溯周期（天，可选）
                <select
                  aria-label="回溯周期"
                  className={`${inputClass} mt-1 block w-full`}
                  value={periodDays}
                  onChange={(e) => setPeriodDays(e.target.value)}
                >
                  <option value="">全部授权历史</option>
                  <option value="30">近 30 天</option>
                  <option value="90">近 90 天</option>
                  <option value="180">近 180 天</option>
                </select>
              </label>
              <label className="min-w-0 flex-[2] basis-64 text-slate-600">
                评估/比选提问（可选）
                <input
                  aria-label="评估提问"
                  className={`${inputClass} mt-1 block w-full`}
                  placeholder="如：最低报价可靠吗？第一家只能供一部分怎么办？"
                  maxLength={360}
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                />
              </label>
              <div className="flex flex-wrap gap-2">
                <Button size="sm" disabled={busy} onClick={() => submitTrial(false)}>
                  {busy ? "测算中…" : "重新评估 / 比选"}
                </Button>
                {skuCode.trim() && (
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => submitTrial(true)}>
                    从 Agent 12 补货带入需求
                  </Button>
                )}
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      {/* 2. Scope, Anchor & Missing Parameters */}
      <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="font-semibold text-slate-900">
            统计口径：{data.stat_unit} · {data.date_anchor}
          </span>
          <div className="flex flex-wrap gap-1.5">
            <Badge tone={data.run_meta.run_mode === "model" ? "emerald" : "amber"}>
              {{ model: "Qwen 自主规划", rules: "规则核算", partial: "部分降级" }[data.run_meta.run_mode]} · {data.run_meta.rounds} 轮
            </Badge>
            {data.run_meta.snapshot_changed && <Badge tone="amber">期间数据已更新并重算</Badge>}
            {data.absolute_ranking_suppressed && <Badge tone="amber">样本不足 · 不作绝对排名</Badge>}
          </div>
        </div>
        <p className="text-slate-600">{data.warehouse_scope_note}</p>
        {missingItems.length > 0 && (
          <div className="rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-amber-900">
            <strong>尚缺以下参数（未自动替您补全默认值）：</strong>
            {missingItems.join("；")}
          </div>
        )}
      </div>

      {/* 3. Supplier Master vs Observed Fulfillment */}
      <Card>
        <CardHeader className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-slate-900">供应商全局主档 vs 实测履约凭证（{data.suppliers.length} 家）</h3>
            <p className="mt-0.5 text-xs text-slate-500">待检库存不计入良品；分批收货不重复计单；尚未到期与缺交期单单独列示。</p>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          {data.suppliers.map((s) => {
            const o = s.observed;
            return (
              <div key={s.supplier_id} className="rounded-xl border border-slate-200 p-3 space-y-2.5">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-slate-900">{s.name}</span>
                      <span className="font-mono text-[11px] text-slate-400">{s.code}</span>
                      <Badge tone={RISK_TONE[s.risk_flag] || "slate"}>{RISK_TEXT[s.risk_flag] || s.risk_flag}</Badge>
                      <Badge tone={o.sample_sufficiency === "sufficient" ? "emerald" : "amber"}>
                        {o.sample_sufficiency === "sufficient" ? "样本较充分" : "样本不足"}
                      </Badge>
                    </div>
                    <p className="mt-1 text-slate-500">
                      全局主档：交期 {s.master.lead_time_days} 天 · 准时率 {fmtPct(s.master.on_time_rate * 100, 0)} · 质检 {fmtPct(s.master.qc_pass_rate * 100, 0)} · 默认币种 {s.master.currency}
                    </p>
                  </div>
                  <div className="text-right text-[11px] text-slate-500 tabular-nums">
                    {Object.entries(o.po_amount_by_currency).map(([curr, amt]) => (
                      <div key={curr}>已生效 PO：{curr} {amt}</div>
                    ))}
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2 rounded-lg bg-slate-50 p-2.5 sm:grid-cols-4 lg:grid-cols-6 tabular-nums">
                  <div>
                    <span className="text-slate-400">到期/全量单</span>
                    <div className="font-semibold text-slate-900">{o.due_po_count} / {o.committed_po_count}</div>
                  </div>
                  <div>
                    <span className="text-slate-400">实测按时足量</span>
                    <div className="font-semibold text-slate-900">
                      {o.observed_on_time_full_rate != null ? fmtPct(o.observed_on_time_full_rate * 100, 1) : "—"}
                      <span className="ml-1 text-[10px] font-normal text-slate-400">({o.numerators_denominators.on_time_full_po})</span>
                    </div>
                  </div>
                  <div>
                    <span className="text-slate-400">实测质检合格</span>
                    <div className="font-semibold text-slate-900">
                      {o.observed_qc_pass_rate != null ? fmtPct(o.observed_qc_pass_rate * 100, 1) : "—"}
                      <span className="ml-1 text-[10px] font-normal text-slate-400">({o.numerators_denominators.qc_pass_of_received})</span>
                    </div>
                  </div>
                  <div>
                    <span className="text-slate-400">良品 / 次品 / 待检</span>
                    <div className="font-semibold text-slate-900">
                      {o.passed_qty} / <span className={o.damaged_qty > 0 ? "text-rose-700" : ""}>{o.damaged_qty}</span> / <span className={o.hold_qty > 0 ? "text-amber-700" : ""}>{o.hold_qty}</span>
                    </div>
                  </div>
                  <div>
                    <span className="text-slate-400">逾期 / 尚未到期</span>
                    <div className="font-semibold text-slate-900">
                      <span className={o.overdue_unreceived_count > 0 ? "text-rose-700" : ""}>{o.overdue_unreceived_count}</span> / {o.not_due_count}
                    </div>
                  </div>
                  <div>
                    <span className="text-slate-400">交期变更 / 短装</span>
                    <div className="font-semibold text-slate-900">{o.promise_change_count} / {o.short_closed_count}</div>
                  </div>
                </div>

                <p className="text-[11px] text-slate-500">{o.sample_sufficiency_note}</p>
                {!!s.risk_reasons.length && (
                  <p className="text-amber-800">风险触发项：{s.risk_reasons.join("；")}</p>
                )}

                {s.vouchers.length > 0 && (
                  <details className="rounded-lg border border-slate-100 bg-white px-3 py-2">
                    <summary className="cursor-pointer font-medium text-indigo-700">
                      查看可查原单凭证（{s.vouchers.length} 笔 · 支持 {s.supporting_vouchers.length} / 反例 {s.opposing_vouchers.length}）
                    </summary>
                    <div className="mt-2 space-y-1.5">
                      {s.vouchers.map((v) => (
                        <div key={v.po_id} className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-1.5">
                          <div className="min-w-0">
                            {onOpenPO ? (
                              <button className="cursor-pointer font-mono font-semibold text-indigo-700 underline" onClick={() => onOpenPO(v.po_id)}>
                                {v.po_no}
                              </button>
                            ) : (
                              <span className="font-mono font-semibold text-slate-800">{v.po_no}</span>
                            )}
                            <span className="ml-2 text-slate-500">
                              {v.warehouse_id} · 下单 {v.order_date} · 承诺 {v.expected_date || "缺失"} · 实收 {v.received_qty}/{v.ordered_qty}（良 {v.passed_qty}/次 {v.damaged_qty}/待 {v.hold_qty}）
                            </span>
                            {v.receipt_nos.length > 0 && (
                              <span className="ml-1 font-mono text-[10.5px] text-slate-400">收货单：{v.receipt_nos.join(", ")}</span>
                            )}
                          </div>
                          <div className="flex items-center gap-1.5">
                            <Badge tone={v.polarity === "support" ? "emerald" : v.polarity === "oppose" ? "rose" : "slate"}>
                              {BUCKET_LABELS[v.bucket] || v.bucket}
                            </Badge>
                          </div>
                        </div>
                      ))}
                    </div>
                  </details>
                )}
              </div>
            );
          })}
        </CardContent>
      </Card>

      {/* 4. Quote Comparison, Constraints & 4 Procurement Schemes */}
      {qc && (
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-900">
                {qc.sku_code} 同口径比价与采购择案 · {qc.target_currency}
              </h3>
              <p className="mt-0.5 text-xs text-slate-500">
                运费口径：{qc.freight_source}
                {qc.warehouse_budget && qc.warehouse_budget.cap != null && ` · 收货仓 ${qc.warehouse_budget.warehouse_id} 月度可用余额 ${qc.warehouse_budget.currency} ${qc.warehouse_budget.available?.toFixed(2)}`}
              </p>
            </div>
            {qc.multi_currency_blocked && <Badge tone="amber">多币种缺汇率，不做单一价格排名</Badge>}
          </CardHeader>
          <CardContent className="space-y-4">
            {qc.quotes.length > 0 && (
              <div className="overflow-x-auto rounded-lg border border-slate-200">
                <ResponsiveTable className="w-full min-w-[680px] text-left">
                  <thead className="bg-slate-50 text-slate-500">
                    <tr>
                      <th className="px-3 py-2">供应商 / 最新版本</th>
                      <th className="px-3 py-2">单价</th>
                      <th className="px-3 py-2">MOQ / 倍数 / 单批上限</th>
                      <th className="px-3 py-2">工厂交货 → 国内到仓 → 海外可售</th>
                      <th className="px-3 py-2">交期校验</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 tabular-nums">
                    {qc.quotes.map((q) => (
                      <tr key={q.supplier_id}>
                        <td className="px-3 py-2 font-medium text-slate-900">
                          {q.name} <span className="font-mono text-[11px] text-slate-500">V{q.version}</span>
                        </td>
                        <td className="px-3 py-2 font-semibold">{fmtMoney(q.unit_cost, q.target_currency)}</td>
                        <td className="px-3 py-2">
                          MOQ {q.moq} · {q.packing.multiple} 件/倍 · 上限 {q.packing.capacity ?? "未设"}
                        </td>
                        <td className="px-3 py-2 text-[11px]">
                          {q.supplier_delivery_date} ({q.lead_time_days}d) → {q.domestic_arrival_date} → {q.overseas_sellable_date} (+{q.transit_days}d)
                        </td>
                        <td className="px-3 py-2">
                          <Badge tone={q.deadline_met ? "emerald" : "rose"}>
                            {q.deadline_met ? `${q.stage_days} 天达标` : `超期 ${q.delay_over_deadline_days} 天`}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </ResponsiveTable>
              </div>
            )}

            {qc.eliminated_suppliers.length > 0 && (
              <div className="rounded-lg border border-amber-200 bg-amber-50/70 p-3 space-y-1">
                <div className="font-semibold text-amber-900">淘汰 / 不可用报价（新版失效不回退旧价）：</div>
                {qc.eliminated_suppliers.map((e, i) => (
                  <div key={`${e.supplier_id}-${i}`} className="text-amber-900">
                    • {e.supplier_name} {e.quote_version ? `V${e.quote_version}` : ""}：{e.reason}
                  </div>
                ))}
              </div>
            )}

            {qc.schemes.length > 0 && (
              <div className="grid gap-3 md:grid-cols-2">
                {qc.schemes.map((s) => (
                  <div
                    key={s.scheme_code}
                    className={`rounded-xl border p-3.5 space-y-2 ${
                      s.feasible ? "border-emerald-200 bg-emerald-50/20" : "border-rose-200 bg-rose-50/20"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-sm font-semibold text-slate-900">{s.scheme_name}</span>
                      <div className="flex flex-wrap gap-1">
                        <Badge tone={s.feasible ? "emerald" : "rose"}>{s.feasible ? "可行" : "不可行"}</Badge>
                        {s.scheme_code === "split_order" && <Badge tone="amber">仅试算 · 12 暂不支持多供应商拟单</Badge>}
                        {data.recommended_scheme_code === s.scheme_code && s.feasible && <Badge tone="indigo">AI 优先推荐</Badge>}
                      </div>
                    </div>
                    <p className="text-slate-700">{s.rationale}</p>
                    <div className="grid grid-cols-2 gap-2 rounded-lg bg-white p-2 border border-slate-100 tabular-nums">
                      <div>需求 / 分配：{s.requested_qty} / <b>{s.allocated_qty}</b> 件</div>
                      <div>缺口 / 超采：{s.shortage_qty} / {s.over_purchase_qty} 件</div>
                      <div>货款：{fmtMoney(s.total_goods_amount, s.currency)}</div>
                      <div>
                        已知总成本：{s.total_known_cost != null ? fmtMoney(s.total_known_cost, s.currency) : "缺运费未计"}
                      </div>
                    </div>

                    {s.allocations.map((a) => (
                      <div key={a.supplier_id} className="rounded-lg border border-slate-200 bg-white p-2 text-[11px] space-y-0.5 tabular-nums">
                        <div className="font-semibold text-slate-800">
                          {a.supplier_name} V{a.quote_version} · {a.qty} 件 × {fmtMoney(a.unit_cost, a.currency)} = {fmtMoney(a.goods_amount, a.currency)}
                        </div>
                        <div className="text-slate-500">
                          MOQ {a.moq} · 包装倍数 {a.packing_multiple} · 单批上限 {a.batch_capacity ?? "未设"}
                          {a.budget_share_pct != null && ` · 占预算 ${a.budget_share_pct}%`}
                        </div>
                        <div className="text-slate-500">
                          工厂交货 {a.supplier_delivery_date} · 国内到仓 {a.domestic_arrival_date} · 海外可售 {a.overseas_sellable_date}
                        </div>
                      </div>
                    ))}

                    {!s.feasible && s.blocking_reasons.length > 0 && (
                      <div className="text-rose-800 space-y-0.5">
                        <div>阻塞原因：{s.blocking_reasons.join("；")}</div>
                        {s.negotiation_conditions.length > 0 && (
                          <div className="text-amber-800">待谈条件：{s.negotiation_conditions.join("；")}</div>
                        )}
                      </div>
                    )}

                    {s.feasible && s.scheme_code !== "split_order" && s.allocations.length === 1 && (
                      <div className="pt-1 flex flex-wrap items-center gap-2">
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={handoffBusy === s.scheme_code}
                          onClick={() => void verifyHandoff(s)}
                        >
                          {handoffBusy === s.scheme_code ? "服务端重验中…" : "带入 Agent 12 只读复核"}
                        </Button>
                      </div>
                    )}

                    {handoffResult?.schemeCode === s.scheme_code && (
                      <div
                        className={`rounded-lg p-2.5 text-[11px] space-y-1 ${
                          handoffResult.resp.agent12_supported
                            ? "border border-emerald-200 bg-emerald-50 text-emerald-900"
                            : "border border-amber-200 bg-amber-50 text-amber-900"
                        }`}
                      >
                        <div className="flex items-center gap-1.5 font-semibold">
                          {handoffResult.resp.agent12_supported ? (
                            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                          ) : (
                            <AlertTriangle className="h-3.5 w-3.5 text-amber-600" />
                          )}
                          <span>{handoffResult.resp.message}</span>
                        </div>
                        {handoffResult.resp.differences.length > 0 && (
                          <div>重验差异：{handoffResult.resp.differences.join("；")}</div>
                        )}
                        {handoffResult.resp.agent12_supported && onHandoffAgent12 && (
                          <Button size="sm" onClick={() => onHandoffAgent12(handoffResult.resp)}>
                            进入 Agent 12 补货复核
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}

            {handoffErr && (
              <div className="flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 p-2.5 text-rose-800" role="alert">
                <ShieldAlert className="h-4 w-4 shrink-0" />
                <span>{handoffErr}</span>
              </div>
            )}

            {/* Facts vs Estimates vs Assumptions & Excluded Costs */}
            <div className="grid gap-2 md:grid-cols-3 rounded-lg bg-slate-50 p-3 text-[11px]">
              <div>
                <div className="font-semibold text-slate-800">已知事实</div>
                {qc.facts_vs_estimates.facts.map((x, i) => <div key={i}>• {x}</div>)}
              </div>
              <div>
                <div className="font-semibold text-slate-800">估算与未含费用</div>
                {qc.facts_vs_estimates.estimates.map((x, i) => <div key={i}>• {x}</div>)}
                <div className="text-slate-500 mt-1">未含：{qc.excluded_costs.join("、")}</div>
              </div>
              <div>
                <div className="font-semibold text-slate-800">用户试算假设</div>
                {qc.facts_vs_estimates.assumptions.length ? (
                  qc.facts_vs_estimates.assumptions.map((x, i) => <div key={i}>• {x}</div>)
                ) : (
                  <div className="text-slate-400">未设置额外试算假设</div>
                )}
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      {/* 5. Concentration, Trends & Agent 09 Quality Trace */}
      <div className="grid gap-3 md:grid-cols-2">
        <Card>
          <CardHeader><h3 className="text-sm font-semibold text-slate-900">供应集中度与交付趋势</h3></CardHeader>
          <CardContent className="space-y-2">
            <p className="font-medium text-slate-800">{data.concentration.risk_note}</p>
            {data.concentration.qty_shares.map((sh) => (
              <div key={sh.supplier_id} className="flex justify-between border-b border-slate-100 pb-1 tabular-nums">
                <span>{sh.supplier_name}</span>
                <span>{sh.ordered_qty} 件（{sh.share_pct}%）</span>
              </div>
            ))}
            <div className="text-slate-600 pt-1">
              交付趋势：<b>{TREND_TEXT[data.trends.delivery_trend] || data.trends.delivery_trend}</b> · 质检趋势：
              <b>{TREND_TEXT[data.trends.quality_trend] || data.trends.quality_trend}</b>
            </div>
            {data.concentration.alternatives.length > 0 && (
              <div className="text-[11px] text-slate-500">
                备选报价：{data.concentration.alternatives.map((a) => `${a.supplier_name} V${a.quote_version}(${a.currency} ${a.unit_cost})`).join("；")}
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader><h3 className="text-sm font-semibold text-slate-900">质量批次追溯（兼容 Agent 09）</h3></CardHeader>
          <CardContent className="space-y-2">
            <Badge tone={data.quality_trace.status === "verified_available" ? "emerald" : "amber"}>
              {{
                restricted: "权限受限 · 仅采购收货口径",
                no_batch_allocation: "缺出库批次归属 · 不计入供应商缺陷率",
                verified_available: "存在已确认出库批次线索",
              }[data.quality_trace.status]}
            </Badge>
            <p className="text-slate-700">{data.quality_trace.reason}</p>
            {data.quality_trace.confirmed_links.slice(0, 3).map((l) => (
              <div key={JSON.stringify([l.return_no,l.batch_no,l.po_no])} className="rounded bg-slate-50 p-2 text-[11px]">
                {l.return_no} · {l.po_no}（{l.supplier_name}）· 批次 {l.batch_no} · {l.note}
              </div>
            ))}
          </CardContent>
        </Card>
      </div>

      {/* 6. Counter-Examples & Copyable Inquiry/Negotiation Drafts */}
      {(data.counter_examples.length > 0 || data.inquiry_drafts.length > 0) && (
        <div className="grid gap-3 md:grid-cols-2">
          {data.counter_examples.length > 0 && (
            <Card>
              <CardHeader><h3 className="text-sm font-semibold text-slate-900">反例与淘汰依据</h3></CardHeader>
              <CardContent className="space-y-2">
                {data.counter_examples.map((ex, i) => (
                  <div key={i} className="rounded-lg border border-amber-200 bg-amber-50/40 p-2.5">
                    <div className="font-semibold text-slate-900">{ex.title}</div>
                    <div className="mt-0.5 text-slate-600">{ex.detail}</div>
                  </div>
                ))}
              </CardContent>
            </Card>
          )}
          {data.inquiry_drafts.length > 0 && (
            <Card>
              <CardHeader className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-slate-900">询价与谈判草案（只读）</h3>
                <Badge tone="slate">不自动联系供应商</Badge>
              </CardHeader>
              <CardContent className="space-y-2.5">
                {data.inquiry_drafts.map((d) => (
                  <div key={d.supplier_id} className="rounded-lg border border-slate-200 p-2.5 space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-slate-800">{d.supplier_name} · {d.purpose}</span>
                      <CopyDraftButton text={d.content} />
                    </div>
                    <pre className="whitespace-pre-wrap break-words rounded bg-slate-50 p-2 text-[11px] font-sans text-slate-700">{d.content}</pre>
                  </div>
                ))}
              </CardContent>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}
