"""Whitelisted read-only investigation tools and snapshot fingerprint for Agent 02."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.domains.procurement import decision as replenishment_decision, limits
from app.models.entities import (
    AuditLog,
    PurchaseOrder,
    PurchaseOrderChange,
    PurchaseOrderItem,
    PurchaseReceipt,
    SKU,
    Supplier,
    SupplierQuote,
)
from .fulfillment import evaluate_suppliers_from_records
from .quotes_and_schemes import compare_quotes_and_plan_schemes

TOOL_DESCRIPTIONS: dict[str, str] = {
    "inspect_supplier_fulfillment": "回查授权范围内采购订单行、承诺交期、分批实收、质检分桶（良品/次品/待检）及交期变更凭证",
    "inspect_concentration_and_trends": "分析采购数量与分币种金额集中度、交付与质检趋势变化及备选供应商",
    "inspect_quality_batch_trace": "按当前岗位权限核查 Agent 09 出库批次退货追溯线索（无批次分配不归责供应商）",
    "inspect_quote_and_constraints": "核查目标 SKU 最新报价版本、淘汰报价、MOQ、包装倍数、单批产能、运费来源与仓库月度预算",
    "inspect_replenishment_demand": "联动 Agent 12 只读核查当前 SKU 补货需求、在途与未收抵扣及可带入的报价方案",
}


def allowed_tools_for_user(user: UserContext, scope_ctx: dict[str, Any]) -> list[str]:
    tools = [
        "inspect_supplier_fulfillment",
        "inspect_concentration_and_trends",
        "inspect_quality_batch_trace",
    ]
    if scope_ctx.get("sku") is not None:
        tools.extend([
            "inspect_quote_and_constraints",
            "inspect_replenishment_demand",
        ])
    return tools


def snapshot_fingerprint(db: Session, scope_ctx: dict[str, Any]) -> str:
    """Detect concurrent changes to suppliers, quotes, POs, receipts, packing rules, or budget caps."""
    wh_ids = scope_ctx["scoped_warehouse_ids"]
    sup_rows = db.execute(select(Supplier.id, Supplier.status, Supplier.lead_time_days, Supplier.on_time_rate, Supplier.qc_pass_rate).order_by(Supplier.id)).all()
    po_sig = db.execute(
        select(func.count(PurchaseOrder.id), func.max(PurchaseOrder.created_at), func.sum(PurchaseOrderItem.ordered_qty), func.sum(PurchaseOrderItem.received_qty))
        .join(PurchaseOrderItem, PurchaseOrderItem.po_id == PurchaseOrder.id)
        .where(PurchaseOrder.warehouse_id.in_(wh_ids))
    ).one()
    rcpt_cnt = db.scalar(select(func.count(PurchaseReceipt.id)).where(PurchaseReceipt.warehouse_id.in_(wh_ids)))
    chg_cnt = db.scalar(select(func.count(PurchaseOrderChange.id)))
    sku: SKU | None = scope_ctx.get("sku")
    sku_sig: Any = None
    if sku:
        fresh_sku = db.get(SKU, sku.id)
        quotes = db.execute(
            select(SupplierQuote.id, SupplierQuote.version_no, SupplierQuote.unit_cost, SupplierQuote.moq, SupplierQuote.lead_time_days)
            .where(SupplierQuote.sku_id == sku.id)
            .order_by(SupplierQuote.supplier_id, SupplierQuote.version_no.desc())
        ).all()
        sku_sig = (
            fresh_sku.attributes_json if fresh_sku else None,
            fresh_sku.unit_cost if fresh_sku else None,
            [(q[0], q[1], str(q[2]), q[3], q[4]) for q in quotes],
        )
    rec_wh = scope_ctx.get("effective_receiving_id")
    bud_sig = None
    if rec_wh:
        curr = scope_ctx.get("effective_currency") or (sku.currency if sku else "USD")
        cap, rev = limits.current(db, rec_wh, curr, scope_ctx["anchor_date"])
        bud_sig = (str(cap), rev)
    payload = {
        "sups": [(r[0], r[1], r[2], str(r[3]), str(r[4])) for r in sup_rows],
        "po": [str(x) for x in po_sig],
        "rcpt": rcpt_cnt,
        "chg": chg_cnt,
        "sku": sku_sig,
        "bud": bud_sig,
    }
    return sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def run_investigation_tool(
    db: Session,
    user: UserContext,
    tool_name: str,
    scope_ctx: dict[str, Any],
    fulfillment: dict[str, Any],
    quote_report: dict[str, Any] | None,
    *,
    focus_supplier_id: str | None = None,
) -> dict[str, Any]:
    allowed = set(allowed_tools_for_user(user, scope_ctx))
    if tool_name not in allowed:
        raise ValueError(f"工具 {tool_name} 不在允许列表内")

    if focus_supplier_id:
        valid_ids = {s["supplier_id"] for s in fulfillment["suppliers"]}
        if focus_supplier_id not in valid_ids:
            raise ValueError(f"未知或无权访问的供应商 ID: {focus_supplier_id}")

    if tool_name == "inspect_supplier_fulfillment":
        data = (
            evaluate_suppliers_from_records(db, user, scope_ctx, focus_supplier_id=focus_supplier_id)
            if focus_supplier_id
            else fulfillment
        )
        cards = data["suppliers"]
        overdue_total = sum(c["observed"]["overdue_unreceived_count"] for c in cards)
        hold_total = sum(c["observed"]["hold_qty"] for c in cards)
        dmg_total = sum(c["observed"]["damaged_qty"] for c in cards)
        summary = (
            f"核查 {len(cards)} 家供应商历史凭证：已到期承诺单 {sum(c['observed']['due_po_count'] for c in cards)} 笔，"
            f"到期未收 {overdue_total} 笔，累计待检 {hold_total} 件（不计良品），次品 {dmg_total} 件。"
        )
        return {"summary": summary, "data": {"suppliers": cards}}

    if tool_name == "inspect_concentration_and_trends":
        conc = fulfillment["concentration"]
        trends = fulfillment["trends"]
        summary = (
            f"采购集中度等级 {conc['risk_level']}（Top1 数量占比 {conc['top1_qty_share_pct']:.1f}%），"
            f"交付趋势 {trends['delivery_trend']}，质检趋势 {trends['quality_trend']}。"
            f"{conc['risk_note']}"
        )
        return {"summary": summary, "data": {"concentration": conc, "trends": trends}}

    if tool_name == "inspect_quality_batch_trace":
        qt = fulfillment["quality_trace"]
        summary = f"Agent 09 质量批次追溯状态={qt['status']}：{qt['reason']}"
        return {"summary": summary, "data": {"quality_trace": qt}}

    if tool_name == "inspect_quote_and_constraints":
        qr = quote_report or compare_quotes_and_plan_schemes(db, user, scope_ctx, fulfillment)
        if not qr:
            return {"summary": "未指定 SKU，跳过报价与约束核查。", "data": {}}
        feasible_names = [s["scheme_name"] for s in qr.get("schemes", []) if s["feasible"]]
        summary = (
            f"{qr['sku_code']} 有效最新报价 {len(qr['quotes'])} 家，淘汰/失效 {len(qr['eliminated_suppliers'])} 家，"
            f"运费来源：{qr['freight_source']}；可行方案：{'、'.join(feasible_names) if feasible_names else '无整单可行方案'}。"
        )
        return {"summary": summary, "data": {"quote_report": qr}}

    if tool_name == "inspect_replenishment_demand":
        sku: SKU | None = scope_ctx.get("sku")
        if not sku:
            return {"summary": "未指定 SKU，跳过 Agent 12 补货联动核查。", "data": {}}
        plan = scope_ctx.get("repl_plan")
        if plan is None:
            try:
                r_params = {
                    "sku_code": sku.sku_code,
                    "sales_window_days": scope_ctx["req"].sales_window_days,
                    "target_cover_days": scope_ctx["req"].target_cover_days,
                    "transit_days": scope_ctx["effective_transit_days"],
                }
                if scope_ctx["effective_store_id"]:
                    r_params["store_id"] = scope_ctx["effective_store_id"]
                if scope_ctx["effective_warehouse_id"]:
                    r_params["warehouse_id"] = scope_ctx["effective_warehouse_id"]
                _, _, inputs, scope = replenishment_decision.resolve_inputs(db, user, r_params)
                plan = replenishment_decision.prepare(db, user, inputs, scope)
            except Exception as exc:
                return {
                    "summary": f"Agent 12 补货测算受限或未就绪：{exc}",
                    "data": {"agent12_unavailable": str(exc)},
                }
        if not plan["demand_scope"]["resolved"]:
            return {"summary": "Agent 12 供需待核，暂不可交接。" + "；".join(plan["blocks"]),
                    "data": {"blocks": plan["blocks"], "plan_hash": plan["plan_hash"]}}
        summary = (
            f"Agent 12（{plan['decision_date']}）：日均销量 {plan['daily_sales']} 件，"
            f"海外可用 {plan['overseas_available']} 件，国内可用 {plan['domestic_available']} 件，"
            f"有效在途 {plan['effective_inbound']} 件，开放 PO 未收 {plan['open_po_qty']} 件，"
            f"建议采购 {plan['recommended_qty']} 件（{plan['currency']} {plan['estimated_amount']:.2f}）。"
        )
        return {
            "summary": summary,
            "data": {
                "recommended_qty": plan["recommended_qty"],
                "net_shortage": plan["net_shortage"],
                "daily_sales": plan["daily_sales"],
                "open_po_qty": plan["open_po_qty"],
                "effective_inbound": plan["effective_inbound"],
                "overdue_qty": plan["overdue_qty"],
                "blocks": plan["blocks"],
                "plan_hash": plan["plan_hash"],
            },
        }

    raise ValueError(f"未知工具: {tool_name}")
