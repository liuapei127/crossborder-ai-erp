import { RefreshCw, Clock, CheckCircle2, AlertTriangle } from "lucide-react";
import { fmtMoney, fmtPct } from "@/lib/api";
import { Badge, Button, Card, CardContent, CardHeader } from "@/components/ui/primitives";
import type { PostApprovalReviewItem } from "./AdDecisionPanel";

interface AdReviewPanelProps {
  items: PostApprovalReviewItem[];
  loading: boolean;
  onRefresh: () => void;
}

const STATUS_META: Record<
  PostApprovalReviewItem["status"],
  { label: string; tone: "emerald" | "amber" | "slate" }
> = {
  comparable: { label: "前后可比复盘", tone: "emerald" },
  observing: { label: "待观察（数据不足）", tone: "amber" },
  insufficient_data: { label: "基期数据不足", tone: "slate" },
};

export function AdReviewPanel({ items, loading, onRefresh }: AdReviewPanelProps) {
  return (
    <Card>
      <CardHeader className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-sm font-semibold text-[#171826]">审批后效果复盘</div>
          <div className="text-xs text-[#64748B]">
            按草稿生效日核对调整前后可比指标；生效后不足 3 天显示「待观察」，避免将同期波动直接归因为调整收益
          </div>
        </div>
        <Button size="sm" variant="outline" disabled={loading} onClick={onRefresh}>
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          刷新复盘
        </Button>
      </CardHeader>
      <CardContent className="space-y-3 text-xs">
        {items.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-200 py-6 text-center text-[#64748B]">
            当前站点暂无已审批生效的广告调整记录。草稿批准生效后将自动在此跟踪前后表现。
          </div>
        ) : (
          items.map((r) => {
            const meta = STATUS_META[r.status];
            const curr = r.currency || "USD";
            return (
              <div key={r.draft_id} className="rounded-xl border border-slate-200 bg-white p-3.5 space-y-2.5">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-slate-900">{r.title}</span>
                      <Badge tone={meta.tone}>
                        {r.status === "comparable" ? (
                          <CheckCircle2 className="mr-1 inline h-3 w-3" />
                        ) : (
                          <Clock className="mr-1 inline h-3 w-3" />
                        )}
                        {meta.label}
                      </Badge>
                      {r.sku_code && <Badge tone="slate">{r.sku_code}</Badge>}
                    </div>
                    <div className="mt-1 text-[11px] text-slate-500">
                      {r.change_summary} · 生效日 <b className="font-mono text-slate-700">{r.effective_date}</b>
                      {r.approved_by ? ` · 审批人 ${r.approved_by}` : ""}
                    </div>
                  </div>
                  <span className="font-mono text-[11px] text-slate-400">{r.draft_id}</span>
                </div>

                <div className="grid gap-2.5 sm:grid-cols-2">
                  <div className="rounded-lg border border-slate-200/80 bg-slate-50/70 p-2.5 tabular-nums">
                    <div className="font-semibold text-slate-700">
                      调整前（{r.before_metrics.date_range || "无数据"} · {r.before_metrics.days_with_data} 天）
                    </div>
                    <div className="mt-1 grid grid-cols-2 gap-1 text-[11px] text-slate-600">
                      <span>总花费：{fmtMoney(r.before_metrics.spend, curr)}</span>
                      <span>日均花费：{fmtMoney(r.before_metrics.avg_daily_spend, curr)}</span>
                      <span>归因销售：{fmtMoney(r.before_metrics.attributed_sales, curr)}</span>
                      <span>ACOS：{fmtPct(r.before_metrics.acos_pct, 2)}</span>
                    </div>
                  </div>
                  <div className="rounded-lg border border-indigo-200/70 bg-indigo-50/30 p-2.5 tabular-nums">
                    <div className="font-semibold text-indigo-900">
                      调整后（{r.after_metrics.date_range || "待采集"} · {r.after_metrics.days_with_data} 天）
                    </div>
                    <div className="mt-1 grid grid-cols-2 gap-1 text-[11px] text-slate-700">
                      <span>总花费：{fmtMoney(r.after_metrics.spend, curr)}</span>
                      <span>日均花费：{fmtMoney(r.after_metrics.avg_daily_spend, curr)}</span>
                      <span>归因销售：{fmtMoney(r.after_metrics.attributed_sales, curr)}</span>
                      <span>ACOS：{fmtPct(r.after_metrics.acos_pct, 2)}</span>
                    </div>
                  </div>
                </div>

                <div className="text-slate-700">{r.observation_note}</div>
                {r.delta_notes.length > 0 && (
                  <div className="flex flex-wrap gap-2 text-[11px] font-medium text-indigo-800">
                    {r.delta_notes.map((d, i) => (
                      <span key={i} className="rounded bg-indigo-50 px-2 py-0.5">
                        {d}
                      </span>
                    ))}
                  </div>
                )}
                <div className="flex items-start gap-1.5 rounded-lg bg-amber-50/70 px-2.5 py-1.5 text-[11px] text-amber-900">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                  <span>{r.causality_caveat}</span>
                </div>
              </div>
            );
          })
        )}
      </CardContent>
    </Card>
  );
}
