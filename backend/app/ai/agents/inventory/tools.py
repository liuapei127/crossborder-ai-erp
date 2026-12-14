"""库存和履约智能体。只使用授权仓库的只读视图，保留晨报与 Copilot 的工具字段。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.domains.inventory import operations as ops
from app.models.entities import SKU, InventoryBalance


@tool_registry.register(
    name="get_sku_inventory", owner="inventory", domain="inventory",
    description="按仓库权限区分国内中转、FBA 可售与在途，查询库存覆盖、待检和退货",
)
def get_sku_inventory(
    db: Session, user: UserContext, sku_code: str | None = None, warehouse_id: str | None = None,
) -> dict:
    if user.role != "admin" and not user.allowed_warehouse_ids:
        raise PermissionError("当前账号没有授权仓库")
    as_of, rows = ops.balances(db, user, sku_code, warehouse_id)
    returns = ops.pending_returns(db, user, sku_code, warehouse_id)
    if sku_code and not warehouse_id and not rows and not returns:
        exists = db.scalar(select(InventoryBalance.id).join(SKU).where(SKU.sku_code == sku_code).limit(1))
        if exists:
            raise PermissionError("该 SKU 的库存不在授权仓库范围")
    for row in rows:
        cover = row["cover_days"]
        if cover is not None and cover < 7:
            risk = "stockout_critical"
        elif cover is not None and cover < 14:
            risk = "low_coverage"
        elif row["avg_age_days"] >= 90 or (cover is not None and cover >= 120):
            risk = "slow_moving_aging"
        else:
            risk = "normal" if cover is not None else "no_sales"
        row.update(risk_tag=risk, daily_sales_7d=row["recent_daily_sales"])
    return {
        "as_of": as_of.isoformat(), "available_formula": ops.FORMULA, "items": rows,
        "pending_returns": returns,
        "holds": [r for r in rows if r["inspection_hold"]],
    }


@tool_registry.register(
    name="get_shipment_eta_risks", owner="inventory", domain="inventory", mode="calc",
    description="计算在途 FBA 货件 ETA 与目的仓库存覆盖天数的差额",
)
def get_shipment_eta_risks(
    db: Session, user: UserContext, sku_code: str | None = None, warehouse_id: str | None = None,
) -> dict:
    inv = get_sku_inventory(db, user, sku_code, warehouse_id)
    rows = ops.eta_chart(ops.shipments(db, user, sku_code, warehouse_id), inv["items"])
    for row in rows:
        gap = row["stockout_gap_days"]
        row.update(current_cover_days=row["cover_days"], potential_stockout_gap_days=gap,
                   is_stockout_before_eta=gap is not None and gap > 0)
    return {"as_of": ops.DEMO_DATE.isoformat(), "items": rows, "holds": inv["holds"],
            "pending_returns": inv["pending_returns"]}


def _qc_alerts(data):
    findings, evidence = [], []
    for row in data["holds"]:
        label = f"{row['sku_code']}@{row['warehouse_code']}"
        findings.append(FindingItem(
            title=f"{label} 待复检", severity="medium", sku_code=row["sku_code"],
            detail=f"{row['stock_pool']} 待检 {row['inspection_hold']} 件，未计入可用库存。",
        ))
        evidence.append(EvidenceItem(source_type="domain_tool", source_id="get_sku_inventory",
                                     metric=f"{label}_inspection_hold", value=row["inspection_hold"], unit="件"))
    for ret in data["pending_returns"]:
        findings.append(FindingItem(
            title=f"{ret['return_no']} 退货待处理", severity="medium", sku_code=ret["sku_code"],
            detail=f"{ret['warehouse_id']} 待收 {ret['remaining_qty']} 件，已收待检 {ret['hold_qty']} 件。",
        ))
        evidence.append(EvidenceItem(
            source_type="erp_table", source_id=ret["return_no"], metric="pending_rma_qty",
            value=ret["remaining_qty"] + ret["hold_qty"], unit="件",
            calculation_note="待收与已收待检合计，已收待检包含在仓库待检数中",
        ))
    return findings, evidence


def _summarize(user, data, fallback):
    # 仓库岗位使用确定性口径，防止生成未经授权的费用推测。
    if not user.can_view_money:
        return fallback, "deterministic-fallback"
    return invoke_qwen_text(
        "只依据授权仓库的演示数据总结风险。区分 A_LOCAL 国内中转、B_FBA 可售和在途。"
        "销量或 ETA 缺失时不可推断断货日期。标注【演示数据】。",
        str(data), fast=True, fallback_text=fallback,
    )


@agent_registry.register(
    scenario_key="inventory_health", agent_id="Agent 06", name="库存健康与风险",
    owner="inventory", priority="P0", tech_stack=["LangChain", "Qwen", "Deterministic Stock Rules"],
    description="识别缺货、低覆盖、滞销、待检和退货风险并区分库存池",
)
def run_agent_06(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    inv = get_sku_inventory(db, user, params.get("sku_code"), params.get("warehouse_id"))
    findings, evidence = _qc_alerts(inv)
    critical = aging = 0
    for row in inv["items"]:
        label = f"{row['sku_code']}@{row['warehouse_code']}"
        cover = row["cover_days"]
        coverage = f"可覆盖 {cover} 天" if cover is not None else "缺少近期销量，覆盖天数未知"
        evidence.append(EvidenceItem(
            source_type="domain_tool", source_id="get_sku_inventory", metric=f"{label}_available",
            value=row["available"], unit="件",
            calculation_note=f"{row['stock_pool']}，{coverage}，库龄 {row['avg_age_days']} 天，"
                             f"在途 inbound={row['inbound']} 件，待检 {row['inspection_hold']} 件",
        ))
        if row["risk_tag"] in ("stockout_critical", "low_coverage"):
            critical += 1
            title, severity = "低覆盖预警", "high"
        elif row["risk_tag"] == "slow_moving_aging":
            aging += 1
            title, severity = "滞销或高库龄预警", "medium"
        else:
            continue
        findings.append(FindingItem(
            title=f"{label} {title}", severity=severity,
            sku_code=row["sku_code"], detail=f"{row['stock_pool']} 可用 {row['available']} 件，{coverage}，"
            f"日均销量 {row['daily_sales_7d']} 件，库龄 {row['avg_age_days']} 天，在途 {row['inbound']} 件。",
        ))
    fallback = (
        f"【演示数据】授权仓库中有 {critical} 条低覆盖、{aging} 条高库龄或滞销记录，"
        f"{len(inv['holds'])} 条待检库存、{len(inv['pending_returns'])} 张待处理退货单。"
        "A_LOCAL 为国内中转，B_FBA 为平台仓。在途和待检均不计入可用库存。"
    )
    summary, model = _summarize(user, inv, fallback)
    recommendations = []
    if critical:
        recommendations.append(RecommendationItem(action="逐仓核对在途与可用量，再评估调拨或补货",
                                                   priority="P0", rationale="覆盖不足 14 天", requires_approval=True))
    if aging:
        recommendations.append(RecommendationItem(action="复核高库龄库存的去化计划", rationale="降低积压风险"))
    return AIScenarioResponse(
        scenario="inventory_health", agent_id="Agent 06", owner="inventory", summary=summary,
        findings=findings, recommendations=recommendations, evidence=evidence, data_as_of=inv["as_of"],
        confidence=0.92, limitations=["演示数据按授权店铺近七天销量估算，国内覆盖不代表海外可售天数"],
        graph_trace=[GraphStepTrace(node="scan_inventory_5_buckets", summary=f"扫描 {len(inv['items'])} 条库存记录"),
                     GraphStepTrace(node="qwen_summary", summary=model)], model_used=model,
    )


@agent_registry.register(
    scenario_key="logistics_eta_risk", agent_id="Agent 07", name="物流 ETA 与履约风险",
    owner="inventory", priority="P1", tech_stack=["LangChain", "Qwen", "ETA Gap Calculator"],
    description="评估在途运输延误对库存覆盖日期与潜在断货窗口的影响",
)
def run_agent_07(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    data = get_shipment_eta_risks(db, user, params.get("sku_code"), params.get("warehouse_id"))
    findings, evidence = _qc_alerts(data)
    risks = unknown = 0
    for row in data["items"]:
        gap = row["stockout_gap_days"]
        label = f"{row['sku_code']}@{row['warehouse_code']} {row['shipment_no']}"
        eta = row["estimated_eta"] or "待确认"
        evidence.append(EvidenceItem(
            source_type="domain_tool", source_id="get_shipment_eta_risks",
            metric=f"{row['shipment_no']}_stockout_gap_days", value=gap, unit="天",
            calculation_note=f"{label} {row['stock_pool']}，货件在途 {row['qty']} 件，ETA {eta}，"
                             f"覆盖 {row['cover_days'] if row['cover_days'] is not None else '未知'} 天",
        ))
        if gap is None:
            unknown += 1
            detail = "ETA 待确认" if row["eta_pending"] else "缺少销量或仓库余额，覆盖天数未知"
        elif gap > 0:
            risks += 1
            detail = f"当前覆盖 {row['cover_days']} 天，预计 {eta} 到达，断货缺口 {gap} 天。"
        else:
            continue
        findings.append(FindingItem(title=label, severity="high" if gap else "medium",
                                    detail=detail, sku_code=row["sku_code"]))
    fallback = (f"【演示数据】授权范围内有 {len(data['items'])} 票 FBA 在途货件，"
                f"{risks} 票预计到货前断货，{unknown} 票资料不足。"
                f"另有 {len(data['pending_returns'])} 张待处理退货单。")
    summary, model = _summarize(user, data, fallback)
    recommendations = []
    if risks:
        recommendations.append(RecommendationItem(action="评估加急调拨或调整销售节奏", priority="P0",
                                                   rationale="目的仓库存无法覆盖到货前需求", requires_approval=True))
    if unknown:
        recommendations.append(RecommendationItem(action="补齐预计到仓日期与销量资料", rationale="核实断货缺口"))
    return AIScenarioResponse(
        scenario="logistics_eta_risk", agent_id="Agent 07", owner="inventory", summary=summary,
        findings=findings, recommendations=recommendations, evidence=evidence, data_as_of=data["as_of"],
        confidence=0.65 if unknown else 0.86, limitations=["ETA 为模拟估计值，未计入国内中转库存或未签收货件"],
        graph_trace=[GraphStepTrace(node="compute_eta_gap", summary="比对在途 ETA 与目的仓覆盖天数"),
                     GraphStepTrace(node="qwen_summary", summary=model)], model_used=model,
    )
