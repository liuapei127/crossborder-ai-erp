from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_log

from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.domains.procurement import service, watch, arrivals, packing, adjustments, freight, portfolio, amazon, sales_feed, limits, order_reviews
from app.domains.procurement.supplier_evaluation.contracts import HandoffCheckInput
from app.domains.procurement.supplier_evaluation.handoff import handoff_check
from app.domains.procurement.guards import PlanConflict, lock_skus
from app.models.entities import AuditLog, PurchaseOrder, SKU, Store, Supplier, Warehouse

router = APIRouter(prefix="/api/procurement", tags=["采购供应链全闭环"])


@contextmanager
def api_errors(db):
    try:
        yield
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (service.ReceiptConflict, PlanConflict) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class POItemRequest(BaseModel):
    sku_id: str
    ordered_qty: int = Field(gt=0)
    unit_cost: service.PurchaseUnitCost


class CreatePORequest(BaseModel):
    supplier_id: str
    warehouse_id: str = "wh-sz-cn"
    sku_id: str | None = None
    ordered_qty: int | None = Field(default=None, gt=0)
    unit_cost: service.PurchaseUnitCost | None = None
    items: list[POItemRequest] | None = None
    currency: str = "USD"
    expected_date: date | None = None
    note: str | None = None
    auto_submit: bool = False
    source_recommendation_id: str | None = None
    manual_stock: bool = False
    cost_unverified: bool = False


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
    freight_fee: Decimal = Field(default=Decimal("0.00"), ge=0, max_digits=12, decimal_places=2)
    request_key: str = Field(min_length=4)
    note: str = ""


class GenerateRequest(BaseModel):
    target_cover_days: int = 30
    sales_window_days: int = 7
    transit_days: int = 0
    warehouse_id: str | None = None
    only_needed: bool = True
    store_id: str | None = None


class ReasonRequest(BaseModel):
    reason: str = Field(max_length=255)


class NoteRequest(BaseModel):
    note: str = ""


class RecommendationPORequest(BaseModel):
    ordered_qty: int | None = Field(default=None, gt=0)
    supplier_id: str | None = None
    warehouse_id: str | None = None
    unit_cost: service.PurchaseUnitCost | None = None
    note: str | None = None


class POChangeRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=255)
    expected_date: date | None = None
    note: str | None = None
    po_item_id: str | None = None
    new_ordered_qty: int | None = Field(default=None, gt=0)
    new_unit_cost: service.PurchaseUnitCost | None = None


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


class SupplierCreate(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=150)
    contact_name: str = Field(default="联系人", min_length=1, max_length=80)
    lead_time_days: int = Field(default=14, ge=1, le=180)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    status: str = Field(default="active", pattern=r"^(active|disabled)$")


class SupplierUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    contact_name: str | None = Field(default=None, min_length=1, max_length=80)
    lead_time_days: int | None = Field(default=None, ge=1, le=180)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    status: str | None = Field(default=None, pattern=r"^(active|disabled)$")


@router.post("/suppliers")
def create_supplier(payload: SupplierCreate, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        user.require_roles(["admin", "buyer"])
        user.require_action("purchase")
        code = payload.code.strip().upper()
        if db.scalar(select(Supplier.id).where(Supplier.code == code)):
            raise ValueError("供应商编码已存在")
        row = Supplier(id=f"sup-{uuid.uuid4().hex[:10]}", code=code, name=payload.name.strip(),
                       contact_name=payload.contact_name.strip(), lead_time_days=payload.lead_time_days,
                       currency=payload.currency, status=payload.status)
        db.add(row)
        write_audit_log(db, user_id=user.user_id, action="procurement.supplier_create",
                        resource_type="supplier", resource_id=row.id, detail=row.code)
        db.commit()
        return {"demo": True, **_columns(row)}


@router.patch("/suppliers/{supplier_id}")
def update_supplier(supplier_id: str, payload: SupplierUpdate, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        user.require_roles(["admin", "buyer"])
        user.require_action("purchase")
        row = db.get(Supplier, supplier_id)
        if not row:
            raise HTTPException(404, "供应商不存在")
        for field, value in payload.model_dump(exclude_unset=True).items():
            if value is None:
                raise ValueError(f"{field} 不能为空")
            setattr(row, field, value.strip() if isinstance(value, str) else value)
        write_audit_log(db, user_id=user.user_id, action="procurement.supplier_update",
                        resource_type="supplier", resource_id=row.id, detail=row.code)
        db.commit()
        return {"demo": True, **_columns(row)}


@router.get("/sales-feed")
def sales_status(store_id: str, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return amazon.status(db, user, store_id)


@router.post("/sales-feed/retry")
def retry_sales(store_id: str, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    from datetime import datetime, timezone
    with api_errors(db):
        sales_feed.require_admin(user)
        user.require_store_access(store_id)
        store = db.get(Store, store_id)
        if not store:
            raise ValueError("店铺不存在")
        amazon.run_sync(db, user, store, datetime.now(timezone.utc), manual=True)
        db.commit()
        return amazon.status(db, user, store_id)


@router.post("/sales-feed")
def import_report(body: sales_feed.Report, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        result = sales_feed.ingest(db, user, body)
        if body.confirm:
            db.commit()
        return result


@router.post("/freight-quote")
def request_freight(body: freight.QuoteRequest, db: Session = Depends(get_db),
                    user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        key = freight.request(db, user, body)
        db.commit()
        return {"demo": True, "rate_id": key}


class PackRequest(BaseModel):
    sku_id: str
    supplier_id: str
    previous: int = Field(gt=0)
    previous_capacity: int | None = None
    multiple: int | None = Field(default=None, gt=0, le=100000, strict=True)
    capacity: int | None = Field(default=None, gt=0, le=10000000, strict=True)


@router.put("/packing")
def set_pack(body: PackRequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        pack = packing.configure(db, user, body)
        db.commit()
        return {"demo": True, "packing": pack}


@router.get("/meta")
def procurement_meta(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return dict(demo=True,
        stores=[dict(id=s.id, name=s.store_name, market=s.marketplace)
                for s in db.scalars(select(Store).where(Store.status == "active").order_by(Store.id))
                if user.can_access_store(s.id)],
        skus=[_meta_sku(s, user.can_view_cost) for s in db.scalars(select(SKU).where(SKU.status == "active")).all()],
        suppliers=[_columns(s) for s in db.scalars(select(Supplier).where(Supplier.status == "active")).all()],
        warehouses=[_columns(w) for w in db.scalars(select(Warehouse)).all() if user.can_access_warehouse(w.id)])


@router.get("/replenishment/scan")
def replenishment_scan(target_cover_days: int = 30, sales_window_days: int = 7, warehouse_id: str | None = None,
        transit_days: int = 0, store_id: str | None = None,
        db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return {"demo": True, **service.scan_replenishment_suggestions(db, user, target_cover_days, sales_window_days, warehouse_id, transit_days, store_id)}


@router.get("/replenishment/plan/{sku_code}")
def api_replenishment_plan(sku_code: str, target_cover_days: int = 30, sales_window_days: int = 7,
        warehouse_id: str | None = None, transit_days: int = 0, store_id: str | None = None,
        db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return {"demo": True, **service.compute_replenishment_plan(db, sku_code, target_cover_days,
                                                                  sales_window_days, warehouse_id, user, transit_days=transit_days, store_id=store_id)}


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
        lock_skus(db, [rec.sku_id])
        rec = service.require_recommendation_access(db, user, rec_id, for_update=True)
        if rec.status != "open":
            raise ValueError("仅 open 建议单可转为人工 PO")
        plan = service.compute_replenishment_plan(db, db.get(SKU, rec.sku_id).sku_code,
            rec.target_cover_days, rec.sales_window_days, rec.target_warehouse_id, user, transit_days=rec.transit_days,
            store_id=json.loads(rec.snapshot_json).get("store_id"))
        if (payload.warehouse_id or rec.target_warehouse_id or "wh-sz-cn") not in plan["receiving_ids"]:
            raise PlanConflict("收货仓不匹配当前站点")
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


@router.get("/order-change-requests")
def list_order_changes(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return order_reviews.pending(db, user)


@router.post("/order-change-requests/{key}")
def review_order_change(key: str, body: adjustments.Review, db: Session = Depends(get_db),
                        user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        result = order_reviews.review(db, user, key, body)
        db.commit()
        return result


@router.post("/purchase-orders/{po_id}/changes")
def api_change_po(po_id: str, payload: POChangeRequest, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        result = service.apply_purchase_order_change(db, user=user, po_id=po_id, **payload.model_dump())
        db.commit()
        return {"demo": True, **result}


class FollowOrder(BaseModel):
    previous: date
    expected: date | None = None


class ConfirmArrival(BaseModel):
    version: str = Field(pattern="^[a-f0-9]{64}$")


@router.get("/monthly-budget")
def monthly_budget(warehouse_id: str, currency: str, db: Session = Depends(get_db),
                   user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return limits.summary(db, user, warehouse_id, currency, service.decision_day())


@router.put("/monthly-budget")
def set_monthly_budget(body: limits.Limit, db: Session = Depends(get_db),
                       user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        result = limits.configure(db, user, body, service.decision_day())
        db.commit()
        return result


@router.post("/replenishment/budget")
def allocate_budget(body: portfolio.Budget, db: Session = Depends(get_db),
                    user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        return portfolio.allocate_budget(db, user, body)


@router.get("/risk-center")
def risk_center(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        report = watch.patrol(db, user)
        report["adjustments"] = adjustments.pending(db, user)
        report["can_request"] = user.role == "buyer"
        log = db.get(AuditLog, watch.daily_id(user))
        report["last_run"] = log.created_at.replace(tzinfo=watch.timezone.utc).astimezone(watch.CN).isoformat() if log else None
        return report


@router.post("/risk-center/orders/{po_id}")
def follow_order(po_id: str, body: FollowOrder, db: Session = Depends(get_db),
                 user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        message = watch.follow_po(db, user, po_id, body.previous, body.expected)
        db.commit()
        return {"demo": True, "message": message}


@router.post("/risk-center/arrivals/{receipt_id}")
def confirm_arrival(receipt_id: str, body: ConfirmArrival, db: Session = Depends(get_db),
                    user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        watch.require_view(user)
        result = arrivals.confirm(db, user, receipt_id, body.version)
        db.commit()
        return result


@router.post("/risk-center/adjustments")
def propose_adjustment(body: adjustments.Proposal, db: Session = Depends(get_db),
                       user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        watch.require_view(user)
        message = adjustments.propose(db, user, body)
        db.commit()
        return {"demo": True, "message": message}


@router.post("/risk-center/adjustments/{key}")
def review_adjustment(key: str, body: adjustments.Review, db: Session = Depends(get_db),
                      user: UserContext = Depends(get_current_user)):
    with api_errors(db):
        watch.require_view(user)
        message = adjustments.review(db, user, key, body)
        db.commit()
        return {"demo": True, "message": message}


@router.post("/supplier-evaluation/handoff-check")
def check_supplier_handoff(
    body: HandoffCheckInput,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    with api_errors(db):
        return handoff_check(db, user, body)
