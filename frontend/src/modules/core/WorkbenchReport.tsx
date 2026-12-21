import type { ComponentProps } from "react";
import { AIPanel } from "@/components/ai/AIPanel";
import type { Navigate } from "@/components/ui/WorkspaceContext";
import type { AIScenarioResponse, UserProfile } from "@/lib/api";
import { SalesReport } from "../sales_ads/SalesInvestigation";
import { AdDecisionReport } from "../sales_ads/AdDecisionPanel";
import { StockHealth, type StockResult } from "../inventory/StockHealth";
import { hasReturnPeriods, QualityReport } from "../finance_rma/ReturnInsights";
import { ReplenishmentReport } from "./procurement/ReplenishmentDecision";

type Props = Omit<ComponentProps<typeof AIPanel>, "businessReport" | "result"> & {
  scenario: string;
  result: (AIScenarioResponse & StockResult) | null;
  profile?: UserProfile | null;
  go: Navigate;
  onChecked: (next: AIScenarioResponse) => void;
};

// Render the existing response once. Only business pages supply draft and posting actions.
export function WorkbenchReport({scenario, result, profile, go, onChecked, ...panel}: Props) {
  const fallback = <AIPanel {...panel} result={result}/>;
  if (panel.loading) return <div role="status" className="flex items-center gap-3 rounded-xl bg-white p-5 text-sm text-slate-700">
    <span className="size-2 animate-pulse rounded-full bg-indigo-600"/>正在核对授权范围内的业务数据…
  </div>;
  if (!result || panel.error || result.draft_ref) return fallback;
  const modules = profile?.allowed_modules ?? [];
  switch (scenario) {
    case "sales_anomaly":
      return <div data-sales-monitor>
        <SalesReport key={result.trace_id} result={result}
          onOrder={modules.includes("sales") ? (ref, store) => go("sales", "orders", ref, {store_id: store}) : undefined}/>
      </div>;
    case "ad_diagnosis":
      if (!result.ad_analysis) return fallback;
      return <AdDecisionReport key={result.trace_id} result={result} analysis={result.ad_analysis}/>;
    case "inventory_health":
      if (!result.stock_health) return fallback;
      return <StockHealth key={result.trace_id} result={result} profile={profile} windowDays={result.stock_health.window}/>;
    case "logistics_eta_risk":
    case "profit_attribution":
      return <AIPanel {...panel} businessReport result={result}
        onOpenShipment={modules.includes("logistics") ? id => go("logistics", "tracking", id) : undefined}/>;
    case "return_insights":
      if (!hasReturnPeriods(result)) return fallback;
      return <section className="ri09" aria-label="客诉与质量分析">
        <QualityReport key={result.trace_id} data={result}
          openSource={modules.includes("rma") ? (source, ref) =>
            go("rma", source === "ticket" ? "tickets" : source === "review" ? "reviews" : "returns", ref) : undefined}/>
      </section>;
    case "smart_replenishment":
      if (!result.decision) return fallback;
      return <ReplenishmentReport result={result} decision={result.decision} onChecked={onChecked}/>;
    default:
      return fallback;
  }
}
