"""Agent 12 read-only forecasting, conservation of stock and comparable costs."""
from datetime import date, timedelta

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.ai.graphs import replenishment_investigation
from app.ai.rag import library
from app.core.database import SessionLocal
from app.domains.procurement.allocation import allocate, split
from app.domains.procurement.forecast import predict
from app.domains.procurement.strategy import StrategyOptions
from app.main import app
from app.models.entities import (
    AIActionDraft, FreightBill, InventoryBalance, Listing, SalesOrder, SalesOrderItem, Shipment, Warehouse,
)

client = TestClient(app)
END = date(2026, 12, 10)
US, UK = "store-amz-us", "store-amz-uk"


@pytest.fixture(autouse=True)
def isolated(fresh_demo_db, monkeypatch):
    # These examples assert the Dec 10 snapshot. Live and rollover cases use test_agent12_monitor.
    from datetime import date as snapshot_date
    monkeypatch.setattr("app.domains.procurement.service.decision_day", lambda: snapshot_date(2026, 12, 10))
    monkeypatch.setattr(replenishment_investigation, "_choose", lambda *_: None)
    monkeypatch.setattr(library, "search_library", lambda *a, **kw: {"hits": []})


def diagnose(status=200, user="u-buyer", **data):
    response = client.post("/api/ai/replenishment/v2", headers={"X-Demo-User": user},
                           json={"sku_code": "SKU-A100", **data})
    assert response.status_code == status, response.text
    if status == 200:
        assert not response.json()["draft_ref"]
        return response.json()["decision"]


def test_demand_seasonality_promo_missing_and_backtest():
    samples = {END - timedelta(days=i): 6 if (END - timedelta(days=i)).weekday() == 5 else 2 for i in range(42)}
    info, path = predict(samples, END, 14, StrategyOptions())
    assert info["weekday"] and path[1] > path[0] and path[7:] == path[:7]
    assert info["mae"] is not None
    more, promo = predict(samples, END, 14, StrategyOptions(promo_pct=100, promo_days=7))
    assert more["qty"] > info["qty"] and sum(promo[7:]) == sum(path[7:])
    info, path = predict({}, END, 7, StrategyOptions())
    assert path is None and "reason" in info
    info, path = predict({END - timedelta(days=i): 0 for i in range(7)}, END, 7, StrategyOptions())
    assert info["qty"] == 0 and not any(path)
    sparse = {END - timedelta(days=i): 4 for i in range(14) if i != 1}
    info, path = predict(sparse, END, 7, StrategyOptions())
    assert info["missing"] == 1 and sum(path) == 28 and not info["weekday"]
    assert predict(sparse, END + timedelta(days=8), 7, StrategyOptions())[1] is None


def test_a100_compare_buffer_cost_and_read_only_inputs():
    d = diagnose()
    s = d["strategy"]
    assert d["recommended_qty"] == 210 and d["projection"]["shadow_qty"] == 150
    assert s["horizon"] == 59 and s["demand"] == 321 and s["forecasts"][0]["pending"] == 5
    assert s["standard_rate"] == 4.1 and "FRT-US-1206" in s["rate_source"]
    best = s["cases"][s["best"]]
    assert (best["qty"], best["delay"], best["ending"], best["purchase_amount"]) == (160, 9, 43, 1472)
    assert s["order_date"] == "2026-12-19" and s["saving"] == 227.13
    assert all(c["buffer_gap"] == 2 for c in s["cases"] if c["qty"] == 150)
    assert abs(best["total"] - best["freight"] - best["holding"] - best["loss_cost"]) < 0.011
    alt = diagnose(strategy=dict(currency="USD", fast_days=5, fast_rate=6, promo_pct=50))
    assert alt["plan_hash"] == d["plan_hash"] and alt["recommended_qty"] == 210
    report = alt["strategy"]
    assert report["demand"] == 340 and report["cases"][report["best"]]["route"] == "加急"
    assert all(c["qty"] == 0 or (c["qty"] >= 60 and not c["qty"] % 10) for c in report["cases"])
    expensive = diagnose(strategy=dict(currency="USD", fast_days=5, fast_rate=60))["strategy"]
    assert expensive["cases"][expensive["best"]]["route"] == "常规"
    with SessionLocal() as db:
        assert db.scalar(select(AIActionDraft).where(AIActionDraft.action_type == "create_purchase_order")) is None


def test_same_market_shipment_split_no_double_count_and_scope():
    with SessionLocal() as db:
        db.add(Warehouse(id="second", name="美东仓", code="EAST", warehouse_type="fba_us"))
        db.flush()
        db.add(InventoryBalance(id="inv-second", sku_id="sku-a100", warehouse_id="second", on_hand=8))
        db.commit()
    ambiguous = diagnose(user="u-admin")["strategy"]
    assert ambiguous["best"] is None and "分仓发货依据" in str(ambiguous["issues"])
    with SessionLocal() as db:
        order = db.scalar(select(SalesOrder).join(SalesOrderItem).where(
            SalesOrderItem.sku_id == "sku-a100", SalesOrder.status == "shipped"))
        for wid, qty in [("wh-fba-us", 3), ("second", 1)]:
            db.add(Shipment(id="sale-" + wid, shipment_no="sale-" + wid, order_id=order.id, warehouse_id=wid,
                sku_id="sku-a100", qty=qty, tracking_no=wid, request_key="shipment-" + wid,
                shipment_type="sales_fulfillment", status="shipped"))
        db.commit()
    s = diagnose(user="u-admin", strategy={"currency": "USD", "standard_rate": 4})["strategy"]
    assert sorted(r["demand"] for r in s["destinations"]) == [80, 241]
    assert sum(r["safety"] for r in s["destinations"]) == 35
    assert sum(r["confirmed"] for r in s["destinations"]) == 20
    assert sum(m["qty"] for m in s["routes"]["常规"]) <= 107
    assert sum(m["qty"] for m in s["routes"]["常规"] if m["ref"] == "PO-20261201-001") <= 100
    assert s["best"] is not None
    for case in s["cases"]:
        assert sum(x["purchase"] for x in case["details"]) == case["qty"]
    restricted = diagnose()["strategy"]
    assert "美东仓" not in str(restricted)
    diagnose(status=403, warehouse_id="second")


def test_domestic_lot_goes_to_earliest_unmet_demand():
    from collections import defaultdict
    dest = {wid: dict(available=n, arrivals=defaultdict(int), safety=0, path=[3, 3, 3])
            for wid, n in [("a", 0), ("b", 6)]}
    flows, moves = allocate(dest, [(0, "cn", "现货", 2), (2, "cn", "PO", 4)], 1)
    assert flows["a"][1] == 2 and flows["b"][1] == 0
    assert flows["a"][3] == flows["b"][3] == 2 and sum(m["qty"] for m in moves) == 6
    assert sum(split(17, {"a": 3, "b": 2}).values()) == 17


def test_missing_quotes_stale_data_and_mixed_currency():
    with SessionLocal() as db:
        bill = db.get(FreightBill, "frt-us")
        bill.currency = "GBP"
        db.commit()
    s = diagnose()["strategy"]
    assert s["standard_rate"] is None and s["best"] is None
    assert all(c["total"] is None for c in s["cases"])
    assert diagnose(strategy={"standard_rate": 0, "currency": "USD"})["strategy"]["best"] is not None
    with SessionLocal() as db:
        db.add(Listing(id="uk-a100", store_id=UK, sku_id="sku-a100", asin="UK-A100", msku="UK-A100", title="新增上架"))
        db.commit()
    mixed = diagnose()["strategy"]
    assert "币种" in str(mixed["issues"]) and not mixed["cases"] and mixed["demand"] is None
    limited = diagnose(store_id=US, strategy={"standard_rate": 2, "currency": "USD"})["strategy"]
    assert limited["best"] is not None and len(limited["forecasts"]) == 1
    with SessionLocal() as db:
        for order in db.scalars(select(SalesOrder)):
            order.order_date -= timedelta(days=40)
        db.commit()
    stale = diagnose(store_id=US)["strategy"]
    assert "数据已过期" in str(stale["issues"]) and stale["best"] is None


def test_invalid_options_do_not_bypass_authorization_or_enter_writes():
    diagnose(status=403, user="u-pm", strategy={})
    diagnose(status=400, mode="create_draft", strategy={"annual_pct": 0})
    diagnose(status=400, strategy={"currency": "GBP", "unit_loss": 3})
    diagnose(status=400, strategy={"currency": "USD", "fast_rate": 8, "fast_days": 15})
    for invalid in ({"promo_pct": 400}, {"standard_rate": 7}, {"annual_pct": -1}, {"fast_days": 2},
                    {"promo_days": True}, {"warehouse_id": "wh-fba-uk"}, {"qty": 999}):
        diagnose(status=422, strategy=invalid)
