from __future__ import annotations

"""
【组长核心领域】采购供应链全闭环服务：
- 确定性智能补货计算器（公式可复算，不让 LLM 拍脑袋出数字）
- 由审批通过的 AI 草稿创建正式采购单 PO
- 采购单收货过账（强校验未收数量，调用成员 C 的统一 post_inbound 服务）
"""

from datetime import date, timedelta
from decimal import Decimal
import math
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_log
from app.core.security import UserContext
from app.domains.inventory.service import post_inbound
from app.models.entities import (
    InventoryBalance,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    SKU,
    SalesOrder,
    SalesOrderItem,
    Supplier,
)


def compute_replenishment_plan(db: Session, sku_code: str, target_cover_days: int = 30) -> dict:
    """
    确定性补货公式（可审计、可复算）：
      日均销量 = 近 7 天销量 / 7
      当前可抵扣库存 = sum(available) + valid_inbound（仅当 inbound_eta 存在且早于断货日或交期才抵扣）
      目标库存需求 = ceil(日均销量 * (交期 + target_cover_days)) + 安全库存
      净缺口 = max(0, 目标库存需求 - 当前可抵扣库存)
      建议采购量 = 0 if 净缺口 == 0 else max(MOQ, ceil(净缺口 / 10) * 10)
    """
    sku = db.execute(select(SKU).where(SKU.sku_code == sku_code)).scalar_one_or_none()
    if not sku:
        raise ValueError(f"未找到 SKU: {sku_code}")

    supplier = db.get(Supplier, sku.default_supplier_id) if sku.default_supplier_id else None
    lead_time_days = supplier.lead_time_days if supplier else 14

    balances = db.execute(select(InventoryBalance).where(InventoryBalance.sku_id == sku.id)).scalars().all()
    total_on_hand = sum(b.on_hand for b in balances)
    total_reserved = sum(b.reserved for b in balances)
    total_damaged = sum(b.damaged for b in balances)
    total_hold = sum(b.inspection_hold for b in balances)
    total_available = sum(b.available for b in balances)
    total_inbound = sum(b.inbound for b in balances)

    # Recent 7-day sales
    max_date = db.execute(select(func.max(SalesOrder.order_date))).scalar() or date(2026, 12, 11)
    start_7d = max_date - timedelta(days=6)
    sales_7d = (
        db.execute(
            select(func.coalesce(func.sum(SalesOrderItem.ordered_qty), 0))
            .join(SalesOrder, SalesOrderItem.order_id == SalesOrder.id)
            .where(SalesOrderItem.sku_id == sku.id, SalesOrder.order_date >= start_7d)
        ).scalar()
        or 0
    )
    daily_sales = round(sales_7d / 7.0, 2)
    cover_days = round(total_available / daily_sales, 1) if daily_sales > 0 else 999.0
    stockout_date = (max_date + timedelta(days=int(cover_days))).isoformat() if daily_sales > 0 and cover_days < 365 else None

    # Only count inbound whose ETA is present and arrives before lead_time_days
    effective_inbound = 0
    inbound_note = []
    for b in balances:
        if b.inbound > 0:
            if b.inbound_eta and (b.inbound_eta - max_date).days <= lead_time_days:
                effective_inbound += b.inbound
                inbound_note.append(f"{b.warehouse_id} 在途 {b.inbound} 件(ETA {b.inbound_eta}) 计入抵扣")
            else:
                inbound_note.append(f"{b.warehouse_id} 在途 {b.inbound} 件(ETA 缺失或晚于交期) 不抵扣")

    demand_during_cycle = math.ceil(daily_sales * (lead_time_days + target_cover_days)) + sku.safety_stock
    net_shortage = max(0, demand_during_cycle - (total_available + effective_inbound))
    if net_shortage == 0:
        recommended_qty = 0
    else:
        rounded = math.ceil(net_shortage / 10.0) * 10
        recommended_qty = max(sku.moq, rounded)

    risk_level = "high" if cover_days < lead_time_days else ("medium" if cover_days < lead_time_days + 10 else "low")
    estimated_amount = (Decimal(recommended_qty) * sku.unit_cost).quantize(Decimal("0.01"))

    return {
        "sku_id": sku.id,
        "sku_code": sku.sku_code,
        "sku_title": sku.title,
        "supplier_id": supplier.id if supplier else None,
        "supplier_name": supplier.name if supplier else "未指定供应商（需人工确认）",
        "lead_time_days": lead_time_days,
        "safety_stock": sku.safety_stock,
        "moq": sku.moq,
        "unit_cost": float(sku.unit_cost),
        "currency": sku.currency,
        "sales_7d": int(sales_7d),
        "daily_sales": daily_sales,
        "total_on_hand": total_on_hand,
        "total_reserved": total_reserved,
        "total_damaged": total_damaged,
        "total_inspection_hold": total_hold,
        "total_available": total_available,
        "total_inbound": total_inbound,
        "effective_inbound": effective_inbound,
        "inbound_notes": inbound_note,
        "cover_days": cover_days,
        "estimated_stockout_date": stockout_date,
        "target_cover_days": target_cover_days,
        "demand_during_cycle": demand_during_cycle,
        "net_shortage": net_shortage,
        "recommended_qty": recommended_qty,
        "estimated_amount": float(estimated_amount),
        "risk_level": risk_level,
        "formula": (
            f"目标需求 = ceil({daily_sales} * ({lead_time_days}天交期 + {target_cover_days}天目标覆盖)) + "
            f"{sku.safety_stock}安全库存 = {demand_during_cycle}；"
            f"净缺口 = max(0, {demand_during_cycle} - ({total_available}可用 + {effective_inbound}有效在途)) = {net_shortage}；"
            f"建议采购量 = max(MOQ {sku.moq}, 向上取整十位({net_shortage})) = {recommended_qty}"
        ),
        "data_as_of": max_date.isoformat(),
    }


def create_purchase_order(
    db: Session,
    *,
    user: UserContext,
    supplier_id: str,
    warehouse_id: str,
    sku_id: str,
    ordered_qty: int,
    unit_cost: Decimal,
    currency: str = "USD",
    status: str = "approved",
    source_draft_id: str | None = None,
) -> PurchaseOrder:
    if ordered_qty <= 0:
        raise ValueError("采购数量必须大于 0")
    supplier = db.get(Supplier, supplier_id)
    if not supplier:
        raise ValueError(f"供应商不存在: {supplier_id}")
    today = date.today()
    po = PurchaseOrder(
        id=f"po-{uuid.uuid4().hex[:10]}",
        po_no=f"PO-{today.strftime('%Y%m%d')}-{uuid.uuid4().hex[:4].upper()}",
        supplier_id=supplier_id,
        warehouse_id=warehouse_id,
        order_date=today,
        expected_date=today + timedelta(days=supplier.lead_time_days),
        currency=currency,
        status=status,
        source_draft_id=source_draft_id,
        created_by=user.user_id,
        items=[
            PurchaseOrderItem(
                id=f"poi-{uuid.uuid4().hex[:10]}",
                sku_id=sku_id,
                ordered_qty=ordered_qty,
                received_qty=0,
                unit_cost=unit_cost,
            )
        ],
    )
    db.add(po)
    write_audit_log(
        db,
        user_id=user.user_id,
        action="procurement.create_po",
        resource_type="purchase_order",
        resource_id=po.po_no,
        detail=f"sku={sku_id}, qty={ordered_qty}, source_draft={source_draft_id}",
    )
    db.flush()
    return po


def receive_purchase_order(
    db: Session,
    *,
    user: UserContext,
    po_id: str,
    po_item_id: str,
    received_qty: int,
    request_key: str,
    qc_status: str = "passed",
) -> dict:
    """采购收货过账：校验状态与剩余未收量，再调用成员 C 的 post_inbound。"""
    po = db.get(PurchaseOrder, po_id)
    if not po:
        raise ValueError(f"采购单不存在: {po_id}")
    if po.status not in ("approved", "partially_received"):
        raise ValueError(f"当前采购单状态为 {po.status}，不允许收货过账")

    # Idempotency check on receipt request_key first
    existing_receipt = db.execute(
        select(PurchaseReceipt).where(PurchaseReceipt.request_key == request_key)
    ).scalar_one_or_none()
    if existing_receipt:
        return {
            "idempotent_replay": True,
            "receipt_no": existing_receipt.receipt_no,
            "po_no": po.po_no,
            "po_status": po.status,
            "message": "重复请求已幂等拦截，未重复变更库存",
        }

    item = next((i for i in po.items if i.id == po_item_id), None)
    if not item:
        raise ValueError(f"采购单明细不存在: {po_item_id}")

    remaining = item.ordered_qty - item.received_qty
    if received_qty <= 0 or received_qty > remaining:
        raise ValueError(f"收货数量不合法：请求收货 {received_qty}，当前剩余未收 {remaining}（严禁超量收货）")

    # Call Member C's canonical inventory service
    txn, balance, _ = post_inbound(
        db,
        user=user,
        sku_id=item.sku_id,
        warehouse_id=po.warehouse_id,
        qty=received_qty,
        ref_type="purchase_order",
        ref_id=po.po_no,
        request_key=request_key,
        qc_status=qc_status,
        note=f"PO {po.po_no} 收货过账",
    )

    item.received_qty += received_qty
    all_received = all(i.received_qty >= i.ordered_qty for i in po.items)
    po.status = "received" if all_received else "partially_received"

    receipt = PurchaseReceipt(
        id=f"rcpt-{uuid.uuid4().hex[:10]}",
        receipt_no=f"RCV-{uuid.uuid4().hex[:8].upper()}",
        po_id=po.id,
        warehouse_id=po.warehouse_id,
        request_key=request_key,
        status="posted",
        received_by=user.user_id,
    )
    db.add(receipt)
    db.flush()
    db.add(
        PurchaseReceiptItem(
            id=f"rcpti-{uuid.uuid4().hex[:10]}",
            receipt_id=receipt.id,
            po_item_id=item.id,
            sku_id=item.sku_id,
            received_qty=received_qty,
            qc_status=qc_status,
        )
    )
    db.commit()

    return {
        "idempotent_replay": False,
        "receipt_no": receipt.receipt_no,
        "po_no": po.po_no,
        "po_status": po.status,
        "item_ordered_qty": item.ordered_qty,
        "item_received_qty": item.received_qty,
        "item_remaining_qty": item.ordered_qty - item.received_qty,
        "inventory_txn_no": txn.txn_no,
        "warehouse_available": balance.available,
    }
