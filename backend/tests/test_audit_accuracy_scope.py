"""Exercise the public diagnosis and approval protocol against the isolated test schema."""
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.ai.agents.executive_brief import facts
from app.core.database import SessionLocal
from app.core.security import get_current_user
from app.domains.inventory import operations
from app.domains.procurement import service
from app.main import app
from app.models.entities import (
    AdDailyFact, AIActionDraft, ProductReview, PurchaseOrder, SalesOrder, SalesOrderItem,
)
from app.seed import FBA_US, US, UK
from tests.copilot_cases import client as copilot_client
from tests.replenishment_requests import confirmation, PATH
from tests.test_qwen_12_scenarios import SCENARIOS

client = TestClient(app)
DAY = date(2026, 12, 16)
ACTOR = {"X-Demo-User": "u-admin"}
A = dict(store_id=US, sku_code="SKU-A100")
TARGET = dict(**A, warehouse_id=FBA_US)
INPUT = dict(**TARGET, target_cover_days=30, transit_days=15, sales_window_days=7)


@pytest.fixture(autouse=True)
def seeded(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(service, "decision_day", lambda: DAY)


def ask(agent, **body):
    r = client.post("/api/ai/scenarios/" + SCENARIOS[agent-1], json=body, headers=ACTOR)
    assert r.status_code == 200, r.text[:300]
    return r.json()


def sale(key, channel="fba", store=US, sku="sku-a100", qty=700, price=10, day=10):
    return SalesOrder(id=key, order_no=key, platform_order_no=key, store_id=store,
                      order_date=date(2026, 12, day), status="paid", fulfillment_channel=channel,
                      items=[SalesOrderItem(id=key, sku_id=sku, ordered_qty=qty, unit_price=price)])


def add(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()


def test_fba_invariant_and_approval_recalculation():
    before = ask(12, **INPUT)["decision"]
    assert before["recommended_qty"] == 310
    add(sale("merchant", "fbm"))
    after = ask(12, **INPUT)["decision"]
    assert after["recommended_qty"] == before["recommended_qty"]
    assert after["daily_sales"] == round(37/7, 2)
    assert after["estimated_amount"] == before["estimated_amount"]
    request = confirmation(client, INPUT) | {"receiving_warehouse_id": FBA_US}
    first, second = [client.post(PATH, headers=ACTOR, json=request).json()["draft_ref"] for _ in range(2)]
    assert first["draft_id"] == second["draft_id"]
    assert first["payload"]["ordered_qty"] == before["recommended_qty"]
    add(sale("real"))
    assert ask(12, **INPUT)["decision"]["recommended_qty"] > after["recommended_qty"]
    r = client.post(f"/api/ai/drafts/{first['draft_id']}/approve", headers=ACTOR, json={"approved": True})
    assert r.status_code == 409
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(AIActionDraft)) == 1
        assert db.scalar(select(func.count()).select_from(PurchaseOrder)) == 3


def test_fba_across_tools():
    add(sale("merchant", "fbm"), sale("gift", price=0), sale("future", day=17))
    ad = ask(5, **A, extra={"ad_type": "SP", "analysis_mode": "quick"})["ad_analysis"]["campaigns"][0]["inventory"]
    assert ad["fba_cover_days"] == round(18*7/37, 2)
    stock = ask(6, **TARGET)["stock_health"]["rows"][0]
    eta = ask(7, **TARGET, extra={"as_of": str(DAY), "analysis_mode": "rules"})["logistics_analysis"]
    assert stock["cover"] == eta["timelines"][0]["site_cover_days"] == 3.4
    assert "3.4 天" in ask(10, **A, question="美国站 SKU-A100 FBA 现货还能卖几天？")["summary"]
    rows = ask(11, **A)["executive_brief"]["rows"]
    assert any("3.4 天" in r["text"] for r in rows if r["source"] == "stock")
    gap = round(4 - 18*7/37, 1)
    purchase = ask(12, **INPUT)["decision"]
    assert ad["stockout_gap_days"] == eta["priority_queue"][0]["stockout_gap_days"] == gap
    assert purchase["continuous_gap_days"] == gap
    assert purchase["overseas_cover_days"] == stock["cover"]
    assert any(r["severity"] == gap for r in rows if r["source"] == "eta")
    with SessionLocal() as db:
        user = get_current_user("admin", db)
        scope = facts.scopes(db, user, A)
        for key in ("stock", "eta", "ads"):
            expected = facts.read(db.get_bind(), user, scope, key, US, A["sku_code"])
            assert sorted(expected, key=lambda r: r["id"]) == [r for r in rows if r["source"] == key]


def test_uk_sale_changes_only_uk(copilot_client):
    add(sale("uk", store=UK, sku="sku-a300", qty=140))
    us = dict(store_id=US, sku_code="SKU-A300")
    direct = ask(10, **us, question="美国站 SKU-A300 FBA 现货还能卖几天？")
    assert "10.3 天" in direct["summary"]
    joint = copilot_client.post("/api/ai/chat", headers={"X-Demo-User": "u-buyer"},
                                json={"question": "SKU-A300 还能卖几天？按补货 SOP 下一步该核对什么？",
                                      "warehouse_id": FBA_US, "session_id": "audit-a-joint"}).json()
    assert joint["route"] == "joint" and "10.3 天" in joint["summary"]
    assert any(e.get("document_version") for e in joint["evidence"])
    assert ask(6, **us, warehouse_id=FBA_US)["stock_health"]["rows"][0]["cover"] == 10.3
    rows = ask(11, **us)["executive_brief"]["rows"]
    assert any("10.3 天" in r["text"] for r in rows if r["source"] == "stock")
    uk = ask(12, sku_code="SKU-A300", store_id=UK)["decision"]
    assert uk["sales_windows"]["7"]["qty"] == 140 and uk["blocks"]
    assert uk["overseas_available"] is None and uk["overseas_cover_days"] is None


def test_unknown_balance(monkeypatch):
    monkeypatch.setattr(operations, "balances", lambda *a, **kw: (DAY, []))
    data = ask(7, **TARGET, extra={"analysis_mode": "rules"})["logistics_analysis"]
    tl = data["timelines"][0]
    assert tl["initial_available"] is None and not tl["simulation"]["calculable"]
    assert not data["remediation_comparisons"] and not data["freight_quotes"]
    for key in ("total_shortage_qty", "delay_added_shortage_qty", "first_stockout_date"):
        assert tl["simulation"][key] is None


def test_zero_ads():
    with SessionLocal() as db:
        for row in db.scalars(select(AdDailyFact).where(AdDailyFact.campaign_id == "cmp-a100",
                               AdDailyFact.fact_date >= date(2026, 12, 4))):
            row.orders = row.attributed_sales = 0
        db.commit()
    brief = ask(11, **A)["executive_brief"]
    row, = [x for x in brief["issues"] if x["source"] == "ads" and "392" in x["text"]]
    assert "不可算" in row["text"] and row["risk"] and not row["missing"]
    assert row["acos_pct"] is None and "40%" not in row["reason"] and "归因" in row["review"]


@pytest.mark.parametrize("count", [36, 37, 1000])
def test_review_burst(count):
    add(*(ProductReview(id=f"burst-{i}", review_no=f"BURST-{i}", store_id=US, sku_id="sku-a100",
                        rating=1, topic="size_mismatch", content="Too wide",
                        created_at=datetime(2026, 12, 16, 3, 4)) for i in range(count)))
    data = ask(9, **A, extra={"days": 1, "source": "review", "mode": "rules"})
    period = data["evidence"][0]["value"]
    assert period["reviews"] == period["negative"] == count and period["orders"] == 0
    assert period["sampled"] == min(36, count)
    assert period["unanalyzed"] == count - period["sampled"]
    rows = ask(11, **A)["executive_brief"]["rows"]
    quality, = [r for r in rows if r["source"] == "quality"]
    # The seven-day brief also contains a seeded low-star review and other feedback.
    assert f"评价 {count + 1} 条" in quality["text"]
    assert quality["total"] == quality["sampled"] + quality["unanalyzed"] == count + 4
    assert quality["omitted"] == {"review": quality["unanalyzed"]}
    with SessionLocal() as db:
        user = get_current_user("admin", db)
        expected, = facts.read(db.get_bind(), user, facts.scopes(db, user, A), "quality", US, A["sku_code"])
        assert expected == quality
