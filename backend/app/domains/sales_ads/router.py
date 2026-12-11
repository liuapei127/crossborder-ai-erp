from __future__ import annotations

"""
【成员 B 业务域】销售订单与广告投放：
- SalesOrder / OrderItem、订单发货（调用成员 C 的 post_outbound）
- AdCampaign / AdDailyFact（严格按店铺、SKU、币种、归因窗口聚合分子分母后再算 ACOS/ROAS）
"""

from datetime import date, timedelta
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.domains.inventory.service import post_outbound
from app.models.entities import AdCampaign, AdDailyFact, SKU, SalesOrder, Shipment, Store

router = APIRouter(prefix="/api/sales-ads", tags=["[B] 销售订单与广告投放"])


class ShipOrderRequest(BaseModel):
    order_item_id: str
    warehouse_id: str = "wh-fba-us"
    ship_qty: int = Field(gt=0)
    carrier: str = "UPS-Demo"
    request_key: str = Field(min_length=4)


@router.get("/orders")
def list_sales_orders(
    store_id: str | None = Query(default=None),
    limit: int = Query(default=30, le=100),
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    if store_id and not user.can_access_store(store_id):
        raise HTTPException(status_code=403, detail=f"无权查看店铺 {store_id} 的订单数据")

    stmt = select(SalesOrder).order_by(desc(SalesOrder.order_date), desc(SalesOrder.id)).limit(limit)
    if store_id:
        stmt = stmt.where(SalesOrder.store_id == store_id)
    orders = db.execute(stmt).scalars().all()
    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    stores = {s.id: s.store_code for s in db.execute(select(Store)).scalars().all()}

    items = []
    for o in orders:
        if not user.can_access_store(o.store_id):
            continue
        items.append({
            "id": o.id,
            "order_no": o.order_no,
            "platform_order_no": o.platform_order_no,
            "store_id": o.store_id,
            "store_code": stores.get(o.store_id, o.store_id),
            "order_date": o.order_date.isoformat(),
            "currency": o.currency,
            "status": o.status,
            "items": [
                {
                    "id": it.id,
                    "sku_id": it.sku_id,
                    "sku_code": skus.get(it.sku_id, it.sku_id),
                    "ordered_qty": it.ordered_qty,
                    "shipped_qty": it.shipped_qty,
                    "remaining_qty": it.ordered_qty - it.shipped_qty,
                    "unit_price": float(it.unit_price),
                }
                for it in o.items
            ],
        })
    return {"demo": True, "items": items}


@router.post("/orders/{order_id}/ship")
def ship_sales_order(
    order_id: str,
    payload: ShipOrderRequest,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    order = db.get(SalesOrder, order_id)
    if not order:
        raise HTTPException(status_code=404, detail=f"销售订单不存在: {order_id}")
    if not user.can_access_store(order.store_id):
        raise HTTPException(status_code=403, detail=f"无权操作店铺 {order.store_id} 的订单")
    if order.status not in ("paid", "partially_shipped"):
        raise HTTPException(status_code=400, detail=f"订单当前状态为 {order.status}，不允许发货")

    existing_ship = db.execute(
        select(Shipment).where(Shipment.request_key == payload.request_key)
    ).scalar_one_or_none()
    if existing_ship:
        return {
            "idempotent_replay": True,
            "shipment_no": existing_ship.shipment_no,
            "order_no": order.order_no,
            "order_status": order.status,
        }

    item = next((i for i in order.items if i.id == payload.order_item_id), None)
    if not item:
        raise HTTPException(status_code=404, detail=f"订单明细不存在: {payload.order_item_id}")
    remaining = item.ordered_qty - item.shipped_qty
    if payload.ship_qty > remaining:
        raise HTTPException(status_code=400, detail=f"发货量 {payload.ship_qty} 超过待发量 {remaining}")

    try:
        txn, balance, _ = post_outbound(
            db,
            user=user,
            sku_id=item.sku_id,
            warehouse_id=payload.warehouse_id,
            qty=payload.ship_qty,
            ref_type="sales_order",
            ref_id=order.order_no,
            request_key=payload.request_key,
            note=f"销售订单 {order.order_no} 发货出库",
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    item.shipped_qty += payload.ship_qty
    all_shipped = all(i.shipped_qty >= i.ordered_qty for i in order.items)
    order.status = "shipped" if all_shipped else "partially_shipped"

    shipment = Shipment(
        id=f"shp-{uuid.uuid4().hex[:10]}",
        shipment_no=f"SHP-{uuid.uuid4().hex[:8].upper()}",
        shipment_type="sales_fulfillment",
        order_id=order.id,
        warehouse_id=payload.warehouse_id,
        sku_id=item.sku_id,
        qty=payload.ship_qty,
        carrier=payload.carrier,
        tracking_no=f"TRK-{uuid.uuid4().hex[:10].upper()}",
        status="shipped",
        request_key=payload.request_key,
    )
    db.add(shipment)
    db.commit()

    return {
        "idempotent_replay": False,
        "shipment_no": shipment.shipment_no,
        "order_no": order.order_no,
        "order_status": order.status,
        "inventory_txn_no": txn.txn_no,
        "remaining_available": balance.available,
    }


@router.get("/ads/summary")
def get_ad_summary(
    days: int = Query(default=7, ge=1, le=30),
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    """
    先按同店铺、同 SKU、同币种、同归因窗口聚合 SUM(spend) 与 SUM(attributed_sales)，
    再求 ACOS / ROAS，绝不跨币种混算。
    """
    if store_id and not user.can_access_store(store_id):
        raise HTTPException(status_code=403, detail=f"无权查看店铺 {store_id} 的广告数据")

    max_date = db.execute(select(func.max(AdDailyFact.fact_date))).scalar() or date(2026, 12, 11)
    start_date = max_date - timedelta(days=days - 1)

    stmt = (
        select(
            AdDailyFact.store_id,
            AdDailyFact.sku_id,
            AdDailyFact.campaign_id,
            AdDailyFact.currency,
            AdDailyFact.attribution_window,
            func.sum(AdDailyFact.spend).label("spend"),
            func.sum(AdDailyFact.attributed_sales).label("attributed_sales"),
            func.sum(AdDailyFact.clicks).label("clicks"),
            func.sum(AdDailyFact.orders).label("orders"),
        )
        .where(AdDailyFact.fact_date >= start_date)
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

    rows = db.execute(stmt).all()
    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    campaigns = {c.id: c.campaign_name for c in db.execute(select(AdCampaign)).scalars().all()}

    items = []
    for r in rows:
        if not user.can_access_store(r.store_id):
            continue
        spend = float(r.spend or 0)
        attr_sales = float(r.attributed_sales or 0)
        acos = round((spend / attr_sales) * 100, 2) if attr_sales > 0 else None
        roas = round(attr_sales / spend, 2) if spend > 0 else None
        items.append({
            "store_id": r.store_id,
            "sku_id": r.sku_id,
            "sku_code": skus.get(r.sku_id, r.sku_id),
            "campaign_id": r.campaign_id,
            "campaign_name": campaigns.get(r.campaign_id, r.campaign_id),
            "currency": r.currency,
            "attribution_window": r.attribution_window,
            "spend": round(spend, 2),
            "attributed_sales": round(attr_sales, 2),
            "clicks": int(r.clicks or 0),
            "orders": int(r.orders or 0),
            "acos_pct": acos,
            "roas": roas,
            "flag": "high_acos" if (acos is not None and acos >= 40.0) else "normal",
        })

    return {
        "demo": True,
        "date_range": f"{start_date.isoformat()} ~ {max_date.isoformat()}",
        "formula": "ACOS = SUM(spend) / SUM(attributed_sales); ROAS = SUM(attributed_sales) / SUM(spend)（按店铺/币种/归因窗口分别聚合）",
        "items": items,
    }
