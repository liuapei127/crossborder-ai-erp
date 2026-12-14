from __future__ import annotations

from contextlib import contextmanager
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.domains.procurement import service
from app.models.entities import PurchaseOrder, SKU, Supplier, Warehouse

router = APIRouter(prefix="/api/procurement", tags=["采购供应链全闭环"])


@contextmanager
def api_errors(db):
    try:
        yield
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class POItemRequest(BaseModel):
    sku_id: str
    ordered_qty: int = Field(gt=0)
    unit_cost: float = Field(gt=0, allow_inf_nan=False)


class CreatePORequest(BaseModel):
    supplier_id: str
    warehouse_id: str = "wh-sz-cn"
    sku_id: str | None = None
    ordered_qty: int | None = Field(default=None, gt=0)
    unit_cost: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    items: list[POItemRequest] | None = None
    currency: str = "USD"
    expected_date: date | None = None
    note: str | None = None
    auto_submit: bool = False
    source_recommendation_id: str | None = None


class UpdatePORequest(BaseModel):
    supplier_id: str | None = None
    warehouse_id: str | None = None
    expected_date: date | None = None
    note: str | None = None
    items: list[POItemRequest] | None = None


class ReceivePORequest(BaseModel):
    po_item_id: str
    passed_qty: int = Field(default=0, ge=0)
    damaged_qty: int = Field(default=0, ge=0)
    hold_qty: int = Field(default=0, ge=0)
    received_qty: int | None = Field(default=None, gt=0)
    qc_status: str | None = Field(default=None, pattern="^(passed|hold|damaged)$")
    request_key: str = Field(min_length=4)
    note: str = ""


class GenerateRequest(BaseModel):
    target_cover_days: int = 30
    sales_window_days: int = 7
    transit_days: int = 0
    warehouse_id: str | None = None
    only_needed: bool = True


class ReasonRequest(BaseModel):
    reason: str = Field(max_length=255)


class NoteRequest(BaseModel):
    note: str = ""


class RecommendationPORequest(BaseModel):
    ordered_qty: int | None = Field(default=None, gt=0)
    supplier_id: str | None = None
    warehouse_id: str | None = None
    unit_cost: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    note: str | None = None


def _columns(row):
    return {c.name: getattr(row, c.name) for c in row.__table__.columns}


def _meta_sku(sku: SKU, can_view_cost: bool) -> dict:
    item = _columns(sku)
    if not can_view_cost:
        item["unit_cost"] = None
    return item


@router.get("/suppliers")
def list_suppliers(db: Session = Depends(get_db), _user: UserContext = Depends(get_current_user)):
    return {"demo": True, "items": [_columns(s) for s in db.scalars(select(Supplier)).all()]}


@router.get("/meta")
def procurement_meta(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return dict(demo=True,
        skus=[_meta_sku(s, user.can_view_cost) for s in db.scalars(select(SKU).where(SKU.status == "active")).all()],
        suppliers=[_columns(s) for s in db.scalars(select(Supplier)).all()],
        warehouses=[_columns(w) for w in db.scalars(select(Warehouse)).all() if user.can_access_warehouse(w.id)])


@router.get("/replenishment/scan")
def replenishment_scan(target_cover_days: int = 30, sales_window_days: int = 7, warehouse_id: str | None = None,
        transit_days: int = 0,
        db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return {"demo": True, **service.scan_replenishment_suggestions(db, user, target_cover_days, sales_window_days, warehouse_id, transit_days)}


@router.get("/replenishment/plan/{sku_code}")
def api_replenishment_plan(sku_code: str, target_cover_days: int = 30, sales_window_days: int = 7,
        warehouse_id: str | None = None, transit_days: int = 0,
        db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return {"demo": True, **service.compute_replenishment_plan(db, sku_code, target_cover_days,
                                                                  sales_window_days, warehouse_id, user, transit_days=transit_days)}


@router.get("/replenishment/recommendations")
def recommendations(status: str | None = None, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return {"demo": True, "items": service.list_replenishment_recommendations(db, user, status)}


@router.post("/replenishment/recommendations/generate")
def generate_recommendations(payload: GenerateRequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        result = service.generate_replenishment_recommendations(db, user, **payload.model_dump())
        db.commit()
        return {"demo": True, **result}


@router.post("/replenishment/recommendations/{rec_id}/dismiss")
def dismiss_recommendation(rec_id: str, payload: ReasonRequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        result = service.dismiss_replenishment_recommendation(db, user, rec_id, payload.reason)
        db.commit()
        return {"demo": True, **result}


@router.post("/replenishment/recommendations/{rec_id}/to-po")
def recommendation_to_po(rec_id: str, payload: RecommendationPORequest,
        db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        user.require_roles(["admin", "buyer"])
        rec = service.require_recommendation_access(db, user, rec_id)
        if rec.status != "open":
            raise ValueError("仅 open 建议单可转为人工 PO")
        plan = service.compute_replenishment_plan(db, db.get(SKU, rec.sku_id).sku_code,
            rec.target_cover_days, rec.sales_window_days, rec.target_warehouse_id, user, transit_days=rec.transit_days)
        po = service.create_purchase_order(db, user=user,
            supplier_id=payload.supplier_id or rec.supplier_id,
            warehouse_id=payload.warehouse_id or rec.target_warehouse_id or "wh-sz-cn",
            sku_id=rec.sku_id, ordered_qty=payload.ordered_qty if payload.ordered_qty is not None else plan["recommended_qty"],
            unit_cost=payload.unit_cost if payload.unit_cost is not None else plan["unit_cost"],
            currency=rec.currency, note=payload.note, source_recommendation_id=rec.id)
        db.commit()
        return {"demo": True, **service.purchase_order_dict(db, po)}


@router.get("/purchase-orders")
def list_purchase_orders(status: str | None = None, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    stmt = select(PurchaseOrder).order_by(PurchaseOrder.created_at.desc())
    if status:
        stmt = stmt.where(PurchaseOrder.status == status)
    return {"demo": True, "items": [service.purchase_order_dict(db, po) for po in db.scalars(stmt).all()
                                    if user.can_access_warehouse(po.warehouse_id)]}


@router.get("/purchase-orders/{po_id}")
def purchase_order_detail(po_id: str, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return {"demo": True, **service.purchase_order_detail(db, user, po_id)}


@router.post("/purchase-orders")
def api_create_po(payload: CreatePORequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        po = service.create_purchase_order(db, user=user, **payload.model_dump())
        db.commit()
        return {"demo": True, **service.purchase_order_dict(db, po)}


@router.put("/purchase-orders/{po_id}")
def api_update_po(po_id: str, payload: UpdatePORequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        changes = payload.model_dump(exclude_unset=True)
        if any(changes.get(k, "absent") is None for k in ("supplier_id", "warehouse_id", "items")):
            raise ValueError("供应商、仓库与明细不可为空")
        po = service.update_purchase_order(db, user, po_id, **changes)
        db.commit()
        return {"demo": True, **service.purchase_order_dict(db, po)}


def _transition_response(db, user, po_id, handler, note):
    with api_errors(db):
        po = handler(db, user, po_id, note)
        db.commit()
        return {"demo": True, **service.purchase_order_dict(db, po)}


@router.post("/purchase-orders/{po_id}/submit")
def submit_po(po_id: str, payload: NoteRequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return _transition_response(db, user, po_id, service.submit_purchase_order, payload.note)


@router.post("/purchase-orders/{po_id}/approve")
def approve_po(po_id: str, payload: NoteRequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return _transition_response(db, user, po_id, service.approve_purchase_order, payload.note)


@router.post("/purchase-orders/{po_id}/reject")
def reject_po(po_id: str, payload: ReasonRequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return _transition_response(db, user, po_id, service.reject_purchase_order, payload.reason)


@router.post("/purchase-orders/{po_id}/cancel")
def cancel_po(po_id: str, payload: ReasonRequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return _transition_response(db, user, po_id, service.cancel_purchase_order, payload.reason)


@router.post("/purchase-orders/{po_id}/close-remaining")
def close_po(po_id: str, payload: ReasonRequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return _transition_response(db, user, po_id, service.close_remaining_purchase_order, payload.reason)


@router.post("/purchase-orders/{po_id}/receive")
def api_receive_po(po_id: str, payload: ReceivePORequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        result = service.receive_purchase_order(db, user=user, po_id=po_id, **payload.model_dump())
        db.commit()
        return result
