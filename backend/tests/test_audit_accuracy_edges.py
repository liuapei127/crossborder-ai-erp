"""Invariants for channels, splits, report maturity and missing balances."""
import json
from datetime import date, datetime, timedelta

from sqlalchemy import select

from app.ai.agents.inventory.tools import get_sku_inventory
from app.ai.agents.sales_ads.tools import get_sku_sales_metrics
from app.core.database import SessionLocal
from app.core.security import get_current_user
from app.domains.procurement import service
from app.models.entities import (
    AIActionDraft, AdDailyFact, CustomerTicket, InventoryBalance, Listing, Shipment, Store, Warehouse,
)
from app.seed import US, FBA_US
from tests.replenishment_requests import confirmation, PATH
from tests.test_audit_accuracy_scope import A, ACTOR, DAY, INPUT, TARGET, add, ask, client, sale, seeded


def test_channel_change_requires_fresh_confirmation_and_all_channel_totals():
    old = confirmation(client, INPUT) | {"receiving_warehouse_id": FBA_US}
    before = ask(12, **INPUT)["decision"]
    add(sale("outside", "fbm"))
    after = ask(12, **INPUT)["decision"]
    assert before["recommended_qty"] == after["recommended_qty"]
    assert before["strategy"]["cases"] == after["strategy"]["cases"]
    assert client.post(PATH, headers=ACTOR, json=old).status_code == 409
    with SessionLocal() as db:
        user = get_current_user("admin", db)
        total = get_sku_sales_metrics(db, user, **A)["reports"][0]["ranking"][0]
        assert total["current"] == 37 + 700
        assert not db.scalar(select(AIActionDraft.id))
    add(sale("merchant-tomorrow", "fbm", day=15), sale("gift", price=0, day=16))
    decision = ask(12, **INPUT)["decision"]
    assert decision["freshness"]["through"] == "2026-12-10"
    assert decision["daily_sales"] == after["daily_sales"]


def test_legacy_draft_cannot_be_approved(monkeypatch):
    from app.domains.procurement import decision

    with monkeypatch.context() as patch:
        patch.setattr(decision, "VERSION", "coverage-v2")
        request = confirmation(client, INPUT) | {"receiving_warehouse_id": FBA_US}
        ref = client.post(PATH, headers=ACTOR, json=request).json()["draft_ref"]
    draft = ref["draft_id"]
    response = client.post(f"/api/ai/drafts/{draft}/approve", headers=ACTOR, json={"approved": True})
    assert response.status_code == 409 and "版本" in response.text
    with SessionLocal() as db:
        original = db.get(AIActionDraft, draft)
        assert json.loads(original.payload_json)["formula_version"] == "coverage-v2"
        assert original.status == "pending_approval"


def test_two_destinations_require_evidence_then_conserve_demand():
    add(Warehouse(id="east", name="East", code="EAST", warehouse_type="fba_us"))
    add(InventoryBalance(id="inv-east", sku_id="sku-a100", warehouse_id="east", on_hand=12))
    pending = ask(12, **INPUT)["decision"]
    assert pending["blocks"] and not pending["recommended_qty"] and not pending["strategy"]["best"]
    assert ask(6, **TARGET)["stock_health"]["rows"][0]["cover"] is None
    with SessionLocal() as db:
        user = get_current_user("admin", db)
        assert get_sku_inventory(db, user, "SKU-A100", FBA_US)["items"][0]["cover_days"] is None
    add(*(Shipment(id=f"sale-{wid}", shipment_no=f"OUT-{wid}", warehouse_id=wid, sku_id="sku-a100",
                   qty=n, tracking_no=wid, request_key=f"ship-{wid}", order_id="so-0001",
                   shipment_type="sales_fulfillment", status="shipped") for wid, n in ((FBA_US, 3), ("east", 1))))
    plans = [ask(12, **(INPUT | {"warehouse_id": wid}))["decision"] for wid in (FBA_US, "east")]
    quotas = [p["sales_windows"]["7"]["qty"] for p in plans]
    assert quotas == [28, 9] and sum(quotas) == 37
    rows = ask(6, **A)["stock_health"]["rows"]
    assert sum(x["demand_qty"] for x in rows if x["stock_pool"] == "B_FBA") == sum(quotas)
    assert sum(d["safety"] for p in plans for d in p["strategy"]["destinations"]) == 35
    assert sum(p["strategy"]["demand"] for p in plans) == plans[0]["strategy"]["forecasts"][0]["store_qty"]
    for p in plans:
        assert sum(d["demand"] for d in p["strategy"]["destinations"]) == p["strategy"]["demand"]


def test_shared_warehouse_requires_full_scope(monkeypatch):
    from app.domains.inventory import operations
    monkeypatch.delitem(operations.FBA_SETTLEMENT_STORES, FBA_US)
    with SessionLocal() as db:
        platform = db.get(Store, US).platform_id
    add(Store(id="second", platform_id=platform, store_name="Other", store_code="US-2",
              currency="USD", marketplace="US"))
    add(Listing(id="other", store_id="second", sku_id="sku-a100", asin="O", msku="O", title="Other"))
    add(*(sale(f"s-{i}", store="second", qty=2, day=i) for i in range(4, 11)))
    with SessionLocal() as db:
        user = get_current_user("admin", db)
        row, = get_sku_inventory(db, user, "SKU-A100", FBA_US)["items"]
        assert row["demand_qty"] == 37 + 14
        assert row["cover_days"] == round(18 * 7 / 51, 1)
        partial, = get_sku_inventory(db, user, "SKU-A100", FBA_US, store_id=US)["items"]
        assert partial["cover_days"] is None and "共享仓" in str(partial["demand_issues"])
    assert ask(12, **INPUT)["decision"]["blocks"]
    assert ask(12, sku_code="SKU-A100", warehouse_id=FBA_US)["decision"]["sales_windows"]["7"]["qty"] == 51


def test_feedback_deduplicates_links_and_preserves_privacy():
    add(*(CustomerTicket(id=f"many-{i}", ticket_no=f"M-{i}", store_id=US, sku_code="SKU-A100",
                         order_id="so-0001", subject="private", customer_message="Too wide email@private.invalid",
                         created_at=datetime(2026, 12, 16)) for i in range(90)))
    result = ask(9, **A, extra=dict(source="ticket", days=1, mode="rules"))
    period = result["evidence"][0]["value"]
    assert period["orders"] == 1 and period["total"] == 90 and period["unanalyzed"] == 54
    assert "email@private.invalid" not in str(result)
    quality, = [r for r in ask(11, **A)["executive_brief"]["rows"] if r["source"] == "quality"]
    assert "so-0001" not in str(quality) and quality["omitted"].get("ticket")


def test_mature_zero_no_spend_and_missing_report(monkeypatch):
    from app.ai.agents.executive_brief import facts

    monkeypatch.setattr(service, "decision_day", lambda: DAY + timedelta(days=2))
    with SessionLocal() as db:
        user = get_current_user("admin", db)
        def read():
            scope = facts.scopes(db, user, A)
            return next(x for x in facts.read(db.get_bind(), user, scope, "ads", US, "SKU-A100")
                        if x["object"].startswith("cmp-a100 "))
        rows = list(db.scalars(select(AdDailyFact).where(AdDailyFact.campaign_id == "cmp-a100",
                    AdDailyFact.fact_date >= date(2026, 12, 4)).order_by(AdDailyFact.fact_date)))
        for row in rows:
            row.orders = row.attributed_sales = 0
        db.commit()
        mature = read()
        assert mature["risk"] and mature["attribution_status"] == "mature" and mature["acos_pct"] is None
        for row in rows:
            row.spend = 0
        db.commit()
        empty = read()
        assert not empty["risk"] and not empty["missing"] and empty["attribution_status"] == "no_spend"
        rows[0].fact_date = date(2024, 1, 1)
        db.commit()
        missing = read()
        assert missing["missing"] and missing["attribution_status"] == "missing" and not missing["risk"]
