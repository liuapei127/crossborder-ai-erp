"""Sales pick records live in the same transaction as the shipment and stock posting.

A server-written, versioned event is keyed by the outbound transaction. Its digest on
the transaction binds the order line, shipment and exact picks without a DDL change.
"""
from datetime import date
from hashlib import sha256
import json
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.core.audit import write_audit_log
from app.models.entities import (
    AuditLog, InventoryBalance, InventoryBatch as Batch, InventoryTransaction as Tx,
    PurchaseOrder as PO, PurchaseOrderItem as Line, PurchaseReceipt as Receipt,
    PurchaseReceiptItem as QC, Supplier, utcnow,
)

ACTION = "inventory.sales_pick.v1"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class BatchQuantity(Strict):
    batch_no: str = Field(min_length=1, max_length=64)
    qty: int = Field(gt=0, le=2147483647)


Serial = Annotated[str, Field(min_length=4, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")]


def cycle_key(digest, inbound_id=None):
    # Preserve the v3 index for the first sale. A subsequent sale consumes one receipt once.
    if not inbound_id:
        return digest
    return sha256(f"resale-v1|{digest}|{inbound_id}".encode()).hexdigest()


def serial_hash(sku_id, number):
    return sha256(f"unit-v1|{sku_id}|{number}".encode()).hexdigest()


class Pick(BatchQuantity):
    resale_qty: int | None = Field(None, ge=0, le=200)
    serial_numbers: list[Serial] = Field(default_factory=list, max_length=200)

    def hashes(self, sku_id):
        return sorted(serial_hash(sku_id, n) for n in self.serial_numbers)


class Allocation(BatchQuantity):
    # Per-unit predecessor is a verified return intake, not another procurement.
    returned_from: dict[str, str] = Field(default_factory=dict, max_length=200)
    serial_hashes: list[str] = Field(default_factory=list, max_length=200)
    batch_id: str
    receipt_id: str
    po_id: str
    inbound_id: str
    supplier_id: str
    before: int
    after: int = Field(ge=0)


class Manifest(Strict):
    order_id: str
    line_id: str
    shipment_id: str
    txn_id: str
    warehouse_id: str
    sku_id: str
    qty: int = Field(gt=0)
    unbatched_qty: int = Field(ge=0)
    batches: list[Allocation] = Field(max_length=32)

    @model_validator(mode="after")
    def reconcile(self):
        if self.unbatched_qty + sum(b.qty for b in self.batches) != self.qty:
            raise ValueError("分配总数不符")
        if len({b.batch_id for b in self.batches}) != len(self.batches):
            raise ValueError("批次重复")
        if any(not set(b.returned_from).issubset(b.serial_hashes) or
               b.before - b.after != b.qty - len(b.returned_from) for b in self.batches):
            raise ValueError("批次结余不符")
        tokens = [token for b in self.batches for token in b.serial_hashes]
        if len(tokens) > 200 or len(set(tokens)) != len(tokens) or any(
                b.serial_hashes and len(b.serial_hashes) != b.qty for b in self.batches):
            raise ValueError("序列号重复或数量不符")
        return self


def stock(db, user, sku_id, warehouse_id, *, lock=False):
    user.require_module_access("sales")
    user.require_action("ops")
    user.require_warehouse_access(warehouse_id)
    balance_stmt = select(InventoryBalance).where(
        InventoryBalance.sku_id == sku_id, InventoryBalance.warehouse_id == warehouse_id)
    batches = select(Batch).where(Batch.sku_id == sku_id, Batch.warehouse_id == warehouse_id,
                                   Batch.qty_remaining > 0).order_by(Batch.id)
    if lock:
        balance_stmt = balance_stmt.with_for_update().execution_options(populate_existing=True)
        batches = batches.with_for_update().execution_options(populate_existing=True)
    balance = db.scalar(balance_stmt)
    rows = db.scalars(batches).all()
    available = balance.available if balance else 0
    good = balance.on_hand - balance.damaged - balance.inspection_hold if balance else 0
    from . import resale
    returned, protected = resale.available(db, user, sku_id, warehouse_id)
    unbatched = good - sum(b.qty_remaining for b in rows) - protected
    extra = returned.keys() - {b.id for b in rows}
    if extra:
        rows.extend(db.scalars(select(Batch).where(Batch.id.in_(extra), Batch.sku_id == sku_id)))
    if unbatched < 0 or any(b.qty_remaining > b.qty_received for b in rows):
        raise ValueError("批次余量与良品库存不符，请仓库复盘出入库凭证")
    return rows, available, min(available, unbatched), returned


def options(db, user, item, warehouse_id):
    rows, available, unbatched, returned = stock(db, user, item.sku_id, warehouse_id)
    return dict(demo=True, available=available, unbatched_available=unbatched,
                items=[dict(batch_no=b.batch_no, remaining=b.qty_remaining if b.warehouse_id == warehouse_id else 0,
                            received_date=b.received_date,
                            **({"resale_available":len(returned[b.id])} if b.id in returned else {}))
                       for b in sorted(rows, key=lambda r: (r.received_date, r.batch_no))])


def provenance(db, user, batch, at=None):
    """Require a single posted receipt line and its good-stock transaction."""
    user.require_warehouse_access(batch.warehouse_id)
    stmt = select(Receipt, QC, PO, Supplier, Tx).select_from(Receipt).join(
        QC, QC.receipt_id == Receipt.id).join(Line, Line.id == QC.po_item_id).join(
        PO, PO.id == Line.po_id).join(Supplier, Supplier.id == PO.supplier_id).join(
        Tx, Tx.request_key == Receipt.request_key + ":passed").where(
            Receipt.id == batch.receipt_id, Receipt.po_id == batch.po_id, PO.id == batch.po_id,
            Receipt.warehouse_id == batch.warehouse_id, PO.warehouse_id == batch.warehouse_id,
            Receipt.status == "posted", QC.sku_id == batch.sku_id, Line.sku_id == batch.sku_id,
            QC.passed_qty == batch.qty_received, QC.passed_qty > 0, QC.damaged_qty >= 0, QC.hold_qty >= 0,
            QC.received_qty == QC.passed_qty + QC.damaged_qty + QC.hold_qty,
            Tx.sku_id == batch.sku_id, Tx.warehouse_id == batch.warehouse_id, Tx.ref_type == "purchase_order",
            Tx.ref_id == PO.po_no, Tx.txn_type == "purchase_inbound", Tx.qty_delta == QC.passed_qty)
    if at:
        stmt = stmt.where(Receipt.received_at <= at, Tx.created_at <= at)
    matches = db.execute(stmt.limit(2)).all()
    if len(matches) == 1:
        receipt, qc, po, supplier, inbound = matches[0]
        try:
            nos = json.loads(qc.inventory_txn_nos or "[]")
        except ValueError:
            return None
        if isinstance(nos, list) and nos.count(inbound.txn_no) == 1:
            return receipt, qc, po, supplier, inbound
    return None


def prepare(db, user, item, payload):
    rows, available, loose, returned = stock(db, user, item.sku_id, payload.warehouse_id, lock=True)
    lookup = {b.batch_no: b for b in rows}
    picks = payload.batch_allocations
    unbatched = payload.unbatched_qty
    if unbatched is None:
        if rows and not picks:
            raise ValueError("该仓有采购批次，请核对实物批号或明确填写无批号件数")
        unbatched = 0 if picks else payload.ship_qty
    if sum(p.qty for p in picks) + unbatched != payload.ship_qty:
        raise ValueError("采购批次与无批号件数合计必须等于本次发货数量")
    if len({p.batch_no for p in picks}) != len(picks):
        raise ValueError("同一采购批次请合并填写")
    numbers = [n for p in picks for n in p.serial_numbers]
    if len(numbers) > 200 or len(numbers) != len(set(numbers)):
        raise ValueError("一次最多登记 200 件序列号，且不能重复")
    if any(p.serial_numbers and len(p.serial_numbers) != p.qty for p in picks):
        raise ValueError("登记序列号的批次须逐件录入，数量必须与该批出库数一致")
    if unbatched > loose and (rows or unbatched <= available):
        raise ValueError("无批号库存不足，不能占用已登记的采购批次")
    result = []
    for pick in sorted(picks, key=lambda p: p.batch_no):
        batch = lookup.get(pick.batch_no)
        sources = returned.get(batch.id, {}) if batch else {}
        hashes = pick.hashes(item.sku_id)
        reuse = {h:sources[h] for h in hashes if h in sources}
        if pick.resale_qty is not None and pick.resale_qty != len(reuse):
            raise ValueError("复售数量与本仓已核验的退回序列号不一致，请核对实物")
        fresh = pick.qty - len(reuse)
        if (not batch or batch.received_date > date.today() or batch.qty_remaining < fresh
                or (fresh and batch.warehouse_id != payload.warehouse_id)):
            raise ValueError("批次不属于当前仓库和商品、尚未入库或剩余数量不足，请刷新")
        origin = provenance(db, user, batch, utcnow())
        if not origin:
            raise ValueError("批次收货质检或良品入库流水不符，请仓库复核")
        receipt, _, po, supplier, inbound = origin
        result.append(Allocation(batch_no=pick.batch_no, qty=pick.qty, serial_hashes=hashes,
            returned_from=reuse,
            batch_id=batch.id, receipt_id=receipt.id,
            po_id=po.id, supplier_id=supplier.id, inbound_id=inbound.id,
            before=batch.qty_remaining, after=batch.qty_remaining-fresh))
    return result, unbatched


def record(db, user, item, ship, txn, picks, unbatched):
    user.require_warehouse_access(ship.warehouse_id)
    data = Manifest(order_id=ship.order_id, line_id=item.id, shipment_id=ship.id, txn_id=txn.id,
                    warehouse_id=ship.warehouse_id, sku_id=item.sku_id, qty=ship.qty,
                    unbatched_qty=unbatched, batches=picks)
    for pick in picks:
        batch = db.get(Batch, pick.batch_id)
        if batch.qty_remaining != pick.before:
            raise ValueError("批次余量已变更，请刷新重试")
        if pick.before != pick.after:
            batch.qty_remaining = pick.after
        # A unique primary key also guards simultaneous scans in different warehouses.
        for digest in pick.serial_hashes:
            register_serial(db, user, txn, cycle_key(digest, pick.returned_from.get(digest)), "ship")
    detail = data.model_dump_json()
    txn.request_fingerprint = sha256(detail.encode()).hexdigest()
    write_audit_log(db, user_id=user.user_id, action=ACTION, resource_type=Tx.__tablename__,
                    resource_id=txn.id, detail=detail)
    return data


def register_serial(db, user, txn, digest, phase):
    event = write_audit_log(db, user_id=user.user_id, action="inventory.serial."+phase,
                            resource_type=Tx.__tablename__, resource_id=txn.id, detail=digest)
    event.id = phase + "-" + digest[:32]


def serial_events(db, phase, digests):
    ids = {phase + "-" + value[:32] for value in digests if value}
    if not ids:
        return {}
    return {event.detail: event for event in db.scalars(select(AuditLog).where(
        AuditLog.id.in_(ids), AuditLog.action == "inventory.serial."+phase,
        AuditLog.resource_type == Tx.__tablename__, AuditLog.result == "success"))}


def check_serial(events, txn, digest, phase):
    event = events.get(digest)
    if not event or (event.id, event.resource_id, event.user_id) != (
            phase+"-"+digest[:32], txn.id, txn.operator_id):
        raise ValueError("序列号与库存凭证不一致")


def read(db, user, ship, txn):
    user.require_warehouse_access(ship.warehouse_id)
    events = db.scalars(select(AuditLog).where(AuditLog.resource_id == txn.id,
        AuditLog.action == ACTION, AuditLog.resource_type == Tx.__tablename__).limit(2)).all()
    if not events and not txn.request_fingerprint:
        return None  # Historical shipment; no ERP allocation existed.
    if len(events) != 1 or events[0].result != "success" or events[0].user_id != txn.operator_id:
        raise ValueError("分配凭证缺失或重复")
    detail = events[0].detail or ""
    if txn.request_fingerprint != sha256(detail.encode()).hexdigest():
        raise ValueError("分配指纹不符")
    data = Manifest.model_validate_json(detail)
    actual = (ship.id, ship.order_id, ship.warehouse_id, ship.sku_id, ship.qty, txn.id)
    if (data.shipment_id, data.order_id, data.warehouse_id, data.sku_id, data.qty, data.txn_id) != actual:
        raise ValueError("配货凭证与运单不符")
    if (txn.warehouse_id, txn.sku_id, -txn.qty_delta, txn.request_key) != actual[2:5] + (ship.request_key,):
        raise ValueError("配货凭证与库存流水不符")
    return data


def public_picks(data):
    return dict(batch_allocations=[dict(batch_no=p.batch_no, qty=p.qty,
                **({"resale_qty":len(p.returned_from)} if p.returned_from else {})) for p in data.batches],
                unbatched_qty=data.unbatched_qty)


def replay(db, user, order, item, ship, payload):
    txn = db.scalar(select(Tx).where(Tx.request_key == ship.request_key, Tx.ref_type == "sales_order",
                                    Tx.ref_id == order.order_no, Tx.txn_type == "sales_outbound"))
    if not txn:
        raise ValueError("历史运单缺少销售出库凭证")
    data = read(db, user, ship, txn)
    if data is None:
        if payload.batch_allocations or payload.unbatched_qty is not None:
            raise ValueError("不可通过重试为历史运单补录批次")
        return {}
    expected = sorted((p.batch_no, p.qty, p.serial_hashes) for p in data.batches)
    received = sorted((p.batch_no, p.qty, p.hashes(item.sku_id)) for p in payload.batch_allocations)
    loose = payload.unbatched_qty
    if loose is None:
        loose = 0 if received else payload.ship_qty
    original = {p.batch_no:len(p.returned_from) for p in data.batches}
    if any(p.resale_qty is not None and p.resale_qty != original.get(p.batch_no) for p in payload.batch_allocations):
        raise ValueError("发货幂等键的复售件数已变化")
    if data.line_id != item.id or expected != received or loose != data.unbatched_qty:
        raise ValueError("发货幂等键对应的明细行或批次分配已变化")
    return dict(inventory_txn_no=txn.txn_no, **public_picks(data))
