"""Read only. A shipment's request key links its outbound transaction, never its inbound lot."""
import json
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import inspect, select, text

from app.domains.finance_rma.service import visible
from app.domains.inventory import outbound_lots, resale, return_units
from app.models.entities import (
    InventoryBatch as Batch, InventoryTransaction as Tx, PurchaseOrder as PO, PurchaseOrderItem as Line,
    PurchaseReceipt as Receipt, PurchaseReceiptItem as QC, Refund, ReturnOrder, SalesOrder, SalesOrderItem,
    Shipment, SKU, Supplier,
)
from .feedback import collect, parse
from .model import REFUNDS, TRACE


class Returned(BaseModel):
    ref: str
    return_no: str
    status: Literal["已确认", "候选"]
    quantity: int
    initial_qc: str
    qc_txn: str


class Chain(BaseModel):
    returned: list[Returned] | None = None
    status: Literal["已确认", "候选", "缺少关联"]
    refs: list[str]
    detail: str
    next_step: str
    shipment: str | None = None
    batch_no: str | None = None
    quantity: int | None = None
    purchase_order: str | None = None
    supplier: str | None = None
    receipt: str | None = None
    outbound: str | None = None
    inbound: str | None = None
    order_item: str | None = None
    resale_qty: int | None = None
    resale_receipts: list[str] | None = None


def allowed(user):
    user.require_module_access("rma")
    tools = []
    if all(user.can_access_module(m) for m in ("sales", "inventory", "logistics", "procurement")) and (
        user.role == "admin" or user.allowed_warehouse_ids
    ):
        tools.append(TRACE)
    if user.can_access_module("finance") and user.can_view_money:
        tools.append(REFUNDS)
    return tools


def current(db, user, scope, tool):
    if tool not in allowed(user):
        raise PermissionError("当前岗位无权访问该售后明细")
    rows, start, _ = collect(db, user, parse(scope))
    return [r for r in rows if r.day >= start and r.order]


def refunds(db, user, scope):
    rows = {r.number: r for r in current(db, user, scope, REFUNDS) if r.source == "return"}
    stmt = select(Refund, ReturnOrder.return_no, SalesOrder.order_no, SKU.sku_code).join(
        ReturnOrder, ReturnOrder.id == Refund.return_id).join(SalesOrder, SalesOrder.id == Refund.order_id).join(
        SKU, SKU.id == Refund.sku_id).where(
            ReturnOrder.return_no.in_(rows), Refund.store_id == ReturnOrder.store_id,
            Refund.sku_id == ReturnOrder.sku_id, Refund.order_id == ReturnOrder.order_id,
            SalesOrder.store_id == Refund.store_id, Refund.status == "refunded").order_by(Refund.refund_no)
    output = []
    for rf, no, order, sku in db.execute(visible(stmt, Refund, user)):
        if rows[no].key == (rf.store_id, order, sku) and rf.currency:
            output.append(dict(ref=rows[no].eid, number=rf.refund_no, amount=str(rf.amount), currency=rf.currency))
    return output


def allocation(db, txn):
    # Optional trusted WMS view, provisioned outside the ERP. Never parse customer text or notes.
    if not inspect(db.connection()).has_table("agent09_outbound_lots"):
        return None
    pairs = db.execute(text("SELECT batch_id, qty FROM agent09_outbound_lots WHERE txn_id=:id"),
                       {"id": txn.id}).all()
    if len(pairs) == 1 and pairs[0].qty == -txn.qty_delta:
        return pairs[0].batch_id
    return None


def lots(db, user, scope):
    return trace_rows(db, user, current(db, user, scope, TRACE))


def trace_rows(db, user, rows):
    """Verify scoped feedback already selected by a trusted domain reader."""
    if TRACE not in allowed(user):
        raise PermissionError("当前岗位无权查询批次")
    rows = [row for row in rows if row.order]
    groups = {}
    verified = {}  # request-local only, never serialized or sent to the model
    for row in rows:
        groups.setdefault(row.key, {})[row.eid] = row.reported_at
    result = []
    for (store, order, sku), reported in groups.items():
        user.require_store_access(store)
        lines = db.execute(select(SalesOrder.id, SalesOrderItem.id, SKU.id, SalesOrderItem.shipped_qty)
                           .join(SalesOrderItem, SalesOrderItem.order_id == SalesOrder.id)
                           .join(SKU, SKU.id == SalesOrderItem.sku_id)
                           .where(SalesOrder.store_id == store, SalesOrder.order_no == order,
                                  SKU.sku_code == sku)).all()
        if not lines:
            continue
        oid, _, sid, _ = lines[0]
        stmt = select(Shipment).where(Shipment.order_id == oid, Shipment.sku_id == sid,
            Shipment.shipment_type == "sales_fulfillment", Shipment.status.in_(["shipped", "delayed", "delivered"]))
        if user.role != "admin" and "*" not in user.allowed_warehouse_ids:
            stmt = stmt.where(Shipment.warehouse_id.in_(user.allowed_warehouse_ids))
        shipments = db.scalars(stmt.order_by(Shipment.id)).all()
        prefix = f"{order} · {sku} · 订单行 " + "、".join(x[1] for x in lines)
        unmatched = [eid for eid, at in reported.items() if not any(s.created_at <= at for s in shipments)]
        if unmatched:
            result.append(Chain(refs=unmatched, status="缺少关联", detail=prefix + " · 反馈前无可核实发货单",
                                next_step="补订单行对应的发货单、出库流水与仓库授权"))
        for ship in shipments:
            refs = [eid for eid, at in reported.items() if ship.created_at <= at]
            if not refs:
                continue
            result.extend(trace_shipment(db, user, ship, order, refs, prefix,
                                         {line[1]: line[3] for line in lines},
                                         len(shipments) == len(lines) == 1 and lines[0][3] == ship.qty, reported, verified))
    for row in rows:
        if row.source == "return":
            attach_returns(db, user, row, [c for c in result if row.eid in c.refs and c.batch_no], verified)
    return result


def attach_returns(db, user, row, chains, verified):
    """Only this RMA's own receipt can prove the units returned against a sales pick."""
    if not chains:
        return
    ret = db.scalar(select(ReturnOrder).join(SalesOrder, SalesOrder.id == ReturnOrder.order_id)
                    .join(SKU, SKU.id == ReturnOrder.sku_id).where(
                        ReturnOrder.return_no == row.number, ReturnOrder.store_id == row.store,
                        SalesOrder.store_id == row.store, SalesOrder.order_no == row.order,
                        SKU.sku_code == row.sku))
    if not ret or not ret.received_qty or ret.status not in ("received", "closed"):
        return
    user.require_store_access(ret.store_id)
    user.require_warehouse_access(ret.warehouse_id)
    txns = db.scalars(select(Tx).where(
        Tx.ref_type == "return_order", Tx.ref_id == ret.return_no,
        Tx.sku_id == ret.sku_id, Tx.warehouse_id == ret.warehouse_id,
        Tx.txn_type.in_(return_units.KINDS.values())).order_by(Tx.id)).all()
    labels = {"damaged": "次品隔离", "sellable": "良品可售", "hold": "待检复核"}
    evidence = {}
    try:
        if not (0 < ret.received_qty <= ret.requested_qty and
                ret.received_qty == ret.qc_sellable_qty + ret.qc_damaged_qty + (ret.hold_qty or 0) and
                ret.received_qty == sum(t.qty_delta for t in txns)):
            raise ValueError("实收与流水件数不符")
        for txn in txns:
            entry = return_units.inbound(db, user, ret, txn)
            if not entry:
                continue
            events = outbound_lots.serial_events(db, "ship", (x.cycle for x in entry.links))
            for link in entry.links:
                pair = verified.get((link.outbound_id, link.batch_id))
                if not pair:
                    continue
                outgoing, pick = pair
                if not return_units.verify_pick(events, outgoing, pick, link):
                    raise ValueError("实物标识与发货不一致")
                key = (outgoing.txn_no, pick.batch_no, txn.txn_no, bool(link.serial_hash))
                if key not in evidence:
                    evidence[key] = Returned(ref=row.eid, return_no=row.number, quantity=0,
                        status="已确认" if link.serial_hash else "候选",
                        initial_qc=labels[return_units.bucket(txn)], qc_txn=txn.txn_no)
                evidence[key].quantity += 1
    except ValueError:
        for chain in chains:
            chain.next_step += f" {row.eid} 退件凭证冲突，请核对面单、序列号及原始质检流水。"
        return
    for chain in chains:
        hits = [v for k, v in evidence.items() if k[:2] == (chain.outbound, chain.batch_no)]
        if hits and sum(x.quantity for x in hits) <= chain.quantity:
            chain.returned = (chain.returned or []) + hits
            chain.next_step = ("仅列本批已核对的退件记录，其他件待核。初检结果不代表最终复检或供应商责任。"
                               if any(x.status == "已确认" for x in chain.returned)
                               else "仅面单和批号相符，缺少逐件序列号。请复核实物，不能据此判责。")


def trace_shipment(db, user, ship, order, refs, prefix, line_qty, unique, reported, verified):
    wh, sid = ship.warehouse_id, ship.sku_id
    user.require_warehouse_access(wh)
    detail = f"{prefix} → {wh} / {ship.shipment_no}"
    txn = db.scalar(select(Tx).where(Tx.request_key == ship.request_key, Tx.ref_type == "sales_order",
        Tx.ref_id == order, Tx.txn_type == "sales_outbound", Tx.warehouse_id == wh,
        Tx.sku_id == sid, Tx.qty_delta == -ship.qty, Tx.qty_delta < 0))
    if not txn:
        return [Chain(refs=refs, status="缺少关联", detail=detail, next_step="补同幂等键、同仓、同数量销售出库流水")]
    late = [eid for eid in refs if txn.created_at > reported[eid]]
    pending = [Chain(refs=late, status="缺少关联", detail=detail,
                     next_step="出库过账晚于反馈，请核对发货时间")] if late else []
    matching = [eid for eid in refs if eid not in late]
    if matching:
        pending.extend(trace_posting(db, user, ship, txn, order, matching, detail, line_qty, unique, verified))
    return pending


def trace_posting(db, user, ship, txn, order, refs, detail, line_qty, unique, verified):
    wh, sid = ship.warehouse_id, ship.sku_id
    detail += f" → {txn.txn_no}"
    try:
        manifest = outbound_lots.read(db, user, ship, txn)
    except ValueError:
        return [Chain(refs=refs, status="缺少关联", detail=detail, next_step="出库分配凭证冲突，请核对原始流水及审计指纹")]
    if manifest is not None:
        if line_qty.get(manifest.line_id, 0) < ship.qty:
            return [Chain(refs=refs, status="缺少关联", detail=detail, next_step="分配行或已发数量冲突，请核对销售明细")]
        head = f"{order} · 订单行 {manifest.line_id} → {wh} / {ship.shipment_no} → {txn.txn_no}"
        common = dict(refs=refs, shipment=ship.shipment_no, outbound=txn.txn_no, order_item=manifest.line_id)
        result = []
        if manifest.unbatched_qty:
            result.append(Chain(**common, status="缺少关联", quantity=manifest.unbatched_qty, detail=head,
                          next_step="无批号库存出库，需补退件照片、原箱标签和仓库拣货记录，不能反推采购批次"))
        history = resale.History(db, user)
        for pick in manifest.batches:
            batch = db.scalar(select(Batch).where(
                Batch.id == pick.batch_id, Batch.batch_no == pick.batch_no,
                Batch.sku_id == sid, Batch.receipt_id == pick.receipt_id, Batch.po_id == pick.po_id,
                Batch.qty_received >= pick.before, Batch.qty_remaining >= 0, Batch.qty_remaining <= pick.after))
            at = min(ship.created_at, txn.created_at)
            ancestry = set()
            try:
                if not batch or (batch.warehouse_id != wh and len(pick.returned_from) != pick.qty):
                    raise ValueError("发货仓与采购批次冲突")
                user.require_warehouse_access(batch.warehouse_id)
                if pick.returned_from:
                    tokens = [outbound_lots.cycle_key(d, r) for d, r in pick.returned_from.items()]
                    events = outbound_lots.serial_events(db, "ship", tokens)
                    for digest, receipt_id in pick.returned_from.items():
                        token = outbound_lots.cycle_key(digest, receipt_id)
                        outbound_lots.check_serial(events, txn, token, "ship")
                        ancestry.update(history.follow(digest, receipt_id, batch, wh, at))
                origin = outbound_lots.provenance(db, user, batch, at)
            except (ValueError, PermissionError):
                result.append(Chain(**common, status="缺少关联", detail=head,
                              next_step="复售或原批次凭证不完整或受限，请核对上次良品入库、原出库与仓库权限"))
                continue
            if not origin or origin[3].id != pick.supplier_id or origin[4].id != pick.inbound_id:
                result.append(Chain(**common, status="缺少关联", detail=head,
                              next_step="批次结余、采购收货、供应商或入库流水不一致，请核对原始采购与质检凭证"))
                continue
            receipt, qc, po, supplier, inbound = origin
            verified[txn.id, pick.batch_id] = txn, pick
            result.append(Chain(**common, status="已确认", quantity=pick.qty, batch_no=batch.batch_no,
                purchase_order=po.po_no, supplier=supplier.name, receipt=receipt.receipt_no, inbound=inbound.txn_no,
                resale_qty=len(pick.returned_from) or None, resale_receipts=sorted(ancestry) or None,
                detail=f"{head} → {batch.batch_no} × {pick.qty} 件 → {inbound.txn_no} / {receipt.receipt_no} "
                       f"收货合格{qc.passed_qty}、次品{qc.damaged_qty}、待检{qc.hold_qty} → {po.po_no} → {supplier.name}",
                next_step="已确认发货来源。退件批次仍待核，请核对退件标签或序列号及留样，不能据此判责。"))
        return result
    return [historical(db, ship, txn, refs, detail, unique)]


def historical(db, ship, txn, refs, detail, unique):
    wh, sid = ship.warehouse_id, ship.sku_id
    allocated = allocation(db, txn)
    stmt = select(Batch, Receipt.receipt_no, Receipt.request_key, QC, PO.po_no, Supplier.name).join(
        PO, PO.id == Batch.po_id).join(Supplier, Supplier.id == PO.supplier_id).join(
        Receipt, Receipt.id == Batch.receipt_id).join(QC, QC.receipt_id == Receipt.id).join(
        Line, Line.id == QC.po_item_id).where(
            Batch.warehouse_id == wh, Batch.sku_id == sid, Batch.received_date <= ship.created_at.date(),
            Line.sku_id == sid, QC.sku_id == sid, Receipt.po_id == PO.id, Line.po_id == PO.id,
            Receipt.status == "posted", Receipt.warehouse_id == wh, PO.warehouse_id == wh,
            Receipt.received_at <= ship.created_at, QC.damaged_qty >= 0, QC.hold_qty >= 0,
            QC.passed_qty == Batch.qty_received, QC.passed_qty > 0,
            QC.received_qty == QC.passed_qty + QC.damaged_qty + QC.hold_qty)
    if allocated:
        stmt = stmt.where(Batch.id == allocated)
    candidates = db.execute(stmt.order_by(Batch.received_date.desc(), Batch.id).limit(4)).all()
    pieces = []
    verified = False
    for batch, receipt, receipt_key, qc, po, supplier in candidates[:3]:
        try:
            nos = json.loads(qc.inventory_txn_nos or "[]")
        except ValueError:
            nos = []
        if not isinstance(nos, list) or not all(isinstance(n, str) for n in nos):
            nos = []
        inbound = db.scalars(select(Tx.txn_no).where(Tx.txn_no.in_(nos), Tx.sku_id == sid,
            Tx.warehouse_id == wh, Tx.txn_type == "purchase_inbound", Tx.ref_type == "purchase_order",
            Tx.ref_id == po, Tx.qty_delta == qc.passed_qty, Tx.created_at <= txn.created_at,
            Tx.request_key == receipt_key + ":passed")).all()
        verified = bool(allocated and unique and len(candidates) == len(inbound) == 1
                        and ship.qty <= batch.qty_received)
        pieces.append(f"{batch.batch_no} / {inbound[0] if len(inbound)==1 else '入库待核'} / {receipt} "
                      f"收货合格{qc.passed_qty}、次品{qc.damaged_qty}、待检{qc.hold_qty} → {po} → {supplier}")
    if verified:
        return Chain(refs=refs, status="已确认", detail=detail + " → " + pieces[0],
                     batch_no=batch.batch_no, purchase_order=po, supplier=supplier, receipt=receipt,
                     shipment=ship.shipment_no, quantity=ship.qty, outbound=txn.txn_no, inbound=inbound[0],
                     next_step="仅确认发货来源，复核退件序列号与留样，不能据此判责")
    if pieces:
        detail += " · 候选 " + "；".join(pieces) + ("（仅列前三）" if len(candidates) > 3 else "")
    return Chain(refs=refs, status="候选" if pieces else "缺少关联", detail=detail,
                 next_step="补出库流水到批次的逐件分配、退件序列号及采购质检入库凭证，同仓同品不能确认来源")
