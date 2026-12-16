"""销售履约、V2.14 广告分组口径、审批及权限回归。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from app.ai.agents.sales_ads import tools
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import (
    AIActionDraft, AdCampaign, AdDailyFact, AdKeywordFact, AuditLog, HandoffTodo, InventoryBalance,
    InventoryTransaction, Listing, SalesOrder, Shipment,
)
from app.seed import US, UK

client = TestClient(app)
PREFIX = "/api/sales-ads/"
ADS = "us_ads"
OPS = "us_ops"
ORDER = "orders/so-0066/"
IMPORT = dict(store_id=US, platform_order_no="EX-001", msku="US-A100-BLK", qty=2, unit_price=14.95)
SHIP = dict(order_item_id="soi-0066", ship_qty=1, request_key="ship-1")
CAMPAIGN = dict(store_id=US, sku_id="sku-a100", campaign_name="Brand video", ad_type="SB", daily_budget=10)


@pytest.fixture(autouse=True)
def fresh(monkeypatch, fresh_demo_db):
    monkeypatch.setattr(tools, "invoke_qwen_text", lambda *a, **kw: (kw["fallback_text"], "demo"))


def api(path, user="admin", body=None, expected=200, method="GET"):
    response = client.request(method, path if path.startswith("/") else PREFIX + path,
                              headers={"X-Demo-User": user}, json=body)
    assert response.status_code == expected, response.text
    return response.json()


def post(path, user="admin", body=None, expected=200):
    return api(path, user, body, expected, "POST")


def test_import_replay_mapping_and_payment():
    payload = {**IMPORT, "msku": "新:MSKU" + "a" * 58}
    result = post("orders/import", OPS, payload)
    order = result["order"]
    assert order["status"] == "mapping_exception" and not order["items"] and not result["duplicate_skipped"]
    assert order["msku_raw"] == payload["msku"] and order["total_amount"] == 29.90
    assert post("orders/import", OPS, IMPORT) == {**result, "duplicate_skipped": True}
    path = f"orders/{order['id']}/"
    post(path + "mark-paid", OPS, expected=400)
    post(path + "pair-msku", OPS, {"sku_id": "sku-a400"}, 400)
    paired = post(path + "pair-msku", OPS, dict(sku_id="sku-a100", create_listing=True))["order"]
    assert paired["status"] == "unpaid" and paired["items"][0]["ordered_qty"] == 2
    assert paired["items"][0]["unit_price"] == 14.95
    assert post(path + "mark-paid", OPS)["order"]["status"] == "paid"
    post(path + "cancel", OPS, expected=400)
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(SalesOrder).where(SalesOrder.platform_order_no == "EX-001")) == 1
        assert db.scalar(select(Listing.sku_id).where(Listing.msku == payload["msku"])) == "sku-a100"


def test_import_mapped_direct_sku_and_validation():
    post("orders/import", ADS, IMPORT, 403)
    post("orders/import", OPS, {**IMPORT, "store_id": UK}, 403)
    for patch in (dict(qty=0), dict(unit_price=-1), dict(msku=" ")):
        post("orders/import", OPS, {**IMPORT, **patch}, 422)
    assert post("orders/import", OPS, IMPORT)["order"]["status"] == "paid"
    data = dict(IMPORT, msku=None, sku_id="sku-a400", store_id=UK, unit_price=0.01, paid=False)
    other = post("orders/import", "cs_amy", data)["order"]
    assert other["currency"] == "GBP" and other["status"] == "unpaid"
    post(f"orders/{other['id']}/mark-paid", OPS, expected=403)
    assert post(f"orders/{other['id']}/cancel", "cs_amy")["order"]["status"] == "cancelled"


@pytest.mark.parametrize("actor", ["cs_amy", OPS])
def test_review_freeze_ship_guard_and_audit(actor):
    found = api("orders?q=SO-US-88431&status=paid&review_status=pending_verify", actor)["items"]
    assert [o["id"] for o in found] == ["so-0066"]
    assert api("orders?q=114-1000066-2066", actor)["items"] == found
    assert len(api("orders?q=sku-a100&limit=3", actor)["items"]) == 3
    post(ORDER + "freeze", actor, {"reason": "   "}, 400)
    assert post(ORDER + "review", actor)["order"]["review_status"] == "reviewed"
    o = post(ORDER + "freeze", actor, {"reason": "核对地址"})["order"]
    assert o["previous_status"] == "paid" and o["review_status"] == "frozen"
    assert post(ORDER + "ship", actor, SHIP, 400)["detail"] == "订单处于冻结状态，禁止发货"
    post(ORDER + "review", actor, expected=400)
    post(ORDER + "cancel", actor, expected=400)
    o = post(ORDER + "unfreeze", actor)["order"]
    assert (o["status"], o["review_status"], o["frozen_reason"]) == ("paid", "reviewed", None)
    with SessionLocal() as db:
        todo = db.scalar(select(HandoffTodo).where(HandoffTodo.ref_id == o["order_no"]))
        assert todo.status == "done" and todo.is_read and todo.resolved_at
        assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.resource_id == o["id"])) == 3
        assert not db.scalar(select(Shipment).where(Shipment.request_key == SHIP["request_key"]))


def test_delivered_order_cannot_be_frozen_or_reviewed():
    row = post("orders/import", OPS, IMPORT)["order"]
    path = f"orders/{row['id']}/"
    post(path + "ship", OPS, dict(SHIP, order_item_id=row["items"][0]["id"], ship_qty=2))
    post(path + "deliver", OPS)
    post(path + "freeze", OPS, {"reason": "再次核对"}, 400)
    post(path + "review", OPS, expected=400)
    with SessionLocal() as db:
        assert db.get(SalesOrder, row["id"]).status == "delivered"
        assert db.scalar(select(Shipment.status).where(Shipment.order_id == row["id"])) == "delivered"


def test_review_rejects_repeat_without_duplicate_audit():
    def submit(_):
        return client.post(PREFIX + ORDER + "review", headers={"X-Demo-User": OPS}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, range(2))) == [200, 400]
    post(ORDER + "review", OPS, expected=400)
    with SessionLocal() as db:
        assert db.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.resource_id == "so-0066", AuditLog.action == "sales.review")) == 1
    row = post("orders/import", OPS, dict(IMPORT, msku="UNMAPPED"))["order"]
    assert row["status"] == "mapping_exception"
    post(f"orders/{row['id']}/review", OPS, expected=400)


def test_no_ops_permission_and_scope():
    for actor in [ADS, "warehouse", "buyer"]:
        post(ORDER + "freeze", actor, {"reason": "test"}, 403)
        post(ORDER + "review", actor, expected=403)
        post(ORDER + "unfreeze", actor, expected=403)
        post(ORDER + "ship", actor, SHIP, 403)
    api("orders?store_id=" + UK, OPS, expected=403)
    post("orders/so-0004/review", OPS, expected=403)
    post("orders/so-0004/ship", OPS, SHIP, 403)
    post(ORDER + "ship", OPS, dict(SHIP, warehouse_id="wh-fba-uk"), 403)


def test_pending_verification_blocks_dispatch_until_review_without_side_effects():
    # Even a stale client claiming approval must not change the server's decision.
    for actor, body in [(OPS, SHIP), ("admin", dict(SHIP, review_status="reviewed"))]:
        error = post(ORDER + "ship", actor, body, 400)
        assert "核实" in error["detail"]
    with SessionLocal() as db:
        order = db.get(SalesOrder, "so-0066")
        assert (order.status, order.review_status, order.items[0].shipped_qty) == ("paid", "pending_verify", 0)
        assert db.get(InventoryBalance, "inv-a100-fba").available == 18
        assert not db.scalar(select(Shipment).where(Shipment.order_id == order.id))
        assert not db.scalar(select(InventoryTransaction).where(InventoryTransaction.request_key == SHIP["request_key"]))
        assert not db.scalar(select(AuditLog).where(AuditLog.action == "inventory.post_outbound"))
        assert db.scalar(select(HandoffTodo.status).where(HandoffTodo.ref_id == order.order_no)) == "open"

    # A rejected attempt must not consume the key. Concurrent retries after approval ship once.
    post(ORDER + "review", OPS)
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda _: post(ORDER + "ship", OPS, SHIP), range(2)))
    assert sorted(r["idempotent_replay"] for r in receipts) == [False, True]
    assert receipts[0]["shipment_no"] == receipts[1]["shipment_no"]
    with SessionLocal() as db:
        assert db.get(SalesOrder, "so-0066").items[0].shipped_qty == 1
        assert db.get(InventoryBalance, "inv-a100-fba").available == 17


def test_freeze_unfreeze_cannot_approve_a_pending_order():
    frozen = post(ORDER + "freeze", OPS, {"reason": "再次核对地址"})["order"]
    assert frozen["status"] == frozen["review_status"] == "frozen"
    assert api("orders?review_status=frozen", OPS)["items"] == [frozen]
    assert not api("orders?review_status=pending_verify", OPS)["items"]
    assert "冻结" in post(ORDER + "ship", OPS, SHIP, 400)["detail"]
    restored = post(ORDER + "unfreeze", OPS)["order"]
    assert (restored["status"], restored["review_status"]) == ("paid", "pending_verify")
    assert "收货地址" in restored["frozen_reason"]
    assert "核实" in post(ORDER + "ship", OPS, SHIP, 400)["detail"]
    with SessionLocal() as db:
        assert db.scalar(select(HandoffTodo.status).where(HandoffTodo.ref_id == restored["order_no"])) == "open"
        freeze_log = db.scalar(select(AuditLog).where(
            AuditLog.resource_id == restored["id"], AuditLog.action == "sales.freeze"))
        assert "再次核对地址" in freeze_log.detail
    post(ORDER + "review", OPS)
    assert post(ORDER + "ship", OPS, SHIP)["order_status"] == "partially_shipped"


@pytest.mark.parametrize("review_status", ["pending_verify", None, "unknown"])
def test_each_new_partial_shipment_requires_positive_review(review_status):
    post(ORDER + "review", OPS)
    post(ORDER + "ship", OPS, SHIP)
    with SessionLocal() as db:
        db.get(SalesOrder, "so-0066").review_status = review_status
        db.commit()
    pending, = api("orders?review_status=pending_verify", OPS)["items"]
    assert pending["id"] == "so-0066" and pending["review_status"] == "pending_verify"
    second = dict(SHIP, ship_qty=4, request_key="ship-remaining")
    assert "核实" in post(ORDER + "ship", OPS, second, 400)["detail"]
    with SessionLocal() as db:
        order = db.get(SalesOrder, "so-0066")
        assert (order.status, order.items[0].shipped_qty) == ("partially_shipped", 1)
        assert db.get(InventoryBalance, "inv-a100-fba").available == 17
        assert not db.scalar(select(Shipment).where(Shipment.request_key == second["request_key"]))
    post(ORDER + "review", OPS)
    assert post(ORDER + "ship", OPS, second)["order_status"] == "shipped"


def test_partial_final_ship_replay_and_no_cancel():
    post(ORDER + "review", OPS)
    assert post(ORDER + "ship", OPS, SHIP)["order_status"] == "partially_shipped"
    assert post(ORDER + "ship", OPS, SHIP)["idempotent_replay"]
    post(ORDER + "cancel", OPS, expected=400)
    post(ORDER + "ship", OPS, {**SHIP, "ship_qty": 2}, 409)
    final = dict(SHIP, ship_qty=4, request_key="ship-2")
    result = post(ORDER + "ship", OPS, final)
    assert result["order_status"] == "shipped"
    assert post(ORDER + "ship", OPS, final)["shipment_no"] == result["shipment_no"]
    post(ORDER + "cancel", OPS, expected=400)
    with SessionLocal() as db:
        assert db.get(InventoryBalance, "inv-a100-fba").available == 13
        assert db.scalar(select(func.sum(InventoryTransaction.qty_delta)).where(
            InventoryTransaction.ref_id == "SO-US-88431")) == -5


def test_sp_summary_and_dashboard_reconcile():
    rows = api("ads/summary", ADS)["items"]
    assert rows == api("ads/summary?ad_type=SP", ADS)["items"]
    assert [(r["sku_code"], r["spend"], r["attributed_sales"], round(r["acos_pct"], 1)) for r in rows] == [
        ("SKU-A100", 392, 616, 63.6), ("SKU-A300", 128, 516, 24.8)]
    result = api("ads/dashboard")
    groups = {r["currency"]: r for r in result["items"]}
    assert set(groups) == {"USD", "GBP"}
    us = groups["USD"]
    assert (us["spend"], us["attributed_sales"], round(us["acos_pct"], 1)) == (520, 1132, 45.9)
    assert us["total_store_sales"] == round(37 * 29.99 + 21 * 18.99 + 42 * 16.99 + 7 * 14.99, 2)
    for curr, group in groups.items():
        daily = [d for d in result["daily_series"] if d["currency"] == curr]
        assert len(daily) == 7 and daily == sorted(daily, key=lambda d: d["date"])
        assert sum(d["spend"] for d in daily) == group["spend"]
        for metric, numerator, denominator, mul in [
            ("tacos_pct", "spend", "total_store_sales", 100), ("roas", "attributed_sales", "spend", 1),
            ("cpa", "spend", "orders", 1), ("cpc", "spend", "clicks", 1),
            ("ctr_pct", "clicks", "impressions", 100), ("cvr_pct", "orders", "clicks", 100),
        ]:
            assert group[metric] == round(group[numerator] / group[denominator] * mul, 2)
    for days in (14, 30):
        assert len(api(f"ads/dashboard?days={days}", ADS)["daily_series"]) == days
    api("ads/dashboard?days=8", expected=400)


def test_zero_denominators_different_attribution_window_and_no_foreign_store_leak():
    with SessionLocal() as db:
        db.add(AdDailyFact(id="separate", store_id=US, sku_id="sku-a100", campaign_id="cmp-a100",
                           fact_date=date(2026, 12, 10), spend=0, attributed_sales=0,
                           currency="USD", attribution_window="14d_click"))
        db.commit()
    groups = {g["attribution_window"]: g for g in api("ads/dashboard", ADS)["items"]}
    assert groups["7d_click"]["spend"] == 520
    assert all(groups["14d_click"][k] is None for k in ("acos_pct", "roas", "cpc", "ctr_pct", "cpa", "cvr_pct"))
    for path in ["summary", "dashboard", "dayparting", "campaigns", "keyword-expander", "billing", "offsite"]:
        api("ads/" + path + "?store_id=" + UK, ADS, expected=403)


def test_campaign_create_patch_budget_and_authorization():
    path = "ads/campaigns"
    for user in [OPS, "boss", "finance"]:
        post(path, user, CAMPAIGN, 403)
    post(path, ADS, dict(CAMPAIGN, store_id=UK), 403)
    post(path, ADS, dict(CAMPAIGN, sku_id="sku-a400"), 400)
    post(path, ADS, dict(CAMPAIGN, daily_budget=0), 422)
    post(path, ADS, dict(CAMPAIGN, ad_type="TV"), 422)
    c = post(path, ADS, CAMPAIGN)["campaign"]
    assert c["ad_type"] == "SB" and c["currency"] == "USD"
    target = path + "/" + c["id"]
    assert api(target, ADS, {"status": "paused"}, method="PATCH")["campaign"]["status"] == "paused"
    d = post(target + "/budget-draft", ADS, {"new_budget": 17})["draft"]
    assert d["status"] == "pending_approval" and d["action_type"] == "ad_budget_update"
    assert d["created_at"].endswith(("Z", "+00:00"))
    with SessionLocal() as db:
        assert db.get(AdCampaign, c["id"]).daily_budget == 10
        todo = db.scalar(select(HandoffTodo).where(HandoffTodo.ref_id == d["id"]))
        assert (todo.target_role, todo.target_module, todo.store_id) == ("approver", "ads", US)
    assert api("ads/billing", "boss")["drafts"] == [d]
    assert {r["ad_type"] for r in api("ads/summary?ad_type=ALL", ADS)["items"]} == {"SP", "SB", "SD"}


def test_keywords_and_protection():
    rows = api("ads/keywords?campaign_id=cmp-a100", ADS)["items"]
    assert all(k["acos_pct"] is None for k in rows)
    assert rows[-1]["sample_status"] == "small_sample_protected"
    missing = api("ads/keywords?sku_code=SKU-A300&term_type=search_term", ADS)
    assert not missing["items"] and missing["missing_search_term_report"] and "暂无" in missing["message"]
    path = "ads/keywords/negative-draft"
    assert "小样本保护" in post(path, ADS, {"keyword_ids": ["kw-1", "kw-3"]}, 400)["detail"]
    assert not api("ads/billing")["drafts"]
    d = post(path, ADS, {"keyword_ids": ["kw-1", "kw-2"]})["draft"]
    assert d["action_type"] == "ad_negative_keywords"
    candidates = api("ads/keyword-expander", ADS)["items"]
    assert candidates and {x["store_id"] for x in candidates} == {US}
    assert "keywords" in {r["source"] for r in api("ads/keyword-expander?store_id=" + UK)["items"]}


def test_dayparting_timezone_and_draft():
    result = api("ads/dayparting?store_id=" + US, ADS)
    assert result["timezone"] == "America/Los_Angeles"
    assert len({(x["day"], x["hour"]) for x in result["heatmap"]}) == 168
    assert api("ads/dayparting?store_id=" + UK)["timezone"] == "Europe/London"
    body = dict(campaign_id="cmp-a100", policy_id=result["policies"][0]["id"])
    path = "ads/dayparting/bind-draft"
    post(path, OPS, body, 403)
    post(path, "admin", dict(body, campaign_id="cmp-a400"), 400)
    assert post(path, ADS, body)["draft"]["action_type"] == "ad_dayparting_bind"
    with SessionLocal() as db:
        assert not db.get(AdCampaign, "cmp-a100").dayparting_policy_id


def test_rules_hit_protection_and_draft_audit(monkeypatch):
    from app.domains.procurement import service
    path = "ads/rules/dry-run"
    # The 15 Dec ETA has not been received on the 16th. It cannot justify scaling.
    monkeypatch.setattr(service, "decision_day", lambda: date(2026, 12, 16))
    late = post(path, ADS, {})
    assert not any(h["rule_code"] == "RULE-SCALE-UP" and h["sku_code"] == "SKU-A300"
                   for h in late["hits"])
    # Exercise the original positive control while inbound can still arrive in time.
    monkeypatch.setattr(service, "decision_day", lambda: date(2026, 12, 11))
    result = post(path, ADS, {})
    assert not result["drafts"] and not api("ads/billing", ADS)["drafts"]
    hits = result["hits"]
    assert all(h["store_id"] == US for h in hits)
    assert sum(h["spend"] for h in hits if h["rule_code"] == "RULE-STOP-LOSS") == 152
    low = next(h for h in hits if h["rule_code"] == "RULE-LOW-STOCK")
    assert low["sku_code"] == "SKU-A100" and low["fba_stock_b"] == 18 and low["fba_cover_days"] < 7
    assert low["new_budget"] == 45.5
    scale = next(h for h in hits if h["rule_code"] == "RULE-SCALE-UP")
    assert scale["sku_code"] == "SKU-A300" and scale["cover_used_days"] >= 14
    assert scale["new_budget"] > scale["daily_budget"]
    assert result["protected_items"][0]["keyword_text"] == "bamboo desk riser"
    assert "bamboo" not in str(hits)
    post(path, OPS, {"create_drafts": True}, 403)
    drafts = post(path, ADS, {"create_drafts": True})["drafts"]
    assert len(drafts) == len(hits)
    with SessionLocal() as db:
        assert db.scalar(select(func.count(AIActionDraft.id))) == len(drafts)
        assert db.scalar(select(func.count(HandoffTodo.id)).where(HandoffTodo.ref_type == "ai_action_draft")) == len(drafts)
        assert db.get(AdCampaign, "cmp-a100").daily_budget == 65


def test_rule_crud_and_disabling():
    path = "ads/rules"
    assert len(api(path, ADS)["items"]) == 4
    api(path, OPS, expected=403)
    body = dict(rule_code="RULE-TEST", name="高额止损", action_type="negative_keyword", params={"min_spend": 80})
    post(path, OPS, body, 403)
    assert post(path, ADS, dict(body, enabled=True))["rule"]["enabled"]
    post(path, ADS, body, 409)
    api(path + "/rule-stop-loss", ADS, {"enabled": False}, method="PATCH")
    hits = post(path + "/dry-run", ADS, {})["hits"]
    assert all(x["rule_code"] != "RULE-STOP-LOSS" for x in hits)
    assert [x["spend"] for x in hits if x["rule_code"] == "RULE-TEST"] == [84]


def test_placements_reconcile_assets_and_offsite():
    path = "ads/assets"
    body = dict(store_id=US, sku_id="sku-a300", ad_type="SD", title="Night walking")
    post(path, OPS, body, 403)
    asset = post(path, ADS, body)["asset"]
    data = api("ads/placements-assets", ADS)
    assert asset in data["assets"] and len(data["placements"]) == 3
    spend = api("ads/dashboard?ad_type=ALL", ADS)["items"][0]["spend"]
    assert round(sum(x["spend"] for x in data["placements"]), 2) == spend
    body = dict(store_id=UK, sku_id="sku-a400", campaign_or_creator="Creator", channel="KOL",
                spend=0, clicks=15, attributed_sales=30)
    post("ads/offsite", ADS, body, 403)
    assert post("ads/offsite", "admin", body)["record"]["roi"] is None
    post("ads/offsite", ADS, dict(body, store_id=US, sku_id="sku-a100", spend=10))
    totals = api("ads/offsite")["totals_by_currency"]
    assert totals["GBP"]["roi"] is None and totals["USD"]["roi"] == round((419.86 + 288.83 + 305.82 + 30) / 275, 2)
    assert "GBP" not in str(api("ads/offsite", ADS))


def test_billing_store_scope_role_and_todo():
    post("ads/campaigns/cmp-a400/budget-draft", "admin", {"new_budget": 19})
    assert not api("ads/billing", ADS)["drafts"]
    batches = api("ads/billing", "finance")["batches"]
    assert len(batches) == 1 and batches[0]["diff_amount"] == 5.5
    path = "ads/billing/ad-set-us/confirm"
    for user in ("u-us-ads", "u-boss", OPS):
        post(path, user, expected=403)
    post("ads/billing/set-us/confirm", "finance", expected=400)
    batch = post(path, "u-finance")["batch"]
    assert batch["status"] == "reconciled" and batch["confirmed_by"] == "u-finance"
    assert post(path, "admin")["batch"]["confirmed_by"] == "u-finance"
    with SessionLocal() as db:
        assert db.scalar(select(HandoffTodo.status).where(HandoffTodo.ref_id == "AD-SET-US-01")) == "done"
        assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "ads.billing_confirm")) == 1


def test_agents_use_scoped_evidence():
    post(ORDER + "freeze", OPS, {"reason": "疑似地址异常"})
    post("orders/import", OPS, dict(IMPORT, msku="UNMATCHED"))
    sales = post("/api/ai/scenarios/sales_anomaly", OPS, {})
    assert "SO-US-88431" in str(sales) and "UNMATCHED" in str(sales) and UK not in str(sales)
    risk = next(e for e in sales["evidence"] if e["source_id"] == "SO-US-88431")
    assert risk["value"]["review_status"] == "frozen"
    ads = post("/api/ai/scenarios/ad_diagnosis", ADS, {})
    assert "GBP" not in str(ads) and "SKU-A400" not in str(ads)
    evidence = ads["evidence"]
    assert any(x["value"] == 152 and "metal bathroom shelf" in x["calculation_note"] for x in evidence)
    assert any(x["value"] == 6 and "bamboo" in x["calculation_note"] for x in evidence)
    assert any(x["value"] < 7 for x in evidence if "FBA" in x["metric"])
    assert all(any(x["metric"].startswith(t) for x in evidence) for t in ("SP", "SB", "SD"))
    post("/api/ai/scenarios/ad_diagnosis", ADS, {"store_id": UK}, 403)


def test_ad_decision_requires_boolean_budget_and_todo_unchanged():
    draft = post("ads/campaigns/cmp-a100/budget-draft", ADS, {"new_budget": 42})["draft"]
    path = f"/api/ai/drafts/{draft['id']}/approve"
    for data in ({}, {"approved": "false"}, {"approved": 0}, {"approved": None}):
        post(path, "boss", data, 422)
    with SessionLocal() as db:
        assert db.get(AdCampaign, "cmp-a100").daily_budget == 65
        assert db.get(AIActionDraft, draft["id"]).status == "pending_approval"
        assert db.scalar(select(HandoffTodo.status).where(HandoffTodo.ref_id == draft["id"])) == "open"
    assert post(path, "boss", {"approved": False})["status"] == "rejected"


def test_negative_keywords_recheck_when_submitting_and_executing_stale_batch():
    path = "ads/keywords/negative-draft"
    older = post(path, ADS, {"keyword_ids": ["kw-2", "kw-1"]})["draft"]
    first = post(path, ADS, {"keyword_ids": ["kw-1"]})["draft"]
    assert post(f"/api/ai/drafts/{first['id']}/approve", "boss", {"approved": True})["status"] == "executed"
    post(path, ADS, {"keyword_ids": ["kw-1"]}, 409)
    post(path, ADS, {"keyword_ids": ["kw-2", "kw-1"]}, 409)
    decide = f"/api/ai/drafts/{older['id']}/approve"
    post(decide, "boss", {"approved": True}, 409)
    with SessionLocal() as db:
        assert db.get(AdKeywordFact, "kw-1").status == "negated"
        assert db.get(AdKeywordFact, "kw-2").status == "enabled"
        assert db.get(AIActionDraft, older["id"]).status == "pending_approval"
        assert db.scalar(select(HandoffTodo.status).where(HandoffTodo.ref_id == older["id"])) == "open"
        assert db.scalar(select(func.count(AIActionDraft.id))) == 2
    assert post(decide, "boss", {"approved": False})["status"] == "rejected"


def test_concurrent_negative_drafts_cannot_execute_the_same_keyword_twice():
    drafts = [post("ads/keywords/negative-draft", ADS, {"keyword_ids": ids})["draft_id"]
              for ids in (["kw-1", "kw-2"], ["kw-2", "kw-1"])]

    def approve(draft_id):
        return client.post(f"/api/ai/drafts/{draft_id}/approve", headers={"X-Demo-User": "boss"},
                           json={"approved": True}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, drafts)) == [200, 409]
    with SessionLocal() as db:
        assert sorted(db.get(AIActionDraft, key).status for key in drafts) == ["executed", "pending_approval"]
        assert db.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "ai.draft_approve_and_execute", AuditLog.resource_id.in_(drafts))) == 1


def test_ad_draft_approval_executes_and_closes_todo():
    b_draft = post("ads/campaigns/cmp-a100/budget-draft", ADS, {"new_budget": 42})["draft"]
    n_draft = post("ads/keywords/negative-draft", ADS, {"keyword_ids": ["kw-1", "kw-2"]})["draft"]
    p_draft = post("ads/dayparting/bind-draft", ADS, {"campaign_id": "cmp-a100", "policy_id": "policy-us"})["draft"]

    post(f"/api/ai/drafts/{b_draft['id']}/approve", ADS, {"approved": True}, 403)
    res_b = post(f"/api/ai/drafts/{b_draft['id']}/approve", "boss", {"approved": True, "note": "批准控预算"})
    assert res_b["status"] == "executed" and res_b["executed_ref_id"] == "cmp-a100"

    res_n = post(f"/api/ai/drafts/{n_draft['id']}/approve", "boss", {"approved": True, "note": "批准否词"})
    assert res_n["status"] == "executed" and res_n["executed_ref_id"] == "negated:2"

    res_p = post(f"/api/ai/drafts/{p_draft['id']}/approve", "boss", {"approved": True, "note": "批准分时"})
    assert res_p["status"] == "executed" and res_p["executed_ref_id"] == "cmp-a100:policy-us"

    with SessionLocal() as db:
        camp = db.get(AdCampaign, "cmp-a100")
        assert float(camp.daily_budget) == 42.0 and camp.dayparting_policy_id == "policy-us"
        assert all(db.get(AdKeywordFact, kid).status == "negated" for kid in ("kw-1", "kw-2"))
        open_todos = db.scalar(select(func.count(HandoffTodo.id)).where(
            HandoffTodo.ref_id.in_([b_draft["id"], n_draft["id"], p_draft["id"]]),
            HandoffTodo.status == "open",
        ))
        assert open_todos == 0


def test_ad_draft_scope_and_stale_budget_rollback():
    path = "ads/campaigns/cmp-a100/budget-draft"
    first, stale = [post(path, ADS, {"new_budget": n})["draft_id"] for n in (42, 43)]
    for actor in ("wh_wang", "cs_amy", "buyer_li"):
        assert not api("/api/ai/drafts", actor)["items"]
    for actor in (ADS, "boss"):
        assert {d["id"] for d in api("/api/ai/drafts", actor)["items"]} == {first, stale}
    decision = f"/api/ai/drafts/{first}/approve"
    post(decision, "boss", {"approved": True})
    post(decision, "admin", {"approved": False}, 400)
    decision = f"/api/ai/drafts/{stale}/approve"
    post(decision, "boss", {"approved": True}, 409)
    todo = select(HandoffTodo).where(HandoffTodo.ref_id == stale)
    with SessionLocal() as db:
        assert db.get(AIActionDraft, stale).status == "pending_approval"
        assert db.scalar(todo).status == "open"
    assert post(decision, "boss", {"approved": False})["status"] == "rejected"
    with SessionLocal() as db:
        assert db.scalar(todo).status == "done"
        assert db.get(AdCampaign, "cmp-a100").daily_budget == 42


@pytest.mark.parametrize("kind", ["gift", "replacement"])
def test_zero_price_requires_declared_business_type_and_reason(kind):
    data = dict(IMPORT, unit_price=0)
    for bad in [data, dict(data, paid=False), dict(data, order_type=kind, reason="  "),
                dict(data, order_type=kind, reason="赠送", unit_price=1)]:
        post("orders/import", OPS, bad, 422)
    row = post("orders/import", OPS, dict(data, order_type=kind, reason="  售后工单 007 "))["order"]
    assert row["order_type"] == kind and row["reason"] == "售后工单 007"
    saved = api("orders?q=EX-001", OPS)["items"][0]
    assert saved["order_type"] == kind and saved["total_amount"] == 0
    post(f"orders/{row['id']}/ship", OPS, dict(SHIP, order_item_id=row["items"][0]["id"]))


def test_zero_price_pairing_cannot_turn_regular_order_into_gift():
    row = post("orders/import", OPS, dict(IMPORT, msku="MISSING"))["order"]
    post(f"orders/{row['id']}/pair-msku", OPS, {"sku_id": "sku-a100", "unit_price": 0}, 400)
    with SessionLocal() as db:
        assert not db.get(SalesOrder, row["id"]).items


def test_new_ad_rule_default_off_until_explicitly_enabled():
    path = "ads/rules"
    body = dict(rule_code="RULE-OFF", name="手动启用", action_type="negative_keyword", params={"min_spend": 80})
    rule = post(path, ADS, body)["rule"]
    assert rule["enabled"] is False
    assert not any(x["rule_code"] == "RULE-OFF" for x in post(path + "/dry-run", ADS, {})["hits"])
    api(path + "/" + rule["id"], ADS, {"enabled": True}, method="PATCH")
    assert any(x["rule_code"] == "RULE-OFF" for x in post(path + "/dry-run", ADS, {})["hits"])


@pytest.mark.parametrize("paid", [False, True])
def test_legacy_zero_price_normal_order_cannot_progress(paid):
    order = post("orders/import", OPS, dict(IMPORT, paid=paid))["order"]
    with SessionLocal() as db:
        db.get(SalesOrder, order["id"]).items[0].unit_price = 0
        db.commit()
    path = f"orders/{order['id']}/"
    if paid:
        post(path + "ship", OPS, dict(SHIP, order_item_id=order["items"][0]["id"]), 400)
    else:
        post(path + "mark-paid", OPS, expected=400)
    with SessionLocal() as db:
        saved = db.get(SalesOrder, order["id"])
        assert saved.status == order["status"] and saved.items[0].shipped_qty == 0
        assert not db.scalar(select(InventoryTransaction).where(InventoryTransaction.ref_id == saved.order_no))
