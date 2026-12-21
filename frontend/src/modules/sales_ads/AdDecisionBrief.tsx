import { ArrowDownRight, ArrowRight, ArrowUpRight, CircleAlert, Minus, Search, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/primitives";
import type { CampaignDecision } from "./AdDecisionPanel";
import "./adDecisionBrief.css";

export function campaignKey(c: CampaignDecision) {
  return JSON.stringify([c.store_id, c.campaign_id, c.currency, c.attribution_window]);
}

const actions = {
  decrease_budget: { label: "降低预算", icon: ArrowDownRight, tone: "risk" },
  scale_up: { label: "谨慎加投", icon: ArrowUpRight, tone: "good" },
  maintain: { label: "维持投放", icon: Minus, tone: "steady" },
  negative_keywords: { label: "复核搜索词", icon: Search, tone: "check" },
};
const incomplete = { label: "补齐日报", icon: CircleAlert, tone: "check" };

export function campaignAdvice(c: CampaignDecision) {
  if (c.spend == null || !c.alternatives.length) return incomplete;
  if (c.recommended_action === "maintain") {
    if (c.status !== "enabled") return { ...actions.maintain, label: "保持现状" };
    if (c.spend > 0 && c.attributed_sales === 0) return { ...incomplete, label: "核对归因" };
    if (c.priority === "P1") return { ...incomplete, label: "复核出价" };
  }
  return actions[c.recommended_action];
}

function explain(c: CampaignDecision) {
  if (c.spend == null || !c.alternatives.length) return "本期广告日报不完整，补齐后再判断转化表现。";
  const { inventory: stock, break_even: line } = c;
  const low = stock.current_stock_risk === "critical" || stock.current_stock_risk === "low";
  const parts: string[] = [];
  if (c.spend > 0 && c.attributed_sales === 0) {
    parts.push("已有广告花费，暂未记录归因销售。请核对转化是否延迟。");
  } else if (line.status === "estimated" && line.break_even_acos_pct != null && c.acos_pct != null) {
    parts.push(c.acos_pct > line.break_even_acos_pct ? "广告成本占比高于预估盈亏平衡线。"
      : c.acos_pct === line.break_even_acos_pct ? "广告成本占比已到预估盈亏平衡线。" : "广告成本占比低于预估盈亏平衡线。");
  } else if (c.recommended_action === "decrease_budget") {
    parts.push("投放成本偏高，建议先控制日花费。");
  } else if (c.recommended_action === "scale_up") {
    parts.push("转化表现和预算利用率支持小幅加投。");
  } else if (line.status === "unavailable") {
    parts.push("财务数据不足，暂时无法估算盈亏平衡线。");
  }
  if (stock.visibility !== "visible") {
    parts.push(stock.visibility === "restricted" ? "库存查看受限，加投前请联系仓库核实。" : "缺少库存记录，加投前请先核实。");
  } else if (stock.is_stale) {
    parts.push(low ? "上次记录显示库存偏低，请先更新库存并核对补货进度。" : "请先更新库存，再评估是否加投。");
  } else if (low) {
    const days = stock.fba_cover_days;
    const cover = days == null ? "库存偏低" : days === 0 ? "可售库存不足" : `库存预计可售约 ${days.toFixed(1)} 天`;
    parts.push(cover + "，请核对在途补货，暂缓加投。");
  } else if (c.recommended_action === "scale_up") {
    parts.push("调整后跟踪转化和可售库存。");
  } else if (c.priority === "P1" && c.recommended_action === "maintain") {
    parts.push("先保留预算上限，检查出价和投放词。");
  }
  return parts.join("") || "继续观察广告转化和预算消耗，再决定是否调整。";
}

type Props = {
  summary: string;
  campaigns: CampaignDecision[];
  onReview: (campaign: CampaignDecision, target: "decision" | "keywords" | "calculation") => void;
};

export function AdDecisionBrief({ summary, campaigns, onReview }: Props) {
  const ranked = [...campaigns].sort((a, b) => a.priority.localeCompare(b.priority) || a.waste_rank - b.waste_rank);
  const first = ranked[0];
  // Older reports include a multiline ledger. Keep those figures in the comparison below.
  const short = summary.replace(/^【演示数据】/, "").trim();
  const headline = short && short.length <= 80 && !short.includes("\n") ? short
    : first ? `优先关注${first.sku_code.length <= 16 ? " " + first.sku_code : "重点活动"}，建议${campaignAdvice(first).label}。`
    : "当前范围暂无广告数据，请核对筛选条件。";
  return (
    <section className="ad-brief" aria-label="广告诊断结论">
      <header>
        <div className="flex items-center gap-2">
          <Sparkles size={16} aria-hidden />
          <h3>诊断结论</h3>
          <Badge tone="amber">演示数据</Badge>
        </div>
        <p>{headline}</p>
      </header>
      {ranked.slice(0, 3).map(c => {
        const { label, icon: Icon, tone } = campaignAdvice(c);
        const count = c.negative_candidates.length;
        const split = campaigns.some(other => other !== c && other.sku_code === c.sku_code);
        return (
          <div key={campaignKey(c)} className="ad-brief-row" data-tone={tone}>
            <div className="ad-brief-title">
              <span className="ad-brief-icon"><Icon size={16} aria-hidden /></span>
              <strong>{c.sku_code}</strong>
              <span>{label}</span>
            </div>
            <div className="ad-brief-reason">
              {split && <div className="text-xs text-slate-500">{c.store_name} · {c.campaign_name} · {c.currency} · {c.attribution_window}</div>}
              {c.inventory.visibility === "visible" && c.inventory.is_stale && <span className="ad-brief-stale">库存数据过期</span>}
              {explain(c)}
              {count > 0 && (
                <div className="mt-1">
                  <button type="button" onClick={() => onReview(c, "keywords")}>
                    <Search size={13} aria-hidden />复核 {count} 个零转化搜索词
                  </button>
                  <span className="ml-2 text-xs text-slate-500">否词前核对归因延迟和商品相关性</span>
                </div>
              )}
            </div>
            <button type="button" aria-label={`${c.sku_code} · ${c.campaign_name} · ${c.prefill_budget_draft ? "查看预算建议" : "查看诊断依据"}`}
              onClick={() => onReview(c, c.prefill_budget_draft ? "decision" : "calculation")}>
              {c.prefill_budget_draft ? "查看预算建议" : "查看诊断依据"}<ArrowRight size={14} aria-hidden />
            </button>
          </div>
        );
      })}
      {ranked.length > 3 && <p className="border-t border-slate-100 px-4 py-2 text-xs text-slate-500">以上为优先关注的活动，其余活动见「活动与优化」。</p>}
    </section>
  );
}
