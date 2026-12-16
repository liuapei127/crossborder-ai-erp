"""Review approved PO quantity and price changes against the current order."""
from datetime import date
from decimal import Decimal
import json
from sqlalchemy import select

from app.core.audit import write_audit_log
from app.domains.system.router import create_handoff_todo
from app.models.entities import AuditLog, HandoffTodo, utcnow
from . import limits, packing, service
from .guards import PlanConflict

KIND = "purchase_change_request"


def snapshot(po):
    return dict(status=po.status, supplier=po.supplier_id, warehouse=po.warehouse_id,
        currency=po.currency, expected=str(po.expected_date), note=po.note,
        items=sorted([i.id, i.ordered_qty, i.received_qty, str(i.unit_cost)] for i in po.items))


def open_requests(db):
    return select(HandoffTodo, AuditLog).join(AuditLog, AuditLog.id == HandoffTodo.ref_id).where(
        HandoffTodo.ref_type == KIND, HandoffTodo.status == "open")


def propose(db, user, po, changes):
    if not user.explicit_identity:
        raise PermissionError("请使用明确员工身份")
    item = next((i for i in po.items if i.id == changes["po_item_id"]), None)
    if not item:
        raise ValueError("请选择有效采购明细")
    qty = changes["new_ordered_qty"] if changes["new_ordered_qty"] is not None else item.ordered_qty
    cost = changes["new_unit_cost"] if changes["new_unit_cost"] is not None else item.unit_cost
    if changes["new_ordered_qty"] is None and changes["new_unit_cost"] is None:
        raise ValueError("请填写新数量或新单价")
    if qty == item.ordered_qty and cost == item.unit_cost:
        raise ValueError("数量和单价与原单相同")
    if qty < item.received_qty:
        raise ValueError("调整后数量不能低于已收数量")
    sku = service.require_purchasable_sku(db, item.sku_id, po.currency)
    combined = qty + sum(i.ordered_qty for i in po.items if i.sku_id == sku.id and i.id != item.id)
    packing.validate_quantity(combined, packing.minimum(db, sku, po.supplier_id), packing.describe(sku, po.supplier_id))
    terms = json.loads(json.dumps(changes, default=str))
    for todo, log in db.execute(open_requests(db).where(AuditLog.resource_id == po.id)):
        if todo.source_user_id == user.user_id and json.loads(log.detail)["request"] == terms:
            return dict(pending=True, request_id=todo.id)
        raise PlanConflict("此采购单已有待审变更")
    delta = cost * qty - item.unit_cost * item.ordered_qty
    if delta > 0:
        room = limits.summary(db, user, po.warehouse_id, po.currency, po.order_date)["available"]
        if room is not None and delta > room:
            raise PlanConflict("采购预算不足")
    data = dict(request=terms, before=snapshot(po), sku=sku.sku_code, old_qty=item.ordered_qty,
                old_cost=str(item.unit_cost), qty=qty, cost=str(cost), delta=str(delta), currency=po.currency)
    log = write_audit_log(db, user_id=user.user_id, action="procurement.change_requested",
                          resource_type="purchase_order", resource_id=po.id, detail=json.dumps(data))
    db.flush()
    todo = create_handoff_todo(db, target_role="admin", target_module="procurement", target_tab="orders",
        source_user_id=user.user_id, source_role=user.role, ref_type=KIND, ref_id=log.id,
        warehouse_id=po.warehouse_id, title=f"{po.po_no} 采购变更待审", detail=changes["reason"])
    return dict(pending=True, request_id=todo.id)


def pending(db, user):
    user.require_module_access("procurement")
    user.require_roles(["admin", "approver", "buyer"])
    return [dict(id=t.id, title=t.title, mine=t.source_user_id == user.user_id, **json.loads(log.detail))
            for t, log in db.execute(open_requests(db).order_by(HandoffTodo.created_at))
            if user.can_access_warehouse(t.warehouse_id) and (user.role != "buyer" or t.source_user_id == user.user_id)]


def review(db, user, request_id, body):
    user.require_roles(["admin", "approver"])
    user.require_action("final")
    if not user.explicit_identity or not body.note.strip():
        raise ValueError("请使用明确员工身份并填写意见")
    todo = db.get(HandoffTodo, request_id, with_for_update=True)
    if not todo or todo.ref_type != KIND or todo.status != "open":
        raise PlanConflict("申请不存在或已处理")
    user.require_warehouse_access(todo.warehouse_id)
    if todo.source_user_id == user.user_id:
        raise PermissionError("请由另一位审批人复核")
    log = db.get(AuditLog, todo.ref_id)
    data = json.loads(log.detail)
    if body.approved:
        po = service._po(db, user, log.resource_id)
        if snapshot(po) != data["before"]:
            raise PlanConflict("采购单或收货进度已变化，请驳回后重新申请")
        changes = data["request"]
        if changes["expected_date"]:
            changes["expected_date"] = date.fromisoformat(changes["expected_date"])
        if changes["new_unit_cost"] is not None:
            changes["new_unit_cost"] = Decimal(changes["new_unit_cost"])
        service.apply_purchase_order_change(db, user=user, reviewed=True, po_id=po.id, **changes)
    todo.status, todo.is_read, todo.resolved_at = "done", True, utcnow()
    service._audit(db, user, "change_reviewed", "purchase_order", log.resource_id,
                   dict(request_id=request_id, approved=body.approved, note=body.note))
    return dict(approved=body.approved)
