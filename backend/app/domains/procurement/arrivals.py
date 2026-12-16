"""Receipt-level transfer suggestions. Only passed goods can make a transfer draft."""
from datetime import timedelta
from math import ceil
from uuid import uuid4

from sqlalchemy import select

from app.core.audit import write_audit_log
from app.domains.inventory.operations import FBA_SETTLEMENT_STORES
from app.domains.system.router import create_handoff_todo
from app.models.entities import (
    FbaShipmentPlan, FbaShipmentPlanItem, HandoffTodo, InventoryBalance, Listing, PurchaseOrder,
    PurchaseReceipt, PurchaseReceiptItem, SKU, Store, Warehouse, utcnow,
)
from . import service
from .decision import digest
from .guards import lock_skus, PlanConflict

KIND = "a12_receipt"


def routes(db, sku_id):
    stores = db.scalars(select(Store).join(Listing).where(
        Listing.sku_id == sku_id, Listing.listing_status == "active", Store.status == "active"
    ).distinct().order_by(Store.id)).all()
    targets = db.scalars(select(Warehouse).join(InventoryBalance).where(
        InventoryBalance.sku_id == sku_id, Warehouse.status == "active").order_by(Warehouse.id)).all()
    return [(s, w) for s in stores for w in targets if w.warehouse_type == f"fba_{s.marketplace.lower()}"
            and FBA_SETTLEMENT_STORES.get(w.id, s.id) == s.id]


def notify_receipt(db, receipt, item, po):
    source = db.get(Warehouse, receipt.warehouse_id)
    if not item.passed_qty or not source or source.warehouse_type != "local_cn":
        return
    mapped = routes(db, item.sku_id)
    if not mapped:
        return
    sku = db.get(SKU, item.sku_id)
    store = mapped[0][0].id if len(mapped) == 1 else None
    create_handoff_todo(db, target_role="buyer", target_module="procurement", target_tab="risk",
        todo_type="transfer_review", ref_type=KIND, ref_id=receipt.id, warehouse_id=source.id, store_id=store,
        title=f"{sku.sku_code} · 到仓良品 {item.passed_qty} 件，复核 FBA 调拨",
        detail=f"{po.po_no} · {receipt.receipt_no} · 待检及次品不进入可调量。")
    db.flush()


def list_arrivals(db, user, *, locked_sku=None):
    """FIFO allocation caps all unconfirmed suggestions by stock and destination shortage."""
    todos = db.scalars(select(HandoffTodo).where(HandoffTodo.ref_type == KIND,
        HandoffTodo.status == "open").order_by(HandoffTodo.created_at, HandoffTodo.id)).all()
    result, remaining, needs = [], {}, {}
    for todo in todos:
        if not user.can_access_warehouse(todo.warehouse_id) or (
                todo.store_id and not user.can_access_store(todo.store_id)):
            continue
        receipt = db.get(PurchaseReceipt, todo.ref_id)
        if not receipt or receipt.status != "posted":
            continue
        line = db.scalar(select(PurchaseReceiptItem).where(PurchaseReceiptItem.receipt_id == receipt.id))
        if not line or not line.passed_qty or (locked_sku and line.sku_id != locked_sku):
            continue
        sku, source = db.get(SKU, line.sku_id), db.get(Warehouse, receipt.warehouse_id)
        mapped = routes(db, sku.id)
        if not any(user.can_access_store(s.id) and user.can_access_warehouse(w.id) for s, w in mapped):
            continue
        row = dict(receipt_id=receipt.id, receipt_no=receipt.receipt_no, po_no=db.get(PurchaseOrder, receipt.po_id).po_no,
                   sku=sku.sku_code, source=source.name, passed=line.passed_qty, hold=line.hold_qty,
                   damaged=line.damaged_qty, qty=0, reason="", target="", target_id=None, store_id=None)
        result.append(row)
        if len(mapped) != 1 or source.status != "active" or sku.status != "active":
            row["reason"] = "仓库、商品或店铺映射需人工核实"
            continue
        store, dest = mapped[0]
        row.update(target=dest.name, target_id=dest.id, store_id=store.id)
        key, target = (source.id, sku.id), (dest.id, sku.id)
        if key not in remaining or target not in needs:
            balances = select(InventoryBalance).where(InventoryBalance.sku_id == sku.id,
                InventoryBalance.warehouse_id.in_([source.id, dest.id])).order_by(InventoryBalance.id)
            if locked_sku:
                balances = balances.with_for_update()
            stock = {b.warehouse_id: b for b in db.scalars(balances.execution_options(populate_existing=True))}
            pending = db.execute(select(FbaShipmentPlan, FbaShipmentPlanItem).join(FbaShipmentPlanItem).where(
                FbaShipmentPlanItem.sku_id == sku.id, FbaShipmentPlan.status.in_(("draft", "submitted", "approved")),
                (FbaShipmentPlan.from_warehouse_id == source.id) | (FbaShipmentPlan.to_warehouse_id == dest.id))).all()
            held = sum(i.planned_qty for p, i in pending if p.from_warehouse_id == source.id and p.status != "approved")
            inbound = sum(i.planned_qty for p, i in pending if p.to_warehouse_id == dest.id and p.status != "approved")
            free = stock[source.id].available if source.id in stock else 0
            remaining.setdefault(key, max(0, free - held))
            plan = service.compute_replenishment_plan(db, sku.sku_code, warehouse_id=dest.id,
                user=user, transit_days=15, store_id=store.id)
            if not plan["daily_sales"] or any("数据已过期" in n or "不符" in n for n in plan["data_limitations"]):
                needs.setdefault(target, 0)
            else:
                # 15 days in transit plus 30 days of target coverage. Production lead time is irrelevant.
                need = ceil(45 * plan["sales_window_qty"] / plan["actual_sample_days"]) + plan["safety_stock"] - plan["total_supply"] - inbound
                needs.setdefault(target, max(0, need))
        qty = min(line.passed_qty, remaining[key], needs[target])
        row.update(qty=qty, available=remaining[key], need=needs[target], source_id=source.id)
        if not qty:
            row["reason"] = "暂无可调缺口，请核对需求、现货与已有调拨"
        remaining[key] -= qty
        needs[target] -= qty
        # Cancellation reopens the todo. A previous confirmation cannot recreate a cancelled draft.
        cancelled = db.scalars(select(FbaShipmentPlan.id).where(
            FbaShipmentPlan.id.startswith(f"arr-{receipt.id}-"), FbaShipmentPlan.status == "cancelled"
        ).order_by(FbaShipmentPlan.id)).all()
        row["version"] = digest([row, service.decision_day().isoformat(), cancelled])
    return result


def confirm(db, user, receipt_id, version):
    user.require_roles(["buyer", "admin"])
    user.require_action("purchase")
    line = db.scalar(select(PurchaseReceiptItem).where(PurchaseReceiptItem.receipt_id == receipt_id))
    if not line:
        raise PlanConflict("找不到可处理的到仓建议")
    lock_skus(db, [line.sku_id])
    todo = db.scalar(select(HandoffTodo).where(HandoffTodo.ref_type == KIND, HandoffTodo.ref_id == receipt_id,
        HandoffTodo.status == "open").with_for_update())
    if not todo:
        raise PlanConflict("到仓建议已处理，请刷新")
    user.require_warehouse_access(todo.warehouse_id)
    if todo.store_id:
        user.require_store_access(todo.store_id)
    row = next((r for r in list_arrivals(db, user, locked_sku=line.sku_id) if r["receipt_id"] == receipt_id), None)
    if not row or not row["qty"] or row["version"] != version:
        raise PlanConflict("到仓建议已变化，请刷新后核对可调量")
    user.require_warehouse_access(row["target_id"])
    user.require_store_access(row["store_id"])
    plan = FbaShipmentPlan(id=f"arr-{receipt_id}-{uuid4().hex[:8]}", plan_no=f"TRF-{uuid4().hex[:12].upper()}",
        from_warehouse_id=row["source_id"], to_warehouse_id=row["target_id"], store_id=row["store_id"],
        carrier="承运商待确认", channel_code="STANDARD", planned_eta=service.decision_day() + timedelta(days=15),
        status="draft", created_by=user.user_id, note=f"Agent 12 到仓跟进 · {row['po_no']} · {row['receipt_no']}",
        items=[FbaShipmentPlanItem(id=uuid4().hex, sku_id=line.sku_id, planned_qty=row["qty"])])
    db.add(plan)
    todo.status, todo.is_read, todo.resolved_at = "done", True, utcnow()
    write_audit_log(db, user_id=user.user_id, action="procurement.arrival_transfer", resource_type="fba_plan",
                    resource_id=plan.plan_no, detail=f"{receipt_id} · {row['qty']} 件")
    db.flush()
    return dict(demo=True, id=plan.id, plan_no=plan.plan_no, qty=row["qty"], status=plan.status)
