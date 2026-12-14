from __future__ import annotations

"""
【库存与物流 AI 模块】库存仓储与物流履约：
- 只读工具：get_sku_inventory / get_shipment_eta_risks
- Agent 06：库存健康与风险（P0 核心：缺货 / 滞销 / 库龄预警）
- Agent 07：物流 ETA 与履约风险（P1 演示：在途延误导致断货日期计算）
"""

from datetime import date, timedelta
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.models.entities import InventoryBalance, SKU, SalesOrder, SalesOrderItem, Shipment, Warehouse


@tool_registry.register(
    name="get_sku_inventory",
    owner="inventory",
    domain="inventory",
    description="按用户仓库权限查询 SKU 五口径库存（现有/锁定/待检/在途/次品/可用）及覆盖天数",
)
def get_sku_inventory(
    db: Session,
    user: UserContext,
    sku_code: str | None = None,
    warehouse_id: str | None = None,
) -> dict:
    if warehouse_id:
        user.require_warehouse_access(warehouse_id)

    max_date = db.execute(select(func.max(SalesOrder.order_date))).scalar() or date(2026, 12, 11)
    start_7d = max_date - timedelta(days=6)
    sales_rows = db.execute(
        select(SalesOrderItem.sku_id, func.coalesce(func.sum(SalesOrderItem.ordered_qty), 0))
        .join(SalesOrder, SalesOrderItem.order_id == SalesOrder.id)
        .where(SalesOrder.order_date >= start_7d)
        .group_by(SalesOrderItem.sku_id)
    ).all()
    daily_map = {sku_id: round(int(qty) / 7.0, 2) for sku_id, qty in sales_rows}

    stmt = (
        select(InventoryBalance, SKU, Warehouse)
        .join(SKU, InventoryBalance.sku_id == SKU.id)
        .join(Warehouse, InventoryBalance.warehouse_id == Warehouse.id)
    )
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    if warehouse_id:
        stmt = stmt.where(InventoryBalance.warehouse_id == warehouse_id)

    items = []
    for bal, sku, wh in db.execute(stmt).all():
        if not user.can_access_warehouse(wh.id):
            continue
        daily = daily_map.get(sku.id, 0.0)
        cover_days = round(bal.available / daily, 1) if daily > 0 else 999.0
        risk = "normal"
        if cover_days < 7:
            risk = "stockout_critical"
        elif cover_days < 14:
            risk = "low_coverage"
        elif bal.avg_age_days >= 90 or cover_days >= 120:
            risk = "slow_moving_aging"

        items.append({
            "sku_code": sku.sku_code,
            "sku_title": sku.title,
            "warehouse_id": wh.id,
            "warehouse_code": wh.code,
            "on_hand": bal.on_hand,
            "reserved": bal.reserved,
            "inspection_hold": bal.inspection_hold,
            "damaged": bal.damaged,
            "inbound": bal.inbound,
            "available": bal.available,
            "daily_sales_7d": daily,
            "cover_days": cover_days,
            "avg_age_days": bal.avg_age_days,
            "inbound_eta": bal.inbound_eta.isoformat() if bal.inbound_eta else None,
            "risk_tag": risk,
        })
    return {
        "as_of": max_date.isoformat(),
        "available_formula": "on_hand - reserved - damaged - inspection_hold",
        "items": items,
    }


@tool_registry.register(
    name="get_shipment_eta_risks",
    owner="inventory",
    domain="inventory",
    mode="calc",
    description="计算在途 FBA/头程物流延误对库存覆盖日期和断货风险的影响",
)
def get_shipment_eta_risks(db: Session, user: UserContext, sku_code: str | None = None) -> dict:
    inv = get_sku_inventory(db, user, sku_code=sku_code)
    inv_by_pair = {(x["sku_code"], x["warehouse_id"]): x for x in inv["items"]}
    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    today = date(2026, 12, 11)

    shipments = db.execute(select(Shipment).where(Shipment.shipment_type == "fba_inbound")).scalars().all()
    risks = []
    for s in shipments:
        if not user.can_access_warehouse(s.warehouse_id):
            continue
        code = skus.get(s.sku_id, s.sku_id)
        if sku_code and code != sku_code:
            continue
        inv_item = inv_by_pair.get((code, s.warehouse_id))
        cover_days = inv_item["cover_days"] if inv_item else None
        delay_days = (s.estimated_eta - s.planned_eta).days if (s.estimated_eta and s.planned_eta) else 0
        eta_days = (s.estimated_eta - today).days if s.estimated_eta else None
        gap_days = round(eta_days - cover_days, 1) if (eta_days is not None and cover_days is not None) else None
        risks.append({
            "shipment_no": s.shipment_no,
            "sku_code": code,
            "warehouse_id": s.warehouse_id,
            "qty": s.qty,
            "carrier": s.carrier,
            "status": s.status,
            "planned_eta": s.planned_eta.isoformat() if s.planned_eta else None,
            "estimated_eta": s.estimated_eta.isoformat() if s.estimated_eta else None,
            "delay_days": delay_days,
            "current_cover_days": cover_days,
            "potential_stockout_gap_days": gap_days,
            "is_stockout_before_eta": bool(gap_days is not None and gap_days > 0),
        })
    return {"as_of": today.isoformat(), "items": risks}


@agent_registry.register(
    scenario_key="inventory_health",
    agent_id="Agent 06",
    name="库存健康与风险",
    owner="inventory",
    priority="P0",
    tech_stack=["LangChain", "Qwen", "Deterministic Stock Rules"],
    description="识别缺货、低覆盖、滞销和库龄风险并区分可用/锁定/在途/次品口径",
)
def run_agent_06(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    sku_code = params.get("sku_code")
    inv = get_sku_inventory(db, user, sku_code=sku_code)
    critical = [x for x in inv["items"] if x["risk_tag"] in ("stockout_critical", "low_coverage")]
    aging = [x for x in inv["items"] if x["risk_tag"] == "slow_moving_aging"]

    fallback = (
        f"【演示数据】库存健康扫描完成（公式：{inv['available_formula']}）："
        f"发现 {len(critical)} 条低覆盖/断货风险记录（如 SKU-A100、SKU-A400 可用覆盖不足 4 天），"
        f"以及 {len(aging)} 条滞销/高库龄风险（如 SKU-A500 库龄 142 天、可售 310 天，存在 FBA 长期仓储费风险）。"
    )
    summary, model_used = invoke_qwen_text(
        "你是跨境供应链库存专家。请基于五口径库存数据总结缺货与滞销风险，并明确区分 available 与 inbound/damaged。",
        f"库存健康数据：{inv}",
        fast=True,
        fallback_text=fallback,
    )
    findings = [
        FindingItem(
            title=f"{x['sku_code']}@{x['warehouse_code']} 断货预警（覆盖 {x['cover_days']} 天）",
            severity="high",
            detail=f"可用={x['available']}（现有={x['on_hand']}, 锁定={x['reserved']}），日均销量={x['daily_sales_7d']}，在途={x['inbound']}。",
            sku_code=x["sku_code"],
        )
        for x in critical
    ] + [
        FindingItem(
            title=f"{x['sku_code']}@{x['warehouse_code']} 滞销/库龄预警（库龄 {x['avg_age_days']} 天）",
            severity="medium",
            detail=f"可用={x['available']}，覆盖天数={x['cover_days']} 天，警惕 FBA 长期仓储费。",
            sku_code=x["sku_code"],
        )
        for x in aging
    ]
    evidence = [
        EvidenceItem(
            source_type="domain_tool",
            source_id="get_sku_inventory",
            metric=f"{x['sku_code']}@{x['warehouse_code']}_available",
            value=x["available"],
            unit="件",
            calculation_note=f"cover_days={x['cover_days']}, age={x['avg_age_days']}d, inbound={x['inbound']}",
        )
        for x in inv["items"]
    ]
    return AIScenarioResponse(
        scenario="inventory_health",
        agent_id="Agent 06",
        owner="inventory",
        summary=summary,
        findings=findings,
        recommendations=[
            RecommendationItem(action="立即对 SKU-A100 启动 Agent 12 智能补货生成 PO 草稿", priority="P0", rationale="美西 FBA 仅余 3.6 天可用库存", requires_approval=True),
            RecommendationItem(action="对 SKU-A500 制定清仓折扣或移除计划", priority="P1", rationale="库龄 142 天且周转极慢", requires_approval=True),
        ],
        evidence=evidence,
        data_as_of=inv["as_of"],
        confidence=0.92,
        limitations=["演示模拟库存，FBA 仓数量非实时 Amazon SP-API 同步值"],
        graph_trace=[GraphStepTrace(node="scan_inventory_5_buckets", summary=f"扫描 {len(inv['items'])} 条仓×SKU 记录"), GraphStepTrace(node="qwen_summary", summary=model_used)],
        model_used=model_used,
    )


@agent_registry.register(
    scenario_key="logistics_eta_risk",
    agent_id="Agent 07",
    name="物流 ETA 与履约风险",
    owner="inventory",
    priority="P1",
    tech_stack=["LangChain", "Qwen", "ETA Gap Calculator"],
    description="评估在途运输延误对库存覆盖日期与潜在断货窗口的影响",
)
def run_agent_07(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    sku_code = params.get("sku_code")
    eta_data = get_shipment_eta_risks(db, user, sku_code=sku_code)
    risky = [x for x in eta_data["items"] if x["is_stockout_before_eta"]]
    if risky:
        top = risky[0]
        fallback = (
            f"【演示数据】检测到在途物流延误断货风险：{top['sku_code']} 货件 {top['shipment_no']}（{top['carrier']}）"
            f"原定 ETA {top['planned_eta']} 延误 {top['delay_days']} 天至 {top['estimated_eta']}；"
            f"当前仓仅可覆盖 {top['current_cover_days']} 天，预计在到货前出现约 {top['potential_stockout_gap_days']} 天断货窗口。"
        )
    else:
        fallback = "【演示数据】当前授权仓库范围内的在途 FBA 货件均可在库存耗尽前到达。"

    summary, model_used = invoke_qwen_text(
        "你是跨境头程物流风控专家。基于 ETA 延误和覆盖天数缺口分析断货窗口，并明确标注 ETA 为模拟估计值。",
        f"物流 ETA 数据：{eta_data}",
        fast=True,
        fallback_text=fallback,
    )
    findings = [
        FindingItem(
            title=f"{x['sku_code']} 货件 {x['shipment_no']} 延误 {x['delay_days']} 天",
            severity="high",
            detail=f"预计断货缺口 {x['potential_stockout_gap_days']} 天（当前覆盖 {x['current_cover_days']} 天，预计到货 {x['estimated_eta']}）。",
            sku_code=x["sku_code"],
        )
        for x in risky
    ]
    evidence = [
        EvidenceItem(
            source_type="domain_tool",
            source_id="get_shipment_eta_risks",
            metric=f"{x['shipment_no']}_eta",
            value=x["estimated_eta"],
            calculation_note=f"planned={x['planned_eta']}, delay={x['delay_days']}d, gap={x['potential_stockout_gap_days']}d",
        )
        for x in eta_data["items"]
    ]
    return AIScenarioResponse(
        scenario="logistics_eta_risk",
        agent_id="Agent 07",
        owner="inventory",
        summary=summary,
        findings=findings,
        recommendations=[
            RecommendationItem(action="评估小批量空运补发或适度控流保排名", priority="P0", rationale="缩短英国仓断货窗口", requires_approval=True)
        ],
        evidence=evidence,
        data_as_of=eta_data["as_of"],
        confidence=0.86,
        limitations=["ETA 为模拟估计值，不代表承运商实时轨迹"],
        graph_trace=[GraphStepTrace(node="compute_eta_gap", summary="比对在途 ETA 与库存覆盖天数"), GraphStepTrace(node="qwen_summary", summary=model_used)],
        model_used=model_used,
    )
