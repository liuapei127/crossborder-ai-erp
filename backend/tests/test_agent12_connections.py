"""Isolated imports, carrier contracts, live spending controls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
import gzip
import json
import httpx
import pytest
from sqlalchemy import select

from app.core.database import SessionLocal
from app.domains.procurement import amazon, freight, service
from app.models.entities import AIActionDraft, AuditLog, PurchaseOrder, SalesOrder, SKU
from tests.test_agent12_scope import client, diagnose, post, setup, submit, US, BUYER

FEED = "/api/procurement/sales-feed"
ADMIN = {"X-Demo-User": "u-admin"}
HEADER = "amazon-order-id\tpurchase-date\torder-status\tfulfillment-channel\tsku\tquantity\tcurrency\titem-price\n"
LINE = "report-1\t2026-12-15T08:30:00Z\tShipped\tAmazon\tUS-A100-BLK\t3\tUSD\t10.00\n"
BODY = dict(tsv=HEADER + LINE, store_id=US, confirm=True)


def test_history_and_replay():
    post(FEED, BODY, 403)
    assert client.post(FEED, json=BODY).status_code == 403
    data = dict(BODY, tsv=HEADER + LINE + LINE.replace("US-A100-BLK", "US-A200-GRY") +
                LINE.replace("Shipped", "Cancelled"))
    result = post(FEED, dict(data, confirm=False), user="u-admin")
    assert result["units"] == 6 and result["skipped"] == 1
    assert post(FEED, data, user="u-admin")["added"] == 1
    assert post(FEED, data, user="u-admin")["duplicates"] == 1
    with SessionLocal() as db:
        order = db.scalar(select(SalesOrder).where(SalesOrder.platform_order_no == "report-1"))
        assert order.order_date == date(2026, 12, 15)
        assert sum(i.shipped_qty * i.unit_price for i in order.items) == Decimal("20")
        assert service.compute_replenishment_plan(db, "SKU-A100", store_id=US)["freshness"]["through"] == "2026-12-15"


@pytest.mark.parametrize("bad", [LINE, LINE.replace("USD", "GBP"), LINE.replace("US-A100-BLK", "unknown"),
                                 LINE.replace("2026", "2027"), LINE.replace("10.00", "NaN")])
def test_invalid_import_is_atomic(bad):
    post(FEED, dict(BODY, tsv=HEADER + LINE + bad), 400, user="u-admin")
    with SessionLocal() as db:
        assert not db.scalar(select(SalesOrder).where(SalesOrder.platform_order_no == "report-1"))


def test_spapi_sync(monkeypatch):
    for name, value in {"store": US, "user": "u-admin", "client_id": "client", "client_secret": "private",
                        "refresh_token": "refresh"}.items():
        monkeypatch.setattr(amazon.settings, "agent12_amazon_" + name, value)
    calls = []
    def handle(req):
        calls.append(req.url.path)
        if req.url.host == "api.amazon.com":
            return httpx.Response(200, json=dict(access_token="lwa"))
        if req.url.host == "files.amazonaws.com":
            assert "x-amz-access-token" not in req.headers
            return httpx.Response(200, content=gzip.compress(BODY["tsv"].encode()))
        assert req.headers["x-amz-access-token"] == "lwa"
        if req.method == "POST":
            assert json.loads(req.content)["reportType"] == amazon.REPORT
            assert json.loads(req.content)["dataEndTime"][:10] == service.decision_day().isoformat()
            return httpx.Response(202, json=dict(reportId="abc"))
        if "/documents/" in req.url.path:
            return httpx.Response(200, json=dict(url="https://files.amazonaws.com/file", compressionAlgorithm="GZIP"))
        return httpx.Response(200, json=dict(reportType=amazon.REPORT, processingStatus="DONE",
                                             reportDocumentId="id", marketplaceIds=[amazon.SITES["US"][1]]))
    factory = httpx.Client
    monkeypatch.setattr(amazon.httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(handle), **kw))
    amazon.tick()
    amazon.tick()
    amazon.tick()
    assert calls.count("/file") == 1
    with SessionLocal() as db:
        assert db.scalar(select(SalesOrder).where(SalesOrder.platform_order_no == "report-1"))
        state = json.loads(db.scalar(select(AuditLog.detail).where(AuditLog.action == amazon.JOB)))
        assert state["state"] == "done"
        assert state["summary"]["coverage_end"] == "2026-12-15"
        assert all("private" not in log.detail for log in db.scalars(select(AuditLog).where(AuditLog.action == amazon.JOB)))


def test_carton_quote(monkeypatch):
    monkeypatch.setattr(freight.settings, "agent12_easypost_key", "private")
    monkeypatch.setattr(freight.settings, "agent12_easypost_routes", json.dumps({
        "wh-fba-us": dict(from_address="adr_one", to_address="adr_two")}))
    path = "/api/procurement/freight-quote"
    def req():
        d = diagnose(transit_days=15)
        return dict(**d["inputs"], plan_hash=d["plan_hash"])
    with SessionLocal() as db:
        sku = db.get(SKU, "sku-a100")
        sku.carton_qty = None
        db.commit()
    post(path, req(), 409)
    with SessionLocal() as db:
        sku = db.get(SKU, "sku-a100")
        sku.carton_qty, sku.carton_length_cm, sku.carton_height_cm = 24, 25.4, 20
        sku.carton_width_cm, sku.carton_weight_kg = 20, 1
        db.commit()
    good = dict(mode="production", rate="12", currency="USD", delivery_days=8, carrier="UPS", service="Ground")
    rates = [dict(good, mode="test", rate="1"), dict(good, delivery_days=20, rate="1"), dict(good, currency="GBP")]
    def fake(url, **kw):
        assert url == "https://api.easypost.com/beta/rates"
        assert kw["json"]["shipment"]["parcel"]["length"] == 10
        return httpx.Response(200, request=httpx.Request("POST", url), json=dict(rates=rates))
    monkeypatch.setattr(freight.httpx, "post", fake)
    post(path, req(), 409)
    rates.append(good)
    key = post(path, req())["rate_id"]
    r = diagnose(transit_days=15, strategy=dict(rate_id=key))["strategy"]
    assert r["standard_rate"] == .5 and "UPS" in r["rate_source"]
    assert all(case["freight"] % 12 == 0 for case in r["cases"])
    with SessionLocal() as db:
        db.get(SKU, "sku-a100").carton_weight_kg = 2
        db.commit()
    post("/api/ai/replenishment/v2", dict(sku_code="SKU-A100", store_id=US, transit_days=15, strategy=dict(rate_id=key)), 409)


LIMIT = "/api/procurement/monthly-budget"
PO = "/api/procurement/purchase-orders"
SCOPE = dict(warehouse_id="wh-sz-cn", currency="USD")
BASE = dict(**SCOPE, supplier_id="sup-sz-home", sku_id="sku-a100", ordered_qty=10, unit_cost="10.00")


def balance(**changes):
    result = client.get(LIMIT, params={**SCOPE, **changes}, headers=BUYER)
    assert result.status_code == 200, result.text
    return result.json()


def set_limit(extra=100):
    before = balance()
    amount = Decimal(str(before["reserved"])) + Decimal(str(before["spent"])) + extra
    data = dict(SCOPE, revision=before["revision"], amount=str(amount), reason="采购月度测试")
    result = client.put(LIMIT, headers=ADMIN, json=data)
    assert result.status_code == 200, result.text
    return data


def test_budget_lifecycle():
    data = set_limit()
    assert client.put(LIMIT, headers=BUYER, json=data).status_code == 403
    assert client.put(LIMIT, headers=ADMIN, json=data).status_code == 409
    assert balance(currency="GBP")["available"] is None
    assert balance(warehouse_id="wh-fba-us")["available"] is None
    draft = post(PO, dict(BASE, ordered_qty=100, unit_cost=1))
    url = PO + "/" + draft["id"]
    assert float(balance()["available"]) == 100
    post(url + "/submit", {})
    assert float(balance()["available"]) == 0
    result = post("/api/procurement/replenishment/budget", dict(SCOPE, amount=2000, store_id=US))
    assert result["available"] == result["spent"] == result["remaining"] == 0
    across = post("/api/procurement/replenishment/budget",
                  dict(budget_warehouse_id=SCOPE["warehouse_id"], amount=2000, currency="USD", store_id=US))
    assert across["available"] == across["spent"] == across["remaining"] == 0
    post(PO, dict(BASE, auto_submit=True), 409)
    post(url + "/reject", dict(reason="退回"), user="u-admin")
    assert float(balance()["available"]) == 100
    post(url + "/submit", {})
    post(url + "/approve", {}, user="u-admin")
    item = draft["items"][0]["id"]
    post(url + "/changes", dict(reason="涨价", po_item_id=item, new_unit_cost=2), 409)
    change = post(url + "/changes", dict(reason="减量", po_item_id=item, new_ordered_qty=80))
    assert float(balance()["available"]) == 0
    post("/api/procurement/order-change-requests/" + change["request_id"], dict(approved=True, note="复核通过"), user="u-admin")
    assert float(balance()["available"]) == 20
    before = balance()
    data = dict(po_item_id=item, passed_qty=30, request_key="partial-budget")
    post(url + "/receive", data)
    post(url + "/receive", data)
    assert float(balance()["spent"]) == float(before["spent"]) + 30
    post(url + "/close-remaining", dict(reason="后续取消"))
    assert float(balance()["available"]) == 70
    another = post(PO, dict(BASE, auto_submit=True, ordered_qty=7))
    post(PO + "/" + another["id"] + "/cancel", dict(reason="取消"))
    assert float(balance()["available"]) == 70


def test_concurrent_warehouse_budget():
    set_limit()
    def create(sku):
        return client.post(PO, headers=BUYER, json=dict(BASE, sku_id=sku, auto_submit=True)).status_code
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(create, ["sku-a100", "sku-a200"])) == [200, 409]
    assert float(balance()["available"]) == 0


def test_ai_budget_rollback():
    draft = submit(diagnose())["draft_ref"]["draft_id"]
    set_limit(0)
    path = f"/api/ai/drafts/{draft}/approve"
    assert "采购预算不足" in post(path, {"approved": True}, 409, user="u-admin")["detail"]
    with SessionLocal() as db:
        assert db.get(AIActionDraft, draft).status == "pending_approval"
        assert not db.scalar(select(PurchaseOrder).where(PurchaseOrder.source_draft_id == draft))
    set_limit(3000)
    post(path, {"approved": True}, user="u-admin")
    assert float(balance()["available"]) == 148


def test_month_rollover(monkeypatch):
    data = set_limit(0)
    draft = post(PO, BASE)
    post(PO + "/" + draft["id"] + "/submit", {}, 409)
    monkeypatch.setattr(service, "decision_day", lambda: date(2027, 1, 1))
    assert float(balance()["available"]) == float(data["amount"])
    post(PO + "/" + draft["id"] + "/submit", {})
    assert float(balance()["available"]) == float(data["amount"]) - 100
