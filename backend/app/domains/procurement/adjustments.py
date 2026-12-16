"""Excess purchase adjustment requests, with a separate human final reviewer."""
from datetime import date
import json

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.audit import write_audit_log
from app.domains.system.router import create_handoff_todo
from app.models.entities import AIActionDraft, AuditLog, HandoffTodo, PurchaseOrder, SKU, utcnow
from . import service
from .decision import accessible, lock_evidence
from .guards import PlanConflict, lock_skus
from .recovery import excess

KIND = "a12_adjustment"


class Proposal(BaseModel):
    sku_id: str
    original_id: str
    replacement_id: str
    version: str
    reduce: int | None = Field(None, gt=0, strict=True)
    postpone: date | None = None
    reason: str = Field(min_length=1, max_length=200)


class Review(BaseModel):
    approved: bool = Field(strict=True)
    note: str = Field(min_length=1, max_length=200)


def pending(db, user):
    if user.role != "admin":
        return []
    stmt = (select(HandoffTodo, AuditLog).join(AuditLog, AuditLog.id == HandoffTodo.ref_id)
            .where(HandoffTodo.ref_type == KIND, HandoffTodo.status == "open")
            .order_by(HandoffTodo.created_at))
    return [dict(id=t.id, title=t.title, **json.loads(log.detail)) for t, log in db.execute(stmt)
            if user.can_access_warehouse(t.warehouse_id)]


def _check(db, user, body):
    from .watch import visible_skus
    if body.sku_id not in {s.id for s in visible_skus(db, user)}:
        raise PermissionError("无商品权限")
    lock_skus(db, [body.sku_id])
    for key in sorted([body.original_id, body.replacement_id]):
        service._po(db, user, key)
    po = db.get(PurchaseOrder, body.replacement_id)
    if not po or not po.source_draft_id:
        raise PlanConflict("订单信息已变化")
    snapshot = json.loads(db.get(AIActionDraft, po.source_draft_id).payload_json)
    if not accessible(user, snapshot["scope"]):
        raise PermissionError("无原诊断范围权限")
    lock_evidence(db, body.sku_id, snapshot["scope"])
    row = next((x for x in excess(db, user, db.get(SKU, body.sku_id))
                if x["version"] == body.version and x["original_id"] == body.original_id
                and x["replacement_id"] == po.id), None)
    if not row or not row["remaining"]:
        raise PlanConflict("超采风险或单据已变化，请重新巡检")
    if (body.reduce is None) == (body.postpone is None) or not body.reason.strip():
        raise ValueError("请填写原因，并选择减量或延期其中一项")
    if body.reduce:
        if body.reduce > min(row["qty"], row["remaining"]) or body.reduce >= row["ordered"]:
            raise ValueError("减量超出风险或剩余数量，全单关闭请走短装结案")
        final = row["ordered"] - body.reduce
        if final < snapshot["moq"] or final % snapshot.get("packing", {}).get("multiple", 10):
            raise ValueError("减量后须满足原单起订量和包装倍数")
    elif not po.expected_date or body.postpone <= max(po.expected_date, service.decision_day()):
        raise ValueError("延期日期必须晚于当前交期及今天")
    return po, row


def propose(db, user, body):
    user.require_roles(["buyer"])
    user.require_action("purchase")
    po, row = _check(db, user, body)
    if db.scalar(select(HandoffTodo.id).join(AuditLog, AuditLog.id == HandoffTodo.ref_id).where(
            HandoffTodo.ref_type == KIND, HandoffTodo.status == "open", AuditLog.resource_id == po.po_no)):
        raise PlanConflict("替代单已有待审批变更")
    data = dict(request=body.model_dump(mode="json"), current=row)
    log = write_audit_log(db, user_id=user.user_id, action="procurement.adjustment_requested",
                          resource_type="purchase_order", resource_id=po.po_no,
                          detail=json.dumps(data, ensure_ascii=False))
    title = f"{po.po_no} · " + (f"申请减量 {body.reduce} 件" if body.reduce else f"申请延期至 {body.postpone}")
    create_handoff_todo(db, target_role="admin", source_user_id=user.user_id, target_module="procurement",
        target_tab="risk", ref_type=KIND, ref_id=log.id, todo_type="approval", title=title,
        warehouse_id=po.warehouse_id, detail="请在采购风险中心复核变更，尚未修改订单。")
    return "已提交管理员复核，订单尚未变更"


def review(db, user, key, body):
    user.require_roles(["admin"])
    user.require_action("final")
    todo = db.get(HandoffTodo, key, with_for_update=True, populate_existing=True)
    if not todo or todo.ref_type != KIND or todo.status != "open" or todo.source_user_id == user.user_id:
        raise PlanConflict("待办已处理或不可审批")
    user.require_warehouse_access(todo.warehouse_id)
    if not body.note.strip():
        raise ValueError("审批意见必填")
    log = db.get(AuditLog, todo.ref_id)
    req = Proposal.model_validate(json.loads(log.detail)["request"])
    if body.approved:
        po, row = _check(db, user, req)
        changes = (dict(new_ordered_qty=row["ordered"] - req.reduce, po_item_id=row["line_id"])
                   if req.reduce else dict(expected_date=req.postpone))
        service.apply_purchase_order_change(db, user=user, po_id=po.id, reason=req.reason, reviewed=True, **changes)
    todo.status, todo.is_read, todo.resolved_at = "done", True, utcnow()
    service._audit(db, user, "adjustment_review", "purchase_order", log.resource_id,
                   dict(request=log.id, approved=body.approved, note=body.note))
    return "已复算并记录订单变更" if body.approved else "已驳回，订单未变更"
