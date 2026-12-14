from __future__ import annotations

"""
【销售与广告 AI 模块】销售订单与广告投放：
- 只读工具：get_sku_sales_metrics / get_ad_metrics
- Agent 04：销售异常诊断
- Agent 05：广告投放诊断（先确定性聚合 ACOS/ROAS，再由 Qwen 解释）
"""

from datetime import date, timedelta
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.models.entities import AdCampaign, AdDailyFact, SKU, SalesOrder, SalesOrderItem


@tool_registry.register(
    name="get_sku_sales_metrics",
    owner="sales_ads",
    domain="sales_ads",
    description="按权限范围查询最近 7 天与前 7 天 SKU 销量及日均销量趋势",
)
def get_sku_sales_metrics(db: Session, user: UserContext, sku_code: str | None = None, store_id: str | None = None) -> dict:
    if store_id:
        user.require_store_access(store_id)
    max_date = db.execute(select(func.max(SalesOrder.order_date))).scalar() or date(2026, 12, 11)
    recent_start = max_date - timedelta(days=6)
    prev_start = max_date - timedelta(days=13)
    prev_end = max_date - timedelta(days=7)

    skus = {k.id: k for k in db.execute(select(SKU)).scalars().all()}
    stmt = (
        select(SalesOrder.store_id, SalesOrderItem.sku_id, SalesOrder.order_date, SalesOrderItem.ordered_qty)
        .join(SalesOrderItem, SalesOrder.id == SalesOrderItem.order_id)
        .where(SalesOrder.order_date >= prev_start)
    )
    if store_id:
        stmt = stmt.where(SalesOrder.store_id == store_id)

    agg: dict[tuple[str, str], dict[str, int]] = {}
    for st_id, sku_id, odate, qty in db.execute(stmt).all():
        if not user.can_access_store(st_id):
            continue
        code = skus[sku_id].sku_code if sku_id in skus else sku_id
        if sku_code and code != sku_code:
            continue
        bucket = agg.setdefault((st_id, code), {"recent_7d": 0, "prev_7d": 0})
        if odate >= recent_start:
            bucket["recent_7d"] += int(qty)
        elif odate <= prev_end:
            bucket["prev_7d"] += int(qty)

    items = []
    for (st_id, code), b in sorted(agg.items()):
        pct = round(((b["recent_7d"] - b["prev_7d"]) / b["prev_7d"]) * 100, 1) if b["prev_7d"] > 0 else 0.0
        items.append({
            "store_id": st_id,
            "sku_code": code,
            "recent_7d_qty": b["recent_7d"],
            "prev_7d_qty": b["prev_7d"],
            "daily_avg_7d": round(b["recent_7d"] / 7.0, 2),
            "change_pct": pct,
        })
    return {"date_range": f"{recent_start.isoformat()} ~ {max_date.isoformat()}", "items": items}


@tool_registry.register(
    name="get_ad_metrics",
    owner="sales_ads",
    domain="sales_ads",
    mode="calc",
    description="按店铺/SKU/币种/归因窗口先聚合 spend 与 attributed_sales，再计算 ACOS 与 ROAS（含近7天对比前7天）",
)
def get_ad_metrics(db: Session, user: UserContext, sku_code: str | None = None, store_id: str | None = None) -> dict:
    if store_id:
        user.require_store_access(store_id)
    max_date = db.execute(select(func.max(AdDailyFact.fact_date))).scalar() or date(2026, 12, 11)
    recent_start = max_date - timedelta(days=6)
    prev_start = max_date - timedelta(days=13)
    prev_end = max_date - timedelta(days=7)

    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    campaigns = {c.id: c.campaign_name for c in db.execute(select(AdCampaign)).scalars().all()}

    def _window(s: date, e: date) -> dict[tuple[str, str, str, str, str], dict[str, float]]:
        stmt = (
            select(
                AdDailyFact.store_id,
                AdDailyFact.sku_id,
                AdDailyFact.campaign_id,
                AdDailyFact.currency,
                AdDailyFact.attribution_window,
                func.sum(AdDailyFact.spend),
                func.sum(AdDailyFact.attributed_sales),
            )
            .where(AdDailyFact.fact_date >= s, AdDailyFact.fact_date <= e)
            .group_by(
                AdDailyFact.store_id,
                AdDailyFact.sku_id,
                AdDailyFact.campaign_id,
                AdDailyFact.currency,
                AdDailyFact.attribution_window,
            )
        )
        if store_id:
            stmt = stmt.where(AdDailyFact.store_id == store_id)
        out = {}
        for row in db.execute(stmt).all():
            st_id, sku_id, cmp_id, curr, win, sp, sales = row
            if not user.can_access_store(st_id):
                continue
            code = skus.get(sku_id, sku_id)
            if sku_code and code != sku_code:
                continue
            out[(st_id, code, cmp_id, curr, win)] = {"spend": float(sp or 0), "sales": float(sales or 0)}
        return out

    rec = _window(recent_start, max_date)
    prv = _window(prev_start, prev_end)
    items = []
    for k in sorted(rec.keys()):
        st_id, code, cmp_id, curr, win = k
        r = rec[k]
        p = prv.get(k, {"spend": 0.0, "sales": 0.0})
        acos = round((r["spend"] / r["sales"]) * 100, 2) if r["sales"] > 0 else None
        prev_acos = round((p["spend"] / p["sales"]) * 100, 2) if p["sales"] > 0 else None
        roas = round(r["sales"] / r["spend"], 2) if r["spend"] > 0 else None
        items.append({
            "store_id": st_id,
            "sku_code": code,
            "campaign_name": campaigns.get(cmp_id, cmp_id),
            "currency": curr,
            "attribution_window": win,
            "spend": round(r["spend"], 2),
            "prev_spend": round(p["spend"], 2),
            "attributed_sales": round(r["sales"], 2),
            "prev_attributed_sales": round(p["sales"], 2),
            "acos_pct": acos,
            "prev_acos_pct": prev_acos,
            "roas": roas,
            "is_anomalous": bool(acos and acos >= 40.0),
        })
    return {"date_range": f"{recent_start.isoformat()} ~ {max_date.isoformat()}", "items": items}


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
    sku_code = params.get("sku_code")
    metrics = get_sku_sales_metrics(db, user, sku_code=sku_code)
    fallback = f"【演示数据】近 7 天共监测 {len(metrics['items'])} 个 SKU 销量数据，整体销量平稳（SKU-A100 销量小幅上升，但需结合广告花费与退货率联合判断是否属于无效放量）。"
    summary, model_used = invoke_qwen_text(
        "你是跨境电商销售运营分析师。仅基于给定销量数据给出简洁诊断，绝不编造数字或未经证实的因果关系。",
        f"近 7 天销量对比：{metrics}",
        fast=True,
        fallback_text=fallback,
    )
    evidence = [
        EvidenceItem(
            source_type="domain_tool",
            source_id="get_sku_sales_metrics",
            metric=f"{m['sku_code']}_sales_7d",
            value=m["recent_7d_qty"],
            unit="件",
            time_range=metrics["date_range"],
            calculation_note=f"前7天={m['prev_7d_qty']}，变化={m['change_pct']}%",
        )
        for m in metrics["items"][:5]
    ]
    return AIScenarioResponse(
        scenario="sales_anomaly",
        agent_id="Agent 04",
        owner="sales_ads",
        summary=summary,
        findings=[FindingItem(title="销售趋势监控完成", severity="info", detail=f"覆盖 {len(metrics['items'])} 个在权 SKU。")],
        recommendations=[RecommendationItem(action="重点复核高广告占比 SKU 的自然单与广告单结构", priority="P1", rationale="避免高 ACOS 换取低质量销量")],
        evidence=evidence,
        data_as_of=metrics["date_range"],
        confidence=0.84,
        limitations=["模拟演示订单数据，暂未区分自然流量与促销活动"],
        graph_trace=[GraphStepTrace(node="get_sku_sales_metrics", summary="聚合并对比近7天/前7天销量"), GraphStepTrace(node="qwen_explain", summary=model_used)],
        model_used=model_used,
    )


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
    sku_code = params.get("sku_code")
    ad_data = get_ad_metrics(db, user, sku_code=sku_code)
    anomalies = [x for x in ad_data["items"] if x["is_anomalous"]]
    if anomalies:
        top = anomalies[0]
        fallback = (
            f"【演示数据】检测到广告低效异常：{top['sku_code']}（活动 {top['campaign_name']}，归因窗口 {top['attribution_window']}）"
            f"近 7 天花费由 {top['prev_spend']} {top['currency']} 激增至 {top['spend']} {top['currency']}，"
            f"而归因销售额反由 {top['prev_attributed_sales']} 降至 {top['attributed_sales']} {top['currency']}，"
            f"导致 ACOS 从 {top['prev_acos_pct']}% 恶化至 {top['acos_pct']}%（ROAS={top['roas']}）。建议排查高花费无转化词并提交降预算草稿。"
        )
    else:
        fallback = "【演示数据】当前授权店铺范围内各广告活动 ACOS 均在 40% 警戒线以内。"

    summary, model_used = invoke_qwen_text(
        "你是亚马逊广告投放专家。严格依据后端聚合后的 spend/attributed_sales/ACOS/ROAS 解释异常并给出优化建议，绝不跨币种相加，不直接执行调预算。",
        f"广告聚合数据：{ad_data}",
        fast=True,
        fallback_text=fallback,
    )
    findings = [
        FindingItem(
            title=f"{a['sku_code']} 广告 ACOS 恶化至 {a['acos_pct']}%",
            severity="high",
            detail=f"花费 {a['prev_spend']}→{a['spend']} {a['currency']}，归因销售额 {a['prev_attributed_sales']}→{a['attributed_sales']} {a['currency']}（窗口 {a['attribution_window']}）。",
            sku_code=a["sku_code"],
        )
        for a in anomalies
    ]
    evidence = [
        EvidenceItem(
            source_type="domain_tool",
            source_id="get_ad_metrics",
            metric=f"{x['sku_code']}_ACOS",
            value=f"{x['acos_pct']}%",
            currency=x["currency"],
            time_range=ad_data["date_range"],
            calculation_note=f"spend={x['spend']}, sales={x['attributed_sales']}, window={x['attribution_window']}",
        )
        for x in ad_data["items"]
    ]
    return AIScenarioResponse(
        scenario="ad_diagnosis",
        agent_id="Agent 05",
        owner="sales_ads",
        summary=summary,
        findings=findings,
        recommendations=[
            RecommendationItem(action="排查高点击低转化搜索词并添加否定关键词", priority="P0", rationale="止血高 ACOS 广告花费", requires_approval=True),
            RecommendationItem(action="提交 SP-US-DeskShelf-Exact 日预算下调草稿", priority="P1", rationale="先人工审核再调整投放预算", requires_approval=True),
        ],
        evidence=evidence,
        data_as_of=ad_data["date_range"],
        confidence=0.9,
        requires_approval=True,
        limitations=["演示广告日事实数据；AI 仅生成优化建议，不直接修改平台预算"],
        graph_trace=[GraphStepTrace(node="aggregate_ad_facts", summary="按店铺/币种/归因窗口聚合 ACOS/ROAS"), GraphStepTrace(node="qwen_diagnose", summary=model_used)],
        model_used=model_used,
    )
