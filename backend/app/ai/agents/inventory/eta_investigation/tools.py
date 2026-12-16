"""Whitelisted read-only investigation tools and snapshot fingerprinting for Agent 07 LangGraph."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.models.entities import (
    FbaShipmentPlan,
    FbaShipmentPlanItem,
    FreightBill,
    InventoryBalance,
    Shipment,
    TrackingNode,
)
from .remediation import (
    build_delivery_variance_review,
    evaluate_remediation_options,
    reconcile_with_agent12,
)

TOOL_DESCRIPTIONS: dict[str, str] = {
    "inspect_tracking_and_anomalies": "核查在途货件轨迹节点顺序、长时间无更新、到港/到仓未上架及承运与签收冲突",
    "inspect_warehouse_inventory_and_inbound": "只读核对 Agent 06 五口径库存、待检/退货及余额在途与货件剩余量对账",
    "inspect_transfer_and_replenishment_options": "核查授权源仓可调现货、未发运计划、在途采购单及 Agent 12 同口径对账",
    "inspect_freight_quotes_and_costs": "按同币种核对历史运费报价与应急补救增量成本试算（需金额权限）",
    "inspect_delivery_review": "复盘已签收/部分签收货件的计划与实际到货偏差及样本充分性",
}

ALL_TOOLS = tuple(TOOL_DESCRIPTIONS.keys())


def allowed_tools_for_user(user: UserContext, scope_ctx: dict[str, Any]) -> tuple[list[str], list[dict[str, str]]]:
    """Return (allowed_tool_names, restricted_tool_notes) strictly honoring UserContext."""
    allowed: list[str] = ["inspect_tracking_and_anomalies", "inspect_delivery_review"]
    restricted: list[dict[str, str]] = []

    if user.can_access_module("inventory"):
        allowed.append("inspect_warehouse_inventory_and_inbound")
    else:
        restricted.append({
            "tool": "inspect_warehouse_inventory_and_inbound",
            "reason": "当前岗位缺少库存模块权限，已限制仓储明细核查",
        })

    if user.can_access_module("inventory") or user.can_access_module("procurement"):
        allowed.append("inspect_transfer_and_replenishment_options")
    else:
        restricted.append({
            "tool": "inspect_transfer_and_replenishment_options",
            "reason": "当前岗位缺少库存与采购模块权限，已限制调拨与补货联动核查",
        })

    if user.can_view_money:
        allowed.append("inspect_freight_quotes_and_costs")
    else:
        restricted.append({
            "tool": "inspect_freight_quotes_and_costs",
            "reason": "当前岗位（如仓库）无金额查看权限，已隐藏运价与增量运费核查",
        })

    return allowed, restricted


def snapshot_fingerprint(db: Session, scope_ctx: dict[str, Any]) -> str:
    """Compute a deterministic fingerprint over in-scope logistics & stock rows to detect concurrent edits."""
    auth_wh_ids = scope_ctx["authorized_warehouse_ids"]
    if not auth_wh_ids:
        return sha256(b"empty").hexdigest()

    shp_stmt = (
        select(
            Shipment.id,
            Shipment.status,
            Shipment.qty,
            Shipment.planned_eta,
            Shipment.estimated_eta,
            Shipment.tracking_no,
        )
        .where(Shipment.warehouse_id.in_(auth_wh_ids))
        .order_by(Shipment.id)
    )
    if scope_ctx["sku_id"]:
        shp_stmt = shp_stmt.where(Shipment.sku_id == scope_ctx["sku_id"])
    if scope_ctx["warehouse_id"]:
        shp_stmt = shp_stmt.where(Shipment.warehouse_id == scope_ctx["warehouse_id"])
    shipments = [list(row) for row in db.execute(shp_stmt).all()]
    shp_ids = [r[0] for r in shipments]

    nodes = []
    if shp_ids:
        nodes = [
            list(row)
            for row in db.execute(
                select(TrackingNode.shipment_id, TrackingNode.sequence, TrackingNode.stage, TrackingNode.eta, TrackingNode.exception)
                .where(TrackingNode.shipment_id.in_(shp_ids))
                .order_by(TrackingNode.shipment_id, TrackingNode.sequence)
            ).all()
        ]

    bal_stmt = (
        select(
            InventoryBalance.sku_id,
            InventoryBalance.warehouse_id,
            InventoryBalance.on_hand,
            InventoryBalance.reserved,
            InventoryBalance.inspection_hold,
            InventoryBalance.inbound,
            InventoryBalance.damaged,
            InventoryBalance.inbound_eta,
        )
        .where(InventoryBalance.warehouse_id.in_(auth_wh_ids))
        .order_by(InventoryBalance.sku_id, InventoryBalance.warehouse_id)
    )
    if scope_ctx["sku_id"]:
        bal_stmt = bal_stmt.where(InventoryBalance.sku_id == scope_ctx["sku_id"])
    balances = [list(row) for row in db.execute(bal_stmt).all()]

    plans = [
        list(row)
        for row in db.execute(
            select(FbaShipmentPlan.id, FbaShipmentPlan.status, FbaShipmentPlanItem.sku_id, FbaShipmentPlanItem.received_qty)
            .join(FbaShipmentPlanItem, FbaShipmentPlanItem.plan_id == FbaShipmentPlan.id)
            .where(
                FbaShipmentPlan.to_warehouse_id.in_(auth_wh_ids)
                | FbaShipmentPlan.from_warehouse_id.in_(auth_wh_ids)
            )
            .order_by(FbaShipmentPlan.id, FbaShipmentPlanItem.id)
        ).all()
    ]

    bills = [
        list(row)
        for row in db.execute(
            select(FreightBill.id, FreightBill.status, FreightBill.quote_amount, FreightBill.total_amount)
            .order_by(FreightBill.id)
        ).all()
    ]

    payload = json.dumps(
        {"shipments": shipments, "nodes": nodes, "balances": balances, "plans": plans, "bills": bills},
        sort_keys=True,
        default=str,
    )
    return sha256(payload.encode("utf-8")).hexdigest()


def run_investigation_tool(
    db: Session,
    user: UserContext,
    tool_name: str,
    *,
    facts: dict[str, Any],
    remediation: dict[str, Any],
    scope_ctx: dict[str, Any],
    focus_shipment_no: str | None = None,
) -> dict[str, Any]:
    """Execute one whitelisted read-only investigation tool and return structured desensitized evidence."""
    if tool_name not in ALL_TOOLS:
        raise ValueError(f"非法调查工具: {tool_name}")

    if tool_name == "inspect_tracking_and_anomalies":
        rows = facts["active_shipments"]
        if focus_shipment_no:
            focused = [r for r in rows if r["shipment_no"] == focus_shipment_no]
            if focused:
                rows = focused + [r for r in rows if r["shipment_no"] != focus_shipment_no][:4]
        items = []
        for s in rows[:8]:
            items.append({
                "shipment_no": s["shipment_no"],
                "sku_code": s["sku_code"],
                "warehouse_code": s["warehouse_code"],
                "carrier": s["carrier"],
                "status": s["status"],
                "remaining_qty": s["remaining_qty"],
                "received_qty": s["received_qty"],
                "planned_eta": s["planned_eta"],
                "estimated_eta": s["estimated_eta"],
                "delay_days": s["delay_days"],
                "fulfillment_stage": s["fulfillment_stage_label"],
                "arrived_not_shelved": s["arrived_not_shelved"],
                "node_count": s["node_count"],
                "stale_days": s["stale_days"],
                "node_out_of_order": s["node_out_of_order"],
                "anomaly_codes": s["anomaly_codes"],
                "anomaly_labels": [a["label"] for a in s["anomalies"]],
                "evidence_gaps": s["evidence_gaps"],
            })
        anomaly_total = sum(len(s["anomalies"]) for s in facts["active_shipments"])
        return {
            "tool": tool_name,
            "summary": f"核查 {len(facts['active_shipments'])} 票在途 FBA 货件轨迹，识别 {anomaly_total} 条异常信号，排除 {len(facts['excluded_non_supply'])} 票非补给/取消单据",
            "active_count": len(facts["active_shipments"]),
            "excluded_non_supply_count": len(facts["excluded_non_supply"]),
            "items": items,
        }

    if tool_name == "inspect_warehouse_inventory_and_inbound":
        user.require_module_access("inventory")
        tl_summaries = []
        for tl in facts["timelines"]:
            sim = tl["simulation"]
            tl_summaries.append({
                "sku_code": tl["sku_code"],
                "warehouse_code": tl["warehouse_code"],
                "initial_available": tl["initial_available"],
                "balance_inbound": tl["balance_inbound"],
                "shipments_remaining_total": tl["shipments_remaining_total"],
                "reconciliation_status": tl["inbound_reconciliation"]["status"],
                "daily_demand": tl["demand"]["daily_demand"],
                "demand_status": tl["demand"]["status"],
                "first_stockout_date": sim["first_stockout_date"],
                "total_stockout_days": sim["total_stockout_days"],
                "total_shortage_qty": sim["total_shortage_qty"],
                "delay_added_shortage_qty": sim["delay_added_shortage_qty"],
                "recovery_date": sim["recovery_date"],
                "risk_classification": tl["risk_classification"],
            })
        return {
            "tool": tool_name,
            "summary": (
                f"核对 {len(facts['timelines'])} 组仓-SKU 联合在途时间线，在途差异 {len(facts['reconciliation_issues'])} 项，"
                f"待复检 {len(facts['holds'])} 项，待处理退货 {len(facts['pending_returns'])} 单"
            ),
            "timelines": tl_summaries,
            "reconciliation_issues": facts["reconciliation_issues"],
            "holds_count": len(facts["holds"]),
            "pending_returns_count": len(facts["pending_returns"]),
        }

    if tool_name == "inspect_transfer_and_replenishment_options":
        a12 = reconcile_with_agent12(db, user, facts, scope_ctx)
        opt_summaries = []
        for comp in remediation["comparisons"]:
            opt_summaries.append({
                "sku_code": comp["sku_code"],
                "warehouse_code": comp["warehouse_code"],
                "default_recommended_option": comp["default_recommended_option"],
                "source_stock": comp["source_stock"],
                "open_pos_count": len(comp["open_pos"]),
                "feasible_options": [
                    {
                        "option_code": o["option_code"],
                        "option_name": o["option_name"],
                        "remedy_qty": o["remedy_qty"],
                        "expected_shortage_reduction": o["expected_shortage_reduction"],
                        "remaining_gap_qty": o["remaining_gap_qty"],
                        "latest_action_date": o["latest_action_date"],
                    }
                    for o in comp["options"]
                    if o["feasible"]
                ],
                "infeasible_options": [
                    {"option_code": o["option_code"], "rationale": o["rationale"]}
                    for o in comp["options"]
                    if not o["feasible"]
                ],
            })
        return {
            "tool": tool_name,
            "summary": (
                f"评估 {len(remediation['comparisons'])} 组补救方案（等待/催查/加急/换渠道/调拨），"
                f"Agent 12 对账状态：{a12['status']}"
            ),
            "comparisons": opt_summaries,
            "agent12_reconciliation": a12,
        }

    if tool_name == "inspect_freight_quotes_and_costs":
        if not user.can_view_money:
            raise PermissionError("当前岗位无金额查看权限，禁止调用运价工具")
        cost_rows = []
        for comp in remediation["comparisons"]:
            cost_rows.append({
                "sku_code": comp["sku_code"],
                "warehouse_code": comp["warehouse_code"],
                "options_cost": [
                    {
                        "option_code": o["option_code"],
                        "feasible": o["feasible"],
                        "incremental_cost": o["incremental_cost"],
                        "currency": o["currency"],
                        "cost_status": o["cost_status"],
                        "is_manual_assumption": o["is_manual_assumption"],
                    }
                    for o in comp["options"]
                ],
            })
        return {
            "tool": tool_name,
            "summary": f"核对 {len(remediation['freight_quotes'])} 组同币种历史运价与补救增量成本",
            "freight_quotes": remediation["freight_quotes"],
            "options_cost": cost_rows,
        }

    if tool_name == "inspect_delivery_review":
        review = build_delivery_variance_review(facts)
        return {
            "tool": tool_name,
            "summary": review["note"],
            "review": review,
        }

    raise ValueError(f"未实现的调查工具: {tool_name}")
