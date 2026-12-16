"""Market boundaries, freshness, packaging, review and simulations."""
from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.ai.graphs import replenishment_investigation
from app.ai.rag import library
from app.core.database import SessionLocal
from app.domains.procurement import service
from app.main import app
from app.models.entities import (
    AIActionDraft, AuditLog, InventoryBalance, Listing, PurchaseOrder, SalesOrder, SalesOrderItem, SKU,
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


US, UK = "store-amz-us", "store-amz-uk"
A = dict(sku_code="SKU-A100")


def diagnose(store=US, **kw):
    return post(AI, dict(A, store_id=store, **kw))["decision"]


def submit(d, wh="wh-sz-cn", status=200, **kwargs):
    return post(AI, dict(**d["inputs"], mode="create_draft", receiving_warehouse_id=wh,
                request_key=uuid4().hex, accept_overdue=True, plan_hash=d["plan_hash"], **kwargs), status)


def test_market_scope_and_wrong_receiving():
    before = diagnose()
    with SessionLocal() as db:
        db.add(InventoryBalance(id="uk-extra", warehouse_id="wh-fba-uk", sku_id="sku-a100", on_hand=100))
        db.commit()
    d = diagnose()
    assert d["recommended_qty"] == before["recommended_qty"] == 310
    assert "wh-fba-uk" not in d["receiving_ids"]
    submit(d, "wh-fba-uk", 409)
    assert not db_drafts()
    assert submit(d)["draft_ref"]


def db_drafts():
    with SessionLocal() as db:
        return db.scalars(select(AIActionDraft.id)).all()


def test_market_share_and_independent_drafts():
    with SessionLocal() as db:
        db.add(Listing(id="uk-a100", store_id=UK, sku_id="sku-a100", asin="UK-A100", msku="UK-A100", title="测试"))
        db.add(InventoryBalance(id="uk-new", warehouse_id="wh-fba-uk", sku_id="sku-a100", on_hand=1))
        order = db.scalar(select(SalesOrder).where(SalesOrder.store_id == UK, SalesOrder.status == "shipped").order_by(SalesOrder.order_date.desc()))
        item = order.items[0]
        item.sku_id, item.ordered_qty = "sku-a100", 25
        db.commit()
    us, uk = diagnose(US), diagnose(UK)
    assert us["shared_supply"] and uk["shared_supply"]
    assert sum(d["strategy"]["domestic"] for d in (us, uk)) == 7
    assert sum(d["overdue_qty"] for d in (us, uk)) == 100
    assert submit(us)["draft_ref"] and submit(uk)["draft_ref"]
    assert len(db_drafts()) == 2
    submit(diagnose(None), status=409)


def test_deadline_and_refreshed_plan(monkeypatch):
    d = diagnose()
    assert d["freshness"]["expires"] == "2026-12-17" and d["freshness"]["status"] == "warning"
    assert any(f["kind"] == "销量临期" for row in report()["rows"] for f in row["flags"])
    monkeypatch.setattr(service, "decision_day", lambda: date(2026, 12, 18))
    old = diagnose()
    assert old["freshness"]["status"] == "expired"
    submit(old, status=409)
    with SessionLocal() as db:
        order = db.scalar(select(SalesOrder).where(SalesOrder.store_id == US, SalesOrder.status == "shipped"))
        order.order_date = date(2026, 12, 18)
        db.commit()
    assert diagnose()["freshness"]["status"] == "fresh"
    submit(old, status=409)


def test_cartons_and_supplier_override():
    with SessionLocal() as db:
        sku = db.get(SKU, "sku-a100")
        sku.carton_qty, sku.carton_weight_kg = 24, 5
        sku.carton_length_cm, sku.carton_width_cm, sku.carton_height_cm = 50, 40, 30
        db.commit()
    d = diagnose()
    assert d["recommended_qty"] == 312
    assert d["boxes"] == {"cartons": 13, "gross_kg": 65, "cubic_m": .78}
    assert all(c["qty"] % 24 == 0 for c in d["strategy"]["cases"])
    assert all(c["qty"] % 24 == 0 for c in d["overdue_scenarios"])
    ref = submit(d)["draft_ref"]
    route = f"/api/ai/drafts/{ref['draft_id']}/approve"
    post(route, dict(approved=True, ordered_qty=310, note="调整"), 400, "u-admin")
    data = dict(sku_id="sku-a100", supplier_id=d["strategy"]["offers"][0]["supplier_id"], previous=24, multiple=1)
    assert client.put("/api/procurement/packing", headers=BUYER, json=data).status_code == 200
    assert client.put("/api/procurement/packing", headers=BUYER, json=data).status_code == 409
    assert diagnose()["recommended_qty"] == 302  # ceil(37 * 59 / 7) + 35 - 45
    post(route, dict(approved=True), 409, "u-admin")


def proposal(**changes):
    draft = submit(diagnose())["draft_ref"]
    post(f"/api/ai/drafts/{draft['draft_id']}/approve", dict(approved=True), user="u-admin")
    post(RISK + "/orders/" + ORDER, dict(previous="2026-12-15", expected="2026-12-22"))
    row, = [f["recovery"] for r in report()["rows"] for f in r["flags"] if "recovery" in f]
    data = {k: row[k] for k in ("sku_id", "replacement_id", "original_id", "version")}
    url = RISK + "/adjustments"
    post(url, dict(data, reduce=110, reason="超限"), 400)
    post(url, dict(data, **changes, reason="与供应商确认"))
    post(url, dict(data, **changes, reason="重复"), 409)
    pending, = client.get(RISK, headers={"X-Demo-User": "u-admin"}).json()["adjustments"]
    return data["replacement_id"], url + "/" + pending["id"]


def test_adjustment_requires_second_reviewer():
    po_id, path = proposal(reduce=100)
    body = dict(approved=True, note="核实通过")
    post(path, body, 403)
    with SessionLocal() as db:
        assert db.get(PurchaseOrder, po_id).items[0].ordered_qty == 310
    post(path, body, user="u-admin")
    post(path, body, 409, "u-admin")
    with SessionLocal() as db:
        assert db.get(PurchaseOrder, po_id).items[0].ordered_qty == 210


def test_adjustment_changed_and_rejected():
    po_id, path = proposal(postpone="2027-01-20")
    post("/api/procurement/purchase-orders/" + ORDER + "/changes", dict(reason="延期", expected_date="2027-06-10"))
    post(path, dict(approved=True, note="复核"), 409, "u-admin")
    post(path, dict(approved=False, note="状态变化"), user="u-admin")


def test_real_quote_contract(monkeypatch):
    from app.domains.procurement import freight
    from datetime import datetime, timedelta, timezone
    import httpx
    import json
    req = dict(**diagnose()["inputs"], plan_hash=diagnose()["plan_hash"])
    path = "/api/procurement/freight-quote"
    monkeypatch.setattr(freight.settings, "agent12_freight_url", "")
    post(path, req, 409)
    monkeypatch.setattr(freight.settings, "agent12_freight_url", "https://test.invalid")
    def fake(url, **kw):
        assert kw["json"]["destination"] == "wh-fba-us"
        return httpx.Response(200, request=httpx.Request("POST", url), json=dict(ref="abc", currency="USD",
            rate="3.2", expires=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()))
    monkeypatch.setattr(freight.httpx, "post", fake)
    key = post(path, req)["rate_id"]
    d = diagnose(strategy=dict(rate_id=key))
    assert d["strategy"]["standard_rate"] == 3.2
    with SessionLocal() as db:
        log = db.get(AuditLog, key)
        record = json.loads(log.detail)
        record["quote"]["expires"] = "2020-01-01T00:00:00Z"
        log.detail = json.dumps(record)
        db.commit()
    post(AI, dict(A, store_id=US, strategy=dict(rate_id=key)), 409)


def test_campaign_budget_safety_and_vendor_split():
    original = diagnose()["strategy"]
    trial = diagnose(strategy=dict(currency="USD", adaptive=True, lead_deviation=5, seasonal_pct=20,
                                   promo_start=10, promo_days=2, promo_pct=50, lost_pct=5, budget=50))["strategy"]
    assert trial["demand"] > original["demand"]
    assert trial["destinations"][0]["safety"] > 35
    assert not trial["offers"][0]["cases"] and trial["best"] is None
    vendor = original["offers"][0]["supplier_id"]
    params = dict(sku_id="sku-a100", supplier_id=vendor, previous=10, multiple=10, capacity=100)
    assert client.put("/api/procurement/packing", headers=BUYER, json=params).status_code == 200
    post("/api/catalog/quotes", dict(sku_id="sku-a100", supplier_id="sup-yw-kit", currency="USD",
          unit_cost=10, moq=60, lead_time_days=12))
    url = "/api/procurement/replenishment/budget"
    body = dict(store_id=US, currency="USD", amount=2000)
    post(url, body, 403, "u-warehouse")
    result = post(url, body)
    assert result["spent"] + result["remaining"] == 2000 and result["remaining"] >= 0
    row = next(r for r in result["rows"] if r["sku"] == "SKU-A100")
    assert [o["qty"] for o in row["orders"]] == [100, 100] and row["unfilled"] == 102
    assert not db_drafts()


def test_review_requires_observed_days(monkeypatch):
    draft = submit(diagnose())["draft_ref"]
    post(f"/api/ai/drafts/{draft['draft_id']}/approve", dict(approved=True), user="u-admin")
    assert report()["history"][0]["actual"] is None
    monkeypatch.setattr(service, "decision_day", lambda: date(2026, 12, 24))
    assert report()["history"][0]["follow"] == "销量待补齐"
    with SessionLocal() as db:
        for day in range(17, 24):
            key = f"perf-{day}"
            db.add(SalesOrder(id=key, order_no=key, platform_order_no=key, order_date=date(2026, 12, day),
                store_id=US, status="shipped", items=[SalesOrderItem(id=key, sku_id="sku-a100",
                ordered_qty=1, unit_price=20)]))
        db.commit()
    row = report()["history"][0]
    assert row["actual"] == 7 and row["deviation"] == 7 - row["forecast"]
    assert row["follow"] == "销量偏差较大"
