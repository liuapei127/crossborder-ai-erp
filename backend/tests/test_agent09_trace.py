"""Trace against actual joined rows and a private in-memory WMS view."""
from dataclasses import replace
from datetime import datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.ai.agents.finance_rma.return_intelligence.trace import lots
from app.core.database import Base
from app.core.security import get_current_user
from app.models.entities import (
    InventoryBatch, InventoryTransaction, PurchaseOrder, PurchaseOrderItem, PurchaseReceipt,
    PurchaseReceiptItem, Shipment,
)
from app.seed import seed_demo_data


def test_trace_two_suppliers_and_verified_allocation():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    received, shipped = datetime(2026,11,21), datetime(2026,11,28)
    sku, wh = "sku-a100", "wh-sz-cn"
    with Session(engine) as db:
        seed_demo_data(db)
        user = get_current_user("admin", db)
        for i, supplier in enumerate(["sup-sz-home", "sup-gz-pet"]):
            key = f"fixture-{i}"
            db.add_all([
                PurchaseOrder(id=key, po_no=f"PO-X{i}", supplier_id=supplier,
                    warehouse_id=wh, order_date=received.date(), status="received"),
                PurchaseOrderItem(id=key, po_id=key, sku_id=sku, ordered_qty=7, received_qty=7, unit_cost=1),
                PurchaseReceipt(id=key, receipt_no=f"RCV-X{i}", po_id=key, warehouse_id=wh,
                    request_key=key, received_by="u-admin", received_at=received),
                PurchaseReceiptItem(id=key, receipt_id=key, po_item_id=key, sku_id=sku, received_qty=7,
                    passed_qty=6, damaged_qty=1, inventory_txn_nos=f'["IN-X{i}"]'),
                InventoryBatch(id=key, batch_no=f"LOT-X{i}", sku_id=sku, warehouse_id=wh, po_id=key,
                    receipt_id=key, qty_received=6, qty_remaining=1, unit_cost=1, effective_unit_cost=1,
                    received_date=received.date()),
                InventoryTransaction(id=key, txn_no=f"IN-X{i}", sku_id=sku, warehouse_id=wh,
                    txn_type="purchase_inbound", qty_delta=6, ref_type="purchase_order", ref_id=f"PO-X{i}",
                    request_key=key+":passed", operator_id="u-admin", created_at=received),
            ])
        db.add(Shipment(id="out", shipment_no="SHP-X", order_id="so-0001", warehouse_id=wh,
                        sku_id=sku, qty=5, tracking_no="private", request_key="out", created_at=shipped))
        db.commit()

        def check(actor=user):
            return next(c for c in lots(db, actor, {}) if "soi-0001" in c.detail)

        assert check().status == "缺少关联"
        db.add(InventoryTransaction(id="out", txn_no="OUT-X", sku_id=sku, warehouse_id=wh,
            txn_type="sales_outbound", qty_delta=-5, ref_type="sales_order", ref_id="SO-20261127-0001",
            request_key="out", operator_id="u-admin", created_at=shipped, note="LOT-X1"))
        db.commit()
        candidate = check()
        assert candidate.status == "候选" and all(p in candidate.detail for p in ["PO-X0","PO-X1"])
        restricted = replace(user, role="operator", allowed_warehouse_ids=("wh-fba-us",))
        assert "SHP-X" not in str(lots(db, restricted, {}))
        with pytest.raises(PermissionError):
            check(get_current_user("us_ops", db))
        db.execute(text("CREATE VIEW agent09_outbound_lots AS SELECT 'out' txn_id, 'fixture-0' batch_id, 5 qty"))
        verified = check()
        assert verified.status == "已确认" and "PO-X1" not in verified.detail
        assert all(k in verified.detail for k in ("PO-X0", "IN-X0", "LOT-X0", "RCV-X0", "次品1"))
        db.get(PurchaseReceiptItem, "fixture-0").damaged_qty = 6
        db.commit()
        assert check().status == "缺少关联"
