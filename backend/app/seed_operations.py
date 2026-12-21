"""Append the optional operations fixture in one transaction. Never reset a nonempty database."""

import json
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_access import MYSQL_DEMO, MYSQL_TEST
from app.core.security import scheduled_user
from app.demo_milestones import ACTION, BATCH, SNAPSHOT, enabled
from app.domains.inventory import service as stock
from app.models import entities as m

CN, UK, US = "wh-sz-cn", "wh-fba-uk", "wh-fba-us"
STORE = "store-amz-uk"
NOTE = "演示数据 · 业务历史补录"


def stamp(offset, hour=9):
    return datetime.combine(
        SNAPSHOT + timedelta(days=offset), datetime.min.time()
    ).replace(hour=hour)


def purchase(db, actor):
    # Quantities on one PO may arrive in several batches. The second supplier
    # includes a late final receipt even though the first batch was on time.
    for key, supplier, wh, sku, unit, due, batches in [
        ("UK01", "sup-gz-pet", UK, "sku-a300", "5.10", -18, [(-19, 48)]),
        ("UK02", "sup-gz-pet", UK, "sku-a300", "5.10", -16, [(-17, 24), (-16, 24)]),
        ("US01", "sup-yw-kit", US, "sku-a200", "4.80", -14, [(-15, 12), (-12, 12)]),
        ("US02", "sup-yw-kit", US, "sku-a200", "4.80", -10, [(-10, 24)]),
    ]:
        count = sum(n for _, n in batches)
        po = m.PurchaseOrder(
            id="demo-po-" + key,
            po_no="PO-DEMO-" + key,
            supplier_id=supplier,
            warehouse_id=wh,
            order_date=stamp(due - 15).date(),
            expected_date=stamp(due).date(),
            status="received",
            currency="USD",
            created_by="u-buyer",
            created_at=stamp(due - 15),
            approved_by="u-admin",
            approved_at=stamp(due - 14),
            note=NOTE,
        )
        item = m.PurchaseOrderItem(
            id="demo-line-" + key,
            sku_id=sku,
            ordered_qty=count,
            received_qty=count,
            unit_cost=D(unit),
        )
        po.items.append(item)
        db.add(po)
        db.flush()
        for i, (offset, qty) in enumerate(batches, 1):
            rec_id = f"demo-rcpt-{key}-{i}"
            at = stamp(offset)
            rec = m.PurchaseReceipt(
                id=rec_id,
                receipt_no=f"RCPT-DEMO-{key}-{i}",
                po_id=po.id,
                warehouse_id=wh,
                request_key=rec_id,
                status="posted",
                received_by=actor.user_id,
                received_at=at,
                note=NOTE,
            )
            db.add(rec)
            db.flush()
            tx, _, replay = stock.post_inbound(
                db,
                user=actor,
                sku_id=sku,
                warehouse_id=wh,
                qty=qty,
                ref_type="purchase_order",
                ref_id=po.po_no,
                request_key=rec_id + "-in",
                note=NOTE,
            )
            if replay:
                raise ValueError("采购入库流水冲突")
            tx.created_at = at
            db.add(
                m.PurchaseReceiptItem(
                    id=rec_id + "-line",
                    receipt_id=rec.id,
                    po_item_id=item.id,
                    sku_id=sku,
                    received_qty=qty,
                    passed_qty=qty,
                    damaged_qty=0,
                    hold_qty=0,
                    qc_status="passed",
                    inventory_txn_nos=json.dumps([tx.txn_no]),
                )
            )
    db.flush()


def sales(db, actor):
    # Common listing in both marketplaces, with two complete comparison weeks.
    for i, qty in enumerate([3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 4, 5, 5, 6], 1):
        at = stamp(i - 15)
        ref = f"demo-uk-{i:02}"
        sale = m.SalesOrder(
            id=ref,
            order_no=f"SO-UK-{at:%Y%m%d}-D",
            platform_order_no="DEMO-" + ref,
            store_id=STORE,
            order_date=at.date(),
            currency="GBP",
            status="shipped",
            fulfillment_channel="fba",
            created_at=at,
        )
        price = D("13.99")
        sale.items.append(
            m.SalesOrderItem(
                id=ref + "-line",
                sku_id="sku-a300",
                ordered_qty=qty,
                shipped_qty=qty,
                unit_price=price,
            )
        )
        db.add(sale)
        db.flush()
        tx, _, replay = stock.post_outbound(
            db,
            user=actor,
            sku_id="sku-a300",
            warehouse_id=UK,
            qty=qty,
            ref_type="sales_order",
            ref_id=sale.order_no,
            request_key=ref + "-out",
            note=NOTE,
        )
        if replay:
            raise ValueError("销售出库流水冲突")
        tx.created_at = at + timedelta(hours=1)
        for kind, amount in [
            ("revenue", price * qty),
            ("cogs", D("4.10") * qty),
            (
                "platform_fee",
                (price * qty * D("0.15")).quantize(D("0.01"), rounding=ROUND_HALF_UP),
            ),
        ]:
            db.add(
                m.FinancialTransaction(
                    id=ref + "-" + kind,
                    txn_type=kind,
                    store_id=STORE,
                    sku_id="sku-a300",
                    ref_type="sales_order",
                    ref_id=ref,
                    amount=amount,
                    currency="GBP",
                    txn_date=at.date(),
                )
            )
    db.flush()


def returns(db, actor):
    signed = {}
    for i in range(1, 6):
        ret = db.get(m.ReturnOrder, f"ret-{i:03}", with_for_update=True)
        if (
            not ret
            or ret.status != "received"
            or ret.qc_sellable_qty + ret.qc_damaged_qty != ret.received_qty
        ):
            raise ValueError("原始演示退件已变化，取消导入")
        signed[ret.id] = ret.requested_at.date().isoformat()
        existing = db.scalar(
            select(m.InventoryTransaction.id)
            .where(
                m.InventoryTransaction.ref_type == "return_order",
                m.InventoryTransaction.ref_id.in_([ret.id, ret.return_no]),
            )
            .limit(1)
        )
        if existing:
            raise ValueError("已有退件入库流水，请核实批次后再导入")
        txs, _, replay = stock.post_return_inbound(
            db,
            user=actor,
            sku_id=ret.sku_id,
            warehouse_id=ret.warehouse_id,
            sellable_qty=ret.qc_sellable_qty,
            damaged_qty=ret.qc_damaged_qty,
            ref_id=ret.return_no,
            request_key=f"demo-hist-{ret.id}",
        )
        if replay:
            raise ValueError("退件入库流水冲突")
        for tx in txs:
            tx.created_at = ret.requested_at + timedelta(hours=1)
    signed["ret-sz-006"] = stamp(0).date().isoformat()
    # A signed parcel awaiting inspection and an authorized return still in transit.
    # Neither is eligible for an ordinary refund yet.
    for suffix, oid, qty, hold in [
        ("hold", "so-0003", 2, True),
        ("transit", "so-0008", 1, False),
    ]:
        order = db.get(m.SalesOrder, oid)
        ret = m.ReturnOrder(
            id="demo-ret-" + suffix,
            return_no="RMA-DEMO-" + suffix.upper(),
            store_id=order.store_id,
            warehouse_id=CN,
            sku_id="sku-a300",
            order_id=oid,
            requested_qty=qty,
            received_qty=qty if hold else 0,
            hold_qty=qty if hold else 0,
            qc_sellable_qty=0,
            qc_damaged_qty=0,
            reason_category="quality_defect",
            customer_comment=NOTE,
            status="received" if hold else "authorized",
            requested_at=stamp(-11),
        )
        db.add(ret)
        db.flush()
        if hold:
            signed[ret.id] = stamp(-6).date().isoformat()
            tx, _, replay = stock.post_inbound(
                db,
                user=actor,
                sku_id=ret.sku_id,
                warehouse_id=CN,
                qty=qty,
                qc_status="hold",
                ref_type="return_order",
                ref_id=ret.return_no,
                request_key="demo-hold-in",
                note=NOTE,
            )
            if replay:
                raise ValueError("待检入库流水冲突")
            tx.created_at = stamp(-6)
    for suffix, oid, kind, ret_id, offset in [
        ("only", "so-0013", "refund_only_exception", None, -8)
    ]:
        ref = "demo-rf-" + suffix
        order = db.get(m.SalesOrder, oid)
        db.add(
            m.Refund(
                id=ref,
                refund_no="RF-DEMO-" + suffix.upper(),
                refund_type=kind,
                store_id=order.store_id,
                sku_id="sku-a300",
                order_id=oid,
                return_id=ret_id,
                amount=D("16.99"),
                currency="USD",
                status="refunded",
                request_key=ref,
                approved_by="u-admin",
                confirmed_by="u-finance",
                reason=json.dumps(
                    {
                        "policy_code": "POL-RO-01",
                        "proof": "演示凭证 DEMO-DAMAGE-01：低货值破损实拍示例",
                        "reason": "演示：单件破损，免退回",
                    },
                    ensure_ascii=False,
                ),
                created_at=stamp(offset),
            )
        )
        db.add(
            m.FinancialTransaction(
                id=ref + "-txn",
                txn_type="refund",
                store_id=order.store_id,
                sku_id="sku-a300",
                ref_type="refund",
                ref_id=ref,
                amount=D("16.99"),
                currency="USD",
                txn_date=stamp(offset).date(),
            )
        )
    return signed


def supplement(db):
    expected = MYSQL_TEST if settings.app_env == "test" else MYSQL_DEMO
    if not enabled() or db.get_bind().url.database != expected:
        raise PermissionError("仅支持演示库或隔离测试库")
    if not db.get(m.AuditLog, "aud-seed-001", with_for_update=True):
        raise ValueError("未发现固定演示种子，取消导入")
    if db.get(m.AuditLog, BATCH):
        return False
    actor = scheduled_user("u-admin", db)
    purchase(db, actor)
    sales(db, actor)
    signed = returns(db, actor)
    deadlines = {}
    for key, role, title, module, tab, kind, ref in [
        (
            "qc",
            "warehouse",
            "深圳仓退件质检复核",
            "inventory",
            "balances",
            "return_order",
            "demo-ret-hold",
        ),
        (
            "receipt",
            "buyer",
            "核对分批交付短缺及延误",
            "procurement",
            "orders",
            "purchase_order",
            "demo-po-US01",
        ),
    ]:
        rid = "demo-todo-" + key
        db.add(
            m.HandoffTodo(
                id=rid,
                title=title,
                detail=NOTE,
                target_role=role,
                target_user_id="u-admin",
                target_module=module,
                target_tab=tab,
                ref_type=kind,
                ref_id=ref,
                created_at=stamp(-5),
                status="open",
            )
        )
        deadlines[rid] = stamp(-3 if key == "qc" else -1).date().isoformat()
    db.add(
        m.PaymentRequest(
            id="demo-ap-review",
            req_no="REQ-DEMO-REVIEW",
            po_id="demo-po-US01",
            supplier_id="sup-yw-kit",
            amount=D("115.20"),
            currency="USD",
            status="pending_approval",
            created_at=stamp(-2),
            requested_by="u-buyer",
            note=NOTE,
        )
    )
    # A single append-only import record preserves non-native milestone fields.
    # created_at is the real import time, business dates are explicit in the payload.
    detail = {
        "source": NOTE,
        "business_day": SNAPSHOT.isoformat(),
        "signed_on": signed,
        "due_on": deadlines,
        "shelf_days": {"shp-fba-100": 2, "shp-fba-400": 1},
        "keyword_sync": {
            f"kw-{i}": stamp(0, 8).isoformat() + "+08:00" for i in range(1, 6)
        },
    }
    db.add(
        m.AuditLog(
            id=BATCH,
            user_id=actor.user_id,
            action=ACTION,
            resource_type="demo_seed",
            resource_id=BATCH,
            trace_id=BATCH,
            result="success",
            detail=json.dumps(detail, ensure_ascii=False),
        )
    )
    db.flush()
    return True


if __name__ == "__main__":
    if settings.database_target != "demo" or settings.app_env == "test":
        raise SystemExit("只允许显式演示库")
    with SessionLocal.begin() as db:
        changed = supplement(db)
    print(BATCH, "imported" if changed else "already present")
