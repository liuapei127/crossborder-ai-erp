from __future__ import annotations

"""
【销售与广告 AI 模块】销售订单与广告投放：
- 只读工具：get_sku_sales_metrics / get_ad_metrics
- Agent 04：销售异常诊断
- Agent 05：广告投放决策（Qwen 规划取证，服务端计算及复核）
"""

from collections import defaultdict
from decimal import Decimal
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text  # noqa: F401 - legacy module export
from app.ai.registry import BUILTIN_TOOL_CAPABILITIES, agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse
from app.core.security import UserContext
from app.domains.sales_ads import service as svc


@tool_registry.register(
    name="get_sku_sales_metrics",
    owner="sales_ads",
    domain="sales_ads",
    description="按店铺和 SKU 比较相邻等长窗口的销量与日趋势，默认每期 7 天",
    capability=BUILTIN_TOOL_CAPABILITIES["get_sku_sales_metrics"],
)
def get_sku_sales_metrics(db: Session, user: UserContext, sku_code: str | None = None,
                          store_id: str | None = None, *, days=7, as_of=None) -> dict:
    from .sales_diagnosis.metrics import metrics
    return metrics(db, user, sku_code, store_id, days=days, as_of=as_of)


@tool_registry.register(
    name="get_store_order_totals", owner="sales_ads", domain="sales_ads", mode="calc",
    description="按下单日、授权店铺和原币汇总有效订单数、订购件数和订单销售额",
)
def get_store_order_totals(db: Session, user: UserContext, *, start, end, store_id=None) -> list[dict]:
    from sqlalchemy import func, select
    from app.models.entities import SalesOrder as Order, SalesOrderItem as Line

    user.require_module_access("sales")
    if not user.can_view_money:
        raise PermissionError("当前岗位无金额查看权")
    if not 0 <= (end - start).days < 30:
        raise ValueError("请指定 1 至 30 天的统计周期。")
    stmt = (select(Order.store_id, Order.currency, func.count(Order.id.distinct()).label("orders"),
                   func.sum(Line.ordered_qty).label("units"),
                   func.sum(Line.ordered_qty * Line.unit_price).label("sales"))
            .join(Line, Line.order_id == Order.id)
            .where(Order.order_date.between(start, end), Order.status.in_(svc.SOLD))
            .group_by(Order.store_id, Order.currency))
    if store_id:
        user.require_store_access(store_id)
        stmt = stmt.where(Order.store_id == store_id)
    elif user.role != "admin" and "*" not in user.allowed_store_ids:
        stmt = stmt.where(Order.store_id.in_(user.allowed_store_ids))
    return [dict(row) for row in db.execute(stmt).mappings()]


@tool_registry.register(
    name="get_ad_metrics",
    owner="sales_ads",
    domain="sales_ads",
    mode="calc",
    description="按店铺/SKU/币种/归因窗口先聚合 spend 与 attributed_sales，再计算 ACOS 与 ROAS（含近7天对比前7天）",
    capability=BUILTIN_TOOL_CAPABILITIES["get_ad_metrics"],
)
def get_ad_metrics(db: Session, user: UserContext, sku_code: str | None = None, store_id: str | None = None,
                   *, metrics_only: bool = False, include_coverage: bool = False, days: int = 7, aggregate: bool = False,
                   currency: str | None = None, attribution_window: str | None = None,
                   campaign_id: str | None = None, ad_type: str = "ALL") -> dict:
    if metrics_only:
        user.require_module_access("ads")
        if not user.can_view_money:
            raise PermissionError("当前岗位无金额查看权")
        if not sku_code or not store_id or not 1 <= days <= 30:
            raise ValueError("请指定一个店铺、SKU 和 1–30 天的统计周期")
        if include_coverage:
            from .ad_optimization.metrics import collect_ad_baseline
            base = collect_ad_baseline(db, user, store_id=store_id, sku_code=sku_code, days=days,
                                       currency=currency, attribution_window=attribution_window,
                                       campaign_id=campaign_id, ad_type=ad_type)
            return dict(as_of=base["as_of"], items=base["campaigns"])
        facts = svc.AdFacts(db, user, store_id, ad_type=ad_type, days=days, sku_code=sku_code,
                            scoped_end=True, campaign_id=campaign_id,
                            currency=currency, attribution_window=attribution_window)
        return dict(date_range=facts.date_range, as_of=str(facts.end) if facts.end else None,
                    items=facts.metric_rows(aggregate), sources=sorted(facts.sources))
    report = svc.AdReport(db, user, store_id, sku_code=sku_code)
    rows = svc.keywords(db, user, store_id, sku_code=sku_code)
    waste, protected = defaultdict(list), []
    for row in rows:
        if row["clicks"] < 10:
            protected.append(row)
        elif row["term_type"] == "search_term" and row["orders"] == 0 and row["spend"] >= 30:
            waste[row["store_id"], row["sku_code"], row["campaign_id"], row["currency"]].append(row)
    losses = [dict(store_id=sid, sku_code=sku, campaign_id=cid, currency=curr,
                   spend=float(sum(Decimal(str(t["spend"])) for t in terms)),
                   terms=[t["keyword_text"] for t in terms]) for (sid, sku, cid, curr), terms in waste.items()]
    return dict(date_range=report.date_range, items=report.campaign_rows(False), sources=sorted(report.sources),
                zero_conversion=losses, protected_items=protected)


@agent_registry.register(
    scenario_key="sales_anomaly",
    agent_id="Agent 04",
    name="销售异常诊断",
    owner="sales_ads",
    priority="P1",
    tech_stack=["LangGraph", "Qwen", "Deterministic Metrics"],
    description="定位销量变化的起点和主要 SKU，核对库存、广告与售后等证据及反例",
)
def run_agent_04(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    from app.ai.graphs.sales_diagnosis_graph import diagnose
    facts = get_sku_sales_metrics(db, user, params.get("sku_code"), params.get("store_id"),
                                  days=params.get("sales_window_days", 7), as_of=params.get("as_of"))
    return diagnose(db, user, params, facts)


@agent_registry.register(
    scenario_key="ad_diagnosis",
    agent_id="Agent 05",
    name="广告投放诊断",
    owner="sales_ads",
    priority="P0/P1",
    tech_stack=["LangGraph", "LangChain", "Qwen", "Strict Window Aggregation"],
    description="按同店铺/币种/归因窗口聚合 ACOS/ROAS，结合盈亏平衡、库存与否词保护自主诊断并给出可审批方案",
)
def run_agent_05(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    from app.ai.graphs.ad_optimization_graph import run_ad_optimization_graph

    return run_ad_optimization_graph(db, user, params)
