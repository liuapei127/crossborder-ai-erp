from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.models.entities import InventoryBalance, InventoryTransaction, SKU, Shipment, Warehouse

router = APIRouter(prefix="/api/inventory", tags=["[C] 库存仓储与物流履约"])


@router.get("/warehouses")
def list_warehouses(
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    rows = db.execute(select(Warehouse)).scalars().all()
    filtered = [w for w in rows if user.can_access_warehouse(w.id)]
    return {
        "demo": True,
        "items": [
            {"id": w.id, "code": w.code, "name": w.name, "warehouse_type": w.warehouse_type, "status": w.status}
            for w in filtered
        ],
    }


@router.get("/balances")
def list_inventory_balances(
    sku_code: str | None = Query(default=None),
    warehouse_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    if warehouse_id and not user.can_access_warehouse(warehouse_id):
        raise HTTPException(status_code=403, detail=f"无权查看仓库 {warehouse_id} 的库存数据")

    stmt = (
        select(InventoryBalance, SKU, Warehouse)
        .join(SKU, InventoryBalance.sku_id == SKU.id)
        .join(Warehouse, InventoryBalance.warehouse_id == Warehouse.id)
    )
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    if warehouse_id:
        stmt = stmt.where(InventoryBalance.warehouse_id == warehouse_id)

    rows = db.execute(stmt).all()
    items = []
    for bal, sku, wh in rows:
        if not user.can_access_warehouse(wh.id):
            continue
        items.append({
            "id": bal.id,
            "sku_id": sku.id,
            "sku_code": sku.sku_code,
            "sku_title": sku.title,
            "warehouse_id": wh.id,
            "warehouse_code": wh.code,
            "warehouse_name": wh.name,
            "on_hand": bal.on_hand,
            "reserved": bal.reserved,
            "inspection_hold": bal.inspection_hold,
            "inbound": bal.inbound,
            "damaged": bal.damaged,
            "available": bal.available,
            "available_formula": "on_hand - reserved - damaged - inspection_hold",
            "avg_age_days": bal.avg_age_days,
            "inbound_eta": bal.inbound_eta.isoformat() if bal.inbound_eta else None,
        })
    return {"demo": True, "formula": "available = on_hand - reserved - damaged - inspection_hold", "items": items}


@router.get("/transactions")
def list_inventory_transactions(
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    rows = db.execute(select(InventoryTransaction).order_by(desc(InventoryTransaction.created_at)).limit(limit)).scalars().all()
    items = [
        {
            "id": t.id,
            "txn_no": t.txn_no,
            "sku_id": t.sku_id,
            "warehouse_id": t.warehouse_id,
            "txn_type": t.txn_type,
            "qty_delta": t.qty_delta,
            "ref_type": t.ref_type,
            "ref_id": t.ref_id,
            "request_key": t.request_key,
            "operator_id": t.operator_id,
            "note": t.note,
            "created_at": t.created_at.isoformat(),
        }
        for t in rows
        if user.can_access_warehouse(t.warehouse_id)
    ]
    return {"demo": True, "items": items}


@router.get("/shipments")
def list_shipments(
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    rows = db.execute(select(Shipment).order_by(desc(Shipment.created_at))).scalars().all()
    items = [
        {
            "id": s.id,
            "shipment_no": s.shipment_no,
            "shipment_type": s.shipment_type,
            "order_id": s.order_id,
            "warehouse_id": s.warehouse_id,
            "sku_id": s.sku_id,
            "qty": s.qty,
            "carrier": s.carrier,
            "tracking_no": s.tracking_no,
            "planned_eta": s.planned_eta.isoformat() if s.planned_eta else None,
            "estimated_eta": s.estimated_eta.isoformat() if s.estimated_eta else None,
            "status": s.status,
            "note": "模拟物流追踪与在途 ETA，不代表真实承运商或 Amazon 实仓数据",
        }
        for s in rows
        if user.can_access_warehouse(s.warehouse_id)
    ]
    return {"demo": True, "items": items}
