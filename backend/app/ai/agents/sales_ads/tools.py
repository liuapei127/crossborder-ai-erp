from __future__ import annotations

"""
【销售与广告 AI 模块】销售订单与广告投放：
- 只读工具：get_sku_sales_metrics / get_ad_metrics
- Agent 04：销售异常诊断
- Agent 05：广告投放诊断（先确定性聚合 ACOS/ROAS，再由 Qwen 解释）
"""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.domains.sales_ads import service as svc
from app.models.entities import SKU, SalesOrder, SalesOrderItem


@tool_registry.register(
    name="get_sku_sales_metrics",
    owner="sales_ads",
    domain="sales_ads",
    description="按权限范围查询最近 7 天与前 7 天 SKU 销量及日均销量趋势",
)
def get_sku_sales_metrics(db: Session, user: UserContext, sku_code: str | None = None, store_id: str | None = None) -> dict:
    ids = svc.store_ids(db, user, store_id)
    scope = SalesOrder.store_id.in_(ids)
    end = db.scalar(select(func.max(SalesOrder.order_date)).where(scope, SalesOrder.status.in_(svc.SOLD))) or svc.DEMO_END
    start = end - timedelta(days=6)
    previous = start - svc.WEEK
    sales = (select(SalesOrder.store_id, SKU.sku_code, SalesOrder.order_date, SalesOrderItem.ordered_qty)
             .join(SalesOrderItem, SalesOrderItem.order_id == SalesOrder.id).join(SKU, SKU.id == SalesOrderItem.sku_id)
             .where(scope, SalesOrder.order_date.between(previous, end), SalesOrder.status.in_(svc.SOLD)))
    exceptions = select(SalesOrder).where(
        scope, or_(SalesOrder.status == "mapping_exception", svc.REVIEW_STATE != "reviewed"))
    if sku_code:
        sales = sales.where(SKU.sku_code == sku_code)
        sku_ids = select(SKU.id).where(SKU.sku_code == sku_code)
        exceptions = exceptions.where(SalesOrder.items.any(SalesOrderItem.sku_id.in_(sku_ids)))
    agg = defaultdict(lambda: [0, 0])
    for sid, code, day, qty in db.execute(sales):
        agg[sid, code][0 if day >= start else 1] += qty
    items = [dict(store_id=sid, sku_code=code, recent_7d_qty=recent, prev_7d_qty=prev,
                  daily_avg_7d=svc.ratio(recent, 7), change_pct=svc.ratio(recent - prev, prev, 100))
             for (sid, code), (recent, prev) in sorted(agg.items())]
    anomalies = [dict(store_id=o.store_id, order_no=o.order_no, status=o.status, review_status=svc.review_state(o),
                      msku_raw=svc.pending_line(o)[0], reason=o.frozen_reason) for o in db.scalars(exceptions)]
    return dict(date_range=f"{start} ~ {end}", items=items, anomalies=anomalies)


@tool_registry.register(
    name="get_ad_metrics",
    owner="sales_ads",
    domain="sales_ads",
    mode="calc",
    description="按店铺/SKU/币种/归因窗口先聚合 spend 与 attributed_sales，再计算 ACOS 与 ROAS（含近7天对比前7天）",
)
def get_ad_metrics(db: Session, user: UserContext, sku_code: str | None = None, store_id: str | None = None,
                   *, metrics_only: bool = False, days: int = 7, aggregate: bool = False,
                   currency: str | None = None, attribution_window: str | None = None,
                   campaign_id: str | None = None, ad_type: str = "ALL") -> dict:
    if metrics_only:
        user.require_module_access("ads")
        if not user.can_view_money:
            raise PermissionError("当前岗位无金额查看权")
        if not sku_code or not store_id or not 1 <= days <= 30:
            raise ValueError("请指定一个店铺、SKU 和 1–30 天的统计周期")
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
    tech_stack=["LangChain", "Qwen", "Deterministic Metrics"],
    description="识别近期销量波动并给出候选业务因素与复核证据",
)
def run_agent_04(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    metrics = get_sku_sales_metrics(db, user, sku_code=params.get("sku_code"), store_id=params.get("store_id"))
    anomalies = metrics["anomalies"]
    fallback = f"【演示数据】监测 {len(metrics['items'])} 组店铺与 SKU 销量，发现 {len(anomalies)} 笔待核实、冻结或未配对订单。"
    summary, model_used = invoke_qwen_text(
        "仅依据销量和异常订单证据简要诊断，禁止推断未证实的因果关系。",
        f"近 7 天销量及待处理订单：{metrics}", fast=True, fallback_text=fallback)
    findings = []
    evidence = [EvidenceItem(source_type="domain_tool", source_id="get_sku_sales_metrics",
                             metric=f"{m['sku_code']}_sales_7d", value=m["recent_7d_qty"], unit="件",
                             time_range=metrics["date_range"],
                             calculation_note=f"{m['store_id']}，前7天={m['prev_7d_qty']}")
                for m in metrics["items"]]
    for row in anomalies:
        if "frozen" in (row["status"], row["review_status"]):
            label = "订单冻结"
        elif row["status"] == "mapping_exception":
            label = "MSKU 未配对"
        else:
            label = "待核实订单"
        findings.append(FindingItem(title=f"{label} · {row['order_no']}", severity="high",
                                    detail=row["reason"] or row["msku_raw"] or row["status"]))
        evidence.append(EvidenceItem(source_type="erp_table", source_id=row["order_no"], metric=label, value=row))
    return AIScenarioResponse(
        scenario="sales_anomaly", agent_id="Agent 04", owner="sales_ads", summary=summary, findings=findings,
        recommendations=[RecommendationItem(action="核实订单并补齐缺失的 MSKU 映射", priority="P1",
                                            rationale="待核实、冻结或未配对的订单不可发货")] if anomalies else [],
        evidence=evidence, data_as_of=metrics["date_range"], confidence=0.84,
        limitations=["销量只计已付款、部分发货及已发货订单，异常清单包含全部待处理单据"],
        graph_trace=[GraphStepTrace(node="get_sku_sales_metrics", summary="核对销量和订单状态"),
                     GraphStepTrace(node="qwen_explain", summary=model_used)], model_used=model_used)


@agent_registry.register(
    scenario_key="ad_diagnosis",
    agent_id="Agent 05",
    name="广告投放诊断",
    owner="sales_ads",
    priority="P0/P1",
    tech_stack=["LangChain", "Qwen", "Strict Window Aggregation"],
    description="按同店铺/币种/归因窗口聚合 ACOS/ROAS，识别低效活动并生成优化建议",
)
def run_agent_05(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    data = get_ad_metrics(db, user, sku_code=params.get("sku_code"), store_id=params.get("store_id"))
    findings, evidence, recs = [], [], []
    for row in data["items"]:
        code, curr = row["sku_code"], row["currency"]
        label = f"{row['ad_type']} · {code}"
        evidence.append(EvidenceItem(
            source_type="domain_tool", source_id="get_ad_metrics", metric=f"{label} ACOS",
            value=row["acos_pct"], unit="%", currency=curr, time_range=data["date_range"],
            calculation_note=f"{row['store_id']} {row['campaign_name']} {row['attribution_window']}，"
                             f"spend={row['spend']}, sales={row['attributed_sales']}, ROAS={row['roas']}"))
        if row["is_anomalous"]:
            detail = f"花费 {row['spend']} {curr}，归因销售额 {row['attributed_sales']} {curr}。"
            if row["low_stock_risk"]:
                detail += f" FBA 可售 {row['fba_stock_b']} 件，仅覆盖 {row['fba_cover_days']} 天。"
                evidence.append(EvidenceItem(source_type="domain_tool", source_id=row["campaign_id"],
                                             metric=f"{code} FBA 覆盖", value=row["fba_cover_days"], unit="天",
                                             calculation_note=f"可售 {row['fba_stock_b']}，日均销量 {row['avg_daily_sales']}"))
            findings.append(FindingItem(title=f"{label} ACOS {row['acos_pct']}%", sku_code=code,
                                        severity="high", detail=detail))
            recs.append(RecommendationItem(action=f"复核 {row['campaign_name']} 并提交预算调整草稿",
                                           rationale=detail, requires_approval=True))
    for loss in data["zero_conversion"]:
        detail = f"{'、'.join(loss['terms'])} 共花费 {loss['spend']:.2f} {loss['currency']}，零订单。"
        findings.append(FindingItem(title="高耗零转化搜索词", severity="high", detail=detail, sku_code=loss["sku_code"]))
        evidence.append(EvidenceItem(source_type="domain_tool", source_id=loss["campaign_id"],
                                     metric="零转化搜索词花费", value=loss["spend"], currency=loss["currency"],
                                     calculation_note=detail))
        recs.append(RecommendationItem(action="提交零转化搜索词否词草稿", priority="P0", rationale=detail,
                                       requires_approval=True))
    for k in data["protected_items"]:
        evidence.append(EvidenceItem(source_type="erp_table", source_id=k["id"], metric="小样本保护",
                                     value=k["clicks"], unit="次", calculation_note=f"{k['keyword_text']} 点击不足 10 次，禁止否词"))
    fallback = "【演示数据】" + (" ".join(f"{f.title} {f.detail}" for f in findings) or "未发现高 ACOS 或高耗零转化词。")
    summary, model_used = invoke_qwen_text(
        "依照后端分店铺、币种和归因窗口的结果诊断。点击不足 10 次禁止否词，预算调整必须审批。",
        f"广告聚合数据：{data}", fast=True, fallback_text=fallback)
    return AIScenarioResponse(
        scenario="ad_diagnosis", agent_id="Agent 05", owner="sales_ads", summary=summary, findings=findings,
        recommendations=recs, evidence=evidence, data_as_of=data["date_range"], confidence=0.9,
        requires_approval=bool(recs), limitations=["演示数据，建议需人工审批", *data["sources"]],
        graph_trace=[GraphStepTrace(node="aggregate_ad_facts", summary="按店铺/币种/归因窗口聚合 ACOS/ROAS"),
                     GraphStepTrace(node="qwen_diagnose", summary=model_used)], model_used=model_used)
