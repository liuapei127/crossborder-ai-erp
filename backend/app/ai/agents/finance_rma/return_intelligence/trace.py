"""Read only. A shipment's request key links its outbound transaction, never its inbound lot."""
import json
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import inspect, select, text

from app.domains.finance_rma.service import visible
from app.models.entities import (
    InventoryBatch as Batch, InventoryTransaction as Tx, PurchaseOrder as PO, PurchaseOrderItem as Line,
    PurchaseReceipt as Receipt, PurchaseReceiptItem as QC, Refund, ReturnOrder, SalesOrder, SalesOrderItem,
    Shipment, SKU, Supplier,
)
from .feedback import collect, parse
from .model import REFUNDS, TRACE


class Chain(BaseModel):
    status: Literal["已确认", "候选", "缺少关联"]
    refs: list[str]
    detail: str
    next_step: str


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
    groups = {}
    for row in current(db, user, scope, TRACE):
        groups.setdefault(row.key, []).append(row.eid)
    result = []
    for (store, order, sku), refs in groups.items():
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
        if not shipments:
            result.append(Chain(refs=refs, status="缺少关联", detail=prefix + " · 无可核实发货单",
                                next_step="补订单行对应的发货单、出库流水与仓库授权"))
        for ship in shipments:
            result.append(trace_shipment(db, user, ship, order, refs, prefix,
                         len(shipments) == len(lines) == 1 and lines[0][3] == ship.qty))
    return result


def trace_shipment(db, user, ship, order, refs, prefix, unique):
    wh, sid = ship.warehouse_id, ship.sku_id
    user.require_warehouse_access(wh)
    detail = f"{prefix} → {wh} / {ship.shipment_no}"
    txn = db.scalar(select(Tx).where(Tx.request_key == ship.request_key, Tx.ref_type == "sales_order",
        Tx.ref_id == order, Tx.txn_type == "sales_outbound", Tx.warehouse_id == wh,
        Tx.sku_id == sid, Tx.qty_delta == -ship.qty, Tx.qty_delta < 0))
    if not txn:
        return Chain(refs=refs, status="缺少关联", detail=detail, next_step="补同幂等键、同仓、同数量销售出库流水")
    detail += f" → {txn.txn_no}"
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
                     next_step="仅确认发货来源，复核退件序列号与留样，不能据此判责")
    if pieces:
        detail += " · 候选 " + "；".join(pieces) + ("（仅列前三）" if len(candidates) > 3 else "")
    return Chain(refs=refs, status="候选" if pieces else "缺少关联", detail=detail,
                 next_step="补出库流水到批次的逐件分配、退件序列号及采购质检入库凭证，同仓同品不能确认来源")
