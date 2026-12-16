"""Physical sale and return intake through both authorized application routes."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.core.database import SessionLocal
from app.domains.inventory import return_units
from app.models.entities import AuditLog, InventoryTransaction, ReturnOrder
from tests.test_agent09_outbound import chains, client, inventory, order, paths, post, receive, ship

pytestmark = pytest.mark.usefixtures("fresh_demo_db")
BASE = "/api/finance-rma/returns/"
SERIAL = "SERIAL-A9-SECRET"
LABEL = "PARCEL-SECRET-51"


def sale(qty=3, serials=True):
    a, b = (receive("scan-recv-"+n, 4)["batch_no"] for n in ("a","b"))
    row = order("SCAN-SALE", qty)
    data = ship(row, "scan-order", [(a, qty-1), (b, 1)])
    if serials:
        data["batch_allocations"][0]["serial_numbers"] = [SERIAL+str(n) for n in range(qty-1)]
        data["batch_allocations"][1]["serial_numbers"] = [SERIAL+"B"]
    post(paths(row)[0], data, user="us_ops")
    return row, a, b, data


def authorize(row, qty):
    ret = post(BASE.rstrip("/"), dict(order_id=row["id"], sku_id="sku-a100", requested_qty=qty,
               reason_category="quality_defect", customer_comment="The seam is torn."))
    url = BASE + ret["id"] + "/"
    post(url+"authorize", {})
    post(url+"tracking", dict(carrier="Demo", tracking_no=LABEL))
    return ret, "/api/inventory/rma/"+ret["id"]+"/qc-receive", url+"qc-receive"


def payload(*items, key="qc-scan-key", label=LABEL):
    return dict(request_key=key, return_scan=dict(tracking_no=label, items=list(items)),
                **{b+"_qty":sum(i["bucket"]==b for i in items) for b in ("damaged","sellable","hold")
                   if any(i["bucket"]==b for i in items)})


def unit(serial="B", bucket="damaged", batch=None):
    return dict(bucket=bucket, serial_no=SERIAL+serial if serial else None, batch_no=batch)


def results():
    return {c["batch_no"]:c.get("returned",[]) for c in chains() if c.get("batch_no")}


def test_verified_units_split_and_replay_across_both_routes():
    row, a, b, sent = sale()
    sent["batch_allocations"][0]["serial_numbers"].reverse()
    assert post(paths(row)[0],sent)["idempotent_replay"]
    sent["batch_allocations"][0]["serial_numbers"][0] = SERIAL+"changed"
    post(paths(row)[0],sent,409)
    ret, inv, finance = authorize(row,3)
    first = payload(unit(batch=b), unit("0","sellable"))
    result = post(inv,first,user="wh_wang")
    snap = inventory()
    first["return_scan"]["items"].reverse()
    assert post(finance,first,user="wh_wang")["idempotent_replay"]
    post(inv,dict(first,return_scan=None),409)
    post(finance,payload(unit("0"),unit("B","sellable")),409)
    post(inv,payload(unit(),key="q-duplicate"),409)
    assert inventory()==snap
    second = payload(unit("1","hold"),key="qc-hold",label="PARCEL-222")
    post(BASE+ret["id"]+"/tracking",dict(carrier="Demo",tracking_no="PARCEL-222"))
    post(inv,second,user="wh_wang")
    assert post(inv, first)["idempotent_replay"]
    snap = inventory()
    by_batch = results()
    assert sorted(x["initial_qc"] for x in by_batch[a])==["待检复核","良品可售"]
    assert by_batch[b][0]["qc_txn"] in result["txn_nos"]
    assert by_batch[b][0]["initial_qc"]=="次品隔离"
    assert all(x["return_no"]==ret["return_no"] and x["quantity"]==1 and x["status"]=="已确认"
               for group in by_batch.values() for x in group)
    assert inventory()==snap and not chains("us_ops")
    assert all(s not in str(by_batch)+str(snap)+str(chains()) for s in (SERIAL,LABEL))


def test_label_only_is_candidate_with_legacy_sale_and_no_autofill():
    row,a,b,_ = sale(serials=False)
    ret, inv, finance = authorize(row,2)
    post(inv,payload(unit()),409)
    scan = payload(unit(None,batch=b))
    post(finance,scan)
    assert post(inv,scan)["idempotent_replay"]
    post(inv,payload(unit(None,batch=b),key="overflow"),409)
    post(inv,dict(request_key="qc-without-scan",sellable_qty=1))
    post(inv,payload(unit(None,"sellable",a),key="qc-without-scan"),409)
    matched = results()
    assert matched[a]==[] and matched[b][0]["status"]=="候选"


def test_reject_invalid_identifiers_counts_permission_and_wrong_order_without_writes():
    row,a,b,_ = sale()
    _, inv, finance = authorize(row,2)
    post(inv,payload(unit()),403,"us_ops")
    post(finance,payload(unit()),403,"us_ops")
    snap = inventory()
    post(inv,payload(unit(),label="wrong"),409)
    post(inv,payload(unit("B",batch=a)),409)
    post(inv,payload(unit("wrong")),409)
    post(inv,payload(unit(None,batch="LOT-FAKE")),409)
    post(inv,payload(unit(),unit()),409)
    post(inv,payload(unit(None)),422)
    post(inv,dict(payload(unit()),damaged_qty=2),400)
    post(finance,dict(payload(unit()),sellable_qty=1),400)
    assert inventory()==snap
    other = order("OTHER-SCAN",1)
    data = ship(other,"other-ship",[(a,1)])
    data["batch_allocations"][0]["serial_numbers"]=[SERIAL+"B"]
    snap = inventory()
    post(paths(other)[0],data,409)
    assert inventory()==snap
    data["batch_allocations"][0]["serial_numbers"]=[SERIAL+"other"]
    post(paths(other)[0],data)
    post(finance,payload(unit("other")),409)


def test_serial_count_and_uniqueness_on_dispatch():
    a = receive("scan-duplicate",3)["batch_no"]
    row = order("SCAN-DUP",2)
    data = ship(row,"dispatch-dup",[(a,2)])
    before = inventory()
    for numbers, code in [([SERIAL],400),([SERIAL,SERIAL],400),(["A","B"],422)]:
        data["batch_allocations"][0]["serial_numbers"]=numbers
        post(paths(row)[0],data,code)
    assert inventory()==before


@pytest.mark.parametrize("damage",["manifest","registration","stock","serial"])
def test_corrupted_scan_cannot_confirm_return(damage):
    row,a,b,_ = sale()
    ret,inv,_ = authorize(row,1)
    post(inv,payload(unit()))
    assert results()[b][0]["status"]=="已确认"
    with SessionLocal() as db:
        if damage=="stock":
            db.scalar(select(InventoryTransaction).where(
                InventoryTransaction.request_key=="qc-scan-key:damaged")).qty_delta=2
        else:
            action = {"manifest":return_units.ACTION,"serial":"inventory.serial.back",
                      "registration":return_units.TRACK}[damage]
            db.scalar(select(AuditLog).where(AuditLog.action==action).order_by(AuditLog.created_at.desc())).detail="bad"
        db.commit()
    assert not results()[b]
    assert any("退件凭证冲突" in c["next_step"] for c in chains())


def test_serial_disambiguates_same_batch_shipped_on_two_waybills():
    batch = receive("recv-split-label",2)["batch_no"]
    row = order("SPLIT-LABEL",2)
    for n in ("1","2"):
        data = ship(row,"dispatch-part-"+n,[(batch,1)])
        data["batch_allocations"][0]["serial_numbers"]=[SERIAL+n]
        sent = post(paths(row)[0],data)
    ret, inv, _ = authorize(row,1)
    # The label alone cannot select either of two dispatches of the same batch.
    post(inv,payload(unit(None,batch=batch)),409)
    post(inv,payload(unit("2")))
    linked = [c for c in chains() if c.get("returned")]
    assert len(linked)==1 and linked[0]["shipment"]==sent["shipment_no"]
    assert linked[0]["returned"][0]["return_no"]==ret["return_no"]


def test_corrupted_first_parcel_blocks_new_claim_and_replay():
    row, a, b, _ = sale()
    _, inv, finance = authorize(row,2)
    post(inv,payload(unit()))
    with SessionLocal() as db:
        db.scalar(select(AuditLog).where(AuditLog.action==return_units.ACTION)).detail="{}"
        db.commit()
    snap = inventory()
    post(finance,payload(unit("0"),key="second-parcel"),409)
    post(inv,payload(unit()),409)
    assert inventory()==snap


def test_failed_return_evidence_write_rolls_back_stock_and_serial(monkeypatch):
    row, _, _, _ = sale()
    ret, inv, _ = authorize(row,1)
    before = inventory()
    original = return_units.record

    def stop(db, *args):
        original(db, *args)
        db.flush()
        raise return_units.HTTPException(409, "验收回滚")

    with monkeypatch.context() as m:
        m.setattr(return_units,"record",stop)
        post(inv,payload(unit()),409)
    assert inventory()==before
    with SessionLocal() as db:
        assert db.get(ReturnOrder,ret["id"]).received_qty==0
    post(inv,payload(unit()))
    assert any(c.get("returned") for c in chains())


def test_race_across_intake_routes_and_different_rmas():
    row,a,b,_ = sale()
    one, inv, _ = authorize(row,1)
    two, _, finance = authorize(row,1)

    def submit(url):
        return client.post(url,json=payload(unit(),key="race-"+url.split("/")[-2]),
                           headers={"X-Demo-User":"admin"}).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(submit,[inv,finance]))==[200,409]
    with SessionLocal() as db:
        assert sum(db.scalars(select(ReturnOrder.received_qty).where(ReturnOrder.order_id==row["id"])))==1
    assert len(results()[b])==1
