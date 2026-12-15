"""Wave 2 仓储、调拨、盘点、物流对账与只读智能体回归。"""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.ai.agents.inventory import tools
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import (
    AuditLog, FbaShipmentPlan, FinancialTransaction, HandoffTodo, InventoryTransaction, ReturnOrder,
    SalesOrder, Shipment, StocktakeSnapshot,
)
from app.seed import FBA_UK, FBA_US, SZ, UK, US

client = TestClient(app)
WH = "wh_wang"
PLAN = "fba-plans/plan-sz-1211"
QC = "rma/ret-sz-005/qc-receive"
SKU = "sku-a100"
LOCAL = {"sku_id": SKU, "warehouse_id": SZ}


@pytest.fixture(autouse=True)
def demo(monkeypatch, fresh_demo_db):
    monkeypatch.setattr(tools, "invoke_qwen_text",
                        lambda *args, **kwargs: (kwargs["fallback_text"], "deterministic-fallback"))


def no_money(value):
    if isinstance(value, dict):
        assert not set(value).intersection({
            "unit_cost", "sale_price", "amount", "unit_price", "total_amount", "base_amount",
            "inspection_fee", "quote_amount", "freight_fee", "freight_amount",
        })
        for child in value.values():
            no_money(child)
    elif isinstance(value, list):
        for child in value:
            no_money(child)


def api(path, data=None, user=WH, status=200):
    url = "/api/" + (path if path.startswith(("ai/", "finance-rma/")) else "inventory/" + path)
    response = client.request("GET" if data is None else "POST", url, headers={"X-Demo-User": user}, json=data)
    assert response.status_code == status, response.text
    result = response.json()
    if user == WH:
        no_money(result)
    return result


def balance(warehouse=SZ):
    return api(f"balances?sku_code=SKU-A100&warehouse_id={warehouse}", user="admin")["items"][0]


def test_inventory_warehouse_scope_and_transaction_operators():
    assert [w["id"] for w in api("warehouses")["items"]] == [SZ]
    for path in ("balances", "age-analysis", "transactions", "shipments", "stocktakes"):
        assert all(x["warehouse_id"] == SZ for x in api(path)["items"])
    api(f"balances?warehouse_id={FBA_US}", status=403)
    assert api("balances")["items"][0]["stock_pool"] == "A_LOCAL"
    assert balance(FBA_US)["stock_pool"] == "B_FBA"
    assert (balance(FBA_US)["recent_daily_sales"], balance(FBA_US)["cover_days"]) == (5.29, 3.4)
    flow = api("transactions?limit=1")["items"][0]
    assert flow["sku_code"] == "SKU-A100" and flow["warehouse_code"] == "SZ-CN"
    assert flow["operator_name"] == "陈总控 · 系统管理员" and flow["operator_role"] == "admin"
    with SessionLocal() as db:
        db.get(InventoryTransaction, flow["id"]).operator_id = "legacy"
        db.commit()
    assert api("transactions")["items"][0]["operator_name"] == "系统演示操作员"
    assert all(t["operator_name"] and "undefined" not in t["operator_name"]
               for t in api("transactions", user="admin")["items"])


def test_age_buckets_and_qc_workbench():
    rows = api("age-analysis", user="admin")["items"]
    assert {x["age_risk"] for x in rows} == {"high_90d", "watch_60d", "healthy"}
    assert all(len(x["buckets"]) == 5 and sum(x["buckets"].values()) == x["on_hand"] for x in rows)
    work = api("qc-workbench")
    assert {i["remaining_qty"] for p in work["pending_pos"] for i in p["items"]} == {100, 40}
    assert {r["return_no"] for r in work["pending_returns"]} == {"RMA-20261211-005", "RMA-20261211-006"}
    assert work["holds"][0]["inspection_hold"] == 2
    assert "unit_cost" in api("qc-workbench", user="admin")["pending_pos"][0]["items"][0]


def test_qc_receives_once_and_hands_off_to_finance():
    # 基线深圳仓为 10 件，先用真实出库将实收前库存降到 4。
    api("scan-outbound", {**LOCAL, "qty": 6, "request_key": "prepare"})
    before = balance()
    assert before["on_hand"] == 4
    data = dict(sellable_qty=1, damaged_qty=0, request_key="qc-one", note="实物完好")
    first = api(QC, data)
    assert first["balance"]["on_hand"] == 5
    assert first["balance"]["available"] == before["available"] + 1
    assert api(QC, data)["idempotent_replay"]
    assert balance()["on_hand"] == 5
    with SessionLocal() as db:
        ret = db.get(ReturnOrder, "ret-sz-005")
        assert (ret.received_qty, ret.qc_sellable_qty, ret.qc_by, ret.status) == (1, 1, "u-warehouse", "received")
        todos = list(db.scalars(select(HandoffTodo).where(HandoffTodo.ref_id == ret.return_no)))
        assert len(todos) == 2
        assert {(t.target_role, t.status) for t in todos} == {("warehouse", "done"), ("finance", "open")}
        finance = next(t for t in todos if t.target_role == "finance")
        assert (finance.target_module, finance.source_role) == ("rma", "warehouse")


def test_qc_empty_excess_and_unauthorized():
    assert api(QC, {"request_key": "zero"}, status=400)["detail"] == "实收数量合计必须大于 0"
    api(QC, dict(request_key="excess", sellable_qty=1, hold_qty=1), status=400)
    api(QC, dict(request_key="bad", sellable_qty=-1), status=422)
    api(QC, dict(request_key="no-stock", damaged_qty=1), "buyer_li", 403)
    assert balance()["on_hand"] == 10


def test_qc_mixed_buckets_replay_and_payload_conflict():
    with SessionLocal() as db:
        db.get(ReturnOrder, "ret-sz-005").requested_qty = 3
        db.commit()
    data = dict(sellable_qty=1, damaged_qty=1, hold_qty=1, request_key="mixed")
    first = api(QC, data)
    assert len(first["txn_nos"]) == 3
    assert api(QC, data)["idempotent_replay"]
    api(QC, {**data, "damaged_qty": 0}, status=400)
    b = balance()
    assert (b["on_hand"], b["damaged"], b["inspection_hold"], b["available"]) == (13, 2, 3, 8)
    api("hold-release", {**LOCAL, "to_sellable_qty": 1, "request_key": "ambiguous"}, status=400)


@pytest.mark.parametrize("explicit", [True, False])
def test_release_hold_links_return_and_closes_task(explicit):
    data = {**LOCAL, "to_sellable_qty": 1, "to_damaged_qty": 0, "request_key": "check"}
    if explicit:
        data["return_id"] = "ret-sz-006"
    api("hold-release", {**data, "to_sellable_qty": 0}, status=400)
    api("hold-release", {**data, "to_sellable_qty": 2}, status=400)
    result = api("hold-release", data)
    assert result["return_order"]["hold_qty"] == 0 and result["return_order"]["qc_sellable_qty"] == 1
    assert api("hold-release", data)["idempotent_replay"]
    b = balance()
    assert (b["inspection_hold"], b["on_hand"], b["available"]) == (1, 10, 8)
    with SessionLocal() as db:
        tasks = db.execute(select(HandoffTodo.target_role, HandoffTodo.status).where(
            HandoffTodo.ref_id == "RMA-20261211-006")).all()
        assert ("warehouse", "done") in tasks
        assert ("finance", "open") in tasks
        assert db.get(ReturnOrder, "ret-sz-006").qc_sellable_qty == 1


def test_scan_outbound_request_key_and_warehouse_access():
    data = {**LOCAL, "qty": 1, "request_key": "scan-1"}
    api("scan-outbound", {**data, "warehouse_id": FBA_US}, status=403)
    api("scan-outbound", {**data, "qty": 8}, status=400)
    first = api("scan-outbound", data)
    assert first["txn"]["operator_name"] == "王强 · 仓库与质检主管"
    assert api("scan-outbound", data)["idempotent_replay"]
    api("scan-outbound", {**data, "qty": 2}, status=400)
    assert balance()["on_hand"] == 9
    assert api("transactions")["items"][0]["operator_name"] == "王强 · 仓库与质检主管"


def ship_plan():
    plan = api("fba-plans")["items"][0]
    assert plan["plan_no"] == "TRF-SZ-1211" and plan["items"][0]["sku_code"] == "SKU-A100"
    assert api(PLAN + "/approve-lock", {})["status"] == "approved"
    assert balance()["reserved"] == 2
    api(PLAN + "/approve-lock", {}, status=400)
    result = api(PLAN + "/ship", {})
    assert result["shipment_no"] and "balance" not in result
    assert result["items"][0]["shipped_qty"] == 2
    local = balance()
    assert (local["on_hand"], local["reserved"], balance(FBA_US)["inbound"]) == (8, 0, 22)
    assert not api("shipments")["items"]
    return result["shipment_no"]


def test_fba_split_receive_idempotency_and_delivery():
    shipment_no = ship_plan()
    path = PLAN + "/receive"
    first = dict(sku_id=SKU, receive_qty=1, request_key="receive-1")
    api(path, first, status=403)
    partial = api(path, first, "admin")
    assert (partial["plan_status"], partial["item_received_qty"]) == ("partially_received", 1)
    replay = api(path, first, "admin")
    assert replay["idempotent_replay"] and replay["item_received_qty"] == 1
    api(path, first, status=403)
    assert (balance(FBA_US)["on_hand"], balance(FBA_US)["inbound"]) == (23, 21)
    excess = api(path, {**first, "receive_qty": 2, "request_key": "too-many"}, "admin", 400)
    assert excess["detail"] == "签收数量超过在途待收数量"
    second = {**first, "request_key": "receive-2"}
    assert api(path, second, "admin")["plan_status"] == "received"
    replay = api(path, second, "admin")
    assert replay["idempotent_replay"] and replay["item_received_qty"] == 2
    assert (balance(FBA_US)["on_hand"], balance(FBA_US)["inbound"]) == (24, 20)
    ships = api("shipments", user="admin")["items"]
    assert next(s for s in ships if s["shipment_no"] == shipment_no)["status"] == "delivered"


def test_concurrent_receive_and_foreign_key_reuse():
    ship_plan()
    path = PLAN + "/receive"
    data = dict(sku_id=SKU, receive_qty=2, request_key="simultaneous")
    api(path, {**data, "request_key": "fba-lock:plan-sz-1211:plan-item-1211"}, "admin", 400)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: api(path, data, "admin"), range(2)))
    assert sorted(r["idempotent_replay"] for r in results) == [False, True]
    assert balance(FBA_US)["on_hand"] == 24


def make_plan(*skus, source=SZ, user=WH):
    data = dict(from_warehouse_id=source, to_warehouse_id=FBA_US, store_id=US,
                items=[dict(sku_id=sku, planned_qty=1) for sku in skus])
    return "fba-plans/" + api("fba-plans", data, user)["id"]


@pytest.mark.parametrize("store, warehouse", [(UK, FBA_US), (US, FBA_UK)])
def test_fba_site_mismatch_rejected_before_creating_plan(store, warehouse):
    data = dict(from_warehouse_id=SZ, to_warehouse_id=warehouse, store_id=store,
                items=[dict(sku_id=SKU, planned_qty=1)])
    before = api("fba-plans", user="admin")["items"]
    api("fba-plans", data, "buyer_li", 400)
    assert api("fba-plans", user="admin")["items"] == before


def test_legacy_fba_site_mismatch_blocks_submission_lock_and_shipping_but_not_cancellation():
    path = make_plan(SKU)
    plan_id = path.split("/")[-1]

    def change_site(store):
        with SessionLocal() as db:
            db.get(FbaShipmentPlan, plan_id).store_id = store
            db.commit()

    change_site(UK)
    api(path + "/submit", {}, status=400)
    api(path + "/packing", dict(box_no="B-01", weight_kg=1, length_cm=10, width_cm=10, height_cm=10), status=400)
    api(path + "/approve-lock", {}, status=400)
    assert balance()["reserved"] == 0
    change_site(US)
    assert api(path + "/approve-lock", {})["status"] == "approved"
    change_site(UK)
    before = balance()
    api(path + "/ship", {}, status=400)
    assert balance() == before
    with SessionLocal() as db:
        plan = db.get(FbaShipmentPlan, plan_id)
        assert plan.status == "approved" and not plan.shipment_no
    api(path + "/cancel", {})
    assert balance()["reserved"] == 0


def test_fba_site_mismatch_rejects_new_receipt_and_preserves_prior_replay():
    ship_plan()
    path = PLAN + "/receive"
    first = dict(sku_id=SKU, receive_qty=1, request_key="receive-before")
    assert api(path, first, "admin")["item_received_qty"] == 1
    with SessionLocal() as db:
        db.get(FbaShipmentPlan, "plan-sz-1211").store_id = UK
        db.commit()
    before = balance(FBA_US)
    assert api(path, first, "admin")["idempotent_replay"]
    api(path, {**first, "request_key": "receive-after"}, "admin", 400)
    assert balance(FBA_US) == before
    with SessionLocal() as db:
        plan = db.get(FbaShipmentPlan, "plan-sz-1211")
        assert plan.status == "partially_received" and plan.items[0].received_qty == 1
        assert not db.scalar(select(InventoryTransaction).where(InventoryTransaction.request_key == "receive-after"))


@pytest.mark.parametrize("rejected", [False, True])
def test_cancel_fba_plan_closes_pending_todos(rejected):
    path = make_plan(SKU)
    plan = api(path + "/submit", {})
    if rejected:
        api(path + "/reject", {"reason": "仓容不足"}, "boss")
    tasks = select(HandoffTodo).where(HandoffTodo.ref_type == "fba_plan", HandoffTodo.ref_id == plan["plan_no"])
    with SessionLocal() as db:
        assert db.scalar(tasks.where(HandoffTodo.status == "open")).todo_type == (
            "rejected" if rejected else "approval")
    assert api(path + "/cancel", {})["status"] == "cancelled"
    api(path + "/cancel", {}, status=400)
    with SessionLocal() as db:
        assert all(t.status == "done" and t.is_read and t.resolved_at for t in db.scalars(tasks))
    assert balance()["reserved"] == 0


def test_fba_draft_rollback_and_cancel():
    invalid = make_plan(SKU, "sku-a200")
    assert balance()["reserved"] == 0
    api(invalid + "/approve-lock", {}, status=400)
    assert balance()["reserved"] == 0
    plan = make_plan(SKU, user="buyer_li")
    api(plan + "/ship", {}, status=400)
    api(plan + "/approve-lock", {}, "boss")
    assert balance()["reserved"] == 1
    api(plan + "/ship", {}, "buyer_li", 403)
    api(plan + "/cancel", {})
    assert balance()["reserved"] == 0
    api(plan + "/ship", {}, status=400)


def test_multi_sku_shipments_and_missing_eta():
    plan = api("fba-plans", dict(
        from_warehouse_id=FBA_US, to_warehouse_id=FBA_UK, store_id="store-amz-uk",
        items=[dict(sku_id=sku, planned_qty=1) for sku in (SKU, "sku-a200")],
    ), "admin")
    path = "fba-plans/" + plan["id"]
    api(path + "/approve-lock", {}, status=403)
    api(path + "/approve-lock", {}, "admin")
    tracking = api(path + "/ship", {}, "admin")["shipment_no"]
    rows = api("logistics-overview", user="admin")["eta_vs_stockout_chart"]
    pending = [s for s in rows if s["tracking_no"] == tracking]
    assert len(pending) == 2
    assert all(r["eta_pending"] and r["stockout_gap_days"] is None for r in pending)
    for sku, status in ((SKU, "partially_received"), ("sku-a200", "received")):
        result = api(path + "/receive", dict(sku_id=sku, receive_qty=1, request_key=sku), "admin")
        assert result["plan_status"] == status
    with SessionLocal() as db:
        statuses = list(db.scalars(select(Shipment.status).where(Shipment.tracking_no == tracking)))
        assert statuses == ["delivered", "delivered"]


def test_partial_count_stays_draft_until_last_line_and_legacy_snapshots_cannot_post():
    snap = api("stocktakes", {"warehouse_id": FBA_US}, "admin")
    path = "stocktakes/" + snap["id"]
    counts = [{"sku_id": i["sku_id"], "counted_on_hand": i["book_on_hand"]} for i in snap["items"]]
    assert len(counts) > 1
    counts[0]["counted_on_hand"] += 1
    partial = api(path + "/count", {"items": counts[:1]}, "admin")
    assert partial["status"] == "draft"
    assert sum(i["counted_on_hand"] is None for i in partial["items"]) == len(counts) - 1
    api(path + "/post", {}, "admin", 400)
    with SessionLocal() as db:
        db.get(StocktakeSnapshot, snap["id"]).status = "counted"  # Old incomplete snapshot
        db.commit()
    api(path + "/post", {}, "admin", 400)
    with SessionLocal() as db:
        assert not db.scalar(select(InventoryTransaction).where(InventoryTransaction.ref_id == snap["stocktake_no"]))
    completed = api(path + "/count", {"items": counts[1:]}, "admin")
    assert completed["status"] == "counted"
    posted = api(path + "/post", {}, "admin")
    assert posted["status"] == "posted"
    assert sum(bool(i["adjustment_txn_no"]) for i in posted["items"]) == 1
    api(path + "/post", {}, "admin", 400)


def test_stocktake_applies_delta_while_warehouse_keeps_operating():
    snap = api("stocktakes", {"warehouse_id": SZ})
    assert snap["items"][0]["book_on_hand"] == 10
    path = "stocktakes/" + snap["id"]
    api(path + "/post", {}, status=400)
    api("scan-outbound", {**LOCAL, "qty": 2, "request_key": "during-count"})
    counts = {"items": [{"sku_id": SKU, "counted_on_hand": 9}]}
    counted = api(path + "/count", counts)
    assert counted["items"][0]["variance_qty"] == -1
    assert balance()["on_hand"] == 8
    posted = api(path + "/post", {})
    assert posted["status"] == "posted" and posted["posted_at"] and posted["posted_by"] == "u-warehouse"
    assert balance()["on_hand"] == 7
    line = api("stocktakes")["items"][0]["items"][0]
    txn = next(t for t in api("transactions")["items"] if t["txn_no"] == line["adjustment_txn_no"])
    assert txn["txn_type"] == "post_stocktake_adjustment" and txn["qty_delta"] == -1
    assert txn["request_key"] == f"stk:{snap['id']}:{line['id']}"
    api(path + "/count", counts, status=400)
    api(path + "/post", {}, status=400)


def test_stocktake_access_and_non_sellable_protection():
    api("stocktakes", {"warehouse_id": FBA_US}, status=403)
    foreign = api("stocktakes", {"warehouse_id": FBA_US}, "admin")
    assert not api("stocktakes")["items"]
    for wh, expected in ((foreign, 403), (api("stocktakes", {"warehouse_id": SZ}), 200)):
        path = "stocktakes/" + wh["id"]
        result = api(path + "/count", {"items": [{"sku_id": SKU, "counted_on_hand": 0}]}, status=expected)
        if expected == 200:
            assert result["status"] == "counted" and result["items"][0]["counted_on_hand"] == 0
        api(path + "/post", {}, status=403 if expected == 403 else 400)
    assert balance()["on_hand"] == 10


def test_logistics_stockout_and_actions_within_scope():
    overview = api("logistics-overview")
    assert overview["pending_plans"][0]["plan_no"] == "TRF-SZ-1211"
    assert overview["pending_rma_parcels"][0]["return_no"] == "RMA-20261211-005"
    assert not overview["shipments"] and not overview["eta_vs_stockout_chart"]
    rows = api("logistics-overview", user="admin")["eta_vs_stockout_chart"]
    uk = next(r for r in rows if r["sku_code"] == "SKU-A400")
    assert (uk["cover_days"], uk["eta_days"], uk["stockout_gap_days"]) == (3.0, 11, 8.0)
    assert not uk["eta_pending"]


def test_freight_permissions_and_store_scope():
    assert api("freight-bills", status=403)["detail"] == "仓库岗位无权查看物流费用账单"
    api("freight-bills/frt-us/confirm", {}, status=403)
    api("freight-bills/frt-us/confirm", {}, "boss", 403)
    assert {b["store_id"] for b in api("freight-bills", user="us_ops")["items"]} == {US}


def test_freight_booking_audited_once_without_profit_change():
    def profit():
        return api("finance-rma/profit?days=7", user="fin_wu")["totals_by_currency"]["USD"]["contribution_profit"]

    before = profit()
    with SessionLocal() as db:
        count = db.scalar(select(func.count()).select_from(FinancialTransaction))
    bill = api("freight-bills/frt-us/confirm", {}, "fin_wu")
    assert (bill["bill_no"], bill["currency"], bill["total_amount"]) == ("FRT-US-1206", "USD", 85.5)
    assert bill["status"] == "booked" and bill["booked_at"]
    assert api("freight-bills/frt-us/confirm", {}, "fin_wu")["idempotent_replay"]
    assert profit() == before
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(FinancialTransaction)) == count
        assert db.scalar(select(HandoffTodo.status).where(HandoffTodo.ref_id == bill["bill_no"])) == "done"
        logs = list(db.scalars(select(AuditLog).where(AuditLog.resource_id == bill["bill_no"])))
        assert len(logs) == 1 and logs[0].user_id == "u-finance"


def test_agents_filter_scope_and_preserve_gap_and_qc_evidence():
    for name in ("inventory_health", "logistics_eta_risk"):
        path = "ai/scenarios/" + name
        result = api(path, {})
        assert "RMA-20261211-005" in str(result["findings"]) and "待复检" in str(result["findings"])
        assert "FBA-INB-" not in str(result) and "SKU-A400" not in str(result)
        api(path, {"warehouse_id": FBA_UK}, status=403)
        api(path, {"sku_code": "SKU-A400"}, status=403)
    health = api("ai/scenarios/inventory_health", {}, "admin")
    assert all(text in str(health["evidence"]) for text in ("A_LOCAL", "B_FBA", "inbound"))
    eta = api("ai/scenarios/logistics_eta_risk", {"warehouse_id": FBA_UK}, "admin")
    assert len(eta["evidence"]) == 1
    assert eta["evidence"][0]["value"] == 8 and "stockout_gap_days" in eta["evidence"][0]["metric"]


def test_no_sales_no_invented_cover_or_gap():
    with SessionLocal() as db:
        for order in db.scalars(select(SalesOrder).where(SalesOrder.store_id == US)):
            order.status = "cancelled"
        db.commit()
    row = balance(FBA_US)
    assert row["recent_daily_sales"] == 0 and row["cover_days"] is None
    chart = api("logistics-overview", user="admin")["eta_vs_stockout_chart"]
    us = next(r for r in chart if r["warehouse_id"] == FBA_US)
    assert not us["eta_pending"] and us["stockout_gap_days"] is None
    eta = api("ai/scenarios/logistics_eta_risk", {"warehouse_id": FBA_US}, "admin")
    assert eta["evidence"][0]["value"] is None
    assert "覆盖天数未知" in eta["findings"][0]["detail"]


def test_fba_shortage_is_visible_before_lock_and_overseas_route_is_distinct():
    body = dict(from_warehouse_id=SZ, to_warehouse_id=FBA_US, store_id=US,
                items=[dict(sku_id=SKU, planned_qty=999)])
    before = balance()
    result = api("fba-plans", body)
    assert result["route_type"] == "domestic" and result["items"][0]["shortage_qty"] == 999 - before["available"]
    path = "fba-plans/" + result["id"]
    api(path + "/approve-lock", {}, status=400)
    assert balance() == before
    overseas = dict(body, from_warehouse_id=FBA_US, to_warehouse_id=FBA_UK, store_id=UK)
    api("fba-plans", overseas, status=403)
    plan = api("fba-plans", overseas, "admin")
    assert plan["route_type"] == "overseas" and plan["items"][0]["shortage_qty"] > 0
    listed = next(r for r in api("fba-plans", user="admin")["items"] if r["id"] == plan["id"])
    assert listed["route_type"] == "overseas" and listed["items"] == plan["items"]
