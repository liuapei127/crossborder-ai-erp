"""Agent 12 inventory conservation, repricing and purchase recovery."""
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
    AIActionDraft, FreightBill, PurchaseOrder,
    AuditLog, RolePermission, SKU, SupplierQuote, User,
)

client = TestClient(app)
RISK = "/api/procurement/risk-center"
AI = "/api/ai/replenishment/v2"
ORDER = "po-2026-001"
BUYER = {"X-Demo-User": "u-buyer"}


@pytest.fixture(autouse=True)
def setup(fresh_demo_db, monkeypatch):
    class BusinessDate(date):
        @classmethod
        def today(cls):
            return date(2026, 12, 16)

    monkeypatch.setattr(service, "date", BusinessDate)
    monkeypatch.setattr(service, "decision_day", BusinessDate.today)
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


PO = "/api/procurement/purchase-orders"
ADMIN = "u-admin"


def transfer(eta):
    url = "/api/inventory/fba-plans"
    doc = post(url, dict(from_warehouse_id="wh-sz-cn", to_warehouse_id="wh-fba-us", store_id="store-amz-us",
                         planned_eta=eta, items=[dict(sku_id="sku-a100", planned_qty=7)]), user=ADMIN)
    return url + "/" + doc["id"]


def plan(**params):
    result = client.get("/api/procurement/replenishment/plan/SKU-A100", headers=BUYER,
                        params=dict(transit_days=15, target_cover_days=29, **params))
    assert result.status_code == 200, result.text
    return result.json()


def test_transfer_exclusive_stages():
    baseline = plan()
    assert baseline["recommended_qty"] == 300
    url = transfer("2026-12-31")
    for action, locked, inbound in [("submit", 0, 20), ("approve-lock", 7, 20), ("ship", 0, 27)]:
        post(url + "/" + action, {}, user=ADMIN)
        p = plan()
        assert p["locked_transfer_qty"] == locked and p["effective_inbound"] == inbound
        assert p["recommended_qty"] == 300 and p["total_supply"] == baseline["total_supply"]
        if locked:
            assert plan(warehouse_id="wh-fba-us")["locked_transfer_qty"] == 7
            assert plan(warehouse_id="wh-sz-cn")["locked_transfer_qty"] == 0
            d = post(AI, dict(sku_code="SKU-A100"))["decision"]
            assert d["locked_transfer_qty"] == 7
            assert sum(w["confirmed"] for w in d["strategy"]["destinations"]) == 27
    for n, inbound in [(3, 24), (4, 20)]:
        body = dict(sku_id="sku-a100", receive_qty=n, request_key=uuid4().hex)
        post(url + "/receive", body, user=ADMIN)
        post(url + "/receive", body, user=ADMIN)
        p = plan()
        assert p["effective_inbound"] == inbound and p["total_supply"] == baseline["total_supply"]
        assert p["locked_transfer_qty"] == 0 and p["recommended_qty"] == 300


@pytest.mark.parametrize("eta,reason", [(None, "缺少 ETA"), ("2026-12-15", "已逾期"), ("2027-04-30", "超出覆盖期")])
def test_transfer_eta_and_release(eta, reason):
    url = transfer(eta)
    post(url + "/submit", {}, user=ADMIN)
    post(url + "/approve-lock", {}, user=ADMIN)
    p = plan()
    assert not p["locked_transfer_qty"] and p["recommended_qty"] == 310
    assert next(e for e in p["supply_events"] if e["kind"] == "transfer")["reason"] == reason
    post(url + "/cancel", {}, user=ADMIN)
    assert plan()["recommended_qty"] == 300


def create(d, optimized=False):
    data = dict(sku_code="SKU-A100", mode="create_draft", receiving_warehouse_id="wh-sz-cn",
                plan_hash=d["plan_hash"], accept_overdue=True, request_key=uuid4().hex)
    if optimized:
        s = d["strategy"]
        case = next(c for c in s["offers"][0]["cases"] if not c["buffer_gap"])
        data.update(adoption=dict(choice_id=case["choice_id"], options=s["options"]))
    return data


def test_freight_absent_manual_and_zero_rate():
    with SessionLocal() as db:
        for bill in db.scalars(select(FreightBill).where(FreightBill.sku_code == "SKU-A100")):
            bill.quote_amount = 0
        db.commit()
    d = post(AI, dict(sku_code="SKU-A100"))["decision"]
    s = d["strategy"]
    assert not s["cost_complete"] and not any(c["cost_complete"] for o in s["offers"] for c in o["cases"])
    assert "成本未核实" in post(AI, create(d, True), 409)["detail"]
    manual = dict(supplier_id=s["offers"][0]["supplier_id"], warehouse_id="wh-sz-cn",
                  sku_id="sku-a100", ordered_qty=310, unit_cost=9.2, cost_unverified=True)
    post(PO, manual, 400)
    doc = post(PO, dict(manual, note="承运商未回复"))
    assert "成本未核实" in doc["note"]
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog.id).where(AuditLog.action == "procurement.cost_unverified",
                                                   AuditLog.resource_id == doc["po_no"]))
    post(PO + "/" + doc["id"] + "/cancel", dict(reason="重新比价"))
    d = post(AI, dict(sku_code="SKU-A100", strategy=dict(currency="USD", standard_rate=0)))["decision"]
    assert d["strategy"]["cost_complete"] and "人工" in d["strategy"]["rate_source"]
    assert post(AI, create(d, True))["draft_ref"]["payload"]["selection"]["case"]["freight"] == 0


def test_freight_version_changed_even_with_same_unit_rate():
    d = post(AI, dict(sku_code="SKU-A100"))["decision"]
    ref = post(AI, create(d, True))["draft_ref"]
    with SessionLocal() as db:
        bill = db.scalar(select(FreightBill).where(FreightBill.bill_no == "FRT-US-1206"))
        bill.qty *= 2
        bill.quote_amount *= 2
        db.commit()
    post(f"/api/ai/drafts/{ref['draft_id']}/approve", dict(approved=True), 409, ADMIN)
    with SessionLocal() as db:
        assert db.get(AIActionDraft, ref["draft_id"]).status == "pending_approval"


def risks(body=None):
    return [f["recovery"] for row in (body or report())["rows"] for f in row["flags"] if "recovery" in f]


def replacement():
    draft = post(AI, create(post(AI, dict(sku_code="SKU-A100"))["decision"]))["draft_ref"]
    assert draft["payload"]["replacement_sources"][0]["po_id"] == ORDER
    post(f"/api/ai/drafts/{draft['draft_id']}/approve", dict(approved=True), user=ADMIN)
    with SessionLocal() as db:
        po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.source_draft_id == draft["draft_id"]))
        assert po.status == "approved" and po.items[0].ordered_qty == 310
        return po.id, po.items[0].id


def test_recovery_after_reconfirmation_quantity_change_and_close():
    po_id, line = replacement()
    assert not risks()
    post(RISK + "/orders/" + ORDER, dict(previous="2026-12-15", expected="2026-12-22"))
    alert, = risks()
    assert (alert["original_id"], alert["replacement_id"], alert["qty"], alert["amount"]) == (ORDER, po_id, 100, 920)
    change = post(PO + "/" + po_id + "/changes", dict(reason="协商减量", po_item_id=line, new_ordered_qty=250))
    post("/api/procurement/order-change-requests/" + change["request_id"], dict(approved=True, note="同意减量"), user=ADMIN)
    assert risks()[0]["qty"] == 48  # 350 - 302, using the unrounded 37/7 rate
    post(PO + "/" + po_id + "/close-remaining", dict(reason="取消剩余订单"))
    assert not risks()


def test_partial_recovery_counts_only_good_and_respects_scope():
    from dataclasses import replace
    replacement()
    key = uuid4().hex
    receive(20, key)
    receive(20, key)
    assert [(r["qty"], r["amount"]) for r in risks()] == [(20, 184)]
    with SessionLocal() as db:
        actor = employee_context(db.get(User, "u-buyer"), db.get(RolePermission, "buyer"))
        assert not risks(watch.patrol(db, replace(actor, allowed_warehouse_ids=("wh-sz-cn",))))
    post(RISK + "/orders/" + ORDER, dict(previous="2026-12-15", expected="2026-12-22"))
    assert risks()[0]["qty"] == 97
    post(PO + "/" + ORDER + "/changes", dict(reason="再次延期", expected_date="2027-05-01"))
    assert risks()[0]["qty"] == 20


def test_no_supplier_or_loss_never_yields_an_adoptable_case():
    with SessionLocal() as db:
        sku = db.get(SKU, "sku-a100")
        sku.sale_price = sku.unit_cost
        db.commit()
    d = post(AI, dict(sku_code="SKU-A100"))["decision"]
    assert not d["strategy"]["cost_complete"]
    assert "缺货损失" in post(AI, create(d, True), 409)["detail"]
    params = dict(sku_code="SKU-A100", strategy=dict(currency="USD", unit_loss=1))
    priced = post(AI, params)["decision"]
    assert priced["strategy"]["cost_complete"]
    with SessionLocal() as db:
        db.get(SupplierQuote, "quote-sku-a100").unit_cost = 0
        db.commit()
    s = post(AI, params)["decision"]["strategy"]
    assert not s["cost_complete"] and not s["offers"] and s["best"] is None
    post(AI, create(priced, True), 409)


def test_closed_original_retains_only_good_received_since_draft():
    receive(10)
    d = post(AI, dict(sku_code="SKU-A100"))["decision"]
    draft = post(AI, create(d))["draft_ref"]
    assert draft["payload"]["replacement_sources"][0]["passed"] == 10
    post(f"/api/ai/drafts/{draft['draft_id']}/approve", dict(approved=True), user=ADMIN)
    assert not risks()
    receive(8)
    post(PO + "/" + ORDER + "/close-remaining", dict(reason="关闭余量"))
    assert risks()[0]["qty"] == 8
