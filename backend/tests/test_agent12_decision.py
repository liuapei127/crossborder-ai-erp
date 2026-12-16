"""MySQL integration tests for Agent 12 diagnosis, idempotency and approval."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from contextlib import closing
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
import pytest
from sqlalchemy import func, select

from app.ai.graphs import replenishment_investigation
from app.core.database import SessionLocal
from app.domains.procurement.projection import post_arrival_shortage, simulate
from app.main import app
from app.models.entities import (
    AIActionDraft, FbaShipmentPlanItem, HandoffTodo, InventoryBalance, InventoryTransaction, PurchaseOrder,
    ReplenishmentRecommendation, SalesOrder, Shipment, Supplier,
)
from tests.replenishment_requests import confirmation, PATH

client = TestClient(app)
BASE = {"sku_code": "SKU-A100"}


@pytest.fixture(autouse=True)
def demo(fresh_demo_db, monkeypatch):
    # These examples assert the Dec 10 snapshot. Live and rollover cases use test_agent12_monitor.
    from datetime import date as snapshot_date
    monkeypatch.setattr("app.domains.procurement.service.decision_day", lambda: snapshot_date(2026, 12, 10))
    monkeypatch.setattr(replenishment_investigation, "_choose",
        lambda *a: AIMessage(content="直接下单99999件"))


def post(data, status=200, path=PATH):
    r = client.post(path, json=data, headers={"X-Demo-User": "u-admin"})
    assert r.status_code == status, r.text
    return r.json()


def snapshot():
    with SessionLocal() as db:
        return tuple(db.scalar(select(func.count()).select_from(model)) for model in (
            AIActionDraft, ReplenishmentRecommendation, PurchaseOrder, HandoffTodo, InventoryTransaction))


def test_diagnose_only_and_no_model_fabrications():
    before = snapshot()
    result = post(BASE)
    decision = result["decision"]
    assert not result["requires_approval"] and not result["draft_ref"]
    assert decision["recommended_qty"] == 210 and decision["pending_review_qty"] == 5
    assert "99999" not in result["summary"] and "挂起" not in str(result["limitations"])
    assert decision["supplier"]["on_time_rate"] == 0.94
    assert decision["sales_windows"]["14"]["qty"] == 72
    assert decision["projection"]["pre_arrival_lost"] == 56
    assert decision["projection"]["shadow_qty"] == 150
    for _ in range(2):
        again = post(dict(BASE, mode="diagnose"), path="/api/ai/replenishment/v2")
        assert again["decision"]["plan_hash"] == decision["plan_hash"]
    assert post(dict(BASE, transit_days=0))["decision"]["recommended_qty"] == 130
    post({}, 400)
    post(dict(BASE, extra={"mode": "create_draft"}), 400)
    post(dict(BASE, store_id="store-amz-uk"), 403)
    post(dict(BASE, mode="create_draft"), 400)
    longest = post(dict(BASE, target_cover_days=180, transit_days=90))["decision"]["projection"]
    assert len(longest["scenarios"][0]["daily"]) == 284
    assert before == snapshot()


def test_rep_full_inheritance():
    rows = post(dict(sales_window_days=14, target_cover_days=45, transit_days=15),
                path="/api/procurement/replenishment/recommendations/generate")["items"]
    rec = next(r for r in rows if r["sku_code"] == "SKU-A100")
    draft = post(confirmation(client, {"recommendation_id": rec["id"]}))["draft_ref"]
    assert rec["recommended_qty"] == draft["payload"]["ordered_qty"] == 280
    assert draft["payload"]["inputs"]["sales_window_days"] == 14


def test_concurrent_draft_requests_and_replay_after_approval():
    a = confirmation(client, BASE)
    b = dict(a, request_key=uuid4().hex)
    barrier = Barrier(2)

    def run(payload):
        with closing(TestClient(app)) as session:
            barrier.wait(timeout=10)
            response = session.post(PATH, json=payload, headers={"X-Demo-User": "u-admin"})
            assert response.status_code == 200, response.text
            return response.json()["draft_ref"]["draft_id"]

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(run, (a, b))
    assert first == second
    assert snapshot()[0] == 1
    post(dict(b, transit_days=0), 409)
    post(confirmation(client, dict(BASE, transit_days=0)), 409)
    post({"approved": True}, path=f"/api/ai/drafts/{first}/approve")
    for payload in a, b:
        replay = post(payload)
        assert replay["draft_ref"]["status"] == "executed"
        assert not replay["requires_approval"]
    assert snapshot()[0] == 1


@pytest.mark.parametrize("change", ["receipt", "eta", "po_date", "disabled", "sales"])
def test_stale_plan_does_not_close_or_execute(change):
    data = confirmation(client, BASE)
    draft = post(data)["draft_ref"]
    with SessionLocal() as db:
        if change == "receipt":
            db.get(InventoryBalance, "inv-a100-cn").on_hand += 300
        elif change == "eta":
            db.get(Shipment, "shp-fba-100").estimated_eta += timedelta(days=1)
        elif change == "po_date":
            db.get(PurchaseOrder, "po-2026-001").expected_date += timedelta(days=3)
        elif change == "disabled":
            db.get(Supplier, "sup-sz-home").status = "inactive"
        else:
            db.get(SalesOrder, "so-0066").status = "unpaid"
        db.commit()
    before = snapshot()
    path = f"/api/ai/drafts/{draft['draft_id']}/approve"
    review = client.get(path.replace("/approve", "/replenishment-review"),
                        headers={"X-Demo-User": "u-admin"})
    assert review.status_code == 200 and review.json()["changed"]
    post({"approved": True}, 409, path)
    assert snapshot() == before
    with SessionLocal() as db:
        assert db.get(AIActionDraft, draft["draft_id"]).status == "pending_approval"
    post({"approved": False}, path=path)
    post(dict(data, request_key=uuid4().hex), 409)


def test_two_existing_drafts_can_only_cover_gap_once():
    first = post(confirmation(client, BASE))["draft_ref"]
    with SessionLocal() as db:
        old = db.get(AIActionDraft, first["draft_id"])
        db.add(AIActionDraft(id="legacy-duplicate", request_key="legacy-second", title=old.title,
            action_type=old.action_type, payload_json=old.payload_json, evidence_json=old.evidence_json,
            status=old.status, created_by=old.created_by, expires_at=old.expires_at))
        db.commit()
    post({"approved": True}, path=f"/api/ai/drafts/{first['draft_id']}/approve")
    assert post(BASE)["decision"]["recommended_qty"] == 0
    post({"approved": True}, 409, "/api/ai/drafts/legacy-duplicate/approve")
    assert snapshot()[2] == 4


def test_manual_and_ai_commitments_are_exclusive():
    data = confirmation(client, BASE)
    draft = post(data)["draft_ref"]
    manual = dict(supplier_id="sup-sz-home", sku_id="sku-a100", ordered_qty=100,
                  unit_cost=9.2, auto_submit=True)
    post(manual, 409, "/api/procurement/purchase-orders")
    post({"approved": False}, path=f"/api/ai/drafts/{draft['draft_id']}/approve")
    post(manual, path="/api/procurement/purchase-orders")
    plan = post(BASE)["decision"]
    assert any(e["reason"] == "待审批" and not e["included"] for e in plan["supply_events"])
    post(dict(data, request_key=uuid4().hex, plan_hash=plan["plan_hash"]), 409)


def test_supply_dates_and_reconciliation():
    with SessionLocal() as db:
        db.get(PurchaseOrder, "po-2026-001").expected_date = date(2027, 5, 1)
        db.get(Shipment, "shp-fba-100").qty = 15
        db.commit()
    result = post(BASE)["decision"]
    assert result["recommended_qty"] == 330
    assert {e["reason"] for e in result["supply_events"]} == {"超出覆盖期", "余额与货件不符"}
    assert all(not e["included"] for e in result["supply_events"])
    assert result["blocks"]


def test_zero_and_lost_sales_projection():
    result = post({"sku_code": "SKU-A500"})
    assert result["decision"]["recommended_qty"] == 0
    assert not result["draft_ref"] and all(s["status"] != "interrupted" for s in result["graph_trace"])
    case = simulate(10, 5, 6, {3: 4, 6: 20})
    assert post_arrival_shortage(case, 4, 0) == 10
    assert [r["lost"] for r in case["daily"]] == [0, 0, 1, 5, 5, 0]
    case = simulate(10, 5, 6, {3: 4, 4: 10, 6: 20})
    assert case["lost_qty"] == case["gap_days"] == 1 and case["ending"] == 15


def test_partially_received_shipment_and_later_batch_are_not_double_counted():
    with SessionLocal() as db:
        line = db.get(FbaShipmentPlanItem, "plan-item-1211")
        line.planned_qty = line.shipped_qty = 20
        line.received_qty = 6
        old = db.get(Shipment, "shp-fba-100")
        old.request_key = "fba-shipment:plan-item-1211"
        db.add(Shipment(id="extra-inbound", shipment_no="FBA-LATER", warehouse_id=old.warehouse_id,
            sku_id=old.sku_id, shipment_type=old.shipment_type, status="shipped", qty=6,
            estimated_eta=old.estimated_eta + timedelta(days=3), tracking_no="later", request_key="later"))
        db.commit()
    d = post(BASE)["decision"]
    daily = d["projection"]["scenarios"][0]["daily"]
    assert [(r["day"], r["incoming"]) for r in daily if r["incoming"]] == [(10, 14), (13, 6)]
    assert d["recommended_qty"] == 210


def test_scope_and_adjustments():
    scoped = confirmation(client, dict(BASE, warehouse_id="wh-fba-us"))
    post(scoped, 409)
    draft = post(confirmation(client, BASE))["draft_ref"]
    path = f"/api/ai/drafts/{draft['draft_id']}/approve"
    post(dict(approved=True, ordered_qty=211, note="包装不符"), 400, path)
    post(dict(approved=True, ordered_qty=50, note="低于起订量"), 400, path)
    post(dict(approved=True, unit_cost=9.5), 400, path)
    post(dict(approved=True, warehouse_id="wh-fba-us", note="变更线路"), 400, path)
    assert post(dict(approved=True, ordered_qty=200, note="按箱调整"), path=path)["status"] == "executed"
