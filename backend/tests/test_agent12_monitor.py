"""Procurement timing and risk patrol tests with an explicit operational date."""
from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.ai.graphs import replenishment_investigation
from app.ai.rag import library
from app.core.database import SessionLocal
from app.core.security import employee_context
from app.domains.procurement import service, watch
from app.main import app
from app.models.entities import (
    AIActionDraft, FbaShipmentPlan, HandoffTodo, InventoryBalance, PurchaseOrder,
    RolePermission, Shipment, SupplierQuote, User,
)

client = TestClient(app)
RISK = "/api/procurement/risk-center"
AI = "/api/ai/replenishment/v2"
ORDER = "po-2026-001"
BUYER = {"X-Demo-User": "u-buyer"}


@pytest.fixture(autouse=True)
def setup(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(service, "decision_day", lambda: date(2026, 12, 16))
    monkeypatch.setattr(replenishment_investigation, "_choose", lambda *_: None)
    monkeypatch.setattr(library, "search_library", lambda *a, **kw: {"hits": []})


def post(url, data, status=200, user="u-buyer"):
    result = client.post(url, json=data, headers={"X-Demo-User": user})
    assert result.status_code == status, result.text
    return result.json()


def report():
    r = client.get(RISK, headers=BUYER)
    assert r.status_code == 200, r.text
    return r.json()


def receive(n, key=None):
    return post(f"/api/procurement/purchase-orders/{ORDER}/receive", dict(
        po_item_id="poi-001", request_key=key or uuid4().hex, passed_qty=n, hold_qty=2, damaged_qty=1))


def test_operational_day_history_consent_and_rollover(monkeypatch):
    sku = {"sku_code": "SKU-A100"}
    d = post(AI, sku)["decision"]
    assert d["decision_date"] == "2026-12-16" and d["recommended_qty"] == 310 and d["overdue_qty"] == 100
    assert [s["qty"] for s in d["overdue_scenarios"]] == [210, 210, 310]
    assert d["projection"]["end_date"] == "2027-02-13"
    old = post(AI, dict(sku, historical=True))["decision"]
    assert old["recommended_qty"] == 210 and old["historical"] and old["plan_hash"] != d["plan_hash"]
    create = dict(sku, mode="create_draft", receiving_warehouse_id="wh-sz-cn", request_key=uuid4().hex,
                  plan_hash=d["plan_hash"])
    post(AI, create, 409)
    post(AI, dict(create, historical=True, plan_hash=old["plan_hash"]), 409)
    post(AI, dict(create, plan_hash=old["plan_hash"], accept_overdue=True), 409)
    draft = post(AI, dict(create, accept_overdue=True))["draft_ref"]
    assert draft["payload"]["ordered_qty"] == 310
    monkeypatch.setattr(service, "decision_day", lambda: date(2026, 12, 17))
    post(f"/api/ai/drafts/{draft['draft_id']}/approve", {"approved": True}, 409, "u-admin")
    with SessionLocal() as db:
        assert db.get(AIActionDraft, draft["draft_id"]).status == "pending_approval"


def test_follow_po_and_reconfirm():
    url = RISK + "/orders/" + ORDER
    data = dict(previous="2026-12-15")
    post(url, data, 403, "u-warehouse")
    post(url, data)
    post(url, data)
    with SessionLocal() as db:
        tasks = db.scalars(select(HandoffTodo).where(HandoffTodo.ref_type == "a12_chase")).all()
        assert len(tasks) == 1 and tasks[0].status == "open"
    post(url, dict(data, expected="2026-12-14"), 400)
    post(url, dict(data, expected="2026-12-22"))
    post(url, data, 409)
    with SessionLocal() as db:
        assert db.get(PurchaseOrder, ORDER).expected_date == date(2026, 12, 22)
        assert db.get(HandoffTodo, tasks[0].id).status == "done"
    assert post(AI, {"sku_code": "SKU-A100"})["decision"]["recommended_qty"] == 210


def test_receipt_replay_qc_approval_and_cancel():
    receive(0)
    assert report()["arrivals"] == []
    key = uuid4().hex
    receive(6, key)
    receive(6, key)
    receive(3)
    rows = report()["arrivals"]
    assert sorted(r["qty"] for r in rows) == [3, 6]
    row = next(r for r in rows if r["qty"] == 6)
    assert row["hold"] == 2 and row["damaged"] == 1
    url = RISK + "/arrivals/" + row["receipt_id"]
    data = dict(version=row["version"])
    post(url, data, 403, "u-warehouse")
    post(url, dict(version="0"*64), 409)
    result = post(url, data)
    post(url, data, 409)
    assert len(report()["arrivals"]) == 1
    plan = "/api/inventory/fba-plans/" + result["id"]
    post(plan + "/approve-lock", {}, 409, "u-admin")
    with SessionLocal() as db:
        assert db.get(InventoryBalance, "inv-a100-cn").reserved == 0
        assert db.get(FbaShipmentPlan, result["id"]).items[0].planned_qty == 6
    post(plan + "/cancel", {})
    assert len(report()["arrivals"]) == 2
    post(url, data, 409)
    renewed = next(r for r in report()["arrivals"] if r["qty"] == 6)
    plan = "/api/inventory/fba-plans/" + post(url, dict(version=renewed["version"]))["id"]
    post(plan + "/submit", {})
    post(plan + "/approve-lock", {}, 200, "u-admin")
    with SessionLocal() as db:
        assert db.get(InventoryBalance, "inv-a100-cn").reserved == 6


def test_daily_once_per_user_and_scoped_risks():
    assert client.get(RISK, headers={"X-Demo-User": "u-warehouse"}).status_code == 403
    with SessionLocal() as db:
        shipment = db.scalar(select(Shipment).where(Shipment.shipment_no == "FBA-INB-20261204"))
        shipment.estimated_eta = date(2026, 12, 15)
        db.add(SupplierQuote(id="risk-quote", sku_id="sku-a100", supplier_id=db.get(SupplierQuote,
            "quote-sku-a100").supplier_id, currency="USD", version_no=2, unit_cost=12,
            moq=60, lead_time_days=10, created_by="u-buyer"))
        db.commit()
        actor = employee_context(db.get(User, "u-buyer"), db.get(RolePermission, "buyer"))
        assert watch.run_daily(db, actor)
        db.commit()
        assert not watch.run_daily(db, actor)
        assert len(db.scalars(select(HandoffTodo).where(HandoffTodo.ref_type == "a12_daily")).all()) == 1
    body = report()
    row = next(r for r in body["rows"] if r["sku"] == "SKU-A100")
    assert {"采购逾期", "物流延误", "报价上涨", "调拨机会"} <= {f["kind"] for f in row["flags"]}
    assert body["last_run"] and body["scanned"] >= 1 and body["urgent"] >= 1
    with SessionLocal() as db:
        db.get(User, "u-buyer").allowed_store_ids = "store-amz-uk"
        db.commit()
    assert "SKU-A100" not in str(report())


def test_live_selection_rechecks_existing_receipt_allocation():
    receive(7)
    arrival, = report()["arrivals"]
    post(RISK + "/arrivals/" + arrival["receipt_id"], {"version": arrival["version"]})
    plan = post(AI, {"sku_code": "SKU-A100"})["decision"]
    offer = plan["strategy"]["offers"][0]
    selected = offer["cases"][offer["best"]]
    create = dict(sku_code="SKU-A100", mode="create_draft", receiving_warehouse_id="wh-sz-cn",
                  request_key=uuid4().hex, plan_hash=plan["plan_hash"], accept_overdue=True,
                  adoption=dict(choice_id=selected["choice_id"], options=plan["strategy"]["options"],
                                include_transfer=True))
    post(AI, create, 409)
    create["adoption"]["include_transfer"] = False
    key = post(AI, create)["draft_ref"]["draft_id"]
    post(f"/api/ai/drafts/{key}/approve", {"approved": True}, 200, "u-admin")
    with SessionLocal() as db:
        order = db.scalar(select(PurchaseOrder).where(PurchaseOrder.source_draft_id == key))
        assert order.items[0].ordered_qty == selected["qty"]
        assert db.get(InventoryBalance, "inv-a100-cn").reserved == 0


def test_stale_samples_only_support_historical_simulation(monkeypatch):
    monkeypatch.setattr(service, "decision_day", lambda: date(2026, 12, 25))
    body = {"sku_code": "SKU-A100"}
    live = post(AI, body)["decision"]
    assert any("已过期" in b for b in live["blocks"]) and not live["strategy"]["offers"]
    post(AI, dict(body, mode="create_draft", receiving_warehouse_id="wh-sz-cn", request_key=uuid4().hex,
                  plan_hash=live["plan_hash"], accept_overdue=True), 409)
    historical = post(AI, dict(body, historical=True))["decision"]
    assert historical["recommended_qty"] == 210 and historical["strategy"]["best"] is not None
