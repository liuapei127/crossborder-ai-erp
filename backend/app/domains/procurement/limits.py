"""Monthly PO controls. Purchase lines are the ledger, limits are append-only revisions."""
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json

from pydantic import BaseModel, Field
from sqlalchemy import case, func, select

from app.core.audit import write_audit_log
from app.models.entities import AuditLog, PurchaseOrder as PO, PurchaseOrderItem as Line, Warehouse
from .guards import PlanConflict

ACTION = "procurement.monthly_limit"


class Limit(BaseModel):
    warehouse_id: str = Field(min_length=1, max_length=40)
    currency: str = Field(pattern="^[A-Z]{3}$")
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)


def scope(warehouse, currency):
    return f"{warehouse}/{currency}"


def lock(db, warehouse):
    # Same lock for limit revisions, submit, AI approval and order changes.
    if not db.get(Warehouse, warehouse, with_for_update=True, populate_existing=True):
        raise ValueError("仓库不存在")


def current(db, warehouse, currency, day):
    key = scope(warehouse, currency)
    logs = db.scalars(select(AuditLog.detail).where(AuditLog.action == ACTION, AuditLog.resource_id == key)
                      .order_by(AuditLog.id.desc()))
    for value in logs:
        rule = json.loads(value)
        if rule["month"] <= day.strftime("%Y-%m"):
            return Decimal(rule["amount"]), rule["revision"]
    return None, 0


def amounts(db, warehouse, currency, day):
    start = day.replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1)
    # Closed orders only consume what arrived. Damaged/held receipts still cost money.
    remaining = case((PO.status == "closed", 0), else_=Line.ordered_qty - Line.received_qty)
    reserved, spent = db.execute(select(func.sum(remaining * Line.unit_cost),
        func.sum(Line.received_qty * Line.unit_cost)).join(PO, PO.id == Line.po_id).where(
        PO.warehouse_id == warehouse, PO.currency == currency,
        PO.order_date >= start, PO.order_date < end,
        PO.status.in_(("submitted", "approved", "partially_received", "received", "closed")))).one()
    return Decimal(reserved or 0), Decimal(spent or 0)


def summary(db, user, warehouse, currency, day):
    from .watch import require_view
    require_view(user)
    user.require_warehouse_access(warehouse)
    if not db.get(Warehouse, warehouse):
        raise ValueError("仓库不存在")
    cap, rev = current(db, warehouse, currency, day)
    reserved, spent = amounts(db, warehouse, currency, day)
    return dict(demo=True, warehouse_id=warehouse, currency=currency, month=day.strftime("%Y-%m"),
                revision=rev, amount=cap, reserved=reserved, spent=spent,
                available=cap-reserved-spent if cap is not None else None)


def configure(db, user, body, day):
    user.require_roles(["admin"])
    user.require_action("final")
    user.require_warehouse_access(body.warehouse_id)
    if not user.explicit_identity:
        raise PermissionError("请使用明确的管理员身份")
    if not body.reason.strip():
        raise ValueError("请填写调整原因")
    lock(db, body.warehouse_id)
    prior = summary(db, user, body.warehouse_id, body.currency, day)
    if body.revision != prior["revision"]:
        raise PlanConflict("额度已调整，请刷新后重试")
    if body.amount < prior["spent"] + prior["reserved"]:
        raise PlanConflict("月度上限不能低于已收货款和在途、待审批占用之和")
    key = scope(body.warehouse_id, body.currency)
    data = body.model_dump(mode="json")
    data.update(revision=body.revision+1, month=prior["month"], previous=str(prior["amount"]))
    event = write_audit_log(db, user_id=user.user_id, action=ACTION, resource_type="purchase_budget",
                            resource_id=key, detail=json.dumps(data, ensure_ascii=False))
    # Deterministic revision order also on MySQL DATETIME without fractional seconds.
    event.id = f"lim-{sha256(key.encode()).hexdigest()[:20]}-{data['revision']:012}"
    db.flush()
    return summary(db, user, body.warehouse_id, body.currency, day)


def enforce(db, user, po):
    lock(db, po.warehouse_id)
    db.flush()
    cap, rev = current(db, po.warehouse_id, po.currency, po.order_date)
    if cap is None:
        return
    reserved, spent = amounts(db, po.warehouse_id, po.currency, po.order_date)
    remaining = cap - reserved - spent
    if remaining < 0:
        raise PlanConflict(f"{po.order_date:%Y-%m} 收货仓采购预算不足，超出 {po.currency} {-remaining:.2f}，"
                           "请减少数量或联系管理员调整额度")
    write_audit_log(db, user_id=user.user_id, action="procurement.budget_check", resource_type="purchase_order",
                    resource_id=po.po_no, detail=json.dumps(dict(revision=rev, month=f"{po.order_date:%Y-%m}",
                    warehouse=po.warehouse_id, currency=po.currency, status=po.status,
                    cap=str(cap), reserved=str(reserved), spent=str(spent), available=str(remaining))))
