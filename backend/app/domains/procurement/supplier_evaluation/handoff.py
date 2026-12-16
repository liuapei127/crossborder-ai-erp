"""Read-only server re-validation before handing an Agent 02 scheme over to Agent 12."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.domains.procurement import decision as replenishment_decision, limits, packing, service as procurement_service
from app.domains.procurement.projection import compare_supply
from app.domains.procurement.strategy import StrategyOptions, strategy as agent12_strategy
from app.models.entities import Listing, SKU, Store, Supplier, SupplierQuote, Warehouse
from .contracts import HandoffCheckInput, require_supplier_eval_access


def handoff_check(db: Session, user: UserContext, body: HandoffCheckInput) -> dict[str, Any]:
    """Strictly read-only revalidation of quote version, scope, packing, capacity, budget, and Agent 12 fit."""
    require_supplier_eval_access(user)
    db.rollback()

    sku_code = body.sku_code.strip().upper()
    sku = db.scalar(select(SKU).where(SKU.sku_code == sku_code))
    if not sku or sku.status != "active":
        raise ValueError(f"SKU {sku_code} 不存在或未启用")

    if body.currency != sku.currency:
        raise ValueError(f"币种 {body.currency} 与 SKU 币种 {sku.currency} 不一致")

    if body.store_id:
        user.require_store_access(body.store_id)
        if not db.get(Store, body.store_id):
            raise ValueError(f"店铺不存在: {body.store_id}")
    if body.warehouse_id:
        user.require_warehouse_access(body.warehouse_id)
        if not db.get(Warehouse, body.warehouse_id):
            raise ValueError(f"仓库不存在: {body.warehouse_id}")
    if body.receiving_warehouse_id:
        user.require_warehouse_access(body.receiving_warehouse_id)
        if not db.get(Warehouse, body.receiving_warehouse_id):
            raise ValueError(f"收货仓不存在: {body.receiving_warehouse_id}")

    stores = [
        s for s in db.scalars(select(Store).where(Store.status == "active"))
        if user.can_access_store(s.id) and (not body.store_id or s.id == body.store_id)
    ]
    if not stores or not db.scalar(
        select(Listing.id).where(Listing.sku_id == sku.id, Listing.store_id.in_([s.id for s in stores])).limit(1)
    ):
        raise PermissionError(f"SKU {sku_code} 不在授权店铺范围内")

    supplier = db.get(Supplier, body.supplier_id)
    if not supplier or supplier.status != "active":
        return {
            "demo": True,
            "read_only": True,
            "valid": False,
            "agent12_supported": False,
            "differences": ["供应商不存在或已停用"],
            "message": "供应商状态已变化，请重新评估后再试。",
        }

    latest_quote = db.scalar(
        select(SupplierQuote)
        .where(SupplierQuote.sku_id == sku.id, SupplierQuote.supplier_id == supplier.id)
        .order_by(SupplierQuote.version_no.desc())
        .limit(1)
    )
    differences: list[str] = []
    if not latest_quote:
        differences.append("未找到该供应商的有效报价记录")
    else:
        if body.quote_version is not None and latest_quote.version_no != body.quote_version:
            differences.append(f"报价版本已更新：原选 V{body.quote_version}，当前最新为 V{latest_quote.version_no}")
        if body.quote_id is not None and latest_quote.id != body.quote_id:
            differences.append("报价记录 ID 已变更")
        if latest_quote.currency != body.currency:
            differences.append(f"最新报价币种为 {latest_quote.currency}，与所选 {body.currency} 不一致")
        if Decimal(latest_quote.unit_cost) != Decimal(body.unit_cost):
            differences.append(f"报价单价已变化：原选 {body.unit_cost:.2f}，最新 {latest_quote.unit_cost:.2f}")
        if body.qty < latest_quote.moq:
            differences.append(f"数量 {body.qty} 件低于最新起订量 {latest_quote.moq} 件")

    pack = packing.describe(sku, supplier.id)
    if body.qty % pack["multiple"] != 0:
        differences.append(f"数量 {body.qty} 件不满足包装倍数 {pack['multiple']} 件")
    if pack["capacity"] is not None and body.qty > pack["capacity"]:
        differences.append(f"数量 {body.qty} 件超出单批产能上限 {pack['capacity']} 件")

    goods_amount = Decimal(body.qty) * Decimal(body.unit_cost)
    if body.budget is not None and goods_amount > Decimal(body.budget):
        differences.append(f"货款 {body.currency} {goods_amount:.2f} 超出试算预算 {body.currency} {body.budget:.2f}")

    today: date = procurement_service.decision_day()
    if body.receiving_warehouse_id:
        lim = limits.summary(db, user, body.receiving_warehouse_id, body.currency, today)
        if lim["available"] is not None and goods_amount > Decimal(str(lim["available"])):
            differences.append(
                f"货款 {body.currency} {goods_amount:.2f} 超出收货仓 {body.receiving_warehouse_id} 月度可用预算 {body.currency} {lim['available']:.2f}"
            )

    if body.scheme_code == "split_order":
        differences.append("多供应商分单方案属于试算组合，Agent 12 单次草稿仅支持单供应商建单")

    # Verify real Agent 12 plan_hash and choice_id without ever fabricating them.
    agent12_supported = False
    agent12_plan_hash: str | None = None
    agent12_choice_id: str | None = None
    agent12_recommended_qty: int | None = None

    if not differences and body.scheme_code != "split_order":
        try:
            r_params: dict[str, Any] = {
                "sku_code": sku_code,
                "sales_window_days": body.sales_window_days,
                "target_cover_days": body.target_cover_days,
                "transit_days": body.transit_days,
            }
            if body.recommendation_id:
                r_params["recommendation_id"] = body.recommendation_id
            if body.store_id:
                r_params["store_id"] = body.store_id
            if body.warehouse_id:
                r_params["warehouse_id"] = body.warehouse_id
            _, _, inputs, scope = replenishment_decision.resolve_inputs(db, user, r_params)
            plan = replenishment_decision.prepare(db, user, inputs, scope)
            agent12_plan_hash = plan["plan_hash"]
            agent12_recommended_qty = plan["recommended_qty"]
            if body.plan_hash and body.plan_hash != plan["plan_hash"]:
                differences.append("Agent 12 补货基准版本 plan_hash 已变化，请重新诊断")
            elif plan.get("blocks"):
                differences.append(f"Agent 12 当前存在阻塞项：{'；'.join(plan['blocks'])}")
            else:
                proj = compare_supply(plan)
                report = agent12_strategy(
                    db,
                    user,
                    sku,
                    plan,
                    proj,
                    StrategyOptions(currency=plan["currency"]),
                )
                offer = next((o for o in report.get("offers", []) if o["supplier_id"] == supplier.id), None)
                matched_case = (
                    next(
                        (
                            c
                            for c in offer.get("cases", [])
                            if c["qty"] == body.qty and c.get("cost_complete")
                            and (not body.choice_id or c["choice_id"] == body.choice_id)
                        ),
                        None,
                    )
                    if offer
                    else None
                )
                if matched_case:
                    agent12_supported = True
                    agent12_choice_id = matched_case["choice_id"]
                else:
                    differences.append(
                        f"Agent 12 当前策略报价未包含 {supplier.name} × {body.qty} 件完整成本 choice_id（Agent 12 建议 {plan['recommended_qty']} 件），仅保持只读试算"
                    )
        except Exception as exc:
            differences.append(f"Agent 12 只读校验未匹配：{exc}")

    return {
        "demo": True,
        "read_only": True,
        "valid": len(differences) == 0,
        "agent12_supported": agent12_supported,
        "differences": differences,
        "sku_code": sku_code,
        "supplier_id": supplier.id,
        "supplier_name": supplier.name,
        "quote_version": latest_quote.version_no if latest_quote else None,
        "qty": body.qty,
        "unit_cost": float(latest_quote.unit_cost) if latest_quote else float(body.unit_cost),
        "currency": body.currency,
        "packing": pack,
        "agent12_plan_hash": agent12_plan_hash,
        "agent12_choice_id": agent12_choice_id,
        "agent12_recommended_qty": agent12_recommended_qty,
        "message": (
            "只读复核通过，可带入 Agent 12 查看确认（不自动生成采购单）。"
            if agent12_supported
            else "已按最新数据库重验；当前方案暂不支持直接带入 Agent 12 自动拟单，已保持只读。"
        ),
    }
