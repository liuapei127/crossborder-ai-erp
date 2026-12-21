"""Cross-workspace invariants for settlement, procurement, returns and dispatch."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.main import app
from app.models.entities import HandoffTodo, PurchaseOrder, ReturnOrder, SalesOrder, SalesOrderItem

pytestmark = pytest.mark.usefixtures("fresh_demo_db")
client = TestClient(app)
F = "/api/finance-rma/"
S = "/api/sales-ads/"
P = "/api/procurement/"
I = "/api/inventory/"
PAY = F + "payment-requests"


def req(path, body=None, user="admin", code=200, verb=None):
    response = client.request(verb or ("POST" if body is not None else "GET"), path,
                              headers={"X-Demo-User": user}, json=body)
    assert response.status_code == code, (path, response.text[:320])
    return response.json()


def cash():
    return req(F + "cash-ledger", user="fin_wu")


def net():
    return cash()["totals_by_currency"].get("USD", {}).get("net_cash_flow", 0)


@pytest.mark.parametrize("first", ["finance", "ads", "simultaneous"])
def test_ad_bill_is_one_debit_across_entry_points(first):
    paths = [F + "settlements/ad-set-us/confirm", S + "ads/billing/ad-set-us/confirm"]
    before = net()
    if first == "simultaneous":
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda path: req(path, {}, "fin_wu"), paths))
    else:
        for path in paths if first == "finance" else reversed(paths):
            req(path, {}, "fin_wu")
    rows = [r for r in cash()["items"] if r["ref_id"] == "AD-SET-US-01"]
    assert [(r["category"], r["direction"], r["amount"]) for r in rows] == [("ad_billing", "outflow", 514.50)]
    assert net() == pytest.approx(before - 514.50)


def test_cash_is_actual_settlement_not_order_revenue():
    before = net()
    req(S + "ads/billing/set-us/confirm", {}, "fin_wu", 400)
    for _ in range(2):
        req(F + "settlements/set-us/confirm", {}, "fin_wu")
    assert net() == pytest.approx(before + 8594.50)
    assert [r["direction"] for r in cash()["items"] if r["category"] == "settlement_receipt"] == ["inflow"]


def approve(req_id):
    return req(f"{PAY}/{req_id}/approve", {"approved": True}, "boss")


def payment(amount=10, **kwargs):
    data = dict(purpose="advance", supplier_id="sup-gz-pet", amount=amount, currency="USD", note="独立样品预付")
    data.update(kwargs)
    key = req(PAY, data, "fin_wu")["id"]
    approve(key)
    return key


def test_payment_sources_and_remaining_balance():
    def choices():
        return {p["id"]: p for p in req(PAY, user="fin_wu")["payable_orders"]}

    oid = "po-2026-002"
    original = choices()[oid]
    assert original["remaining"] == 204
    req(PAY, dict(po_id=oid, amount=204.01), "fin_wu", 400)
    req(PAY, dict(po_id=oid, supplier_id="sup-sz-home", amount=10), "fin_wu", 400)
    req(PAY, dict(po_id=oid, amount=10, purpose="advance"), "fin_wu", 400)
    linked = req(PAY, dict(po_id=oid, amount=20), "fin_wu")
    assert linked["supplier_id"] == original["supplier_id"] and linked["currency"] == original["currency"]
    assert choices()[oid]["remaining"] == 184
    req(f"{PAY}/{linked['id']}/approve", dict(approved=False, reason="退回"), "boss")
    assert choices()[oid]["remaining"] == 204
    data = dict(supplier_id=original["supplier_id"], amount=450)
    req(PAY, data, "fin_wu", 400)
    req(PAY, dict(data, purpose="advance", note="  "), "fin_wu", 400)
    req(PAY, dict(purpose="other", amount=1, note="样品"), "fin_wu", 400)
    payment(450, purpose="other")
    assert choices()[oid]["remaining"] == 204
    # The original 60 received units at 5.10 already have a 306 request.
    req(P + "purchase-orders/" + oid + "/close-remaining", dict(reason="余量不再到货"), "buyer_li")
    assert oid not in choices()
    req(PAY, dict(po_id=oid, amount=0.01), "fin_wu", 400)


def test_cancelled_and_draft_po_cannot_start_payment():
    oid = "po-2026-003"
    req(PAY, dict(po_id=oid, amount=10), "fin_wu", 400)
    req(P + "purchase-orders/" + oid + "/cancel", dict(reason="停止采购"), "buyer_li")
    req(PAY, dict(po_id=oid, amount=10), "fin_wu", 400)
    assert oid not in {p["id"] for p in req(PAY, user="fin_wu")["payable_orders"]}


@pytest.mark.parametrize("stage", ["approve", "pay"])
def test_linked_payment_rechecks_purchase_status(stage):
    key = req(PAY, dict(po_id="po-2026-002", amount=10), "fin_wu")["id"]
    if stage == "pay":
        approve(key)
    with SessionLocal() as db:
        db.get(PurchaseOrder, "po-2026-002").status = "cancelled"
        db.commit()
    before = net()
    if stage == "pay":
        req(f"{PAY}/{key}/pay", dict(payment_ref="VOID"), "fin_wu", 400)
    else:
        req(f"{PAY}/{key}/approve", dict(approved=True), "boss", 400)
    assert net() == before


def test_combined_wire_validates_allocations_and_rejects_reuse():
    a, b, other = payment(10.10), payment(20.20), payment(5, supplier_id="sup-sz-home")
    different = payment(5, currency="GBP")
    path = f"{PAY}/{a}/pay"
    wire = dict(payment_ref="Wire-100")
    before = net()
    for key in (a, other, different):
        req(path, dict(wire, additional_ids=[key], total_amount=20.20 if key == a else 15.10), "fin_wu", 400)
    req(path, dict(wire, additional_ids=[b]), "fin_wu", 400)
    req(path, dict(wire, additional_ids=[b], total_amount=30.31), "fin_wu", 400)
    assert net() == before
    result = req(path, dict(wire, additional_ids=[b], total_amount=30.30), "fin_wu")
    assert result["paid_count"] == 2 and result["paid_total"] == 30.30
    req(f"{PAY}/{other}/pay", dict(payment_ref="  wire-100 "), "fin_wu", 409)
    paid = [r for r in req(PAY, user="fin_wu")["items"] if r["payment_ref"] == "Wire-100"]
    assert {r["id"] for r in paid if r["status"] == "paid"} == {a, b}
    assert [r["amount"] for r in cash()["items"] if r["payment_ref"] == "Wire-100"] == [30.30]
    assert net() == pytest.approx(before - 30.30)


def test_concurrent_wire_posts_only_once():
    keys = [payment(), payment()]

    def send(key):
        return client.post(f"{PAY}/{key}/pay", headers={"X-Demo-User": "fin_wu"},
                           json={"payment_ref": "BANK-RACE"}).status_code

    before = net()
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(send, keys)) == [200, 409]
    assert net() == before - 10
    rows = [r["status"] for r in req(PAY, user="fin_wu")["items"] if r["id"] in keys]
    assert sorted(rows) == ["approved_pending_payment", "paid"]


def test_disabled_supplier_not_selectable_or_usable_for_new_business():
    data = dict(supplier_id="sup-sz-home", sku_id="sku-a100", ordered_qty=5, unit_cost=9.2, auto_submit=False)
    draft = req(P + "purchase-orders", data, "buyer_li")
    pending = req(P + "purchase-orders", dict(data, auto_submit=True), "buyer_li")
    req(P + "suppliers/sup-sz-home", dict(status="disabled"), "buyer_li", verb="PATCH")
    assert "sup-sz-home" not in {s["id"] for s in req(P + "meta", user="buyer_li")["suppliers"]}
    req(P + "purchase-orders", data, "buyer_li", 400)
    req(P + "purchase-orders/" + draft["id"] + "/submit", {}, "buyer_li", 400)
    req(P + "purchase-orders/" + pending["id"] + "/approve", {}, "boss", 400)
    req(PAY, dict(purpose="advance", supplier_id="sup-sz-home", amount=1, note="样品"), "fin_wu", 400)


def test_finance_receives_real_historical_order_values(finance_without_sales):
    assert "sales" not in req("/api/system/me", user="fin_wu")["allowed_modules"]
    rows = req(F + "returns", user="fin_wu")
    orders = {o["id"]: o for o in rows["orders"]}
    assert set(orders) == {r["order_id"] for r in rows["items"]}
    assert orders["so-0011"]["total_amount"] == 149.95
    for key, order in orders.items():
        summary = req(F + "orders/" + key + "/refundable-summary", user="fin_wu")
        assert summary["order_id"] == key and summary["paid_amount"] == order["total_amount"]
        assert all(summary[field] == order[field] for field in ("order_no", "currency", "store_code"))
    limited = req(F + "returns", user="us_ops")
    assert all(o["store_id"] == "store-amz-us" for o in limited.get("orders", []))


def new_return(qty):
    row = req(F + "returns", dict(order_id="so-0002", requested_qty=qty, sku_code="SKU-A200"), "cs_amy")
    req(F + "returns/" + row["id"] + "/authorize", {}, "us_ops")
    return row


def refund(row, amount, key, code=200):
    return req(F + "refunds", dict(order_id="so-0002", return_id=row["id"], amount=amount,
                                    request_key=key), "cs_amy", code)


def limit(row):
    return req(F + "orders/so-0002/refundable-summary")["return_limits"][row["id"]]


def tasks(row):
    with SessionLocal() as db:
        return list(db.execute(select(HandoffTodo.target_role, HandoffTodo.status).where(
            HandoffTodo.ref_id == row["return_no"])))


@pytest.mark.parametrize("prefix", [I + "rma/", F + "returns/"])
def test_partial_receipts_share_tasks_and_refund_limits(prefix):
    row = new_return(2)
    path = prefix + row["id"] + "/qc-receive"
    first = dict(sellable_qty=1, request_key="qc-first")
    req(path, first, "wh_wang")
    req(path, first, "wh_wang")
    assert ("warehouse", "open") in tasks(row)
    assert tasks(row).count(("finance", "open")) == 1
    for endpoint, key in [("logistics-overview", "pending_rma_parcels"), ("qc-workbench", "pending_returns")]:
        pending = req(I + endpoint, user="wh_wang")[key]
        assert next(r["remaining_qty"] for r in pending if r["id"] == row["id"]) == 1
    assert limit(row) == 18.99
    refund(row, 37.98, "too-much", 400)
    rf = refund(row, 10, "partial")
    assert limit(row) == 8.99
    refund(row, 9, "excess", 400)
    req(F + "refunds/" + rf["id"] + "/decide", dict(approved=True), "fin_wu")
    req(F + "refunds/" + rf["id"] + "/confirm", {}, "fin_wu")
    assert limit(row) == 8.99
    req(path, dict(damaged_qty=1, request_key="qc-last"), "wh_wang")
    assert limit(row) == 27.98
    assert ("warehouse", "done") in tasks(row)
    assert ("finance", "open") in tasks(row)
    assert all(r["id"] != row["id"] for r in req(I + "logistics-overview")["pending_rma_parcels"])


def test_hold_is_not_inspection_and_release_opens_refund():
    row = new_return(1)
    path = I + "rma/" + row["id"] + "/qc-receive"
    req(path, dict(request_key="empty-inspection"), "wh_wang", 400)
    ret = req(path, dict(hold_qty=1, request_key="qc-hold"), "wh_wang")["return_order"]
    assert limit(row) == 0 and ("finance", "open") not in tasks(row)
    refund(row, 18.99, "hold-rf", 400)
    req(I + "hold-release", dict(return_id=row["id"], warehouse_id=ret["warehouse_id"], sku_id="sku-a200",
                                 to_sellable_qty=1, request_key="qc-release"), "wh_wang")
    assert limit(row) == 18.99 and ("finance", "open") in tasks(row)
    req(F + "refunds", dict(order_id="so-0011", return_id=row["id"], amount=1,
                           request_key="wrong-order"), "fin_wu", 400)
    refund(row, 18.99, "released-rf")


@pytest.mark.parametrize("stage", ["decide", "confirm"])
def test_refund_rechecks_inspected_limit(stage):
    row = new_return(1)
    req(I + "rma/" + row["id"] + "/qc-receive", dict(sellable_qty=1, request_key="qc-1"), "wh_wang")
    path = F + "refunds/" + refund(row, 18.99, "recheck")["id"] + "/"
    if stage == "confirm":
        req(path + "decide", dict(approved=True), "fin_wu")
    with SessionLocal() as db:
        ret = db.get(ReturnOrder, row["id"])
        ret.qc_sellable_qty, ret.hold_qty = 0, 1
        db.commit()
    before = net()
    req(path + stage, dict(approved=True) if stage == "decide" else {}, "fin_wu", 400)
    assert net() == before


def test_return_selection_uses_shipped_balances_by_sku():
    with SessionLocal() as db:
        db.add(SalesOrder(id="so-multi", order_no="SO-MULTI", platform_order_no="MULTI",
                          store_id="store-amz-us", order_date=date.today(), status="partially_shipped",
                          currency="USD", items=[
                              SalesOrderItem(id="x-1", sku_id="sku-a100", ordered_qty=1, shipped_qty=0,
                                             unit_price=Decimal("10")),
                              SalesOrderItem(id="x-2", sku_id="sku-a200", ordered_qty=1, shipped_qty=1,
                                             unit_price=Decimal("16"))]))
        db.commit()
    lines = req(F + "orders/so-multi/refundable-summary")["items"]
    assert {x["sku_id"]: x["returnable_qty"] for x in lines} == {"sku-a100": 0, "sku-a200": 1}
    data = dict(order_id="so-multi", requested_qty=1)
    req(F + "returns", dict(data, sku_id="sku-a100"), "cs_amy", 400)
    req(F + "returns", dict(data, sku_id="sku-a200"), "cs_amy")
    req(F + "returns", dict(data, sku_id="sku-a200"), "cs_amy", 400)


def plan_row(key, user="admin"):
    return next(p for p in req(I + "fba-plans", user=user)["items"] if p["id"] == key)


def test_transfer_receive_second_outstanding_line():
    plan = req(I + "fba-plans", dict(from_warehouse_id="wh-fba-us", to_warehouse_id="wh-fba-uk",
                                     store_id="store-amz-uk", items=[
                                         dict(sku_id=s, planned_qty=1) for s in ("sku-a100", "sku-a200")]))
    path = I + "fba-plans/" + plan["id"]
    req(path + "/approve-lock", {})
    req(path + "/ship", {})
    a, b = plan_row(plan["id"])["items"]
    first = dict(sku_id=a["sku_id"], receive_qty=1, request_key="recv-first")
    req(path + "/receive", first)
    req(path + "/receive", dict(first, request_key="extra"), code=400)
    pending = plan_row(plan["id"])
    assert "receive" in pending["actions"]
    assert [x["sku_id"] for x in pending["items"] if x["shipped_qty"] > x["received_qty"]] == [b["sku_id"]]
    req(path + "/receive", dict(first, sku_id=b["sku_id"], request_key="recv-last"))
    assert "receive" not in plan_row(plan["id"])["actions"]


@pytest.mark.parametrize("finish", ["cancel", "approve-lock"])
def test_transfer_approval_queue_revision_and_resubmission(finish):
    key = "plan-sz-1211"
    path = I + "fba-plans/" + key + "/"
    req(path + "submit", {}, "buyer_li")
    plan = plan_row(key, "boss")
    assert {"approve-lock", "reject"} <= set(plan["actions"])
    assert "approve-lock" not in plan_row(key, "buyer_li")["actions"]
    with SessionLocal() as db:
        todo = db.scalar(select(HandoffTodo).where(HandoffTodo.ref_id == plan["plan_no"],
                                                   HandoffTodo.status == "open", HandoffTodo.target_role == "approver"))
        assert (todo.target_module, todo.target_tab) == ("ai_workbench", "approvals")
    req(path + "approve-lock", {}, "buyer_li", 403)
    req(path + "reject", dict(reason="   "), "boss", 400)
    req(path + "reject", dict(reason="仓容不足"), "boss")
    assert {"revise", "submit", "cancel"} <= set(plan_row(key, "buyer_li")["actions"])
    req(path + "revise", dict(items=[dict(sku_id="unknown", planned_qty=2)]), "buyer_li", 400)
    changes = dict(items=[dict(sku_id=r["sku_id"], planned_qty=1) for r in plan["items"]])
    req(path + "revise", changes, "buyer_li")
    assert all(r["planned_qty"] == 1 for r in plan_row(key)["items"])
    if finish == "cancel":
        assert req(path + finish, {}, "buyer_li")["status"] == "cancelled"
    else:
        req(path + "submit", {}, "buyer_li")
        assert req(path + finish, {}, "boss")["status"] == "approved"


def test_shipping_key_binds_carrier():
    row = req(S + "orders/import", dict(store_id="store-amz-us", platform_order_no="RECHECK",
                                        msku="US-A100-BLK", qty=2, unit_price=10), "us_ops")["order"]
    payload = dict(order_item_id=row["items"][0]["id"], ship_qty=1, request_key="repeat-S", carrier="DHL")
    path = S + "orders/" + row["id"] + "/ship"
    req(path, dict(payload, carrier="  "), "us_ops", 422)
    original = req(path, payload, "us_ops")
    req(path, dict(payload, carrier="UPS"), "us_ops", 409)
    replay = req(path, payload, "us_ops")
    assert replay["idempotent_replay"] and original["shipment_no"] == replay["shipment_no"]


def test_pairing_candidates_are_scoped_to_the_order_store():
    row = req(S + "orders/import", dict(store_id="store-amz-uk", platform_order_no="MAP01", msku="UK-NEW-673",
                                        qty=1, unit_price=5), "cs_amy")["order"]
    orders = req(S + "orders?status=mapping_exception", user="cs_amy")["items"]
    choices = {s["id"] for o in orders if o["id"] == row["id"] for s in o["pairing_skus"]}
    assert "sku-a400" in choices and "sku-a100" not in choices
    path = S + "orders/" + row["id"] + "/pair-msku"
    req(path, dict(sku_id="sku-a100", create_listing=True), "cs_amy", 400)
    req(path, dict(sku_id="sku-a400", create_listing=True), "cs_amy")
