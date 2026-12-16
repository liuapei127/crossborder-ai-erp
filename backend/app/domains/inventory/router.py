from __future__ import annotations

from datetime import date
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.audit import write_audit_log
from app.core.changes import Change, change_fields, commit_change, replay
from app.core.database import get_db
from app.models.entities import TrackingNode
from app.core.security import UserContext, get_current_user
from app.domains.finance_rma.service import record_cash_entry, sync_return_tasks
from app.domains.inventory import operations as ops, return_units, service
from app.domains.system.router import create_handoff_todo
from app.models.entities import (
    SKU, FbaPackingBox, FbaShipmentPlan, FbaShipmentPlanItem, FreightBill, HandoffTodo,
    InventoryBalance, InventoryBatch, InventoryTransaction, ReturnOrder, Shipment, StocktakeItem,
    StocktakeSnapshot, Store, User, Warehouse, utcnow,
)

router = APIRouter(prefix="/api/inventory", tags=["库存仓储与物流履约"])


def inventory_session(request: Request, db: Session = Depends(get_db)):
    try:
        # SQLite 忽略 FOR UPDATE，写请求先取得写事务再读取单据和幂等键。
        if request.method == "POST" and db.get_bind().dialect.name == "sqlite":
            conn = db.connection()
            if not conn.connection.driver_connection.in_transaction:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield db
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "单据或请求键冲突，请刷新后重试") from exc


DB = Annotated[Session, Depends(inventory_session)]
Actor = Annotated[UserContext, Depends(get_current_user)]
Qty = Annotated[int, Field(strict=True, ge=0)]
PositiveQty = Annotated[int, Field(strict=True, gt=0)]
Key = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Note = Annotated[str, Field(max_length=255)]
FBA_SETTLEMENT_STORES = ops.FBA_SETTLEMENT_STORES


def _document(db, model, key, number):
    row = db.scalar(select(model).where((model.id == key) | (number == key)).with_for_update())
    if not row:
        raise HTTPException(404, "单据不存在")
    return row


def _require_any(user, *actions):
    if not any(user.can_do_action(action) for action in actions):
        raise PermissionError("当前岗位无权执行此操作")


def _close_todos(db, ref_id, role=None, *, ref_type=None):
    stmt = select(HandoffTodo).where(HandoffTodo.ref_id == ref_id, HandoffTodo.status == "open")
    if ref_type:
        stmt = stmt.where(HandoffTodo.ref_type == ref_type)
    if role:
        stmt = stmt.where(HandoffTodo.target_role == role)
    for todo in db.scalars(stmt):
        todo.status, todo.is_read, todo.resolved_at = "done", True, utcnow()


def _existing(db, key):
    return db.scalar(select(InventoryTransaction).where(InventoryTransaction.request_key == key))


def _balance(db, user, sku_id, warehouse_id):
    user.require_warehouse_access(warehouse_id)
    sku = db.get(SKU, sku_id)
    _, rows = ops.balances(db, user, sku.sku_code, warehouse_id)
    return rows[0]


@router.get("/warehouses")
def list_warehouses(db: DB, user: Actor):
    return {"demo": True, "items": [
        {"id": w.id, "code": w.code, "name": w.name, "warehouse_type": w.warehouse_type, "status": w.status}
        for w in db.scalars(select(Warehouse)) if user.can_access_warehouse(w.id)
    ]}


class WarehouseCreate(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=120)
    warehouse_type: Literal["local_cn", "fba_us", "fba_uk", "fba_eu", "3pl"]
    status: Literal["active", "disabled"] = "active"


class WarehouseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    warehouse_type: Literal["local_cn", "fba_us", "fba_uk", "fba_eu", "3pl"] | None = None
    status: Literal["active", "disabled"] | None = None


@router.post("/warehouses")
def create_warehouse(body: WarehouseCreate, db: DB, user: Actor):
    user.require_roles(["admin"])
    code = body.code.strip().upper()
    if db.scalar(select(Warehouse.id).where(Warehouse.code == code)):
        raise HTTPException(400, "仓库编码已存在")
    wh = Warehouse(id=f"wh-{uuid4().hex[:10]}", code=code, name=body.name.strip(),
                   warehouse_type=body.warehouse_type, status=body.status)
    db.add(wh)
    write_audit_log(db, user_id=user.user_id, action="inventory.warehouse_create",
                    resource_type="warehouse", resource_id=wh.id, detail=wh.code)
    db.commit()
    return {"demo": True, "id": wh.id, "code": wh.code, "name": wh.name,
            "warehouse_type": wh.warehouse_type, "status": wh.status}


@router.patch("/warehouses/{warehouse_id}")
def update_warehouse(warehouse_id: str, body: WarehouseUpdate, db: DB, user: Actor):
    user.require_roles(["admin"])
    wh = db.get(Warehouse, warehouse_id)
    if not wh:
        raise HTTPException(404, "仓库不存在")
    for field, value in body.model_dump(exclude_unset=True).items():
        if value is None:
            raise HTTPException(400, f"{field} 不能为空")
        setattr(wh, field, value.strip() if isinstance(value, str) else value)
    write_audit_log(db, user_id=user.user_id, action="inventory.warehouse_update",
                    resource_type="warehouse", resource_id=wh.id, detail=wh.code)
    db.commit()
    return {"demo": True, "id": wh.id, "code": wh.code, "name": wh.name,
            "warehouse_type": wh.warehouse_type, "status": wh.status}


@router.get("/balances")
def list_inventory_balances(db: DB, user: Actor, sku_code: str | None = None, warehouse_id: str | None = None):
    as_of, rows = ops.balances(db, user, sku_code, warehouse_id)
    return {"demo": True, "as_of": as_of, "formula": f"available = {ops.FORMULA}", "items": rows}


@router.get("/transactions")
def list_inventory_transactions(db: DB, user: Actor, limit: int = Query(50, ge=1, le=200)):
    return {"demo": True, "items": ops.transactions(db, user, limit)}


@router.get("/batches")
def list_inventory_batches(db: DB, user: Actor, sku_code: str | None = None, warehouse_id: str | None = None):
    if warehouse_id:
        user.require_warehouse_access(warehouse_id)
    stmt = select(InventoryBatch, SKU.sku_code).join(SKU, InventoryBatch.sku_id == SKU.id)
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    if warehouse_id:
        stmt = stmt.where(InventoryBatch.warehouse_id == warehouse_id)
    items = []
    for b, code in db.execute(stmt.order_by(InventoryBatch.created_at.desc())):
        if not user.can_access_warehouse(b.warehouse_id):
            continue
        row = {
            "id": b.id, "batch_no": b.batch_no, "sku_id": b.sku_id, "sku_code": code,
            "warehouse_id": b.warehouse_id, "po_id": b.po_id, "receipt_id": b.receipt_id,
            "qty_received": b.qty_received, "qty_remaining": b.qty_remaining,
            "received_date": b.received_date.isoformat(), "created_at": b.created_at,
        }
        if user.can_view_cost:
            row.update(unit_cost=float(b.unit_cost), freight_allocated=float(b.freight_allocated),
                       effective_unit_cost=float(b.effective_unit_cost))
        items.append(row)
    return {"demo": True, "items": items}


@router.get("/shipments")
def list_shipments(db: DB, user: Actor):
    return {"demo": True, "items": ops.shipments(db, user)}


@router.get("/age-analysis")
def age_analysis(db: DB, user: Actor, sku_code: str | None = None, warehouse_id: str | None = None):
    _, rows = ops.balances(db, user, sku_code, warehouse_id)
    for row in rows:
        age = row["avg_age_days"] or 0
        row["age_risk"] = "high_90d" if age >= 90 else "watch_60d" if age >= 60 else "healthy"
        row["buckets"] = {k: row["on_hand"] if k == row["age_bucket"] else 0 for k in ops.AGE_BUCKETS}
    return {"demo": True, "basis": "按仓库与 SKU 平均库龄估算，缺少逐批库龄明细", "items": rows}


@router.get("/qc-workbench")
def qc_workbench(db: DB, user: Actor):
    _, rows = ops.balances(db, user)
    return {"demo": True, "pending_pos": ops.pending_orders(db, user, ops.sku_codes(db)),
            "pending_returns": ops.pending_returns(db, user),
            "holds": [r for r in rows if r["inspection_hold"] > 0]}


class QCReceive(BaseModel):
    return_scan: return_units.Scan | None = None
    sellable_qty: Qty = 0
    damaged_qty: Qty = 0
    hold_qty: Qty = 0
    request_key: str = Field(min_length=1, max_length=71, pattern=r"^\S+$")
    note: Note = ""


@router.post("/rma/{return_id}/qc-receive")
def qc_receive(return_id: str, body: QCReceive, db: DB, user: Actor):
    user.require_action("stock")
    ret = _document(db, ReturnOrder, return_id, ReturnOrder.return_no)
    wh = ret.warehouse_id or ops.DEFAULT_WAREHOUSE
    user.require_warehouse_access(wh)
    user.require_store_access(ret.store_id)
    total = body.sellable_qty + body.damaged_qty + body.hold_qty
    if not total:
        raise HTTPException(400, "实收数量合计必须大于 0")

    # 服务按质检结果拆成多条流水。重放必须与原单所有分桶同时吻合。
    quantities = {"sellable": body.sellable_qty, "damaged": body.damaged_qty, "hold": body.hold_qty}
    keys = {f"{body.request_key}:{k}": v for k, v in quantities.items()}
    txns = list(db.scalars(select(InventoryTransaction).where(InventoryTransaction.request_key.in_(keys))))
    replay = bool(txns)
    if replay:
        if (any(t.ref_type != "return_order" or t.ref_id != ret.return_no or t.sku_id != ret.sku_id
                or t.warehouse_id != wh for t in txns)
                or {t.request_key: t.qty_delta for t in txns} != {k: v for k, v in keys.items() if v}):
            raise HTTPException(400, "request_key 已用于其他质检参数")
        return_units.replay(db, user, ret, txns, body.return_scan)
    else:
        if ret.status not in ("authorized", "received"):
            raise HTTPException(400, "当前退货单状态不可收货")
        if total > ret.requested_qty - ret.received_qty:
            raise HTTPException(400, "实收数量超过退货单剩余待收数量")
        ret.warehouse_id = wh
        resolved = return_units.resolve(db, user, ret, body.return_scan, quantities)
        common = dict(user=user, sku_id=ret.sku_id, warehouse_id=wh, ref_id=ret.return_no)
        if body.sellable_qty + body.damaged_qty:
            txns, _, duplicate = service.post_return_inbound(
                db, **common, sellable_qty=body.sellable_qty, damaged_qty=body.damaged_qty,
                request_key=body.request_key,
            )
            if duplicate:
                raise HTTPException(409, "质检请求键冲突")
            if body.note:
                for txn in txns:
                    txn.note = body.note
        if body.hold_qty:
            txn, _, duplicate = service.post_inbound(
                db, **common, qty=body.hold_qty, ref_type="return_order", qc_status="hold",
                request_key=f"{body.request_key}:hold", note=body.note or "退货待检入库",
            )
            if duplicate:
                raise HTTPException(409, "质检请求键冲突")
            txns.append(txn)
        return_units.record(db, user, ret, txns, resolved)
        ret.received_qty += total
        ret.qc_sellable_qty += body.sellable_qty
        ret.qc_damaged_qty += body.damaged_qty
        ret.hold_qty = (ret.hold_qty or 0) + body.hold_qty
        ret.status, ret.qc_by = "received", user.user_id
        sync_return_tasks(db, user, ret)
        db.commit()
    return {"demo": True, "idempotent_replay": replay, "txn_nos": [t.txn_no for t in txns],
            "return_order": ops.return_row(ret, db.get(SKU, ret.sku_id).sku_code),
            "balance": _balance(db, user, ret.sku_id, wh)}


class HoldRelease(BaseModel):
    sku_id: str
    warehouse_id: str
    to_sellable_qty: Qty = 0
    to_damaged_qty: Qty = 0
    return_id: str | None = None
    request_key: Key
    note: Note = ""


@router.post("/hold-release")
def release_hold(body: HoldRelease, db: DB, user: Actor):
    user.require_action("stock")
    user.require_warehouse_access(body.warehouse_id)
    total = body.to_sellable_qty + body.to_damaged_qty
    if not total:
        raise HTTPException(400, "复检数量合计必须大于 0")
    existing = _existing(db, body.request_key)
    return_id = body.return_id
    if existing and not return_id and existing.ref_type == "return_order":
        return_id = existing.ref_id
    ret = None
    if return_id:
        ret = _document(db, ReturnOrder, return_id, ReturnOrder.return_no)
    elif not existing:
        matches = list(db.scalars(select(ReturnOrder).where(
            ReturnOrder.sku_id == body.sku_id, ReturnOrder.hold_qty > 0,
            func.coalesce(ReturnOrder.warehouse_id, ops.DEFAULT_WAREHOUSE) == body.warehouse_id,
        ).with_for_update()))
        if len(matches) > 1:
            raise HTTPException(400, "多个退货单待检，请指定退货单")
        ret = matches[0] if matches else None
    if ret:
        user.require_warehouse_access(ret.warehouse_id or ops.DEFAULT_WAREHOUSE)
        user.require_store_access(ret.store_id)
        if ret.sku_id != body.sku_id or (ret.warehouse_id or ops.DEFAULT_WAREHOUSE) != body.warehouse_id:
            raise HTTPException(400, "退货单与复检仓库或 SKU 不符")
        if not existing and total > (ret.hold_qty or 0):
            raise HTTPException(400, "复检数量超过退货单待检数量")
    txn, _, replay = service.release_inspection_hold(
        db, user=user, sku_id=body.sku_id, warehouse_id=body.warehouse_id,
        to_sellable_qty=body.to_sellable_qty, to_damaged_qty=body.to_damaged_qty,
        ref_type="return_order" if ret else "inspection_hold", ref_id=ret.return_no if ret else body.sku_id,
        request_key=body.request_key, note=body.note,
    )
    if ret and not replay:
        ret.hold_qty -= total
        ret.qc_sellable_qty += body.to_sellable_qty
        ret.qc_damaged_qty += body.to_damaged_qty
        ret.qc_by = user.user_id
        sync_return_tasks(db, user, ret)
    db.commit()
    return {"demo": True, "idempotent_replay": replay, "txn_no": txn.txn_no,
            "return_order": ops.return_row(ret, db.get(SKU, ret.sku_id).sku_code) if ret else None,
            "balance": _balance(db, user, body.sku_id, body.warehouse_id)}


class ScanOutbound(BaseModel):
    sku_id: str
    warehouse_id: str
    qty: PositiveQty
    ref_id: str | None = Field(default=None, max_length=64)
    request_key: Key
    note: Note = ""


@router.post("/scan-outbound")
def scan_outbound(body: ScanOutbound, db: DB, user: Actor):
    user.require_action("stock")
    user.require_warehouse_access(body.warehouse_id)
    sku, wh = db.get(SKU, body.sku_id), db.get(Warehouse, body.warehouse_id)
    if not sku or not wh:
        raise HTTPException(404, "SKU 或仓库不存在")
    ref = body.ref_id or body.request_key[:64]
    old = _existing(db, body.request_key)
    if old and (old.ref_type != "scan_outbound" or old.ref_id != ref or old.sku_id != sku.id
                or old.warehouse_id != wh.id or old.qty_delta != -body.qty or old.operator_id != user.user_id):
        raise HTTPException(400, "request_key 已用于其他出库参数")
    txn, _, replay = service.post_outbound(
        db, user=user, sku_id=sku.id, warehouse_id=wh.id, qty=body.qty, ref_type="scan_outbound",
        ref_id=ref, request_key=body.request_key, note=body.note,
    )
    db.commit()
    return {"demo": True, "idempotent_replay": replay, "balance": _balance(db, user, sku.id, wh.id),
            "txn": ops.transaction_row(txn, sku, wh, db.get(User, txn.operator_id))}


class PlanLine(BaseModel):
    sku_id: str
    planned_qty: PositiveQty


class PlanCreate(BaseModel):
    from_warehouse_id: str
    to_warehouse_id: str
    store_id: str
    carrier: str = Field(default="Demo", min_length=1, max_length=64)
    channel_code: str = Field(default="FBA", min_length=1, max_length=48)
    planned_eta: date | None = None
    items: list[PlanLine] = Field(min_length=1)
    note: Note = ""


class PlanReceive(BaseModel):
    sku_id: str
    receive_qty: PositiveQty
    request_key: Key


@router.get("/fba-plans")
def list_plans(db: DB, user: Actor):
    return {"demo": True, "items": ops.plans(db, user)}


def _save_plan(db, plan):
    db.commit()
    boxes = [{
        "id": b.id, "box_no": b.box_no, "carton_count": b.carton_count,
        "weight_kg": float(b.weight_kg), "length_cm": float(b.length_cm),
        "width_cm": float(b.width_cm), "height_cm": float(b.height_cm),
        "fnsku_labeled": b.fnsku_labeled, "note": b.note,
    } for b in db.scalars(select(FbaPackingBox).where(FbaPackingBox.plan_id == plan.id))]
    return {"demo": True, "plan_id": plan.id, "plan_status": plan.status,
            **ops.plan_row(plan, ops.sku_codes(db), boxes, ops.planning_availability(db, [plan]))}


def _validate_fba_route(db, plan: PlanCreate | FbaShipmentPlan):
    dest = db.get(Warehouse, plan.to_warehouse_id, with_for_update={"read": True})
    store = db.get(Store, plan.store_id, with_for_update={"read": True})
    if not dest or not store:
        raise HTTPException(404, "仓库或店铺不存在")
    if plan.from_warehouse_id == dest.id or not dest.warehouse_type.startswith("fba_"):
        raise HTTPException(400, "目的仓必须是不同的 FBA 仓")
    bound_store = FBA_SETTLEMENT_STORES.get(dest.id)
    if (bound_store and bound_store != store.id) or dest.warehouse_type != f"fba_{store.marketplace.lower()}":
        raise HTTPException(400, "店铺站点与目的 FBA 仓不匹配，请重新选择")


@router.post("/fba-plans")
def create_plan(body: PlanCreate, db: DB, user: Actor):
    _require_any(user, "stock", "purchase")
    user.require_warehouse_access(body.from_warehouse_id)
    user.require_store_access(body.store_id)
    if not db.get(Warehouse, body.from_warehouse_id):
        raise HTTPException(404, "发出仓不存在")
    _validate_fba_route(db, body)
    if len({i.sku_id for i in body.items}) != len(body.items):
        raise HTTPException(400, "计划中同一 SKU 只能出现一次")
    codes = ops.sku_codes(db)
    if any(i.sku_id not in codes for i in body.items):
        raise HTTPException(400, "SKU 不存在")
    plan = FbaShipmentPlan(
        id=uuid4().hex, plan_no=f"TRF-{uuid4().hex[:12].upper()}", created_by=user.user_id,
        status="draft", **body.model_dump(exclude={"items"}),
        items=[FbaShipmentPlanItem(id=uuid4().hex, **i.model_dump()) for i in body.items],
    )
    db.add(plan)
    return _save_plan(db, plan)


def _source_plan(db, user, plan_id, *statuses):
    plan = _document(db, FbaShipmentPlan, plan_id, FbaShipmentPlan.plan_no)
    user.require_warehouse_access(plan.from_warehouse_id)
    if not ops.linked_purchase_ready(db, plan):
        raise HTTPException(409, "请先完成关联采购审批，核对原调拨明细")
    if plan.status not in statuses:
        raise HTTPException(400, "当前调拨计划状态不允许此操作")
    return plan


class PlanReject(BaseModel):
    reason: str = Field(min_length=1, max_length=255)


class PackingBoxInput(BaseModel):
    box_no: str = Field(min_length=1, max_length=48)
    carton_count: PositiveQty = 1
    weight_kg: Decimal = Field(gt=0, max_digits=8, decimal_places=2)
    length_cm: Decimal = Field(gt=0, max_digits=8, decimal_places=2)
    width_cm: Decimal = Field(gt=0, max_digits=8, decimal_places=2)
    height_cm: Decimal = Field(gt=0, max_digits=8, decimal_places=2)
    fnsku_labeled: bool = True
    note: Note = ""


class PlanRevision(BaseModel):
    items: list[PlanLine] = Field(min_length=1)


@router.post("/fba-plans/{plan_id}/revise")
def revise_plan(plan_id: str, body: PlanRevision, db: DB, user: Actor):
    _require_any(user, "stock", "purchase")
    plan = _source_plan(db, user, plan_id, "draft", "rejected")
    if plan.id.startswith(("a12-", "arr-")):
        raise HTTPException(409, "关联调拨不能改写原方案，请取消后重新建单")
    _validate_fba_route(db, plan)
    quantities = {i.sku_id: i.planned_qty for i in body.items}
    if len(quantities) != len(body.items) or quantities.keys() != {i.sku_id for i in plan.items}:
        raise HTTPException(400, "请完整提交原计划明细，不得更换或重复 SKU")
    for item in plan.items:
        item.planned_qty = quantities[item.sku_id]
    write_audit_log(db, user_id=user.user_id, action="inventory.fba_revise", resource_type="fba_plan",
                    resource_id=plan.plan_no, detail=str(quantities)[:255])
    return _save_plan(db, plan)


@router.post("/fba-plans/{plan_id}/submit")
def submit_plan(plan_id: str, db: DB, user: Actor):
    _require_any(user, "stock", "purchase")
    plan = _source_plan(db, user, plan_id, "draft", "rejected")
    _validate_fba_route(db, plan)
    # A draft reserves no units. Serialize competing submissions with Agent 12 confirmation.
    parent = plan.id[4:].rsplit("-", 1)[0] if plan.id.startswith("a12-") else None
    for sku_id in sorted(item.sku_id for item in plan.items):
        db.get(SKU, sku_id, with_for_update=True)
        if ops.transfer_conflict(db, plan.from_warehouse_id, sku_id, parent_id=parent):
            raise HTTPException(409, "同仓同商品已有待处理调拨，请先核对原计划")
    plan.status = "submitted"
    plan.reject_reason = None
    _close_todos(db, plan.plan_no)
    create_handoff_todo(
        db, title=f"{plan.plan_no} FBA 发货计划待审批", target_role="approver",
        target_module="ai_workbench", target_tab="approvals", ref_type="fba_plan", ref_id=plan.plan_no,
        source_role=user.role, source_user_id=user.user_id,
        store_id=plan.store_id, warehouse_id=plan.from_warehouse_id, todo_type="approval",
    )
    return _save_plan(db, plan)


@router.post("/fba-plans/{plan_id}/reject")
def reject_plan(plan_id: str, body: PlanReject, db: DB, user: Actor):
    _require_any(user, "final")
    plan = _source_plan(db, user, plan_id, "draft", "submitted")
    plan.status = "rejected"
    if not body.reason.strip():
        raise HTTPException(400, "驳回原因不能为空")
    plan.reject_reason = body.reason.strip()
    _close_todos(db, plan.plan_no, "approver")
    create_handoff_todo(
        db, title=f"{plan.plan_no} FBA 发货计划已驳回", target_role="buyer",
        target_module="inventory", ref_type="fba_plan", ref_id=plan.plan_no,
        source_role=user.role, source_user_id=user.user_id,
        store_id=plan.store_id, warehouse_id=plan.from_warehouse_id,
        todo_type="rejected", detail=plan.reject_reason,
    )
    return _save_plan(db, plan)


@router.post("/fba-plans/{plan_id}/approve-lock")
def approve_plan(plan_id: str, db: DB, user: Actor):
    _require_any(user, "stock", "purchase", "final")
    plan = _source_plan(db, user, plan_id, "draft", "submitted")
    if plan.id.startswith(("a12-", "arr-")) and plan.status != "submitted":
        raise HTTPException(409, "关联调拨须单独提交审批后才能锁库")
    if plan.status == "submitted":
        user.require_action("final")
    _validate_fba_route(db, plan)
    for item in plan.items:
        service.reserve_stock(
            db, user=user, sku_id=item.sku_id, warehouse_id=plan.from_warehouse_id,
            qty=item.planned_qty, ref_type="fba_plan", ref_id=plan.plan_no,
            request_key=f"fba-lock:{plan.id}:{item.id}",
        )
    plan.status, plan.approved_by = "approved", user.user_id
    plan.reject_reason = None
    _close_todos(db, plan.plan_no)
    return _save_plan(db, plan)


@router.post("/fba-plans/{plan_id}/packing")
def add_packing_box(plan_id: str, body: PackingBoxInput, db: DB, user: Actor):
    _require_any(user, "stock", "purchase")
    plan = _source_plan(db, user, plan_id, "draft", "submitted", "approved")
    _validate_fba_route(db, plan)
    box = FbaPackingBox(id=f"box-{uuid4().hex[:10]}", plan_id=plan.id, **body.model_dump())
    db.add(box)
    write_audit_log(db, user_id=user.user_id, action="inventory.fba_packing_add",
                    resource_type="fba_plan", resource_id=plan.plan_no, detail=body.box_no)
    return _save_plan(db, plan)


@router.post("/fba-plans/{plan_id}/cancel")
def cancel_plan(plan_id: str, db: DB, user: Actor):
    _require_any(user, "stock", "purchase")
    plan = _source_plan(db, user, plan_id, "draft", "submitted", "rejected", "approved")
    if plan.status == "approved":
        for item in plan.items:
            service.release_reserved_stock(
                db, user=user, sku_id=item.sku_id, warehouse_id=plan.from_warehouse_id,
                qty=item.planned_qty, ref_type="fba_plan", ref_id=plan.plan_no,
                request_key=f"fba-cancel:{plan.id}:{item.id}",
            )
    if plan.id.startswith("arr-"):
        receipt_id = plan.id[4:].rsplit("-", 1)[0]
        followup = db.scalar(select(HandoffTodo).where(HandoffTodo.ref_type == "a12_receipt",
            HandoffTodo.ref_id == receipt_id).with_for_update())
        if followup:
            followup.status, followup.is_read, followup.resolved_at = "open", False, None
    plan.status = "cancelled"
    _close_todos(db, plan.plan_no, ref_type="fba_plan")
    return _save_plan(db, plan)


@router.post("/fba-plans/{plan_id}/ship")
def ship_plan(plan_id: str, db: DB, user: Actor):
    user.require_action("stock")
    plan = _source_plan(db, user, plan_id, "approved")
    _validate_fba_route(db, plan)
    plan.shipment_no = f"FBA-INB-{uuid4().hex[:12].upper()}"
    # Shipment 只有一个 SKU。首行使用主货件号，其余行沿用相同跟踪号。
    for index, item in enumerate(plan.items, start=1):
        service.ship_fba_transfer(
            db, user=user, sku_id=item.sku_id, from_warehouse_id=plan.from_warehouse_id,
            to_warehouse_id=plan.to_warehouse_id, qty=item.planned_qty, ref_id=plan.plan_no,
            eta=plan.planned_eta, request_key=f"fba-ship:{plan.id}:{item.id}",
        )
        item.shipped_qty = item.planned_qty
        db.add(Shipment(
            id=uuid4().hex, shipment_type="fba_inbound", warehouse_id=plan.to_warehouse_id,
            shipment_no=plan.shipment_no if index == 1 else f"{plan.shipment_no}-{index}",
            sku_id=item.sku_id, qty=item.shipped_qty, carrier=plan.carrier, tracking_no=plan.shipment_no,
            planned_eta=plan.planned_eta, estimated_eta=plan.planned_eta, status="shipped",
            request_key=f"fba-shipment:{item.id}",
        ))
    plan.status = "shipped"
    for item in plan.items:
        service.refresh_inbound_eta(db, item.sku_id, plan.to_warehouse_id)
    return _save_plan(db, plan)


@router.post("/fba-plans/{plan_id}/receive")
def receive_plan(plan_id: str, body: PlanReceive, db: DB, user: Actor):
    user.require_action("stock")
    plan = _document(db, FbaShipmentPlan, plan_id, FbaShipmentPlan.plan_no)
    user.require_warehouse_access(plan.to_warehouse_id)
    item = next((i for i in plan.items if i.sku_id == body.sku_id), None)
    if not item:
        raise HTTPException(400, "签收 SKU 不在计划中")
    txn = _existing(db, body.request_key)
    replay = txn is not None
    if txn:
        if (txn.txn_type != "receive_fba_transfer" or txn.ref_id != plan.plan_no
                or txn.sku_id != item.sku_id or txn.warehouse_id != plan.to_warehouse_id
                or txn.qty_delta != body.receive_qty):
            raise HTTPException(400, "request_key 已用于其他签收参数")
    else:
        if item.received_qty + body.receive_qty > item.shipped_qty:
            raise HTTPException(400, "签收数量超过在途待收数量")
        if plan.status not in ("shipped", "partially_received"):
            raise HTTPException(400, "当前计划状态不允许签收")
        _validate_fba_route(db, plan)
        txn, _, replay = service.receive_fba_transfer(
            db, user=user, sku_id=item.sku_id, to_warehouse_id=plan.to_warehouse_id,
            qty=body.receive_qty, ref_id=plan.plan_no, request_key=body.request_key,
        )
        if not replay:
            item.received_qty += body.receive_qty
            complete = all(i.received_qty == i.shipped_qty for i in plan.items)
            plan.status = "received" if complete else "partially_received"
            if item.received_qty == item.shipped_qty:
                keys = [f"fba-shipment:{item.id}"]
                for shipment in db.scalars(select(Shipment).where(
                    Shipment.sku_id == item.sku_id,
                    (Shipment.shipment_no == plan.shipment_no) | Shipment.request_key.in_(keys)
                )):
                    shipment.status = "delivered"
                service.refresh_inbound_eta(db, item.sku_id, plan.to_warehouse_id)
        db.commit()
    return {"demo": True, "idempotent_replay": replay, "plan_status": plan.status,
            "plan_no": plan.plan_no, "shipment_no": plan.shipment_no, "txn_no": txn.txn_no,
            "item_received_qty": item.received_qty, "item_remaining_qty": item.shipped_qty - item.received_qty}


class StocktakeCreate(BaseModel):
    warehouse_id: str
    note: Note = ""


class CountLine(BaseModel):
    sku_id: str
    counted_on_hand: Qty


class StocktakeCount(BaseModel):
    items: list[CountLine] = Field(min_length=1)


@router.get("/stocktakes")
def list_stocktakes(db: DB, user: Actor):
    stmt = select(StocktakeSnapshot).options(selectinload(StocktakeSnapshot.items))
    codes = ops.sku_codes(db)
    return {"demo": True, "items": [
        ops.stocktake_row(snap, codes) for snap in db.scalars(stmt.order_by(StocktakeSnapshot.created_at.desc()))
        if user.can_access_warehouse(snap.warehouse_id)
    ]}


def _save_snapshot(db, snap):
    db.commit()
    return {"demo": True, "stocktake_id": snap.id, **ops.stocktake_row(snap, ops.sku_codes(db))}


@router.post("/stocktakes")
def create_stocktake(body: StocktakeCreate, db: DB, user: Actor):
    user.require_action("stock")
    user.require_warehouse_access(body.warehouse_id)
    if not db.get(Warehouse, body.warehouse_id):
        raise HTTPException(404, "仓库不存在")
    rows = db.scalars(select(InventoryBalance).where(InventoryBalance.warehouse_id == body.warehouse_id))
    snap = StocktakeSnapshot(
        id=uuid4().hex, stocktake_no=f"STK-{uuid4().hex[:12].upper()}", warehouse_id=body.warehouse_id,
        status="draft", created_by=user.user_id, note=body.note,
        items=[StocktakeItem(id=uuid4().hex, sku_id=b.sku_id, book_on_hand=b.on_hand) for b in rows],
    )
    db.add(snap)
    return _save_snapshot(db, snap)


def _open_snapshot(db, user, stocktake_id):
    user.require_action("stock")
    snap = _document(db, StocktakeSnapshot, stocktake_id, StocktakeSnapshot.stocktake_no)
    user.require_warehouse_access(snap.warehouse_id)
    if snap.status == "posted":
        raise HTTPException(400, "盘点已经过账")
    return snap


def _complete_count(snap):
    return bool(snap.items) and all(item.counted_on_hand is not None for item in snap.items)


@router.post("/stocktakes/{stocktake_id}/count")
def count_stocktake(stocktake_id: str, body: StocktakeCount, db: DB, user: Actor):
    snap = _open_snapshot(db, user, stocktake_id)
    lines = {i.sku_id: i for i in snap.items}
    for count in body.items:
        item = lines.pop(count.sku_id, None)
        if not item:
            raise HTTPException(400, "SKU 重复或不在盘点快照中")
        item.counted_on_hand = count.counted_on_hand
        item.variance_qty = count.counted_on_hand - item.book_on_hand
    # A partial count is a saved draft. Zero is an explicit count, not a missing one.
    snap.status = "counted" if _complete_count(snap) else "draft"
    return _save_snapshot(db, snap)


@router.post("/stocktakes/{stocktake_id}/post")
def post_stocktake(stocktake_id: str, db: DB, user: Actor):
    snap = _open_snapshot(db, user, stocktake_id)
    if snap.status != "counted" or not _complete_count(snap):
        raise HTTPException(400, "请先录入全部明细的实盘数量，未盘完不可过账")
    for item in snap.items:
        if item.variance_qty:
            txn, _, _ = service.post_stocktake_adjustment(
                db, user=user, sku_id=item.sku_id, warehouse_id=snap.warehouse_id,
                variance_qty=item.variance_qty, ref_id=snap.stocktake_no,
                request_key=f"stk:{snap.id}:{item.id}", note=snap.note,
            )
            item.adjustment_txn_no = txn.txn_no
    snap.status, snap.posted_by, snap.posted_at = "posted", user.user_id, utcnow()
    return _save_snapshot(db, snap)


@router.get("/logistics-overview")
def logistics_overview(db: DB, user: Actor):
    shipments = ops.shipments(db, user)
    if user.can_access_module("logistics"):
        ops.attach_tracking(db, shipments)
    _, balances = ops.balances(db, user)
    return {"demo": True, "as_of": ops.DEMO_DATE, "pending_plans": ops.plans(db, user, pending=True),
            "shipments": shipments, "eta_vs_stockout_chart": ops.eta_chart(shipments, balances),
            "pending_rma_parcels": [r for r in ops.pending_returns(db, user) if r["remaining_qty"] > 0]}


def _require_money(user):
    if not user.can_view_money:
        raise HTTPException(403, "仓库岗位无权查看物流费用账单")


def _bill_row(bill):
    return {
        "id": bill.id, "bill_no": bill.bill_no, "store_id": bill.store_id,
        "marketplace": bill.marketplace, "shipment_ref": bill.shipment_ref, "sku_code": bill.sku_code,
        "qty": bill.qty, "carrier": bill.carrier, "channel_code": bill.channel_code,
        "currency": bill.currency, "base_amount": float(bill.base_amount),
        "inspection_fee": float(bill.inspection_fee), "total_amount": float(bill.total_amount),
        "quote_amount": float(bill.quote_amount), "status": bill.status, "note": bill.note,
        "created_at": bill.created_at, "booked_at": bill.booked_at,
    }


@router.get("/freight-bills")
def freight_bills(db: DB, user: Actor):
    _require_money(user)
    return {"demo": True, "items": [
        _bill_row(b) for b in db.scalars(select(FreightBill)) if user.can_access_store(b.store_id)
    ]}


@router.post("/freight-bills/{bill_id}/confirm")
def confirm_freight(bill_id: str, db: DB, user: Actor):
    _require_money(user)
    user.require_action("refund")
    user.require_roles(("finance", "admin"))
    bill = _document(db, FreightBill, bill_id, FreightBill.bill_no)
    user.require_store_access(bill.store_id)
    replay = bill.status == "booked"
    if not replay:
        if bill.status not in ("pending_approval", "approved_pending_book"):
            raise HTTPException(400, "当前账单状态不可入账")
        bill.status, bill.booked_at = "booked", utcnow()
        record_cash_entry(
            db, user=user, direction="outflow", category="freight_payment", amount=bill.total_amount,
            currency=bill.currency, ref_type="freight_bill", ref_id=bill.bill_no,
            store_id=bill.store_id, counterparty=bill.carrier, note=bill.note,
        )
        _close_todos(db, bill.bill_no)
        write_audit_log(db, user_id=user.user_id, action="inventory.confirm_freight_bill",
                        resource_type="freight_bill", resource_id=bill.bill_no,
                        detail=f"确认物流费用 {bill.total_amount} {bill.currency}")
        db.commit()
    return {"demo": True, "idempotent_replay": replay, **_bill_row(bill)}


class TrackingInput(Change):
    sequence: int = Field(strict=True, ge=0)
    stage: Literal["已揽收", "干线起运", "目的港清关", "查验延误", "预约派送", "已到达目的仓", "异常更新"]
    detail: str = Field(min_length=1, max_length=255)
    eta: date | None = None
    exception: Literal["无异常", "目的港清关查验", "港口拥堵滞留", "预约派送排队", "航司甩柜顺延", "短收待核对"] = "无异常"
    owner: str = Field(default="物流专员", min_length=1, max_length=64)


@router.post("/shipments/{shipment_id}/tracking")
def record_tracking(shipment_id: str, data: TrackingInput, db: DB, user: Actor):
    user.require_module_access("logistics")
    user.require_roles(ops.TRACKING_ROLES)
    shipment = _document(db, Shipment, shipment_id, Shipment.shipment_no)
    user.require_warehouse_access(shipment.warehouse_id)
    fields = change_fields(user, data, shipment.id, "ND")
    old = replay(db, TrackingNode, fields)
    if old:
        return ops.node_row(old)
    if not ops.tracking_open(shipment):
        raise HTTPException(409, "仅在途头程货件可以录入轨迹")
    last = db.scalar(select(func.max(TrackingNode.sequence)).where(TrackingNode.shipment_id == shipment.id)) or 0
    if last != data.sequence:
        raise HTTPException(409, "货件轨迹已变更，请刷新后核对最新节点")
    if data.eta:
        if (ops.DEMO_DATE - data.eta).days > 30:
            raise HTTPException(422, "请核对预计到货日期，不能早于演示日 30 天以上")
        if not shipment.planned_eta:
            shipment.planned_eta = data.eta
        shipment.estimated_eta = data.eta
        shipment.status = "delayed" if data.eta > shipment.planned_eta else "shipped"
        service.refresh_inbound_eta(db, shipment.sku_id, shipment.warehouse_id)
    exception = data.exception
    if data.stage == "查验延误" and exception == "无异常":
        exception = "目的港清关查验"
    row = TrackingNode(**fields, shipment_id=shipment.id, sequence=last+1,
                       stage=data.stage, detail=data.detail, eta=shipment.estimated_eta,
                       exception=exception, owner=data.owner)
    # 到仓只记录承运状态。签收及库存过账仍走 receive_plan。
    return ops.node_row(commit_change(db, row, "logistics.tracking.add", shipment.shipment_no, fields))


Fee = Annotated[Decimal, Field(ge=0, decimal_places=2, max_digits=12)]


class CarrierInvoice(Change):
    shipment_id: str
    bill_no: str = Field(min_length=1, max_length=64)
    currency: Literal["USD", "GBP"]
    weight: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    quote: Fee
    base: Fee
    fuel: Fee
    inspection: Fee
    other: Fee
    note: str = Field(default="", max_length=255)


@router.post("/freight-bills")
def register_invoice(data: CarrierInvoice, db: DB, user: Actor):
    user.require_module_access("logistics")
    user.require_roles(["admin", "finance"])
    _require_money(user)
    s = _document(db, Shipment, data.shipment_id, Shipment.shipment_no)
    user.require_warehouse_access(s.warehouse_id)
    if s.shipment_type != "fba_inbound":
        raise HTTPException(422, "请选择头程货件")
    site = FBA_SETTLEMENT_STORES.get(s.warehouse_id)
    if not site:
        raise HTTPException(422, "目的仓未绑定结算站点")
    user.require_store_access(site)
    store = db.get(Store, site)
    if data.currency != store.currency:
        raise HTTPException(422, "账单币种与货件站点不一致")
    bill_no = data.bill_no.upper()
    pk = "bill-" + sha256(data.request_key.encode()).hexdigest()[:32]
    if (db.get(FreightBill, pk) or db.scalar(select(FreightBill.id).where(FreightBill.bill_no == bill_no))
            or db.scalar(select(HandoffTodo.id).where(HandoffTodo.ref_id == bill_no))):
        raise HTTPException(409, "账单号或 request_key 已登记，请核对原账单")
    total = data.base + data.inspection + data.fuel + data.other
    if total <= 0 or total >= 10**10 or data.quote <= 0:
        raise HTTPException(422, "请核对有效报价与账单总金额")
    reference = db.scalar(select(FreightBill).where(FreightBill.shipment_ref == s.shipment_no,
                                                    FreightBill.store_id == site))
    if reference and reference.quote_amount != data.quote:
        raise HTTPException(409, "报价与货件关联渠道不符，请刷新核对")
    plan = db.scalar(select(FbaShipmentPlan).where(FbaShipmentPlan.shipment_no == s.tracking_no))
    channel = reference.channel_code if reference else (plan.channel_code if plan else "手工核价")
    row = FreightBill(id=pk, bill_no=bill_no, store_id=site, marketplace=store.marketplace,
                      shipment_ref=s.shipment_no, sku_code=db.get(SKU, s.sku_id).sku_code, qty=s.qty,
                      carrier=s.carrier, channel_code=channel, currency=store.currency,
                      base_amount=data.base, inspection_fee=data.inspection, total_amount=total,
                      quote_amount=data.quote, status="pending_approval",
                      note=f"{data.weight} kg · 燃油/清关 {data.fuel} · 其他 {data.other} · {data.note}")
    db.add(row)
    create_handoff_todo(db, title="承运商账单待复核 " + bill_no, target_role="finance",
                        target_module="logistics", target_tab="bills", ref_id=bill_no,
                        store_id=site, source_role=user.role, source_user_id=user.user_id)
    write_audit_log(db, user_id=user.user_id, action="inventory.register_freight_bill",
                    resource_type="freight_bill", resource_id=bill_no,
                    detail=f"{s.shipment_no} 送审 {total} {store.currency}")
    db.commit()
    return _bill_row(row)
