"""Bind a scanned return parcel and physical units to the original sales picks.
Only warehouse posts create evidence. Agent 09 rechecks the persisted facts.
"""
from collections import Counter
from hashlib import sha256
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy import select

from app.core.audit import write_audit_log
from app.domains.inventory import outbound_lots as lots
from app.models.entities import (
    AuditLog, InventoryBatch, InventoryTransaction as Tx, ReturnOrder, SalesOrder, SalesOrderItem, Shipment,
)

ACTION = "inventory.return_scan.v1"
TRACK = "rma.return.tracking"
KINDS = {"sellable": "return_sellable_inbound", "damaged": "return_damaged_inbound",
         "hold": "purchase_inbound"}  # the existing hold route uses post_inbound


class Unit(lots.Strict):
    bucket: Literal["sellable", "damaged", "hold"]
    batch_no: str | None = Field(None, min_length=1, max_length=64)
    serial_no: lots.Serial | None = None

    @model_validator(mode="after")
    def has_identifier(self):
        if not self.serial_no and not self.batch_no:
            raise ValueError("每件至少需要实物批号或序列号")
        return self


class Scan(lots.Strict):
    tracking_no: str = Field(min_length=1, max_length=80)
    items: list[Unit] = Field(min_length=1, max_length=100)


class Link(lots.Strict):
    outbound_id: str
    batch_id: str
    serial_hash: str | None
    printed_batch: str | None
    previous_receipt: str | None = None

    @property
    def cycle(self):
        return lots.cycle_key(self.serial_hash, self.previous_receipt) if self.serial_hash else None


class Entry(lots.Strict):
    return_id: str
    order_id: str
    sku_id: str
    store_id: str
    warehouse_id: str
    inbound_id: str
    request_key: str
    registration: str
    label_hash: str
    links: list[Link] = Field(min_length=1, max_length=100)


def label(ret, tracking_no):
    return sha256(f"parcel-v1|{ret.id}|{tracking_no}".encode()).hexdigest()


def registration(ret):
    return "parcel_sha256=" + label(ret, ret.return_tracking_no)


def bucket(txn):
    kind = txn.request_key.rsplit(":", 1)[-1]
    if txn.txn_type != KINDS.get(kind):
        raise ValueError("质检流水类型不符")
    return kind


def evidence_id(txn_id):
    return "qc-" + sha256(txn_id.encode()).hexdigest()[:32]


def inbound(db, user, ret, txn):
    user.require_store_access(ret.store_id)
    user.require_warehouse_access(ret.warehouse_id)
    bucket(txn)
    if (txn.ref_type, txn.ref_id, txn.sku_id, txn.warehouse_id) != (
            "return_order", ret.return_no, ret.sku_id, ret.warehouse_id):
        raise ValueError("质检流水与退货单不一致")
    event = db.get(AuditLog, evidence_id(txn.id))
    if not event and not txn.request_fingerprint:
        return None
    if not event or (event.action, event.result, event.resource_type, event.resource_id, event.user_id) != (
            ACTION, "success", ReturnOrder.__tablename__, ret.id, txn.operator_id):
        raise ValueError("退件凭证缺失")
    detail = event.detail or ""
    if sha256(detail.encode()).hexdigest() != txn.request_fingerprint:
        raise ValueError("质检凭证指纹冲突")
    data = Entry.model_validate_json(detail)
    if (data.return_id, data.order_id, data.sku_id, data.store_id, data.warehouse_id,
        data.inbound_id, data.request_key, len(data.links)) != (
            ret.id, ret.order_id, ret.sku_id, ret.store_id, ret.warehouse_id,
            txn.id, txn.request_key, txn.qty_delta):
        raise ValueError("退件凭证与单据不一致")
    anchor = db.get(AuditLog, data.registration)
    if not anchor or (anchor.action, anchor.resource_type, anchor.resource_id, anchor.result, anchor.detail) != (
            TRACK, ReturnOrder.__tablename__, ret.id, "success", "parcel_sha256="+data.label_hash):
        raise ValueError("退件面单登记不一致")
    if not ret.requested_at <= anchor.created_at <= txn.created_at:
        raise ValueError("退件面单时间不一致")
    events = lots.serial_events(db, "back", (x.cycle for x in data.links))
    for link in data.links:
        if link.serial_hash:
            lots.check_serial(events, txn, link.cycle, "back")
    return data


def sources(db, user, ret):
    # Lock the original sale before posting inventory. Different RMAs may share its picks.
    sale = db.scalar(select(SalesOrder).where(SalesOrder.id == ret.order_id,
                     SalesOrder.store_id == ret.store_id).with_for_update())
    if not sale:
        raise ValueError("原销售单不一致")
    lines = dict(db.execute(select(SalesOrderItem.id, SalesOrderItem.shipped_qty).where(
        SalesOrderItem.order_id == sale.id, SalesOrderItem.sku_id == ret.sku_id)).all())
    stmt = select(Shipment, Tx).join(Tx, Tx.request_key == Shipment.request_key).where(
        Shipment.order_id == sale.id, Shipment.sku_id == ret.sku_id,
        Shipment.shipment_type == "sales_fulfillment", Shipment.status.in_(["shipped", "delivered", "delayed"]),
        Shipment.created_at <= ret.requested_at, Tx.created_at <= ret.requested_at,
        Tx.ref_type == "sales_order", Tx.ref_id == sale.order_no, Tx.txn_type == "sales_outbound")
    if user.role != "admin" and "*" not in user.allowed_warehouse_ids:
        stmt = stmt.where(Shipment.warehouse_id.in_(user.allowed_warehouse_ids))
    for ship, txn in db.execute(stmt):
        manifest = lots.read(db, user, ship, txn)
        if manifest and lines.get(manifest.line_id, 0) >= ship.qty:
            for pick in manifest.batches:
                yield txn, pick


def verify_pick(events, txn, pick, link):
    if (link.outbound_id, link.batch_id) != (txn.id, pick.batch_id):
        return False
    if link.printed_batch and link.printed_batch != pick.batch_no:
        return False
    if link.serial_hash:
        if (link.serial_hash not in pick.serial_hashes or
                link.previous_receipt != pick.returned_from.get(link.serial_hash)):
            return False
        lots.check_serial(events, txn, link.cycle, "ship")
    return bool(link.serial_hash or link.printed_batch)


def resolve(db, user, ret, scan, counts):
    if scan is None:
        return None
    user.require_store_access(ret.store_id)
    user.require_warehouse_access(ret.warehouse_id)
    if Counter(i.bucket for i in scan.items) != Counter({k:v for k,v in counts.items() if v}):
        raise HTTPException(400, "逐件结果须与本次质检各项数量完全一致")
    if scan.tracking_no != ret.return_tracking_no or not ret.return_carrier:
        raise HTTPException(409, "面单与当前退货单不符，请先在售后登记并核对退件标签")
    anchor = db.scalar(select(AuditLog).where(
        AuditLog.resource_id == ret.id, AuditLog.resource_type == ReturnOrder.__tablename__,
        AuditLog.action == TRACK, AuditLog.result == "success", AuditLog.detail == registration(ret))
        .order_by(AuditLog.created_at.desc(), AuditLog.id).limit(1))
    if not anchor:
        raise HTTPException(409, "缺少面单登记凭证，请在售后重新登记退件标签")
    try:
        choices = list(sources(db, user, ret))
        used = Counter()
        # Count earlier claims, including label-only candidates, under the sale lock.
        previous = select(ReturnOrder, Tx).join(Tx, Tx.ref_id == ReturnOrder.return_no).where(
            ReturnOrder.store_id == ret.store_id, ReturnOrder.order_id == ret.order_id,
            ReturnOrder.sku_id == ret.sku_id, Tx.ref_type == "return_order", Tx.txn_type.in_(KINDS.values()))
        for prior, txn in db.execute(previous):
            record = inbound(db, user, prior, txn)
            if record:
                used.update((x.outbound_id, x.batch_id) for x in record.links)
        digests = [lots.serial_hash(ret.sku_id, item.serial_no) if item.serial_no else None
                   for item in scan.items]
        # Only read serial indexes for a matching authorized outbound transaction.
        scoped = {lots.cycle_key(h, pick.returned_from.get(h))
                  for _, pick in choices for h in pick.serial_hashes if h in digests}
        shipped = lots.serial_events(db, "ship", scoped)
        returned = lots.serial_events(db, "back", scoped)
        from .resale import History
        history = History(db, user)
        seen = set()
        groups = {k: [] for k in KINDS}
        for unit, digest in zip(scan.items, digests, strict=True):
            hits = [(txn,p) for txn,p in choices if (not digest or digest in p.serial_hashes)
                    and (not unit.batch_no or unit.batch_no == p.batch_no)]
            if len(hits) != 1:
                raise ValueError("缺少唯一出库记录")
            txn, pick = hits[0]
            link = Link(outbound_id=txn.id, batch_id=pick.batch_id, serial_hash=digest,
                        printed_batch=unit.batch_no, previous_receipt=pick.returned_from.get(digest))
            if not verify_pick(shipped, txn, pick, link) or (digest and (digest in seen or link.cycle in returned)):
                raise ValueError("重复或无效序列号")
            if link.previous_receipt:
                batch = db.get(InventoryBatch, pick.batch_id)
                if not batch:
                    raise ValueError("复售批次不存在")
                history.follow(digest, link.previous_receipt, batch, txn.warehouse_id, txn.created_at)
            seen.add(digest)
            key = (txn.id, pick.batch_id)
            used[key] += 1
            if used[key] > pick.qty:
                raise ValueError("超出原批次数量")
            groups[unit.bucket].append(link)
        return anchor.id, label(ret, scan.tracking_no), groups
    except ValueError as exc:
        raise HTTPException(409, "退件与原发货不符、重复或无法唯一定位，请复核批号和序列号") from exc


def record(db, user, ret, txns, resolved):
    if not resolved:
        return
    registration_id, label_hash, groups = resolved
    for txn in txns:
        links = groups[bucket(txn)]
        if len(links) != txn.qty_delta or txn.request_fingerprint:
            raise HTTPException(409, "退件与入库流水冲突")
        data = Entry(return_id=ret.id, order_id=ret.order_id, sku_id=ret.sku_id, store_id=ret.store_id,
                     warehouse_id=ret.warehouse_id, inbound_id=txn.id, request_key=txn.request_key,
                     registration=registration_id, label_hash=label_hash, links=links)
        for link in links:
            if link.serial_hash:
                lots.register_serial(db, user, txn, link.cycle, "back")
        detail = data.model_dump_json()
        txn.request_fingerprint = sha256(detail.encode()).hexdigest()
        event = write_audit_log(db, user_id=user.user_id, action=ACTION, resource_type=ReturnOrder.__tablename__,
                                resource_id=ret.id, detail=detail)
        event.id = evidence_id(txn.id)


def replay(db, user, ret, txns, scan):
    actual = Counter()
    try:
        for txn in txns:
            data = inbound(db, user, ret, txn)
            if not data and not scan:
                continue
            if not data or not scan or data.label_hash != label(ret, scan.tracking_no):
                raise ValueError("面单已变更")
            actual.update((bucket(txn), x.printed_batch, x.serial_hash) for x in data.links)
        expected = Counter((i.bucket, i.batch_no, lots.serial_hash(ret.sku_id, i.serial_no) if i.serial_no else None)
                           for i in scan.items) if scan else Counter()
        if actual != expected:
            raise ValueError("逐件明细冲突")
    except ValueError as exc:
        raise HTTPException(409, "质检幂等键已绑定其他退件凭证") from exc
