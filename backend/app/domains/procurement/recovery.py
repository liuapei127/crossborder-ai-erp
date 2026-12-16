"""Read-only attribution of excess supply to a previously excluded purchase line."""
from collections import Counter
import json

from sqlalchemy import func, select

from app.models.entities import (
    AIActionDraft, PurchaseOrder, PurchaseOrderItem, PurchaseReceipt, PurchaseReceiptItem,
)
from .decision import accessible, digest, prepare


def _passed(db, item_id, *, before=None):
    stmt = (select(func.sum(PurchaseReceiptItem.passed_qty)).join(PurchaseReceipt)
            .where(PurchaseReceiptItem.po_item_id == item_id, PurchaseReceipt.status == "posted"))
    if before is not None:
        stmt = stmt.where(PurchaseReceipt.received_at < before)
    return int(db.scalar(stmt) or 0)


def snapshot(db, plan, *, before=None):
    sources = []
    for event in plan.get("supply_events", []):
        if event["kind"] != "po" or event["reason"] != "已逾期":
            continue
        item_id = event.get("po_item_id")
        if not item_id and before:
            # Older drafts only named the PO. Never guess between two matching lines.
            ids = db.scalars(select(PurchaseOrderItem.id).where(
                PurchaseOrderItem.po_id == event["po_id"], PurchaseOrderItem.sku_id == plan["sku_id"])).all()
            if len(ids) != 1:
                continue
            item_id = ids[0]
        if item_id:
            sources.append(dict(po_id=event["po_id"], po_no=event["ref"], item_id=item_id,
                                qty=event["qty"], eta=event["eta"], passed=_passed(db, item_id, before=before)))
    return sources


def excess(db, user, sku):
    """Recompute within the original scope. Consume each recovered unit at most once."""
    if not user.can_view_cost or not user.can_view_money:
        return
    stmt = (select(PurchaseOrder, PurchaseOrderItem, AIActionDraft)
            .join(PurchaseOrderItem, PurchaseOrderItem.po_id == PurchaseOrder.id)
            .join(AIActionDraft, AIActionDraft.id == PurchaseOrder.source_draft_id)
            .where(PurchaseOrderItem.sku_id == sku.id,
                   PurchaseOrder.status.in_(("approved", "partially_received", "received", "closed")))
            .order_by(PurchaseOrder.created_at, PurchaseOrderItem.id))
    allocated = Counter()
    counted = 0
    for po, line, draft in db.execute(stmt):
        if not user.can_access_warehouse(po.warehouse_id):
            continue
        saved = json.loads(draft.payload_json)
        if (not saved.get("accept_overdue") or saved.get("sku_id") != sku.id
                or not saved.get("scope") or not accessible(user, saved["scope"])):
            continue
        links = saved.get("replacement_sources")
        if links is None:
            links = snapshot(db, saved, before=draft.created_at)
        if not links:
            continue
        try:
            current = prepare(db, user, saved["inputs"], saved["scope"])
        except PermissionError:
            continue
        open_qty = {e["po_item_id"]: e["qty"] for e in current["supply_events"]
                    if e["kind"] == "po" and e["included"]}
        remaining = open_qty.get(line.id, 0)
        replacement = remaining + _passed(db, line.id)
        surplus = current["total_supply"] - current["demand_during_cycle"]
        for src in links:
            if replacement <= 0 or surplus <= counted:
                break
            original = db.get(PurchaseOrder, src["po_id"])
            item = db.get(PurchaseOrderItem, src["item_id"])
            if (not original or not item or item.po_id != original.id or item.sku_id != sku.id
                    or original.status == "cancelled" or original.warehouse_id not in saved["scope"]["warehouses"]):
                continue
            good = max(0, _passed(db, item.id) - src["passed"])
            recovered = min(src["qty"], good + open_qty.get(item.id, 0))
            qty = min(recovered - allocated[item.id], replacement, surplus - counted)
            if qty <= 0:
                continue
            allocated[item.id] += qty
            counted += qty
            replacement -= qty
            amount = line.unit_cost * qty
            advice = (f"先联系供应商，评估减量或延期最多 {min(remaining, qty)} 件，必要时关闭未收余量"
                      if remaining else "替代单已无可减余量，请评估跨仓调拨或调整后续采购")
            version = digest([current["plan_hash"], original.id, po.id, line.id, line.ordered_qty,
                              line.received_qty, str(line.unit_cost), recovered, qty, saved["plan_hash"]])
            yield dict(sku_id=sku.id, version=version, line_id=line.id, remaining=remaining,
                       ordered=line.ordered_qty, due=po.expected_date.isoformat() if po.expected_date else None,
                       multiple=saved.get("packing", {}).get("multiple", 10), original_id=original.id, original_no=original.po_no, replacement_id=po.id,
                       replacement_no=po.po_no, recovered=recovered, qty=qty, currency=po.currency,
                       amount=float(amount), advice=advice)
            remaining = max(0, remaining - qty)
