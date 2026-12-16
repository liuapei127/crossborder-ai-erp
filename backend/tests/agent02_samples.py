"""Isolated reproducible fixtures for Agent 02 supplier evaluation tests."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.entities import (
    InventoryBatch,
    InventoryTransaction,
    PurchaseOrder,
    PurchaseOrderChange,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    SKU,
    SalesOrder,
    SalesOrderItem,
    Shipment,
    Supplier,
    SupplierQuote,
)


def setup_three_supplier_comparison_fixture(
    db: Session,
    *,
    anchor: date = date(2026, 12, 11),
) -> dict[str, str]:
    """Configure 3 distinct suppliers + quotes + packing capacities on SKU-A100 for split/deadline tests."""
    sku = db.get(SKU, "sku-a100")
    assert sku is not None

    # Supplier 1 (sup-yw-kit): Lowest price USD 7.80, but 20d factory lead (+15d = 35d > 30d sellable!)
    db.add(SupplierQuote(
        id=f"qt-a100-yw-{uuid4().hex[:6]}",
        sku_id=sku.id,
        supplier_id="sup-yw-kit",
        version_no=1,
        unit_cost=Decimal("7.80"),
        currency="USD",
        moq=200,
        lead_time_days=20,
        note="低价但交期 20 天（30 天可售窗口不可达）",
        created_by="u-buyer",
    ))

    # Supplier 2 (sup-gz-pet): USD 8.90, 12d lead (+15d = 27d <= 30d), single-batch cap 1800, mult 100
    db.add(SupplierQuote(
        id=f"qt-a100-gz-{uuid4().hex[:6]}",
        sku_id=sku.id,
        supplier_id="sup-gz-pet",
        version_no=1,
        unit_cost=Decimal("8.90"),
        currency="USD",
        moq=200,
        lead_time_days=12,
        note="达标交期但单批产能上限 1800 件",
        created_by="u-buyer",
    ))

    # Supplier 3 (sup-sz-home): USD 9.20 (existing quote V1 -> add V2 9.50 to test latest version), 14d lead, cap 2500, mult 50
    db.add(SupplierQuote(
        id=f"qt-a100-sz-v2-{uuid4().hex[:6]}",
        sku_id=sku.id,
        supplier_id="sup-sz-home",
        version_no=2,
        unit_cost=Decimal("9.50"),
        currency="USD",
        moq=100,
        lead_time_days=14,
        note="新版稳健报价，单批上限 2500 件",
        created_by="u-buyer",
    ))

    attrs = json.loads(sku.attributes_json or "{}")
    attrs["purchase_packs"] = {
        "sup-yw-kit": {"multiple": 100, "capacity": 5000},
        "sup-gz-pet": {"multiple": 100, "capacity": 1800},
        "sup-sz-home": {"multiple": 50, "capacity": 2500},
    }
    sku.attributes_json = json.dumps(attrs, ensure_ascii=False)
    db.commit()
    return {"sku_code": sku.sku_code, "anchor": anchor.isoformat()}


def setup_fulfillment_evidence_fixture(db: Session, *, anchor: date = date(2026, 12, 11)) -> dict[str, str]:
    """Create split receipts, QC hold/damaged buckets, overdue PO, not-due PO, missing expected_date, and PO change."""
    # 1. Split-receipt PO on sup-gz-pet: 100 ordered, 40 on-time (passed=30, damaged=5, hold=5), 60 late (passed=55, hold=5).
    po_split = PurchaseOrder(
        id="po-a02-split",
        po_no="PO-A02-SPLIT-01",
        supplier_id="sup-gz-pet",
        warehouse_id="wh-sz-cn",
        order_date=anchor - timedelta(days=25),
        expected_date=anchor - timedelta(days=10),
        currency="USD",
        status="received",
        created_by="u-buyer",
        items=[PurchaseOrderItem(id="poi-a02-split", sku_id="sku-a300", ordered_qty=100, received_qty=100, unit_cost=Decimal("5.10"))],
    )
    db.add(po_split)
    db.flush()
    r1_dt = datetime.combine(anchor - timedelta(days=11), datetime.min.time(), tzinfo=timezone.utc)
    r2_dt = datetime.combine(anchor - timedelta(days=7), datetime.min.time(), tzinfo=timezone.utc)
    db.add_all([
        PurchaseReceipt(
            id="rcpt-a02-1",
            receipt_no="RCV-A02-001",
            po_id=po_split.id,
            warehouse_id="wh-sz-cn",
            request_key="rk-a02-1",
            status="posted",
            received_by="u-warehouse",
            received_at=r1_dt,
        ),
        PurchaseReceipt(
            id="rcpt-a02-2",
            receipt_no="RCV-A02-002",
            po_id=po_split.id,
            warehouse_id="wh-sz-cn",
            request_key="rk-a02-2",
            status="posted",
            received_by="u-warehouse",
            received_at=r2_dt,
        ),
    ])
    db.flush()
    db.add_all([
        PurchaseReceiptItem(
            id="ri-a02-1",
            receipt_id="rcpt-a02-1",
            po_item_id="poi-a02-split",
            sku_id="sku-a300",
            received_qty=40,
            passed_qty=30,
            damaged_qty=5,
            hold_qty=5,
            qc_status="hold",
            inventory_txn_nos="[]",
        ),
        PurchaseReceiptItem(
            id="ri-a02-2",
            receipt_id="rcpt-a02-2",
            po_item_id="poi-a02-split",
            sku_id="sku-a300",
            received_qty=60,
            passed_qty=55,
            damaged_qty=0,
            hold_qty=5,
            qc_status="hold",
            inventory_txn_nos="[]",
        ),
    ])

    # 2. Overdue unreceived PO on sup-yw-kit + promise date change
    po_late = PurchaseOrder(
        id="po-a02-late",
        po_no="PO-A02-LATE-02",
        supplier_id="sup-yw-kit",
        warehouse_id="wh-sz-cn",
        order_date=anchor - timedelta(days=22),
        expected_date=anchor - timedelta(days=3),
        currency="USD",
        status="approved",
        created_by="u-buyer",
        items=[PurchaseOrderItem(id="poi-a02-late", sku_id="sku-a200", ordered_qty=80, received_qty=0, unit_cost=Decimal("4.80"))],
    )
    db.add(po_late)
    db.flush()
    db.add(PurchaseOrderChange(
        id="poc-a02-late",
        change_no="POC-A02-001",
        po_id=po_late.id,
        changed_by="u-buyer",
        reason="工厂排产顺延承诺交期",
        before_json=json.dumps({"expected_date": (anchor - timedelta(days=8)).isoformat()}),
        after_json=json.dumps({"expected_date": (anchor - timedelta(days=3)).isoformat()}),
        created_at=datetime.combine(anchor - timedelta(days=2), datetime.min.time(), tzinfo=timezone.utc),
    ))

    # 3. Missing expected_date PO on sup-yw-kit (must not be marked on-time)
    db.add(PurchaseOrder(
        id="po-a02-nodate",
        po_no="PO-A02-NODATE-03",
        supplier_id="sup-yw-kit",
        warehouse_id="wh-sz-cn",
        order_date=anchor - timedelta(days=5),
        expected_date=None,
        currency="USD",
        status="approved",
        created_by="u-buyer",
        items=[PurchaseOrderItem(id="poi-a02-nodate", sku_id="sku-a200", ordered_qty=40, received_qty=0, unit_cost=Decimal("4.80"))],
    ))

    # 4. On-time full POs on sup-sz-home so sup-sz-home has 3 due POs with sufficient QC qty when combined
    for idx in (1, 2, 3):
        pid = f"po-a02-sz-{idx}"
        rid = f"rcpt-a02-sz-{idx}"
        oid = f"poi-a02-sz-{idx}"
        odate = anchor - timedelta(days=30 - idx * 3)
        edate = odate + timedelta(days=14)
        rdate = edate - timedelta(days=1)
        db.add(PurchaseOrder(
            id=pid,
            po_no=f"PO-A02-SZ-{idx:02d}",
            supplier_id="sup-sz-home",
            warehouse_id="wh-sz-cn",
            order_date=odate,
            expected_date=edate,
            currency="USD",
            status="received",
            created_by="u-buyer",
            items=[PurchaseOrderItem(id=oid, sku_id="sku-a100", ordered_qty=50, received_qty=50, unit_cost=Decimal("9.20"))],
        ))
        db.flush()
        db.add(PurchaseReceipt(
            id=rid,
            receipt_no=f"RCV-A02-SZ-{idx:02d}",
            po_id=pid,
            warehouse_id="wh-sz-cn",
            request_key=f"rk-a02-sz-{idx}",
            status="posted",
            received_by="u-warehouse",
            received_at=datetime.combine(rdate, datetime.min.time(), tzinfo=timezone.utc),
        ))
        db.flush()
        db.add(PurchaseReceiptItem(
            id=f"ri-a02-sz-{idx}",
            receipt_id=rid,
            po_item_id=oid,
            sku_id="sku-a100",
            received_qty=50,
            passed_qty=50,
            damaged_qty=0,
            hold_qty=0,
            qc_status="passed",
            inventory_txn_nos="[]",
        ))
    db.commit()
    return {"split_po": po_split.po_no, "late_po": po_late.po_no}


def setup_verified_agent09_batch_fixture(db: Session, *, anchor: date = date(2026, 12, 11)) -> str:
    """Create an isolated verified outbound-lot link compatible with Agent 09 trace logic (SQLite)."""
    if db.bind and db.bind.dialect.name != "sqlite":
        raise RuntimeError("Isolated view fixture must run on in-memory SQLite")
    db.flush()

    po = PurchaseOrder(
        id="po-a09-link",
        po_no="PO-A09-LINK-01",
        supplier_id="sup-sz-home",
        warehouse_id="wh-fba-us",
        order_date=anchor - timedelta(days=20),
        expected_date=anchor - timedelta(days=10),
        currency="USD",
        status="received",
        created_by="u-buyer",
        items=[PurchaseOrderItem(id="poi-a09-link", sku_id="sku-a100", ordered_qty=20, received_qty=20, unit_cost=Decimal("9.20"))],
    )
    db.add(po)
    db.flush()
    rcpt_dt = datetime.combine(anchor - timedelta(days=11), datetime.min.time(), tzinfo=timezone.utc)
    rcpt = PurchaseReceipt(
        id="rcpt-a09-link",
        receipt_no="RCV-A09-LINK-01",
        po_id=po.id,
        warehouse_id="wh-fba-us",
        request_key="rk-a09-link",
        status="posted",
        received_by="u-warehouse",
        received_at=rcpt_dt,
    )
    db.add(rcpt)
    db.flush()
    in_txn_no = "ITXN-A09-IN-01"
    db.add(InventoryTransaction(
        id="itxn-a09-in",
        txn_no=in_txn_no,
        sku_id="sku-a100",
        warehouse_id="wh-fba-us",
        txn_type="purchase_inbound",
        qty_delta=20,
        ref_type="purchase_order",
        ref_id=po.po_no,
        request_key="rk-a09-link:passed",
        operator_id="u-warehouse",
        created_at=rcpt_dt,
    ))
    db.add(PurchaseReceiptItem(
        id="ri-a09-link",
        receipt_id=rcpt.id,
        po_item_id="poi-a09-link",
        sku_id="sku-a100",
        received_qty=20,
        passed_qty=20,
        damaged_qty=0,
        hold_qty=0,
        qc_status="passed",
        inventory_txn_nos=json.dumps([in_txn_no]),
    ))
    batch = InventoryBatch(
        id="bat-a09-link",
        batch_no="BAT-A09-001",
        sku_id="sku-a100",
        warehouse_id="wh-fba-us",
        po_id=po.id,
        receipt_id=rcpt.id,
        qty_received=20,
        qty_remaining=19,
        unit_cost=Decimal("9.20"),
        freight_allocated=Decimal("0.00"),
        effective_unit_cost=Decimal("9.2000"),
        received_date=anchor - timedelta(days=11),
    )
    db.add(batch)
    db.flush()

    so = db.get(SalesOrder, "so-0001")
    assert so is not None
    from sqlalchemy import select
    so_item = db.scalar(select(SalesOrderItem).where(SalesOrderItem.order_id == so.id, SalesOrderItem.sku_id == "sku-a100"))
    assert so_item is not None
    ship_dt = datetime.combine(anchor - timedelta(days=6), datetime.min.time(), tzinfo=timezone.utc)
    ship = Shipment(
        id="shp-a09-link",
        shipment_no="SHP-A09-LINK-01",
        shipment_type="sales_fulfillment",
        order_id=so.id,
        warehouse_id="wh-fba-us",
        sku_id="sku-a100",
        qty=so_item.shipped_qty,
        carrier="UPS-Demo",
        tracking_no="1ZA09LINK",
        status="delivered",
        request_key="rk-ship-a09-link",
        created_at=ship_dt,
    )
    db.add(ship)
    out_txn = InventoryTransaction(
        id="itxn-a09-out",
        txn_no="ITXN-A09-OUT-01",
        sku_id="sku-a100",
        warehouse_id="wh-fba-us",
        txn_type="sales_outbound",
        qty_delta=-so_item.shipped_qty,
        ref_type="sales_order",
        ref_id=so.order_no,
        request_key="rk-ship-a09-link",
        operator_id="u-warehouse",
        created_at=ship_dt,
    )
    db.add(out_txn)
    db.flush()
    db.execute(text("DROP VIEW IF EXISTS agent09_outbound_lots"))
    db.execute(
        text(
            f"CREATE VIEW agent09_outbound_lots AS SELECT '{out_txn.id}' AS txn_id, '{batch.id}' AS batch_id, {int(so_item.shipped_qty)} AS qty"
        )
    )
    db.commit()
    return batch.batch_no
