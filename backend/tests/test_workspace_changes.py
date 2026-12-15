from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.main import app
from app.models.entities import AuditLog, InventoryBalance, Shipment
from app.seed import upgrade_demo

client = TestClient(app)
COMP = "/api/catalog/skus/sku-a100/competitors"
GOALS = "/api/system/goals"
TRACK = "/api/inventory/shipments/shp-fba-400/tracking"
OV = "/api/inventory/logistics-overview"
snapshot = dict(request_key="comp", store_id="store-amz-us", captured_at="2026-12-11",
                price="30.18", source="人工授权", asin="b0comptest")
goal = dict(request_key="target", version=10, amount="208000.30", reason="复核投放")
node = dict(request_key="track", sequence=1, stage="查验延误", detail="目的港", eta="2026-12-26")


pytestmark = pytest.mark.usefixtures("fresh_demo_db")


def api(path, data=None, user="admin", status=200):
    response = client.request("POST" if data is not None else "GET", path, json=data,
                              headers={"X-Demo-User": user})
    assert response.status_code == status, response.text
    return response.json()


def test_snapshot_scope_currency_and_replay():
    row = api(COMP, snapshot, "us_ops")
    assert row == api(COMP, snapshot, "us_ops")
    assert row["currency"] == "USD" and row["asin"] == "B0COMPTEST"
    api(COMP, dict(snapshot, price=31), "us_ops", 409)
    api(COMP, snapshot, "buyer", 403)
    api(COMP, snapshot, "us_ads", 403)
    api(COMP, dict(snapshot, store_id="store-amz-uk"), "us_ops", 403)
    api(COMP, dict(snapshot, store_id="store-amz-uk"), status=422)
    api(COMP+"?store_id=store-amz-us", user="warehouse", status=403)
    rows = api(COMP+"?store_id=store-amz-us", user="us_ops")["items"]
    assert len(rows) == 2 and rows[0] == row
    for patch in (dict(source=" "), dict(price=0), dict(price="1.234"),
                  dict(captured_at=str(date.today()+timedelta(days=1))), dict(currency="GBP")):
        api(COMP, {**snapshot, **patch}, status=422)


def test_goal_history_and_conflicts():
    path = GOALS+"/US"
    assert [g["id"] for g in api(GOALS, user="us_ops")["items"]] == ["US", "A500"]
    api(GOALS, user="warehouse", status=403)
    api(path, goal, "boss", 403)
    api(path, dict(goal, reason="调整 ＧＢＰ 目标"), status=422)
    api(path, dict(goal, reason=" "), status=422)
    api(GOALS+"/A500", dict(goal, amount=1.4), status=422)
    published = api(path, goal)
    assert api(path, goal) == published
    api(path, dict(goal, amount=23), status=409)
    api(path, dict(goal, request_key="stale"), status=409)
    assert published["forecast"] == 217000 and published["done"] == 77000
    assert [v["amount"] for v in published["versions"]] == [200000, 208000.3]
    assert api(GOALS+"/A500", dict(goal, request_key="units", amount=99))["forecast"] is None
    with SessionLocal() as db:
        upgrade_demo(db)
    assert api(GOALS, user="boss")["items"][0] == published


def test_tracking_eta_stock_and_history():
    def stock():
        with SessionLocal() as db:
            b = db.get(InventoryBalance, "inv-a400-fba")
            return (b.inbound_eta, b.inbound, b.on_hand, b.reserved, b.damaged, b.inspection_hold)
    before = stock()
    for actor in ("finance", "warehouse", "us_ops"):
        api(TRACK, node, actor, 403)
    api(TRACK, dict(node, eta="2026-11-10"), status=422)
    api(TRACK, dict(node, detail=" "), status=422)
    api(TRACK, dict(node, sequence=0), status=409)
    saved = api(TRACK, node)
    assert saved == api(TRACK, node)
    assert saved["exception"] == "目的港清关查验"
    api(TRACK, dict(node, detail="变更"), status=409)
    assert stock() == (date(2026, 12, 26), *before[1:])
    arriving = dict(node, sequence=2, request_key="next", eta=None, stage="已到达目的仓")
    assert api(TRACK, arriving)["eta"] == "2026-12-26"
    with SessionLocal() as db:
        upgrade_demo(db)
        assert len(db.scalars(select(AuditLog).where(AuditLog.action == "logistics.tracking.add")).all()) == 2
        shipment = db.get(Shipment, "shp-fba-400")
        assert shipment.status != "delivered"
    overview = api(OV)
    row = next(s for s in overview["eta_vs_stockout_chart"] if s["id"] == "shp-fba-400")
    assert row["stockout_gap_days"] == 12 and [n["sequence"] for n in row["nodes"]] == [3, 2, 1]
    assert not any(s["id"] == row["id"] for s in api(OV, user="warehouse")["shipments"])
    with SessionLocal() as db:
        db.get(Shipment, "shp-fba-400").status = "delivered"
        db.commit()
    api(TRACK, dict(node, sequence=3, request_key="closed"), status=409)
    us_track = "/api/inventory/shipments/shp-fba-100/tracking"
    assert api(us_track, dict(node, sequence=1, request_key="buyer-trk"), user="buyer")["owner"] == "物流专员"


def test_bill_duplicate_currency_and_separation():
    path = "/api/inventory/freight-bills"
    data = dict(shipment_id="shp-fba-100", currency="USD", quote=82, weight=10.5, base=80,
                fuel=2, inspection=1.12, other=0, bill_no="TEST-001", request_key="bill1")
    api(path, data, "warehouse", 403)
    api(path, dict(data, currency="GBP"), status=422)
    api(path, dict(data, quote=84), status=409)
    row = api(path, data)
    assert row["status"] == "pending_approval" and row["total_amount"] == 83.12
    api(path, dict(data, bill_no="TEST-002"), status=409)
    api(path, dict(data, request_key="another"), status=409)
    assert len(api(path)["items"]) == 3


def test_tracking_capability_matches_authorized_inbound_shipments():
    def rows(user):
        return api("/api/inventory/logistics-overview", user=user)["shipments"]
    assert any(r["can_edit_tracking"] for r in rows("buyer"))
    for actor in ("admin", "buyer"):
        for row in rows(actor):
            assert row["can_edit_tracking"] == (
                row["shipment_type"] == "fba_inbound" and row["status"] in ("shipped", "delayed"))
