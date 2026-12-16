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
    owner="inventory", priority="P0", tech_stack=["LangGraph", "Qwen", "Deterministic Stock Rules"],
    description="识别缺货、低覆盖、滞销、待检和退货风险并区分库存池",
)
def run_agent_06(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    from .stock_health import report
    return report(db, user, params, _qc_alerts)


@agent_registry.register(
    scenario_key="logistics_eta_risk", agent_id="Agent 07", name="物流 ETA 与履约风险",
    owner="inventory", priority="P1", tech_stack=["LangGraph", "Qwen", "Joint ETA Timeline", "Remediation Engine"],
    description="在途货件智能巡检、多票联合到货时间线、断货影响测算与应急补救决策",
)
def run_agent_07(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    from app.ai.graphs.shipment_eta_graph import run_shipment_eta_graph

    return run_shipment_eta_graph(db=db, user=user, params=params)
