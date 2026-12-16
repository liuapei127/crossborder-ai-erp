"""Original serials can circulate only through fully reconciled, sellable receipts."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.core.database import SessionLocal
from app.domains.inventory import outbound_lots, return_units
from app.models.entities import AuditLog, InventoryBatch, InventoryBalance
from tests.test_agent09_outbound import WH, OPS, chains, client, inventory, order, paths, post, receive, ship
from tests.test_agent09_return_units import SERIAL, authorize, payload, unit

pytestmark = pytest.mark.usefixtures("fresh_demo_db")


def dispatch(row, batch, key, serials=("B",), reuse=None, warehouse=WH):
    body = ship(row, key, [(batch,len(serials))])
    body["warehouse_id"] = warehouse
    pick = body["batch_allocations"][0]
    pick["serial_numbers"] = [SERIAL+s for s in serials]
    if reuse is not None:
        pick["resale_qty"] = reuse
    return body


def choices(row, warehouse=WH):
    r = client.get(paths(row)[1], headers=OPS, params={"order_item_id":row["items"][0]["id"],
                                                       "warehouse_id":warehouse})
    assert r.status_code==200, r.text
    assert SERIAL not in r.text
    return r.json()


def seed(qty=1, outcome="sellable", scanned=True):
    batch = receive("cycle-receipt",qty)["batch_no"]
    row = order("CYCLE-FIRST",1)
    sent = post(paths(row)[0],dispatch(row,batch,"cycle-first"),user="us_ops")
    ret, inv, finance = authorize(row,1)
    body = payload(unit("B" if scanned else None,outcome,batch))
    receipt = post(inv,body,user="wh_wang")
    return batch, row, sent, ret, receipt


def balance(batch):
    with SessionLocal() as db:
        return (db.get(InventoryBalance,"inv-a100-cn").available,
                db.scalar(select(InventoryBatch.qty_remaining).where(InventoryBatch.batch_no==batch)))


def test_three_sales_two_good_returns_then_damaged_keep_immutable_proofs():
    batch, original, first, initial_rma, receipt = seed()
    assert balance(batch)==(8,0)
    numbers = [receipt["txn_nos"][0]]
    documents = [initial_rma["return_no"]]
    shipments = [first["shipment_no"]]
    for i, outcome in enumerate(("sellable","damaged"),2):
        row = order("CYCLE-"+str(i),1)
        stock = choices(row)
        assert stock["unbatched_available"]==7 and stock["items"][0]["remaining"]==0
        assert stock["items"][0]["resale_available"]==1
        body = dispatch(row,batch,"cycle-dispatch-"+str(i),reuse=1 if i==2 else None)
        url = paths(row)[0]
        sent = post(url,body,user="us_ops")
        shipments.append(sent["shipment_no"])
        assert sent["batch_allocations"]==[{"batch_no":batch,"qty":1,"resale_qty":1}]
        assert balance(batch)==(7,0)
        assert not choices(row)["items"]
        snap = inventory()
        assert post(url,body)["idempotent_replay"]
        post(url,dispatch(row,batch,body["request_key"],reuse=0),409)
        post(url,dispatch(row,batch,body["request_key"],("other",)),409)
        assert inventory()==snap
        ret, inv, finance = authorize(row,1)
        docs = payload(unit("B",outcome),key="cycle-return-"+str(i))
        post(finance,docs,user="wh_wang")
        again = post(inv,docs,user="wh_wang")
        assert again["idempotent_replay"]
        numbers.append(again["txn_nos"][0])
        documents.append(ret["return_no"])
    assert balance(batch)==(7,0)
    assert not choices(original)["items"]
    before = inventory()
    assert post(paths(original)[0],dispatch(original,batch,"cycle-first"))["idempotent_replay"]
    result = {x["shipment"]:x for x in chains()}
    assert set(result)==set(shipments)
    for i, no in enumerate(shipments):
        chain = result[no]
        assert chain["status"]=="已确认" and chain["batch_no"]==batch
        assert chain.get("resale_qty",0)==int(i>0)
        assert chain.get("resale_receipts",[])==sorted(numbers[:i])
        assert [x["return_no"] for x in chain["returned"]]==[documents[i]]
        assert [x["qc_txn"] for x in chain["returned"]]==[numbers[i]]
    assert inventory()==before and SERIAL not in str(result)+str(before)


@pytest.mark.parametrize("outcome,scanned",[("damaged",True),("hold",True),("sellable",False)])
def test_no_resale_of_quarantined_or_label_only_unit(outcome,scanned):
    batch,*_ = seed(2,outcome,scanned)
    other = order("BLOCK-RESALE",1)
    assert "resale_available" not in choices(other)["items"][0]
    snap = inventory()
    post(paths(other)[0],dispatch(other,batch,"blocked-resale",reuse=1),400)
    post(paths(other)[0],dispatch(other,batch,"implicit-reuse"),409)
    assert inventory()==snap


def test_mixed_pick_consumes_only_new_purchase_qty_and_cannot_bypass():
    batch,*_ = seed(2)
    other = order("MIX-SALE",10)
    url = paths(other)[0]
    before = inventory()
    post(url,ship(other,"loose-bypass",[],8,unbatched_qty=8),400)
    post(url,dispatch(other,batch,"wrong-wh",reuse=1,warehouse="wh-fba-us"),400)
    post(url,dispatch(other,batch,"bad-id",("fake",),1),400)
    post(url,dispatch(other,batch,"wrong-mode",reuse=0),400)
    assert before==inventory()
    body = dispatch(other,batch,"mixed",("B","new"),1)
    sent = post(url,body)
    assert sent["batch_allocations"][0]["resale_qty"]==1 and balance(batch)==(7,0)
    ret, inv, finance = authorize(other,2)
    post(inv,payload(unit("B","damaged"),unit("new","sellable"),key="mixed-qc"))
    assert balance(batch)==(8,0)
    assert choices(other)["items"][0]["resale_available"]==1


def test_fully_released_hold_can_be_resold_with_release_evidence():
    batch, _, _, ret, intake = seed(outcome="hold")
    row = order("CLEARED",1)
    assert choices(row)["items"]==[]
    data = dict(return_id=ret["id"],sku_id="sku-a100",warehouse_id=WH,
                to_sellable_qty=1,to_damaged_qty=0,request_key="release-unit")
    release = post("/api/inventory/hold-release",data)
    assert post("/api/inventory/hold-release",data)["idempotent_replay"]
    assert choices(row)["items"][0]["resale_available"]==1
    sent = post(paths(row)[0],dispatch(row,batch,"released-sale",reuse=1))
    authorize(row,1)
    match = next(c for c in chains() if c.get("shipment")==sent["shipment_no"])
    assert set(match["resale_receipts"])=={release["txn_no"],intake["txn_nos"][0]}
    assert balance(batch)==(7,0)
    with SessionLocal() as db:
        db.scalar(select(AuditLog).where(AuditLog.resource_id==release["txn_no"])).detail="{}"
        db.commit()
    assert not any(c.get("resale_qty") for c in chains())


def test_partial_or_mixed_release_never_assigns_serial_by_guess():
    batch = receive("hold-two",2)["batch_no"]
    row = order("TWO-HELD",2)
    post(paths(row)[0],dispatch(row,batch,"hold-both",("1","2")))
    ret, inv, _ = authorize(row,2)
    post(inv,payload(unit("1","hold"),unit("2","hold")))
    other = order("NO-GUESS",1)
    for i in (0,1):
        post("/api/inventory/hold-release",dict(return_id=ret["id"],sku_id="sku-a100",warehouse_id=WH,
             to_sellable_qty=1-i,to_damaged_qty=i,request_key="release-"+str(i)))
        assert choices(other)["items"]==[]
        post(paths(other)[0],dispatch(other,batch,"try-held",("1",),1),400)


def test_return_accepted_only_at_actual_receiving_warehouse():
    batch = receive("cross-warehouse",1)["batch_no"]
    row = order("CROSS-WH",1)
    post(paths(row)[0],dispatch(row,batch,"first-wh"))
    ret = post("/api/finance-rma/returns", dict(order_id=row["id"],sku_id="sku-a100",requested_qty=1,
               warehouse_id="wh-fba-us",reason_category="quality_defect",customer_comment="Seam is torn."))
    prefix = "/api/finance-rma/returns/"+ret["id"]+"/"
    post(prefix+"authorize",{})
    post(prefix+"tracking",dict(carrier="Demo",tracking_no="CROSS-PARCEL"))
    post(prefix+"qc-receive",payload(unit("B","sellable"),label="CROSS-PARCEL"))
    other = order("NEXT-WH",1)
    assert not choices(other)["items"]
    url = paths(other)[0]
    post(url,dispatch(other,batch,"wrong-origin",reuse=1),400)
    assert choices(other,"wh-fba-us")["items"][0]["resale_available"]==1
    sent = post(url,dispatch(other,batch,"correct-origin",reuse=1,warehouse="wh-fba-us"))
    authorize(other,1)
    assert next(c for c in chains() if c.get("shipment")==sent["shipment_no"])["resale_qty"]==1


def test_two_sales_compete_for_one_returned_serial():
    batch,*_ = seed()
    rows = [order("RESALE-A",1),order("RESALE-B",1)]
    def submit(row):
        body = dispatch(row,batch,"attempt-"+row["id"],reuse=1)
        return client.post(paths(row)[0],json=body,headers=OPS).status_code
    with ThreadPoolExecutor(2) as pool:
        statuses = sorted(pool.map(submit,rows))
    assert statuses[0]==200 and statuses[1] in (400,409)
    assert balance(batch)==(7,0)


def test_receipt_change_invalidates_downstream_proof():
    batch, original, first, ret, receipt = seed()
    row = order("AFTER-SALE",1)
    sent = post(paths(row)[0],dispatch(row,batch,"sale-before-tamper",reuse=1))
    authorize(row,1)
    with SessionLocal() as db:
        db.scalar(select(AuditLog).where(AuditLog.action==return_units.ACTION)).detail="{}"
        db.commit()
    assert all(c.get("shipment")!=sent["shipment_no"] or c["status"]!="已确认" for c in chains())
    assert not any(c.get("resale_qty") for c in chains())


def test_transaction_abort_does_not_burn_resale_right(monkeypatch):
    batch,*_ = seed()
    row = order("RETRY-RESALE",1)
    body = dispatch(row,batch,"retry-sale",reuse=1)
    original = outbound_lots.record
    before = inventory()
    def fail(db,*args):
        original(db,*args)
        db.flush()
        raise ValueError("验收回滚")
    with monkeypatch.context() as m:
        m.setattr(outbound_lots,"record",fail)
        post(paths(row)[0],body,409)
    assert before==inventory()
    post(paths(row)[0],body)
    assert balance(batch)==(7,0)
