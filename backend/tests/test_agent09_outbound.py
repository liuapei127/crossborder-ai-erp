"""Real procurement -> sales -> RMA routes. No manually supplied trace mapping."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.core.database import SessionLocal
from app.domains.inventory import outbound_lots
from app.main import app
from app.models.entities import (
    AuditLog, InventoryBalance, InventoryBatch, InventoryTransaction, PurchaseReceiptItem,
    ReturnOrder, SalesOrderItem, Shipment,
)

client = TestClient(app)
pytestmark = pytest.mark.usefixtures("fresh_demo_db")
BASE = "/api/sales-ads/orders/"
WH = "wh-sz-cn"
OPS = {"X-Demo-User": "us_ops"}


def post(path, body, status=200, user="admin"):
    r = client.post(path, headers={"X-Demo-User":user}, json=body)
    assert r.status_code == status, r.text
    return r.json()


def receive(key, qty):
    return post("/api/procurement/purchase-orders/po-2026-001/receive", dict(
        request_key=key, po_item_id="poi-001", passed_qty=qty, damaged_qty=1, hold_qty=1))


def order(no, qty=5):
    return post(BASE+"import", dict(store_id="store-amz-us", platform_order_no=no,
        msku="US-A100-BLK", qty=qty, unit_price=10, fulfillment_channel="fbm"), user="us_ops")["order"]


def ship(row, key, picks, qty=None, **kwargs):
    return dict(order_item_id=row["items"][0]["id"], warehouse_id=WH,
                request_key=key, ship_qty=qty or sum(q for _,q in picks),
                batch_allocations=[dict(batch_no=n, qty=q) for n,q in picks], **kwargs)


def paths(row):
    return BASE+row["id"]+"/ship", BASE+row["id"]+"/outbound-lots"


def feedback(row):
    return post("/api/finance-rma/returns", dict(order_id=row["id"], sku_id="sku-a100",
        requested_qty=1, reason_category="packaging_damaged", customer_comment="The box was crushed."))


def chains(user="admin"):
    result = post("/api/ai/scenarios/return_insights", dict(sku_code="SKU-A100",
        extra=dict(days=1, mode="rules", source="return")), user=user)
    assert not result["draft_ref"] and not result["requires_approval"]
    return [e["value"] for e in result["evidence"] if e["metric"]=="批次追溯"]


def inventory():
    with SessionLocal() as db:
        return [db.execute(select(t.__table__).order_by(t.id)).all() for t in
                (InventoryBalance, InventoryBatch, InventoryTransaction, Shipment, SalesOrderItem, AuditLog)]


def test_two_lots_partial_shipments_replay_and_read_only_trace():
    first, second = receive("recv-first", 3), receive("recv-second", 4)
    a, b = first["batch_no"], second["batch_no"]
    sale = order("LOT-SPLIT")
    url, query = paths(sale)
    params = dict(warehouse_id=WH, order_item_id=sale["items"][0]["id"])
    choices = client.get(query, headers=OPS, params=params).json()
    assert {x["batch_no"]:x["remaining"] for x in choices["items"]} == {a:3,b:4}
    assert choices["unbatched_available"] == 7
    assert all(set(x)=={"batch_no","remaining","received_date"} for x in choices["items"])
    payload = ship(sale, "order-pick-a", [(b,1),(a,2)])
    sent = post(url, payload, user="us_ops")
    assert sent["order_status"] == "partially_shipped"
    snapshot = inventory()
    again = post(url, ship(sale,"order-pick-a",[(a,2),(b,1)]), user="us_ops")
    assert again["idempotent_replay"] and again["inventory_txn_no"] == sent["inventory_txn_no"]
    post(url, ship(sale,"order-pick-a",[(a,1),(b,2)]), 409, "us_ops")
    assert inventory() == snapshot
    last = post(url, ship(sale,"order-pick-b",[(b,2)]), user="us_ops")
    assert last["order_status"] == "shipped"
    feedback(sale)
    snapshot = inventory()
    rows = chains()
    assert all(x["status"] == "已确认" and x["purchase_order"] == "PO-20261201-001" and x["supplier"]
               and x["order_item"] == params["order_item_id"] for x in rows)
    assert {(x["shipment"],x["batch_no"],x["quantity"],x["receipt"],x["inbound"]) for x in rows} == {
        (sent["shipment_no"],a,2,first["receipt_no"],first["inventory_txn_no"]),
        (sent["shipment_no"],b,1,second["receipt_no"],second["inventory_txn_no"]),
        (last["shipment_no"],b,2,second["receipt_no"],second["inventory_txn_no"])}
    assert chains("us_ops") == [] and snapshot == inventory()
    with SessionLocal() as db:
        assert sorted(db.scalars(select(InventoryBatch.qty_remaining))) == [1,1]
        assert db.get(InventoryBalance,"inv-a100-cn").available == 9


def test_scope_overdraw_validation_and_no_silent_legacy_allocation():
    batch = receive("recv-scope", 2)["batch_no"]
    row = order("LOT-VALIDATE", 12)
    url, query = paths(row)
    valid = ship(row,"pick-scope",[(batch,1)])
    key = valid["order_item_id"]
    assert client.get(query, headers=OPS, params=dict(order_item_id=key,warehouse_id="wh-fba-uk")).status_code == 403
    assert client.get(BASE+"so-0004/outbound-lots", headers=OPS,
                      params=dict(order_item_id="soi-0004",warehouse_id=WH)).status_code == 403
    assert client.get(query, headers={"X-Demo-User":"buyer"},
                      params=dict(order_item_id=key,warehouse_id=WH)).status_code == 403
    post(url, dict(valid,warehouse_id="wh-fba-uk"),403,"us_ops")
    before = inventory()
    for invalid in [dict(valid,warehouse_id="wh-fba-us"), dict(valid,ship_qty=2),
                    dict(valid,batch_allocations=[]), ship(row,"pick-duplicate",[(batch,1),(batch,1)]),
                    ship(row,"pick-short",[(batch,3)]), ship(row,"pick-missing",[("UNKNOWN",1)]),
                    ship(row,"pick-loose",[],8,unbatched_qty=8)]:
        post(url,invalid,400,"us_ops")
    for qty in (True,0,-1,"1",1.5):
        post(url,dict(valid,batch_allocations=[{"batch_no":batch,"qty":qty}]),422)
    assert inventory() == before
    post(url,ship(row,"pick-mixed",[(batch,1)],2,unbatched_qty=1))
    feedback(row)
    assert {(x["status"],x["quantity"]) for x in chains()} == {("已确认",1),("缺少关联",1)}


@pytest.mark.parametrize("late", ["shipment", "transaction"])
def test_later_shipment_or_posting_is_not_evidence_for_prior_complaint(late):
    batch = receive("recv-late", 3)["batch_no"]
    row = order("LOT-LATE")
    sent = post(paths(row)[0], ship(row, "pick-early", [(batch, 1)]))
    post(paths(row)[0], ship(row, "pick-late", [(batch, 1)]))
    feedback(row)
    with SessionLocal() as db:
        at = db.scalar(select(ReturnOrder.requested_at).where(ReturnOrder.order_id == row["id"]))
        model = Shipment if late == "shipment" else InventoryTransaction
        db.scalar(select(model).where(model.request_key == "pick-late")).created_at = at + timedelta(hours=1)
        db.commit()
    verified = [c["shipment"] for c in chains() if c["status"] == "已确认"]
    assert verified == [sent["shipment_no"]]


def test_two_orders_contend_for_same_last_unit():
    batch = receive("recv-race",1)["batch_no"]
    rows = [order("LOT-RACE-1"),order("LOT-RACE-2")]

    def dispatch(row):
        return client.post(paths(row)[0],json=ship(row,"race-"+row["id"],[(batch,1)]),headers=OPS).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(dispatch,rows)) == [200,400]
    with SessionLocal() as db:
        assert db.scalar(select(InventoryBatch.qty_remaining)) == 0
        assert db.get(InventoryBalance,"inv-a100-cn").available == 7
        assert len(db.scalars(select(AuditLog).where(AuditLog.action == outbound_lots.ACTION)).all()) == 1


def test_failure_after_post_rolls_back_all_writes(monkeypatch):
    batch = receive("recv-rollback", 2)["batch_no"]
    row = order("LOT-ROLLBACK")
    before = inventory()
    original = outbound_lots.record

    def fail(db,*args):
        original(db,*args)
        db.flush()
        raise ValueError("injected failure")

    monkeypatch.setattr(outbound_lots,"record",fail)
    post(paths(row)[0],ship(row,"pick-abort",[(batch,1)]),409)
    assert inventory() == before


@pytest.mark.parametrize("damage",["fingerprint","audit","receipt","balance"])
def test_damaged_evidence_cannot_confirm_or_fall_back_to_nearest_lot(damage):
    batch = receive("recv-check", 2)["batch_no"]
    row = order("LOT-CHECK")
    post(paths(row)[0],ship(row,"pick-check",[(batch,2)]))
    feedback(row)
    with SessionLocal() as db:
        if damage=="fingerprint":
            db.scalar(select(InventoryTransaction).where(InventoryTransaction.request_key=="pick-check")).request_fingerprint = None
        elif damage=="audit":
            db.scalar(select(AuditLog).where(AuditLog.action == outbound_lots.ACTION)).detail = "{}"
        elif damage=="balance":
            db.scalar(select(InventoryBatch)).qty_remaining = 2
        else:
            lot = db.scalar(select(InventoryBatch))
            db.scalar(select(PurchaseReceiptItem).where(PurchaseReceiptItem.receipt_id==lot.receipt_id)).passed_qty = 0
        db.commit()
    result = chains()
    assert len(result)==1 and result[0]["status"]=="缺少关联" and "supplier" not in result[0]
