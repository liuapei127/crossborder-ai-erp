"""Shared gateway and scope contracts for 01/06/07 in the integrated ERP."""
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.domains.procurement import service
from app.main import app
from app.models.entities import AIActionDraft, AIAnalysis, InventoryTransaction, SalesOrder, SalesOrderItem
from app.seed import FBA_US, US, UK

client = TestClient(app)
SCOPE = dict(sku_code="SKU-A100", store_id=US, warehouse_id=FBA_US)


@pytest.fixture(autouse=True)
def demo(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "dashscope_api_key", "")
    monkeypatch.setattr(service, "decision_day", lambda: date(2026, 12, 16))


def query(scenario, body, actor="admin"):
    res = client.post("/api/ai/scenarios/" + scenario, headers={"X-Demo-User": actor}, json=body)
    assert res.status_code == 200, res.text[:300]
    data = res.json()
    assert data["trace_id"] and not data["draft_ref"]
    return data


def counts():
    with SessionLocal() as db:
        return [db.scalar(select(func.count()).select_from(table)) for table in (AIActionDraft, InventoryTransaction)]


@pytest.mark.parametrize("window", [7, 30])
def test_stock_to_eta_keeps_window_date_and_fba_demand(window):
    with SessionLocal() as db:
        for key, channel, price in [("merchant", "fbm", 10), ("gift", "fba", 0)]:
            db.add(SalesOrder(id=key, order_no=key, platform_order_no=key, store_id=US,
                              order_date=date(2026, 12, 10), status="paid", fulfillment_channel=channel,
                              items=[SalesOrderItem(id=key, sku_id="sku-a100", ordered_qty=600, unit_price=price)]))
        db.commit()
    before = counts()
    scope = dict(SCOPE, sales_window_days=window)
    stock = query("inventory_health", scope)
    row, = stock["stock_health"]["rows"]
    eta = query("logistics_eta_risk", dict(scope, extra={"analysis_mode": "rules", "as_of": stock["data_as_of"]}))
    logistics = eta["logistics_analysis"]
    timeline, = logistics["timelines"]
    assert stock["data_as_of"] == eta["data_as_of"] == "2026-12-16"
    assert logistics["sales_window_days"] == stock["stock_health"]["window"] == window
    assert timeline["initial_available"] == row["available"] == 18
    assert timeline["balance_inbound"] == row["inbound"]
    assert timeline["demand"]["store_ids"] == [US]
    assert timeline["demand"]["sales_qty"] == row["sales"][str(window)]
    if window == 7:
        assert timeline["demand"]["sales_qty"] == 37
    assert counts() == before


@pytest.mark.parametrize("scenario", ["inventory_health", "logistics_eta_risk", "product_enrichment"])
def test_cross_agent_nested_scope_override_is_rejected(scenario):
    response = client.post("/api/ai/scenarios/" + scenario, headers={"X-Demo-User": "u-admin"},
                           json={"sku_code": "SKU-A100", "store_id": US, "extra": {"store_id": UK}})
    assert response.status_code in (400, 422)


def test_product_documents_never_enter_inventory_or_logistics():
    before = counts()
    for scenario in ("inventory_health", "logistics_eta_risk"):
        response = client.post("/api/ai/scenarios/" + scenario, headers={"X-Demo-User":"u-admin"},
            json={**SCOPE, "extra": {"sources": [{"kind":"supplier", "name":"demo", "text":"1 kg"}]}})
        assert response.status_code == 422
    assert counts() == before


def test_large_reports_do_not_break_workbench_history_or_scope():
    # Exceed the default MySQL sort buffer with valid reports, including timestamp ties.
    with SessionLocal() as db:
        for i in range(110):
            db.add(AIAnalysis(id=f"large-{i:03d}", trace_id=f"trace-{i:03d}",
                              user_id="u-warehouse" if i < 3 else "u-admin",
                              scenario="inventory_health", input_json="{}", summary="hidden",
                              response_json='{"text":"' + "x" * 58000 + '"}',
                              model_name="test", prompt_version="test", created_at=datetime(2026, 12, 16)))
        db.commit()
    for actor, limit, highest in (("u-admin", 25, 109), ("u-admin", 100, 109), ("u-warehouse", 2, 2)):
        result = client.get(f"/api/ai/traces?limit={limit}", headers={"X-Demo-User": actor})
        assert result.status_code == 200
        rows = result.json()["items"]
        assert [r["trace_id"] for r in rows] == [f"trace-{i:03d}" for i in range(highest, highest-limit, -1)]
        assert all(r["user_id"] == actor and "response_json" not in r and "hidden" not in r["summary"] for r in rows)
