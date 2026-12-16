"""Derive sellable serialized stock from immutable receipt / sale pairs.

The initial sale consumes purchase stock. Every subsequent sale consumes one
distinct QC receipt. Its serial event is the unique claim on that receipt.
"""
from collections import defaultdict
from hashlib import sha256
import json

from sqlalchemy import select

from app.domains.inventory import outbound_lots as lots, return_units as units
from app.models.entities import (
    AuditLog, InventoryBatch as Batch, InventoryTransaction as Tx,
    ReturnOrder, SalesOrder, SalesOrderItem, Shipment,
)


def cleared_holds(db, user, ret):
    """Existing reviews have aggregate counts. Only an all-good final disposition is unambiguous."""
    user.require_store_access(ret.store_id)
    user.require_warehouse_access(ret.warehouse_id)
    if ret.hold_qty or ret.received_qty != ret.requested_qty or ret.status not in ("received", "closed"):
        return []
    rows = db.scalars(select(Tx).where(
        Tx.sku_id == ret.sku_id, Tx.warehouse_id == ret.warehouse_id,
        Tx.ref_type == "return_order", Tx.ref_id == ret.return_no)).all()
    held = [t for t in rows if t.txn_type == "purchase_inbound" and t.request_key.endswith(":hold")]
    releases = [t for t in rows if t.txn_type == "release_inspection_hold"]
    if not held or not releases:
        return []
    qty = sum(t.qty_delta for t in held)
    if (sum(t.qty_delta for t in rows if t.txn_type == "return_sellable_inbound") + qty != ret.qc_sellable_qty
            or sum(t.qty_delta for t in rows if t.txn_type == "return_damaged_inbound") != ret.qc_damaged_qty):
        return []
    released = 0
    for txn in releases:
        events = db.scalars(select(AuditLog).where(
            AuditLog.resource_id == txn.txn_no, AuditLog.resource_type == "inventory_transaction",
            AuditLog.action == "inventory.release_inspection_hold", AuditLog.result == "success",
            AuditLog.user_id == txn.operator_id).limit(2)).all()
        if len(events)!=1 or not events[0].detail or sha256(events[0].detail.encode()).hexdigest()!=txn.request_fingerprint:
            return []
        try:
            fields = json.loads(events[0].detail)
        except ValueError:
            return []
        if not isinstance(fields, dict):
            return []
        delta = fields.get("inspection_hold")
        if (type(delta) is not int or delta >= 0 or fields.get("damaged") != 0
                or fields.get("operation") != txn.txn_type or fields.get("sku_id") != ret.sku_id
                or fields.get("warehouse_id") != ret.warehouse_id or fields.get("ref_id") != ret.return_no
                or fields.get("ref_type") != "return_order" or txn.qty_delta != 0):
            return []
        released -= delta
    return releases if released == qty and max(t.created_at for t in held) <= max(
        t.created_at for t in releases) else []


class History:
    """One request, scoped to a user. Cache documents, never raw serials."""
    def __init__(self, db, user):
        self.db, self.user = db, user
        self.receipts = {}
        self.dispatches = {}
        self.releases = {}

    def receipt(self, txn_id):
        if txn_id in self.receipts:
            return self.receipts[txn_id]
        txn = self.db.get(Tx, txn_id)
        if not txn or txn.txn_type not in ("return_sellable_inbound","purchase_inbound") or txn.ref_type != "return_order":
            raise ValueError("缺少良品入库流水")
        self.user.require_warehouse_access(txn.warehouse_id)
        ret = self.db.scalar(select(ReturnOrder).where(ReturnOrder.return_no == txn.ref_id))
        if not ret:
            raise ValueError("缺少退货单")
        self.user.require_store_access(ret.store_id)
        if (ret.status not in ("received", "closed") or not 0 < ret.received_qty <= ret.requested_qty
                or ret.received_qty != ret.qc_sellable_qty + ret.qc_damaged_qty + (ret.hold_qty or 0)
                or ret.qc_sellable_qty < txn.qty_delta):
            raise ValueError("良品数量或实收状态不符")
        releases = []
        if txn.txn_type == "purchase_inbound":
            if ret.id not in self.releases:
                self.releases[ret.id] = cleared_holds(self.db, self.user, ret)
            releases = self.releases[ret.id]
            if not releases:
                raise ValueError("待检件尚未全部核实为良品")
        data = units.inbound(self.db, self.user, ret, txn)
        if not data:
            raise ValueError("缺少逐件质检凭证")
        links = {x.serial_hash:x for x in data.links if x.serial_hash}
        if len(links) != sum(bool(x.serial_hash) for x in data.links):
            raise ValueError("退件标识重复")
        self.receipts[txn_id] = txn, ret, links, releases
        return self.receipts[txn_id]

    def dispatch(self, txn_id):
        if txn_id in self.dispatches:
            return self.dispatches[txn_id]
        txn = self.db.get(Tx, txn_id)
        if not txn or txn.txn_type != "sales_outbound" or txn.ref_type != "sales_order":
            raise ValueError("原出库流水缺失")
        self.user.require_warehouse_access(txn.warehouse_id)
        ship = self.db.scalar(select(Shipment).where(Shipment.request_key == txn.request_key,
            Shipment.shipment_type == "sales_fulfillment", Shipment.status.in_(["shipped","delivered","delayed"])))
        order = self.db.get(SalesOrder, ship.order_id) if ship else None
        if not order or txn.ref_id != order.order_no:
            raise ValueError("原销售单不符")
        self.user.require_store_access(order.store_id)
        manifest = lots.read(self.db, self.user, ship, txn)
        line = self.db.get(SalesOrderItem, manifest.line_id) if manifest else None
        if not line or line.order_id != order.id or line.sku_id != txn.sku_id or line.shipped_qty < ship.qty:
            raise ValueError("原订单行不符")
        tokens = [lots.cycle_key(h, p.returned_from.get(h)) for p in manifest.batches for h in p.serial_hashes]
        events = lots.serial_events(self.db, "ship", tokens)
        self.dispatches[txn_id] = txn, ship, order, {p.batch_id:p for p in manifest.batches}, events
        return self.dispatches[txn_id]

    def follow(self, digest, receipt_id, batch, warehouse_id, before=None):
        """Walk backwards to the initial purchase pick, independent of the latest cycle."""
        seen, numbers = set(), []
        while receipt_id:
            if receipt_id in seen:
                raise ValueError("序列号凭证循环")
            seen.add(receipt_id)
            txn, ret, links, releases = self.receipt(receipt_id)
            if before and any(t.created_at > before for t in releases):
                raise ValueError("复售早于复检")
            numbers.extend(t.txn_no for t in releases)
            link = links.get(digest)
            if (not link or link.batch_id != batch.id or txn.sku_id != batch.sku_id
                    or txn.warehouse_id != warehouse_id or (before and txn.created_at > before)):
                raise ValueError("复售仓库、时序或原批号不一致")
            outgoing, ship, sale, picks, events = self.dispatch(link.outbound_id)
            pick = picks.get(batch.id)
            if (sale.id != ret.order_id or sale.store_id != ret.store_id or outgoing.sku_id != ret.sku_id
                    or max(ship.created_at, outgoing.created_at) > ret.requested_at
                    or not pick or not units.verify_pick(events, outgoing, pick, link)
                    or (batch.batch_no, batch.receipt_id, batch.po_id) != (pick.batch_no, pick.receipt_id, pick.po_id)
                    or not 0 <= batch.qty_remaining <= pick.after <= pick.before <= batch.qty_received):
                raise ValueError("原销售凭证与回收凭证不一致")
            numbers.append(txn.txn_no)
            receipt_id = link.previous_receipt
            warehouse_id = outgoing.warehouse_id
            before = min(outgoing.created_at, ship.created_at)
        if not numbers or batch.warehouse_id != warehouse_id:
            raise ValueError("缺少首次出库来源")
        origin = lots.provenance(self.db, self.user, batch, before)
        if not origin or origin[3].id != pick.supplier_id or origin[4].id != pick.inbound_id:
            raise ValueError("首次出库采购凭证冲突")
        return numbers


def available(db, user, sku_id, warehouse_id):
    """Exclude even inaccessible serialized returns from unbatched inventory."""
    user.require_warehouse_access(warehouse_id)
    history = History(db, user)
    stmt = select(Tx).where(
        Tx.warehouse_id == warehouse_id, Tx.sku_id == sku_id, Tx.ref_type == "return_order",
        Tx.txn_type.in_(("return_sellable_inbound", "purchase_inbound")))
    pending = {}
    txns = {units.evidence_id(t.id):t for t in db.scalars(stmt)}
    events = {e.id:e for e in db.scalars(select(AuditLog).where(AuditLog.id.in_(txns.keys())))} if txns else {}
    for event_id, txn in txns.items():
        txn_id, fingerprint = txn.id, txn.request_fingerprint
        event = events.get(event_id)
        if not event and not fingerprint:
            continue
        if not event or not event.detail or sha256(event.detail.encode()).hexdigest() != fingerprint:
            raise ValueError("本仓退件台账不一致，请先复核质检凭证")
        try:
            entry = units.Entry.model_validate_json(event.detail)
        except ValueError as exc:
            raise ValueError("退件凭证格式异常，请先核对流水") from exc
        if txn.txn_type == "purchase_inbound":
            if not user.can_access_store(entry.store_id):
                continue
            try:
                history.receipt(txn_id)
            except (PermissionError, ValueError):
                continue
        for link in entry.links:
            if link.serial_hash:
                key = lots.cycle_key(link.serial_hash, txn_id)
                pending[key] = (entry.store_id, txn_id, link)
    consumed = lots.serial_events(db, "ship", pending)
    result, protected = defaultdict(dict), 0
    for token, (store_id, txn_id, link) in pending.items():
        if token in consumed:
            continue
        protected += 1
        if not user.can_access_store(store_id):
            continue
        batch = db.get(Batch, link.batch_id)
        if not batch or batch.sku_id != sku_id or not user.can_access_warehouse(batch.warehouse_id):
            continue
        try:
            history.follow(link.serial_hash, txn_id, batch, warehouse_id)
        except (ValueError, PermissionError):
            continue  # incomplete evidence remains protected, never loose stock
        result[batch.id][link.serial_hash] = txn_id
    return result, protected
