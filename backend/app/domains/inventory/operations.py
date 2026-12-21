"""仓储台与只读智能体共用的权限范围、库存及物流口径。"""
from datetime import date, datetime, timedelta, timezone
import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.changes import business_time
from app.core.security import UserContext
from . import demand
from app.models.entities import (
    AIActionDraft, SKU, FbaPackingBox, FbaShipmentPlan, FbaShipmentPlanItem, InventoryBalance, InventoryTransaction,
    PurchaseOrder, ReturnOrder, SalesOrder, SalesOrderItem, Shipment, StocktakeSnapshot, TrackingNode, User,
    Warehouse,
)

FBA_SETTLEMENT_STORES = {"wh-fba-us": "store-amz-us", "wh-fba-uk": "store-amz-uk"}
DEFAULT_WAREHOUSE = "wh-sz-cn"
DEMO_DATE = date(2026, 12, 11)
FORMULA = "on_hand - reserved - damaged - inspection_hold"
AGE_BUCKETS = ("0-30", "31-90", "91-180", "180+", "unknown")


def age_bucket(days):
    if days is None:
        return "unknown"
    for limit, bucket in zip((30, 90, 180), AGE_BUCKETS):
        if days <= limit:
            return bucket
    return "180+"


def stock_pool(warehouse):
    if warehouse.warehouse_type == "local_cn":
        return "A_LOCAL"
    return "B_FBA" if warehouse.warehouse_type.startswith("fba_") else "OTHER"


def daily_sales(db: Session, user: UserContext, *, pairs=None, today=None, window=7, store_id=None):
    from app.domains.procurement.service import decision_day

    today = today or decision_day()
    if pairs is None:
        pairs = db.execute(select(InventoryBalance.sku_id, Warehouse).join(Warehouse))
    grouped = {}
    for sku_id, wh in pairs:
        if user.can_access_warehouse(wh.id):
            grouped.setdefault(sku_id, []).append(wh)
    facts = {}
    for sku_id, warehouses in grouped.items():
        for wid, fact in demand.by_warehouse(db, user, sku_id, warehouses, today, window, store_id).items():
            facts[sku_id, wid] = fact
    dates = [date.fromisoformat(x["through"]) for x in facts.values() if x["through"]]
    return min(dates, default=today), facts


def balance_row(bal, sku, wh, daily):
    return {
        "id": bal.id, "sku_id": sku.id, "sku_code": sku.sku_code, "sku_title": sku.title,
        "warehouse_id": wh.id, "warehouse_code": wh.code, "warehouse_name": wh.name,
        "warehouse_type": wh.warehouse_type, "stock_pool": stock_pool(wh),
        "on_hand": bal.on_hand, "reserved": bal.reserved, "inspection_hold": bal.inspection_hold,
        "inbound": bal.inbound, "damaged": bal.damaged, "available": bal.available,
        "available_formula": FORMULA, "avg_age_days": bal.avg_age_days,
        "age_bucket": age_bucket(bal.avg_age_days),
        "inbound_eta": bal.inbound_eta.isoformat() if bal.inbound_eta else None,
        "recent_daily_sales": daily, "cover_days": round(bal.available / daily, 1) if daily else None,
    }


def balances(db: Session, user: UserContext, sku_code=None, warehouse_id=None, *,
             today=None, window=7, store_id=None, physical_only=False, sku_codes=None):
    if warehouse_id:
        user.require_warehouse_access(warehouse_id)
    stmt = select(InventoryBalance, SKU, Warehouse).join(
        SKU, SKU.id == InventoryBalance.sku_id
    ).join(Warehouse, Warehouse.id == InventoryBalance.warehouse_id)
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    if sku_codes is not None:
        stmt = stmt.where(SKU.sku_code.in_(sku_codes))
    if warehouse_id:
        stmt = stmt.where(Warehouse.id == warehouse_id)
    records = [(b, sku, wh) for b, sku, wh in db.execute(stmt) if user.can_access_warehouse(wh.id)]
    if physical_only:
        return today or DEMO_DATE, [balance_row(*row, None) for row in records]
    if records and all(stock_pool(wh) == "A_LOCAL" for _, _, wh in records):
        # Domestic-only queries have no FBA sales cutoff, including when the
        # same SKU is listed in several overseas stores.
        from app.domains.procurement.service import decision_day
        as_of, daily = today or decision_day(), {}
    elif today is None and window == 7 and not store_id and sku_codes is None:
        as_of, daily = daily_sales(db, user)
    else:
        as_of, daily = daily_sales(db, user, pairs=[(sku.id, wh) for _, sku, wh in records],
                                   today=today, window=window, store_id=store_id)
    rows, dates = [], []
    for b, sku, wh in records:
        fact = daily.get((sku.id, wh.id))
        # Older providers publish only a SKU rate. Never apply it to local staging.
        rate = daily.get(sku.id) if stock_pool(wh) == "B_FBA" else None
        if fact:
            rate = fact["rate"] if fact["observed"] == window else None
            if fact["through"]:
                dates.append(date.fromisoformat(fact["through"]))
        row = balance_row(b, sku, wh, float(rate) if rate else None)
        row.update(recent_daily_sales=round(float(rate), 2) if rate else 0,
                   sales_window_days=window, sales_through=fact["through"] if fact else None,
                   demand_qty=fact["qty"] if fact and rate is not None else None,
                   demand_issues=fact["issues"] if fact else [])
        if fact and fact["observed"] < window:
            row["demand_issues"].append("销量样本不足")
        rows.append(row)
    as_of = min(dates, default=as_of)
    return as_of, rows


def transaction_row(txn, sku, wh, operator):
    name = operator.display_name.strip() if operator else ""
    return {
        "id": txn.id, "txn_no": txn.txn_no, "txn_type": txn.txn_type, "qty_delta": txn.qty_delta,
        "sku_id": txn.sku_id, "sku_code": sku.sku_code, "warehouse_id": txn.warehouse_id,
        "warehouse_code": wh.code, "warehouse_name": wh.name, "ref_type": txn.ref_type,
        "ref_id": txn.ref_id, "request_key": txn.request_key, "operator_id": txn.operator_id,
        "operator_name": name if name and name.lower() not in ("undefined", "none") else "系统演示操作员",
        "operator_role": operator.role if operator else "system",
        "note": txn.note, "created_at": txn.created_at.isoformat(),
    }


def transactions(db, user, limit):
    t = InventoryTransaction
    stmt = (select(t, SKU, Warehouse, User).join(SKU, t.sku_id == SKU.id)
            .join(Warehouse, t.warehouse_id == Warehouse.id).outerjoin(User, t.operator_id == User.id))
    if user.role != "admin" and "*" not in user.allowed_warehouse_ids:
        stmt = stmt.where(t.warehouse_id.in_(user.allowed_warehouse_ids))
    return [transaction_row(*row) for row in db.execute(stmt.order_by(t.created_at.desc()).limit(limit))]


def sku_codes(db):
    return dict(db.execute(select(SKU.id, SKU.sku_code)).all())


def pending_orders(db, user, codes):
    stmt = select(PurchaseOrder).options(selectinload(PurchaseOrder.items)).where(
        PurchaseOrder.status.in_(("approved", "partially_received"))
    )
    orders = []
    for po in db.scalars(stmt):
        if not user.can_access_warehouse(po.warehouse_id):
            continue
        lines = []
        for item in po.items:
            if item.ordered_qty <= item.received_qty:
                continue
            line = {"id": item.id, "po_item_id": item.id, "sku_id": item.sku_id,
                    "sku_code": codes[item.sku_id], "ordered_qty": item.ordered_qty,
                    "received_qty": item.received_qty, "remaining_qty": item.ordered_qty - item.received_qty}
            if user.can_view_money and user.can_view_cost:
                line.update(unit_cost=float(item.unit_cost), currency=po.currency)
            lines.append(line)
        if lines:
            orders.append({"id": po.id, "po_no": po.po_no, "warehouse_id": po.warehouse_id,
                           "status": po.status, "expected_date": po.expected_date, "items": lines})
    return orders


def return_row(ret, code):
    return {
        "id": ret.id, "return_no": ret.return_no, "warehouse_id": ret.warehouse_id or DEFAULT_WAREHOUSE,
        "sku_id": ret.sku_id, "sku_code": code, "status": ret.status, "requested_qty": ret.requested_qty,
        "received_qty": ret.received_qty, "remaining_qty": ret.requested_qty - ret.received_qty,
        "qc_sellable_qty": ret.qc_sellable_qty, "qc_damaged_qty": ret.qc_damaged_qty,
        "hold_qty": ret.hold_qty or 0, "qc_by": ret.qc_by, "reason_category": ret.reason_category,
    }


def pending_returns(db, user, sku_code=None, warehouse_id=None, *, sku_codes=None):
    stmt = select(ReturnOrder, SKU.sku_code).join(SKU).where(
        ReturnOrder.status.in_(("authorized", "received")),
        (ReturnOrder.received_qty < ReturnOrder.requested_qty) | (ReturnOrder.hold_qty > 0),
    )
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    if sku_codes is not None:
        stmt = stmt.where(SKU.sku_code.in_(sku_codes))
    if warehouse_id:
        user.require_warehouse_access(warehouse_id)
        stmt = stmt.where(func.coalesce(ReturnOrder.warehouse_id, DEFAULT_WAREHOUSE) == warehouse_id)
    return [return_row(ret, code) for ret, code in db.execute(stmt)
            if user.can_access_warehouse(ret.warehouse_id or DEFAULT_WAREHOUSE)
            and user.can_access_store(ret.store_id)]


def planning_availability(db, plans, user=None):
    sources = {p.from_warehouse_id for p in plans if p.status in ("draft", "submitted", "rejected")
               and (user is None or user.can_access_warehouse(p.from_warehouse_id))}
    available = {key: {} for key in sources}
    if sources:
        for row in db.scalars(select(InventoryBalance).where(InventoryBalance.warehouse_id.in_(sources))):
            available[row.warehouse_id][row.sku_id] = row.available
    return available


def plan_row(plan, codes, boxes=None, available=None):
    stock = (available or {}).get(plan.from_warehouse_id) if plan.status in ("draft", "submitted", "rejected") else None
    return {
        "id": plan.id, "plan_no": plan.plan_no, "status": plan.status, "shipment_no": plan.shipment_no,
        "route_type": "domestic" if plan.from_warehouse_id == DEFAULT_WAREHOUSE else "overseas",
        "from_warehouse_id": plan.from_warehouse_id, "to_warehouse_id": plan.to_warehouse_id,
        "store_id": plan.store_id, "carrier": plan.carrier, "channel_code": plan.channel_code,
        "planned_eta": plan.planned_eta, "created_by": plan.created_by, "approved_by": plan.approved_by,
        "reject_reason": plan.reject_reason, "created_at": plan.created_at, "note": plan.note,
        "packing_boxes": boxes or [],
        "items": [{"id": i.id, "sku_id": i.sku_id, "sku_code": codes[i.sku_id],
                   "shortage_qty": max(0, i.planned_qty - stock.get(i.sku_id, 0)) if stock is not None else None,
                   "planned_qty": i.planned_qty, "shipped_qty": i.shipped_qty,
                   "received_qty": i.received_qty} for i in plan.items],
    }


def transfer_conflict(db, source, sku_id, *, parent_id=None):
    """Check pending work under the SKU lock. Sibling allocations belong to one forecast."""
    plans = db.scalars(select(FbaShipmentPlan).join(FbaShipmentPlanItem).where(
        FbaShipmentPlan.from_warehouse_id == source, FbaShipmentPlanItem.sku_id == sku_id,
        (FbaShipmentPlan.status == "submitted") |
        ((FbaShipmentPlan.status == "draft") &
         (FbaShipmentPlan.id.startswith("a12-") | FbaShipmentPlan.id.startswith("arr-")))))
    for other in plans:
        if not other.id.startswith("a12-"):
            if parent_id:
                return True
            continue
        owner = other.id[4:].rsplit("-", 1)[0]
        if owner == parent_id:
            continue
        if other.status == "submitted":
            return True
        if parent_id:
            draft = db.get(AIActionDraft, owner, populate_existing=True)
            if draft and draft.status == "pending_approval" and (
                    draft.expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc)):
                continue
            return True
    return False


def linked_purchase_ready(db, plan):
    if not plan.id.startswith("a12-"):
        return True
    draft = db.get(AIActionDraft, plan.id[4:].rsplit("-", 1)[0])
    if not draft or draft.status != "executed" or draft.action_type != "create_purchase_order":
        return False
    payload = json.loads(draft.payload_json)
    links = (payload.get("selection") or {}).get("transfer_plans", [])
    return len(plan.items) == 1 and plan.items[0].sku_id == payload["sku_id"] and any(
        link["id"] == plan.id and link["plan_no"] == plan.plan_no and link["store_id"] == plan.store_id
        and link["source"] == plan.from_warehouse_id and link["target"] == plan.to_warehouse_id
        and link["qty"] == plan.items[0].planned_qty for link in links)


def plan_actions(plan, user):
    actions = []
    if user.can_access_warehouse(plan.from_warehouse_id):
        manage = user.can_do_action("stock") or user.can_do_action("purchase")
        final = user.can_do_action("final")
        if plan.status in ("draft", "rejected") and manage:
            actions += ["revise", "submit"]
        if (plan.status == "draft" and (manage or final)) or (plan.status == "submitted" and final):
            actions.append("approve-lock")
        if plan.status in ("draft", "submitted") and final:
            actions.append("reject")
        if plan.status in ("draft", "submitted", "rejected", "approved") and manage:
            actions.append("cancel")
        if plan.status == "approved" and user.can_do_action("stock"):
            actions.append("ship")
    if (plan.status in ("shipped", "partially_received") and user.can_do_action("stock")
            and user.can_access_warehouse(plan.to_warehouse_id)):
        actions.append("receive")
    if plan.id.startswith(("a12-", "arr-")):
        actions = [a for a in actions if a != "revise" and not (
            a == "approve-lock" and plan.status != "submitted")]
    return actions


def plans(db, user, pending=False):
    codes = sku_codes(db)
    stmt = select(FbaShipmentPlan).options(selectinload(FbaShipmentPlan.items))
    if pending:
        stmt = stmt.where(FbaShipmentPlan.status.in_(("draft", "submitted", "rejected", "approved")))
    rows = [p for p in db.scalars(stmt.order_by(FbaShipmentPlan.created_at.desc()))
            if user.can_access_warehouse(p.from_warehouse_id) or user.can_access_warehouse(p.to_warehouse_id)]
    boxes_by_plan: dict[str, list[dict]] = {}
    if rows:
        for b in db.scalars(select(FbaPackingBox).where(FbaPackingBox.plan_id.in_([p.id for p in rows]))):
            boxes_by_plan.setdefault(b.plan_id, []).append({
                "id": b.id, "box_no": b.box_no, "carton_count": b.carton_count,
                "weight_kg": float(b.weight_kg), "length_cm": float(b.length_cm),
                "width_cm": float(b.width_cm), "height_cm": float(b.height_cm),
                "fnsku_labeled": b.fnsku_labeled, "note": b.note,
            })
    available = planning_availability(db, rows, user)
    return [{**plan_row(p, codes, boxes_by_plan.get(p.id, []), available), "actions": plan_actions(p, user) if linked_purchase_ready(db, p) else []}
            for p in rows]


def stocktake_row(snap: StocktakeSnapshot, codes):
    return {
        "id": snap.id, "stocktake_no": snap.stocktake_no, "warehouse_id": snap.warehouse_id,
        "status": snap.status, "created_by": snap.created_by, "posted_by": snap.posted_by,
        "created_at": snap.created_at, "posted_at": snap.posted_at, "note": snap.note,
        "items": [{"id": i.id, "sku_id": i.sku_id, "sku_code": codes[i.sku_id],
                   "book_on_hand": i.book_on_hand, "counted_on_hand": i.counted_on_hand,
                   "variance_qty": i.variance_qty, "adjustment_txn_no": i.adjustment_txn_no}
                  for i in snap.items],
    }


TRACKING_ROLES = ("admin", "warehouse", "buyer", "logistics")


def tracking_open(shipment):
    return shipment.shipment_type == "fba_inbound" and shipment.status in ("shipped", "delayed")


def shipments(db, user, sku_code=None, warehouse_id=None):
    stmt = (select(Shipment, SKU.sku_code, Warehouse).join(SKU, Shipment.sku_id == SKU.id)
            .join(Warehouse, Shipment.warehouse_id == Warehouse.id).order_by(Shipment.created_at.desc()))
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    if warehouse_id:
        user.require_warehouse_access(warehouse_id)
        stmt = stmt.where(Shipment.warehouse_id == warehouse_id)
    stmt = stmt.outerjoin(FbaShipmentPlanItem, Shipment.request_key == "fba-shipment:" + FbaShipmentPlanItem.id)
    stmt = stmt.add_columns(FbaShipmentPlanItem.received_qty)
    return [{
        "can_edit_tracking": (user.can_access_module("logistics") and user.role in TRACKING_ROLES
                              and tracking_open(s)),
        "received_qty": s.qty if s.status == "delivered" else (received or 0),
        "id": s.id, "shipment_no": s.shipment_no, "shipment_type": s.shipment_type,
        "order_id": s.order_id, "warehouse_id": wh.id, "warehouse_code": wh.code,
        "stock_pool": stock_pool(wh), "sku_id": s.sku_id, "sku_code": code,
        "qty": s.qty, "carrier": s.carrier, "tracking_no": s.tracking_no,
        "planned_eta": s.planned_eta.isoformat() if s.planned_eta else None,
        "estimated_eta": s.estimated_eta.isoformat() if s.estimated_eta else None,
        "eta_pending": s.estimated_eta is None,
        "days_until_eta": (s.estimated_eta - DEMO_DATE).days if s.estimated_eta else None,
        "delay_days": (s.estimated_eta - s.planned_eta).days if s.estimated_eta and s.planned_eta else None,
        "status": s.status, "note": "模拟物流追踪与在途 ETA，不代表真实承运商或 Amazon 实仓数据",
    } for s, code, wh, received in db.execute(stmt) if user.can_access_warehouse(wh.id)]


def eta_chart(shipment_rows, inventory, today=DEMO_DATE):
    by_pair = {(r["sku_id"], r["warehouse_id"]): r for r in inventory}
    chart = []
    for s in shipment_rows:
        if s["shipment_type"] != "fba_inbound" or s["status"] == "delivered":
            continue
        balance = by_pair.get((s["sku_id"], s["warehouse_id"]), {})
        eta = date.fromisoformat(s["estimated_eta"]) if s["estimated_eta"] else None
        window = balance.get("sales_window_days", 7)
        rate = balance["demand_qty"] / window if balance.get("demand_qty") else balance.get("recent_daily_sales")
        timing = demand.arrival(today, eta, balance.get("available"), rate)
        chart.append({**s, **timing, "days_until_eta": timing["eta_days"], "cover_days": balance.get("cover_days"),
                      "sales_through": balance.get("sales_through"), "sales_window_days": window,
                      "inbound": balance.get("inbound"), "available": balance.get("available")})
    return chart


def node_row(node):
    return dict(id=node.id, sequence=node.sequence, stage=node.stage, detail=node.detail,
                eta=node.eta, exception=node.exception, owner=node.owner,
                author=node.author, at=business_time(node.created_at))


def attach_tracking(db, rows):
    inbound = {s["id"]: s for s in rows if s["shipment_type"] == "fba_inbound"}
    if not inbound:
        return
    for row in inbound.values():
        row["nodes"] = []
    nodes = db.scalars(select(TrackingNode).where(TrackingNode.shipment_id.in_(inbound))
                       .order_by(TrackingNode.sequence.desc()))
    for node in nodes:
        inbound[node.shipment_id]["nodes"].append(node_row(node))
