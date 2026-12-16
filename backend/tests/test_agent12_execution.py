"""End-to-end, isolated MySQL tests for selecting a quote and linked transfers."""
from datetime import date, datetime, timedelta, timezone
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.ai.graphs import replenishment_investigation
from app.ai.rag import library
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import AIActionDraft, FbaShipmentPlan, InventoryBalance, PurchaseOrder, SupplierQuote


client = TestClient(app)
PATH = "/api/ai/replenishment/v2"
BUYER = {"X-Demo-User": "u-buyer"}
ADMIN = {"X-Demo-User": "u-admin"}


@pytest.fixture(autouse=True)
def demo(fresh_demo_db, monkeypatch):
    # These examples assert the Dec 10 snapshot. Live and rollover cases use test_agent12_monitor.
    from datetime import date as snapshot_date
    monkeypatch.setattr("app.domains.procurement.service.decision_day", lambda: snapshot_date(2026, 12, 10))
    monkeypatch.setattr(replenishment_investigation, "_choose", lambda *_: None)
    monkeypatch.setattr(library, "search_library", lambda *a, **kw: {"hits": []})


def post(data, status=200, path=PATH, headers=BUYER):
    r = client.post(path, json=data, headers=headers)
    assert r.status_code == status, r.text
    return r.json()


def choose(qty=None, transfer=False, options=None):
    d = post({"sku_code": "SKU-A100", "strategy": options or {}})["decision"]
    s = d["strategy"]
    v = s["offers"][0]
    c = next(c for c in v["cases"] if c["qty"] == qty) if qty else v["cases"][v["best"]]
    body = dict(sku_code="SKU-A100", mode="create_draft", plan_hash=d["plan_hash"],
                request_key=uuid4().hex, receiving_warehouse_id="wh-sz-cn",
                adoption=dict(choice_id=c["choice_id"], options=s["options"], include_transfer=transfer))
    return body, s, c


def stock():
    with SessionLocal() as db:
        return db.scalar(select(InventoryBalance.reserved).where(
            InventoryBalance.warehouse_id == "wh-sz-cn", InventoryBalance.sku_id == "sku-a100"))


def payload(key):
    with SessionLocal() as db:
        return json.loads(db.get(AIActionDraft, key).payload_json)


def quote(cost, moq=60):
    return post(dict(sku_id="sku-a100", supplier_id="sup-yw-kit", currency="USD",
                     unit_cost=cost, lead_time_days=10, moq=moq), path="/api/catalog/quotes")


def test_draft_replay_two_approvals_and_actual_reservation():
    before = stock()
    body, s, c = choose(transfer=True)
    assert len(s["offers"]) == 1 and c["qty"] == 160
    post(dict(body, receiving_warehouse_id="wh-fba-us"), 409)
    key = post(body)["draft_ref"]["draft_id"]
    assert post(body)["draft_ref"]["draft_id"] == key
    assert post(dict(body, request_key=uuid4().hex))["draft_ref"]["draft_id"] == key
    post(dict(body, request_key=uuid4().hex, adoption={**body["adoption"], "include_transfer": False}), 409)
    data = payload(key)
    assert data["ordered_qty"] == 160 and data["estimated_amount"] == 1472
    link, = data["selection"]["transfer_plans"]
    assert link["qty"] == 7 and sum(m["qty"] for m in data["selection"]["deferred"]) == 100
    plan = f"/api/inventory/fba-plans/{link['id']}"
    draft = f"/api/ai/drafts/{key}"
    post({}, 409, plan + "/submit")
    post({}, 409, plan + "/approve-lock", ADMIN)
    review = client.get(draft + "/replenishment-review", headers=ADMIN)
    assert review.status_code == 200 and review.json()["recommended_qty"] == 160, review.text
    post(dict(approved=True, ordered_qty=210, note="调整"), 409, draft + "/approve", ADMIN)
    post(dict(approved=True, unit_cost=1, note="调整"), 409, draft + "/approve", ADMIN)
    post(dict(approved=True), 200, draft + "/approve", ADMIN)
    with SessionLocal() as db:
        po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.source_draft_id == key))
        assert po.items[0].ordered_qty == 160
        assert po.expected_date == max(date.today(), date.fromisoformat(c["order_date"])) + timedelta(
            days=s["offers"][0]["lead_time_days"])
    post({}, 409, plan + "/approve-lock", ADMIN)
    post({}, 200, plan + "/submit")
    post({}, 403, plan + "/approve-lock")
    assert stock() == before
    post({}, 200, plan + "/approve-lock", ADMIN)
    post({}, 400, plan + "/approve-lock", ADMIN)
    assert stock() == before + 7


@pytest.mark.parametrize("expire", [False, True])
def test_gap_and_withdraw(expire):
    body, _, c = choose(150, transfer=True)
    assert c["buffer_gap"] == 2
    post(body, 409)
    body["adoption"]["accept_gap"] = True
    key = post(body)["draft_ref"]["draft_id"]
    data = payload(key)
    assert data["ordered_qty"] == 150
    if expire:
        with SessionLocal() as db:
            db.get(AIActionDraft, key).expires_at = datetime.now(timezone.utc) - timedelta(seconds=20)
            db.commit()
    post(dict(approved=False), 400 if expire else 200, f"/api/ai/drafts/{key}/approve", ADMIN)
    with SessionLocal() as db:
        assert db.get(FbaShipmentPlan, data["selection"]["transfer_plans"][0]["id"]).status == "cancelled"
    post(dict(body, request_key=uuid4().hex))


def test_compare_latest_and_reprice_before_both_writes():
    quote(3)
    q = quote(5)
    body, s, c = choose()
    assert len(s["offers"]) == 2 and s["offers"][0]["supplier_id"] == "sup-yw-kit"
    assert s["offers"][0]["version"] == q["version_no"] and c["purchase_amount"] == 5 * c["qty"]
    quote(6)
    post(body, 409)
    body, _, c = choose()
    key = post(body)["draft_ref"]["draft_id"]
    assert payload(key)["supplier_id"] == "sup-yw-kit" and payload(key)["unit_cost"] == 6
    quote(7)
    post(dict(approved=True), 409, f"/api/ai/drafts/{key}/approve", ADMIN)
    with SessionLocal() as db:
        assert db.get(AIActionDraft, key).status == "pending_approval"
        latest = db.scalar(select(SupplierQuote).where(SupplierQuote.supplier_id == "sup-yw-kit",
            SupplierQuote.sku_id == "sku-a100").order_by(SupplierQuote.version_no.desc()))
        latest.currency = "CNY"
        db.commit()
    assert len(choose()[1]["offers"]) == 1


def test_fast_route_uses_explicit_strategy_and_does_not_trust_raw_qty():
    body, _, c = choose(options=dict(currency="USD", fast_days=5, fast_rate=6, promo_pct=50))
    assert c["route"] == "加急" and c["qty"] == 190
    post(dict(body, adoption={**body["adoption"], "qty": 999}), 422)
    post(dict(body, adoption={**body["adoption"], "options": {}}), 409)
    key = post(body)["draft_ref"]["draft_id"]
    data = payload(key)
    assert data["ordered_qty"] == 190 and data["transit_days"] == 5 and not data["selection"]["transfer_plans"]


def test_competing_manual_submission_blocks_stale_purchase_and_releases_cleanly():
    body, _, _ = choose(transfer=True)
    key = post(body)["draft_ref"]["draft_id"]
    manual = "/api/inventory/fba-plans/plan-sz-1211"
    post({}, 200, manual + "/submit", ADMIN)
    post({"approved": True}, 409, f"/api/ai/drafts/{key}/approve", ADMIN)
    post({"approved": False}, 200, f"/api/ai/drafts/{key}/approve", ADMIN)
    post(dict(body, request_key=uuid4().hex), 409)
    with SessionLocal() as db:
        assert not db.scalar(select(AIActionDraft.id).where(AIActionDraft.status == "pending_approval",
            AIActionDraft.action_type == "create_purchase_order"))
    post({}, 200, manual + "/cancel", ADMIN)
    post(dict(body, request_key=uuid4().hex))


def test_supplier_discount_never_rewards_excess_moq():
    quote(1, moq=2000)
    _, s, _ = choose()
    assert len(s["offers"]) == 2 and s["offers"][0]["supplier_id"] != "sup-yw-kit"
    alternative = s["offers"][1]
    assert all(row["qty"] >= 2000 for row in alternative["cases"])
    assert alternative["cases"][alternative["best"]]["price_delta"] > -2000
