from __future__ import annotations

from decimal import Decimal
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.domains.procurement.service import (
    compute_replenishment_plan,
    create_purchase_order,
    receive_purchase_order,
)
from app.models.entities import PurchaseOrder, SKU, Supplier

router = APIRouter(prefix="/api/procurement", tags=["[组长] 采购供应链全闭环"])


class CreatePORequest(BaseModel):
    supplier_id: str
    warehouse_id: str = "wh-sz-cn"
    sku_id: str
    ordered_qty: int = Field(gt=0)
    unit_cost: float = Field(gt=0)
    currency: str = "USD"


class ReceivePORequest(BaseModel):
    po_item_id: str
    received_qty: int = Field(gt=0)
    qc_status: str = Field(default="passed", pattern="^(passed|hold|damaged)$")
    request_key: str = Field(min_length=4)


@router.get("/suppliers")
def list_suppliers(db: Session = Depends(get_db), _user: UserContext = Depends(get_current_user)):
    rows = db.execute(select(Supplier)).scalars().all()
    return {
        "demo": True,
        "items": [
            {
                "id": s.id,
                "code": s.code,
                "name": s.name,
                "contact_name": s.contact_name,
                "lead_time_days": s.lead_time_days,
                "on_time_rate": float(s.on_time_rate),
                "qc_pass_rate": float(s.qc_pass_rate),
                "currency": s.currency,
                "status": s.status,
            }
            for s in rows
        ],
    }


@router.get("/purchase-orders")
def list_purchase_orders(db: Session = Depends(get_db), _user: UserContext = Depends(get_current_user)):
    orders = db.execute(select(PurchaseOrder).order_by(desc(PurchaseOrder.created_at))).scalars().all()
    suppliers = {s.id: s.name for s in db.execute(select(Supplier)).scalars().all()}
    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    return {
        "demo": True,
        "items": [
            {
                "id": po.id,
                "po_no": po.po_no,
                "supplier_id": po.supplier_id,
                "supplier_name": suppliers.get(po.supplier_id, po.supplier_id),
                "warehouse_id": po.warehouse_id,
                "order_date": po.order_date.isoformat(),
                "expected_date": po.expected_date.isoformat() if po.expected_date else None,
                "currency": po.currency,
                "status": po.status,
                "source_draft_id": po.source_draft_id,
                "items": [
                    {
                        "id": it.id,
                        "sku_id": it.sku_id,
                        "sku_code": skus.get(it.sku_id, it.sku_id),
                        "ordered_qty": it.ordered_qty,
                        "received_qty": it.received_qty,
                        "remaining_qty": it.ordered_qty - it.received_qty,
                        "unit_cost": float(it.unit_cost),
                    }
                    for it in po.items
                ],
            }
            for po in orders
        ],
    }


@router.post("/purchase-orders")
def api_create_po(
    payload: CreatePORequest,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    try:
        user.require_roles(["admin", "buyer"])
        po = create_purchase_order(
            db,
            user=user,
            supplier_id=payload.supplier_id,
            warehouse_id=payload.warehouse_id,
            sku_id=payload.sku_id,
            ordered_qty=payload.ordered_qty,
            unit_cost=Decimal(str(payload.unit_cost)),
            currency=payload.currency,
        )
        db.commit()
        return {"demo": True, "id": po.id, "po_no": po.po_no, "status": po.status}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/purchase-orders/{po_id}/receive")
def api_receive_po(
    po_id: str,
    payload: ReceivePORequest,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    try:
        return receive_purchase_order(
            db,
            user=user,
            po_id=po_id,
            po_item_id=payload.po_item_id,
            received_qty=payload.received_qty,
            request_key=payload.request_key or f"rcv-{uuid.uuid4().hex[:10]}",
            qc_status=payload.qc_status,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/replenishment/plan/{sku_code}")
def api_replenishment_plan(
    sku_code: str,
    target_cover_days: int = 30,
    db: Session = Depends(get_db),
    _user: UserContext = Depends(get_current_user),
):
    try:
        return {"demo": True, **compute_replenishment_plan(db, sku_code, target_cover_days)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
