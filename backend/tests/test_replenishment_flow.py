"""采购补货闭环：真实 seed 口径、权限、状态冲突、缺失/过期、边界与幂等。"""
from datetime import date, timedelta, datetime, timezone
from decimal import Decimal
from uuid import uuid4
import json

from fastapi.testclient import TestClient
from tests.replenishment_requests import confirmation
import pytest
from sqlalchemy import func, select

from app.main import app
from app.core.database import SessionLocal
from app.core.security import get_current_user
from app.domains.procurement import service
from app.ai.graphs import replenishment_investigation
from app.models import (
    AIActionDraft, AuditLog, InventoryBalance, InventoryTransaction, PurchaseOrder,
    PurchaseReceipt, PurchaseReceiptItem, ReplenishmentRecommendation, SKU, SalesOrder, SalesOrderItem, User,
)

client = TestClient(app)
BASE = "/api/procurement"


@pytest.fixture(autouse=True)
def fresh_db(monkeypatch, fresh_demo_db):
    # These examples assert the Dec 10 snapshot. Live and rollover cases use test_agent12_monitor.
    from datetime import date as snapshot_date
    monkeypatch.setattr("app.domains.procurement.service.decision_day", lambda: snapshot_date(2026, 12, 10))
    monkeypatch.setattr(replenishment_investigation, "_choose",
        lambda *args: None)
    yield


def request(method, path, payload=None, user="u-admin", expected=200):
    kwargs = {"headers": {"X-Demo-User": user}}
    if payload is not None:
        kwargs["json"] = payload
    response = client.request(method, path, **kwargs)
    assert response.status_code == expected, response.text
    return response.json()


def plan(sku="SKU-A100", query="", user="u-admin", expected=200):
    return request("GET", f"{BASE}/replenishment/plan/{sku}{query}", user=user, expected=expected)


def new_po(**overrides):
    payload = dict(supplier_id="sup-sz-home", warehouse_id="wh-sz-cn",
                   sku_id="sku-a100", ordered_qty=10, unit_cost=9.2, currency="USD")
    payload.update(overrides)
    return request("POST", f"{BASE}/purchase-orders", payload)


def transition(po_id, action, payload=None, user="u-admin", expected=200):
    return request("POST", f"{BASE}/purchase-orders/{po_id}/{action}",
                   {} if payload is None else payload, user, expected)


def generated_rec():
    result = request("POST", f"{BASE}/replenishment/recommendations/generate", {})
    return next(r for r in result["items"] if r["sku_code"] == "SKU-A100")


def run_draft(rec=None, **params):
    payload = dict(sku_code="SKU-A100")
    if rec:
        payload["recommendation_id"] = rec["id"]
    if not rec:
        payload["transit_days"] = 0
    payload.update(params)
    path = "/api/ai/scenarios/smart_replenishment"
    result = request("POST", path, payload)
    if result["decision"]["blocks"]:
        return result
    return request("POST", path, dict(payload, mode="create_draft",
        receiving_warehouse_id="wh-sz-cn", request_key=uuid4().hex,
        plan_hash=result["decision"]["plan_hash"]))


def get_rec(rec_id):
    return next(r for r in request("GET", f"{BASE}/replenishment/recommendations")["items"] if r["id"] == rec_id)


def test_po_approval_requires_explicit_boolean_and_valid_price():
    rec = generated_rec()
    draft_id = run_draft(rec)["draft_ref"]["draft_id"]
    path = f"/api/ai/drafts/{draft_id}/approve"
    for data in ({}, {"approved": None}, {"approved": "true"}, {"approved": 1},
                 {"approved": True, "unit_cost": 0.001}):
        request("POST", path, data, user="u-buyer", expected=422)
    with SessionLocal() as db:
        assert db.get(AIActionDraft, draft_id).status == "pending_approval"
        assert not db.scalar(select(PurchaseOrder).where(PurchaseOrder.source_draft_id == draft_id))
        assert not db.scalar(select(AuditLog).where(AuditLog.resource_id == draft_id,
                                                   AuditLog.action == "ai.draft_approve_and_execute"))
    assert get_rec(rec["id"])["status"] == "draft_created"
    approved = request("POST", path, {"approved": True, "unit_cost": 0.01, "note": "核实样品折扣"}, user="u-buyer")
    with SessionLocal() as db:
        assert db.get(PurchaseOrder, approved["executed_po_id"]).items[0].unit_cost == Decimal("0.01")


@pytest.mark.parametrize("decision", [True, False])
def test_manual_po_cannot_take_over_ai_recommendation(decision):
    rec = generated_rec()
    draft_id = run_draft(rec)["draft_ref"]["draft_id"]
    payload = dict(supplier_id="sup-sz-home", sku_id="sku-a100", ordered_qty=1,
                   unit_cost=3, source_recommendation_id=rec["id"])
    request("POST", f"{BASE}/replenishment/recommendations/{rec['id']}/to-po", {}, expected=400)
    request("POST", f"{BASE}/purchase-orders", payload, user="u-buyer", expected=400)
    current = get_rec(rec["id"])
    assert current["status"] == "draft_created" and current["linked_draft_id"] == draft_id
    assert not current["linked_po_id"]
    result = request("POST", f"/api/ai/drafts/{draft_id}/approve", {"approved": decision})
    assert result["status"] == ("executed" if decision else "rejected")
    current = get_rec(rec["id"])
    assert current["status"] == ("converted_to_po" if decision else "open")
    with SessionLocal() as db:
        assert db.scalar(select(func.count(PurchaseOrder.id)).where(
            PurchaseOrder.source_recommendation_id == rec["id"])) == int(decision)


def test_manual_conversion_during_ai_explanation_keeps_the_original_po(monkeypatch):
    rec = generated_rec()
    converted = []

    def manual_order(*args, **kwargs):
        # A second session converts this suggestion while the model explains the plan.
        with SessionLocal() as db:
            user = get_current_user(x_demo_user="u-buyer", db=db)
            po = service.create_purchase_order(db, user=user, supplier_id="sup-sz-home",
                warehouse_id="wh-sz-cn", sku_id="sku-a100", ordered_qty=1, unit_cost=Decimal("3.00"),
                source_recommendation_id=rec["id"])
            db.commit()
            converted.append(po.id)
        return None

    monkeypatch.setattr(replenishment_investigation, "_choose", manual_order)
    request("POST", "/api/ai/scenarios/smart_replenishment",
            confirmation(client, dict(sku_code="SKU-A100", recommendation_id=rec["id"])), expected=400)
    after = get_rec(rec["id"])
    assert converted == [after["linked_po_id"]]
    assert after["status"] == "converted_to_po" and not after["linked_draft_id"]
    with SessionLocal() as db:
        assert not db.scalar(select(AIActionDraft).where(AIActionDraft.action_type == "create_purchase_order"))


def test_sku_deactivated_during_ai_explanation_leaves_no_claim_or_draft(monkeypatch):
    rec = generated_rec()

    def deactivate(*args, **kwargs):
        with SessionLocal() as db:
            db.get(SKU, "sku-a100").status = "archived"
            db.commit()
        return None

    monkeypatch.setattr(replenishment_investigation, "_choose", deactivate)
    request("POST", "/api/ai/scenarios/smart_replenishment",
            confirmation(client, dict(sku_code="SKU-A100", recommendation_id=rec["id"])), expected=400)
    with SessionLocal() as db:
        assert db.get(SKU, "sku-a100").status == "archived"
        current = db.get(ReplenishmentRecommendation, rec["id"])
        assert current.status == "open" and current.linked_draft_id is None
        assert not db.scalar(select(AIActionDraft).where(AIActionDraft.action_type == "create_purchase_order"))


def test_legacy_orphaned_recommendation_can_only_reject_without_reopening():
    rec = generated_rec()
    draft = run_draft(rec)["draft_ref"]["draft_id"]
    manual = new_po()
    with SessionLocal() as db:
        old = db.get(ReplenishmentRecommendation, rec["id"])
        old.status, old.linked_po_id = "converted_to_po", manual["id"]
        db.get(PurchaseOrder, manual["id"]).source_recommendation_id = rec["id"]
        db.commit()
    path = f"/api/ai/drafts/{draft}/approve"
    request("POST", path, {"approved": True}, expected=400)
    assert request("POST", path, {"approved": False})["status"] == "rejected"
    after = get_rec(rec["id"])
    assert after["status"] == "converted_to_po" and after["linked_po_id"] == manual["id"]
    with SessionLocal() as db:
        assert not db.scalar(select(PurchaseOrder).where(PurchaseOrder.source_draft_id == draft))


@pytest.mark.parametrize("sku_status", ["archived", "pending_cost"])
def test_inactive_sku_blocked_on_new_edited_submitted_and_received_po(sku_status):
    draft = new_po()
    submitted = new_po(auto_submit=True)
    rec = generated_rec()
    with SessionLocal() as db:
        db.get(SKU, "sku-a100").status = sku_status
        db.commit()
    line = dict(sku_id="sku-a100", ordered_qty=1, unit_cost=3)
    payload = dict(supplier_id="sup-sz-home", items=[line], auto_submit=True)
    request("POST", f"{BASE}/purchase-orders", payload, user="u-buyer", expected=400)
    request("PUT", f"{BASE}/purchase-orders/{draft['id']}", {"items": [line]}, expected=400)
    request("POST", f"{BASE}/replenishment/recommendations/{rec['id']}/to-po", {}, expected=400)
    transition(draft["id"], "submit", expected=400)
    request("POST", "/api/ai/scenarios/smart_replenishment", {"sku_code": "SKU-A100"}, expected=400)
    transition(submitted["id"], "approve", user="boss", expected=400)
    transition("po-2026-001", "receive", dict(po_item_id="poi-001", passed_qty=1,
               request_key="inactive-receipt"), user="u-buyer", expected=400)
    with SessionLocal() as db:
        assert db.get(PurchaseOrder, draft["id"]).status == "draft"
        assert db.get(PurchaseOrder, submitted["id"]).status == "submitted"
        assert not db.scalar(select(PurchaseReceipt).where(PurchaseReceipt.request_key == "inactive-receipt"))
        assert db.get(ReplenishmentRecommendation, rec["id"]).status == "open"
    # Historical documents remain readable and can be withdrawn.
    assert transition(draft["id"], "cancel", {"reason": "停售"})["status"] == "cancelled"


def test_ai_draft_checks_current_sku_before_creating_po_and_allows_rejection():
    rec = generated_rec()
    draft = run_draft(rec)["draft_ref"]["draft_id"]
    with SessionLocal() as db:
        db.get(SKU, "sku-a100").status = "archived"
        db.commit()
    path = f"/api/ai/drafts/{draft}/approve"
    request("POST", path, {"approved": True}, expected=400)
    with SessionLocal() as db:
        assert db.get(AIActionDraft, draft).status == "pending_approval"
        assert not db.scalar(select(PurchaseOrder).where(PurchaseOrder.source_draft_id == draft))
    assert request("POST", path, {"approved": False})["status"] == "rejected"


def test_purchase_cost_precision_all_entry_points_and_persisted_zero():
    root = f"{BASE}/purchase-orders"
    line = dict(sku_id="sku-a100", ordered_qty=2, unit_cost=0.001)
    request("POST", root, dict(supplier_id="sup-sz-home", **line), expected=422)
    for bad in [0.001, 1.005, "10000000000.00"]:
        request("POST", root, dict(supplier_id="sup-sz-home", items=[dict(line, unit_cost=bad)]), expected=422)
    rec = generated_rec()
    request("POST", f"{BASE}/replenishment/recommendations/{rec['id']}/to-po", {"unit_cost": 0.001}, expected=422)
    po = new_po(unit_cost=0.01)
    request("PUT", f"{root}/{po['id']}", {"items": [line]}, expected=422)
    transition("po-2026-001", "changes", dict(po_item_id="poi-001", new_unit_cost=0.001,
               reason="调整报价"), expected=422)
    transition(po["id"], "submit")
    with SessionLocal() as db:
        item = db.get(PurchaseOrder, po["id"]).items[0]
        assert item.unit_cost == Decimal("0.01")
        item.unit_cost = Decimal("0.00")  # Simulate an existing rounded-down price.
        db.get(PurchaseOrder, "po-2026-001").items[0].unit_cost = Decimal("0.00")
        db.commit()
    transition(po["id"], "approve", user="boss", expected=400)
    transition("po-2026-001", "receive", dict(po_item_id="poi-001", passed_qty=1,
               request_key="zero-price-receipt"), user="u-buyer", expected=400)
    with SessionLocal() as db:
        assert not db.scalar(select(PurchaseReceipt).where(PurchaseReceipt.request_key == "zero-price-receipt"))
        user = get_current_user(x_demo_user="u-admin", db=db)
        with pytest.raises(ValueError):
            service.create_purchase_order(db, user=user, supplier_id="sup-sz-home",
                                          warehouse_id="wh-sz-cn", **line)


def test_scan_sort_currency_groups_and_seed_formula():
    scan = request("GET", f"{BASE}/replenishment/scan")
    items, summary = scan["items"], scan["summary"]
    assert len(items) == summary["total_skus"] == 5
    assert items[0]["priority"] == "P0"
    assert [(p["priority"], p["cover_days"]) for p in items] == sorted((p["priority"], p["cover_days"]) for p in items)
    assert set(summary["estimated_amount_by_currency"]) == {"USD", "GBP"}
    for currency, amount in summary["estimated_amount_by_currency"].items():
        assert amount == pytest.approx(sum(p["estimated_amount"] for p in items if p["currency"] == currency))
    p = plan()
    # Existing seed deliberately boosts two days by +1 for the profit attribution demo.
    assert (p["sales_window_qty"], p["daily_sales"], p["demand_during_cycle"]) == (37, 5.29, 268)
    assert (p["total_available"], p["effective_inbound"], p["open_po_qty"]) == (25, 20, 100)
    assert (p["net_shortage"], p["recommended_qty"]) == (123, 130)
    assert p["open_po_details"][0]["po_id"] == "po-2026-001"
    assert sum(b["available"] for b in p["warehouse_breakdown"]) == p["total_available"]
    assert p["sales_7d"] == 37


def test_transit_days_extends_demand_and_separates_overseas_sellable_stock():
    legacy = plan(query="?transit_days=0")
    assert (legacy["demand_during_cycle"], legacy["recommended_qty"]) == (268, 130)
    p = plan(query="?transit_days=15")
    assert (p["transit_days"], p["total_lead_time_days"], p["demand_during_cycle"]) == (15, 29, 347)  # ceil(37 * 59 / 7) + 35
    assert (p["open_po_qty"], p["net_shortage"], p["recommended_qty"]) == (100, 202, 210)
    assert (p["overseas_available"], p["domestic_available"]) == (18, 7)
    assert p["has_overseas_scope"] and p["overseas_cover_days"] == 3.4 and p["cover_days"] == 4.7
    assert p["overseas_stockout_date"] == "2026-12-13" and p["transfer_alert"]
    assert "14天工厂交期 + 15天头程物流 + 30天目标售卖" in p["formula"]
    domestic = plan(query="?warehouse_id=wh-sz-cn&transit_days=15")
    assert domestic["domestic_available"] == 7 and domestic["overseas_available"] == 0
    assert not domestic["has_overseas_scope"] and domestic["overseas_cover_days"] is None
    assert domestic["overseas_stockout_date"] is None and not domestic["transfer_alert"]
    restricted = plan(query="?transit_days=15", user="u-warehouse")
    assert restricted["domestic_available"] == 7 and not restricted["has_overseas_scope"]


def test_overseas_late_inbound_gap_warns_without_lowering_data_confidence():
    p = plan("SKU-A400")
    assert p["overseas_cover_days"] == 3.0 and p["earliest_overseas_inbound_days"] == 12
    assert p["stockout_gap_days"] == 9 and "断货空窗" in p["stockout_gap_note"]
    assert p["stockout_gap_note"] in p["inbound_notes"]
    assert p["stockout_gap_note"] not in p["data_limitations"]
    ai = run_draft(sku_code="SKU-A400")
    assert any(f["severity"] == "high" and "9 天断货空窗" in f["title"] for f in ai["findings"])
    assert "9 天断货空窗" in ai["summary"] and ai["confidence"] == 0.94
    no_gap = plan("SKU-A500")
    assert no_gap["stockout_gap_days"] is None and no_gap["stockout_gap_note"] is None


def test_high_inventory_age_warns_before_replenishing_slow_moving_sku():
    p = plan("SKU-A500")
    assert p["max_inventory_age_days"] == p["avg_inventory_age_days"] == 142
    assert p["warehouse_breakdown"][0]["avg_age_days"] == 142
    assert p["slow_moving_alert"] and "长期仓储费" in p["slow_moving_note"]
    ai = run_draft(sku_code="SKU-A500")
    assert any(f["severity"] == "medium" and "高库龄/滞销" in f["title"] for f in ai["findings"])
    assert any("清仓" in r["action"] for r in ai["recommendations"])
    assert "长期仓储费" in ai["summary"] and ai["draft_ref"] is None
    healthy = plan("SKU-A100")
    assert not healthy["slow_moving_alert"] and healthy["slow_moving_note"] is None
    assert healthy["avg_inventory_age_days"] == 16 and healthy["max_inventory_age_days"] == 18


def test_transit_recommendation_snapshot_is_inherited_by_agent_and_prevents_duplicate_po():
    generated = request("POST", f"{BASE}/replenishment/recommendations/generate", {"transit_days": 15})
    rec = next(r for r in generated["items"] if r["sku_code"] == "SKU-A100")
    assert rec["transit_days"] == rec["snapshot"]["transit_days"] == 15
    assert rec["total_lead_time_days"] == 29 and rec["overseas_available"] == 18
    with SessionLocal() as db:
        assert db.get(ReplenishmentRecommendation, rec["id"]).transit_days == 15
    result = request("POST", "/api/ai/scenarios/smart_replenishment", confirmation(client, {"recommendation_id": rec["id"]}))
    draft = result["draft_ref"]
    assert draft["payload"]["ordered_qty"] == 210 and draft["payload"]["transit_days"] == 15
    assert draft["payload"]["total_lead_time_days"] == 29
    assert {e["metric"] for e in result["evidence"]} >= {"overseas_available", "domestic_available", "overseas_cover_days", "transit_days", "total_lead_time_days"}
    assert any("赶不上首次断货" in f["title"] for f in result["findings"])
    assert any("库存与物流模块" in r["action"] for r in result["recommendations"])
    request("POST", f"/api/ai/drafts/{draft['draft_id']}/approve", {"approved": True})
    after = plan(query="?transit_days=15")
    assert (after["open_po_qty"], after["recommended_qty"]) == (310, 0)


def test_manual_recommendation_conversion_reuses_saved_transit_and_explicit_ai_zero_overrides_it():
    generated = request("POST", f"{BASE}/replenishment/recommendations/generate", {"transit_days": 15})
    rec = next(r for r in generated["items"] if r["sku_code"] == "SKU-A100")
    result = request("POST", "/api/ai/scenarios/smart_replenishment", confirmation(client, {"recommendation_id": rec["id"], "transit_days": 0}))
    assert result["draft_ref"]["payload"]["ordered_qty"] == 130
    assert result["draft_ref"]["payload"]["transit_days"] == 0
    request("POST", f"/api/ai/drafts/{result['draft_ref']['draft_id']}/approve", {"approved": False})
    po = request("POST", f"{BASE}/replenishment/recommendations/{rec['id']}/to-po", {})
    assert po["status"] == "draft" and po["items"][0]["ordered_qty"] == 210


@pytest.mark.parametrize("transit", [-1, 120])
def test_transit_days_out_of_range_is_a_business_error(transit):
    plan(query=f"?transit_days={transit}", expected=400)
    request("GET", f"{BASE}/replenishment/scan?transit_days={transit}", expected=400)
    request("POST", f"{BASE}/replenishment/recommendations/generate", {"transit_days": transit}, expected=400)
    request("POST", "/api/ai/scenarios/smart_replenishment", {"transit_days": transit}, expected=400)


def test_risk_and_scan_order_prioritize_overseas_stock_even_with_large_domestic_supply():
    with SessionLocal() as db:
        db.add(SKU(id="sku-overseas-low", sku_code="SKU-OVERSEAS-LOW", product_id="prod-100", title="海外库存短缺验证",
                   unit_cost=Decimal("1"), sale_price=Decimal("2"), currency="USD", safety_stock=1, moq=10, default_supplier_id="sup-sz-home"))
        db.flush()
        order_id = db.scalar(select(SalesOrder.id).order_by(SalesOrder.order_date.desc()).limit(1))
        db.add(SalesOrderItem(id="soi-overseas-low", order_id=order_id, sku_id="sku-overseas-low", ordered_qty=70, shipped_qty=0, unit_price=Decimal("2")))
        user = get_current_user(x_demo_user="u-admin", db=db)
        service.post_inbound(db, user=user, sku_id="sku-overseas-low", warehouse_id="wh-sz-cn", qty=300,
            ref_type="test", ref_id="overseas-risk", request_key="test-overseas-domestic-stock")
        service.post_inbound(db, user=user, sku_id="sku-overseas-low", warehouse_id="wh-fba-us", qty=10,
            ref_type="test", ref_id="overseas-risk", request_key="test-overseas-sellable-stock")
        db.commit()
    p = plan("SKU-OVERSEAS-LOW")
    assert (p["cover_days"], p["overseas_cover_days"], p["risk_level"], p["priority"]) == (31.0, 1.0, "high", "P0")
    scan = request("GET", f"{BASE}/replenishment/scan")
    assert scan["items"][0]["sku_code"] == "SKU-OVERSEAS-LOW"


def test_open_po_deduction_after_ai_approval_prevents_second_draft():
    data = run_draft()
    draft = data["draft_ref"]
    assert draft["payload"]["ordered_qty"] == 130
    approved = request("POST", f"/api/ai/drafts/{draft['draft_id']}/approve", {"approved": True})
    assert approved["status"] == "executed"
    p = plan()
    assert (p["open_po_qty"], p["recommended_qty"]) == (230, 0)
    again = run_draft()
    assert again["draft_ref"] is None and not again["requires_approval"]
    request("POST", f"/api/ai/drafts/{draft['draft_id']}/approve", {"approved": True}, expected=400)


@pytest.mark.parametrize("window", [7, 14, 30])
def test_sales_windows_and_short_history(window):
    p = plan(query=f"?sales_window_days={window}")
    assert p["actual_sample_days"] == min(window, 14)
    if window == 30:
        assert any("请求 30 天窗口但历史样本仅 14 天" in s for s in p["data_limitations"])
        assert "实际14天" in p["formula"]
        ai = run_draft(sales_window_days=30)
        assert any("样本仅 14 天" in s for s in ai["limitations"])
        assert ai["confidence"] < 0.94


@pytest.mark.parametrize("query", ["?sales_window_days=8", "?target_cover_days=0", "?target_cover_days=181"])
def test_invalid_window_and_coverage(query):
    plan(query=query, expected=400)
    request("GET", f"{BASE}/replenishment/scan{query}", expected=400)


def test_warehouse_scope_never_silently_becomes_zero():
    plan(query="?warehouse_id=wh-fba-us", user="u-warehouse", expected=403)
    request("GET", f"{BASE}/replenishment/scan?warehouse_id=wh-fba-us", user="u-warehouse", expected=403)
    p = plan(user="u-warehouse")
    assert p["total_available"] == 7
    assert {w["warehouse_id"] for w in p["warehouse_breakdown"]} == {"wh-sz-cn"}
    plan("SKU-A300", user="u-warehouse", expected=403)
    scan = request("GET", f"{BASE}/replenishment/scan", user="u-warehouse")
    assert {p["sku_code"] for p in scan["items"]} == {"SKU-A100"}
    with SessionLocal() as db:
        db.add(User(id="u-no-scope", username="no_scope", display_name="无仓权限", role="operator",
                    allowed_warehouse_ids="", allowed_store_ids="*"))
        db.commit()
    request("GET", f"{BASE}/replenishment/scan", user="u-no-scope", expected=403)
    meta = request("GET", f"{BASE}/meta", user="u-warehouse")
    assert len(meta["skus"]) == 5 and len(meta["suppliers"]) == 3
    assert [w["id"] for w in meta["warehouses"]] == ["wh-sz-cn"]


def test_recommendation_upsert_dismiss_and_manual_po_link():
    rec = generated_rec()
    repeat = generated_rec()
    assert repeat["id"] == rec["id"]
    po = request("POST", f"{BASE}/replenishment/recommendations/{rec['id']}/to-po",
        dict(ordered_qty=140, supplier_id="sup-sz-home", warehouse_id="wh-fba-us", unit_cost=9.5, note="人工调量"))
    assert po["status"] == "draft" and po["total_amount"] == 1330
    assert get_rec(rec["id"])["linked_po_id"] == po["id"]
    assert get_rec(rec["id"])["status"] == "converted_to_po"
    request("POST", f"{BASE}/replenishment/recommendations/{rec['id']}/to-po", {}, expected=400)
    rec2 = generated_rec()
    request("POST", f"{BASE}/replenishment/recommendations/{rec2['id']}/dismiss", {"reason": " "}, expected=400)
    dismissed = request("POST", f"{BASE}/replenishment/recommendations/{rec2['id']}/dismiss", {"reason": "暂缓采购"})
    assert dismissed["status"] == "dismissed" and dismissed["dismiss_reason"] == "暂缓采购"
    assert rec2["id"] in {r["id"] for r in request("GET", f"{BASE}/replenishment/recommendations?status=dismissed")["items"]}
    request("POST", f"{BASE}/replenishment/recommendations/generate", {}, user="u-warehouse", expected=403)


def test_warehouse_can_view_local_po_with_restricted_global_source():
    rec = generated_rec()
    po = request("POST", f"{BASE}/replenishment/recommendations/{rec['id']}/to-po", {"warehouse_id": "wh-sz-cn"})
    detail = request("GET", f"{BASE}/purchase-orders/{po['id']}", user="u-warehouse")
    assert detail["source_recommendation"] == {"restricted": True, "id": rec["id"],
        "message": "来源补货建议含跨仓数据，当前账号无权查看明细"}
    assert "wh-fba-us" not in json.dumps(detail)
    assert all(log["resource_id"] != rec["id"] for log in detail["audit_logs"])


def test_recommendation_ai_hitl_adjustment_and_full_audit_chain():
    rec = generated_rec()
    result = run_draft(rec)
    draft_id = result["draft_ref"]["draft_id"]
    assert {e["metric"] for e in result["evidence"]} >= {"open_po_qty", "sales_window_days"}
    assert get_rec(rec["id"])["status"] == "draft_created"
    assert get_rec(rec["id"])["linked_draft_id"] == draft_id
    request("POST", f"/api/ai/drafts/{draft_id}/approve", {"approved": True}, user="u-us-ops", expected=403)
    body = request("POST", f"/api/ai/drafts/{draft_id}/approve",
        dict(approved=True, ordered_qty=150, warehouse_id="wh-fba-us", unit_cost=9.4, note="调整海外仓与采购量"))
    assert body["graph_resume"]["decision"] == "approved"
    assert body["executed_po_id"]
    assert body["graph_resume"]["original_values"]["ordered_qty"] == 130
    assert body["graph_resume"]["adjusted_values"]["ordered_qty"] == 150
    assert body["graph_resume"]["adjusted_values"]["estimated_amount"] == 1410
    rec_after = get_rec(rec["id"])
    assert rec_after["status"] == "converted_to_po"
    po = request("GET", f"{BASE}/purchase-orders/{rec_after['linked_po_id']}")
    assert po["status"] == "approved" and po["warehouse_id"] == "wh-fba-us"
    assert po["approved_by"] == "u-admin" and po["approved_at"]
    assert po["items"][0]["ordered_qty"] == 150 and po["source_draft"]["id"] == draft_id
    assert po["source_recommendation"]["id"] == rec["id"]
    log = next(a for a in po["audit_logs"] if a["action"] == "ai.draft_approve_and_execute")
    detail = json.loads(log["detail"])
    assert detail["original_values"]["warehouse_id"] == "wh-sz-cn"
    assert detail["adjusted_values"]["warehouse_id"] == "wh-fba-us"
    received = transition(po["id"], "receive", dict(po_item_id=po["items"][0]["id"],
        passed_qty=100, damaged_qty=20, hold_qty=30, request_key="ai-approved-po-receive", note="整单验收"))
    assert received["po_status"] == "received" and len(received["inventory_txn_nos"]) == 3
    completed = request("GET", f"{BASE}/purchase-orders/{po['id']}")
    assert completed["source_recommendation"]["id"] == rec["id"]
    assert completed["source_draft"]["id"] == draft_id
    assert completed["receipts"][0]["items"][0]["inventory_txn_nos"] == received["inventory_txn_nos"]


def test_ai_reject_restores_recommendation_and_invalid_override_does_not_execute():
    rec = generated_rec()
    draft_id = run_draft(rec)["draft_ref"]["draft_id"]
    request("POST", f"/api/ai/drafts/{draft_id}/approve", {"approved": True, "supplier_id": "missing"}, expected=400)
    request("POST", f"/api/ai/drafts/{draft_id}/approve", {"approved": True, "warehouse_id": "missing"}, expected=400)
    assert get_rec(rec["id"])["status"] == "draft_created"
    with SessionLocal() as db:
        assert db.get(AIActionDraft, draft_id).status == "pending_approval"
        assert db.scalar(select(func.count()).select_from(PurchaseOrder)) == 3
    result = request("POST", f"/api/ai/drafts/{draft_id}/approve", {"approved": False, "note": "重算"})
    assert result["status"] == "rejected"
    assert get_rec(rec["id"])["status"] == "open" and get_rec(rec["id"])["linked_draft_id"] is None
    run_draft(rec)


def test_ai_warehouse_override_requires_buyer_scope():
    draft_id = run_draft()["draft_ref"]["draft_id"]
    with SessionLocal() as db:
        db.get(User, "u-buyer").allowed_warehouse_ids = "wh-sz-cn"
        db.commit()
    request("POST", f"/api/ai/drafts/{draft_id}/approve",
        {"approved": True, "warehouse_id": "wh-fba-us"}, user="u-buyer", expected=403)
    with SessionLocal() as db:
        assert db.get(AIActionDraft, draft_id).status == "pending_approval"
    # Receiving access alone cannot authorize approval of an all-warehouse decision.
    request("POST", f"/api/ai/drafts/{draft_id}/approve", {"approved": True}, user="u-buyer", expected=403)
    approved = request("POST", f"/api/ai/drafts/{draft_id}/approve", {"approved": True}, user="u-admin")
    assert approved["status"] == "executed"


def test_manual_multi_sku_full_state_machine_and_admin_only_approval():
    po = new_po(items=[dict(sku_id="sku-a100", ordered_qty=10, unit_cost=9.2),
                       dict(sku_id="sku-a200", ordered_qty=20, unit_cost=4.8)])
    po_id = po["id"]
    assert po["status"] == "draft" and len(po["items"]) == 2 and po["total_amount"] == 188
    edited = request("PUT", f"{BASE}/purchase-orders/{po_id}",
        dict(note="改采购量", expected_date="2026-12-30", supplier_id="sup-yw-kit", warehouse_id="wh-fba-us",
             items=[dict(sku_id="sku-a100", ordered_qty=60, unit_cost=9.2)]), user="u-buyer")
    assert edited["items"][0]["ordered_qty"] == 60
    transition(po_id, "submit", user="u-buyer")
    transition(po_id, "reject", {"reason": " "}, expected=400)
    assert transition(po_id, "reject", {"reason": "数量需核实"})["status"] == "rejected"
    request("PUT", f"{BASE}/purchase-orders/{po_id}", {"note": "已核实"})
    transition(po_id, "submit")
    transition(po_id, "approve", user="u-buyer", expected=403)
    approved = transition(po_id, "approve")
    assert approved["status"] == "approved" and approved["approved_by"] == "u-admin"
    transition(po_id, "cancel", {"reason": "已审批不可取消"}, expected=400)
    request("PUT", f"{BASE}/purchase-orders/{po_id}", {"note": "不可编辑"}, expected=400)
    logs = request("GET", f"{BASE}/purchase-orders/{po_id}")["audit_logs"]
    assert {a["action"] for a in logs} >= {"procurement.create_po", "procurement.update_po",
        "procurement.po_submitted", "procurement.po_rejected", "procurement.po_approved"}
    cancelled = transition(new_po()["id"], "cancel", {"reason": "重复计划"})
    assert cancelled["status"] == "cancelled"
    transition(cancelled["id"], "submit", expected=400)
    assert all(p["status"] == "cancelled" for p in request("GET", f"{BASE}/purchase-orders?status=cancelled")["items"])


def test_close_remaining_removes_open_po_without_deleting_history():
    assert plan("SKU-A300")["open_po_qty"] == 40
    result = transition("po-2026-002", "close-remaining", {"reason": "供应商短装结案"}, user="u-buyer")
    assert result["status"] == "closed" and result["closed_reason"] == "供应商短装结案"
    assert plan("SKU-A300")["open_po_qty"] == 0
    detail = request("GET", f"{BASE}/purchase-orders/po-2026-002")
    assert detail["receipt_count"] == 1 and detail["receipts"][0]["items"][0]["passed_qty"] == 60
    transition("po-2026-002", "receive", dict(po_item_id="poi-002", received_qty=1, request_key="closed-receipt"), expected=400)
    replay = transition("po-2026-002", "receive", dict(po_item_id="poi-002", received_qty=60, request_key="seed-rcpt-po-002"))
    assert replay["idempotent_replay"] and replay["receipt_no"] == "RCV-20261205-002"


def balance_and_txns():
    with SessionLocal() as db:
        b = db.scalar(select(InventoryBalance).where(InventoryBalance.sku_id == "sku-a100", InventoryBalance.warehouse_id == "wh-sz-cn"))
        return (b.available, b.damaged, b.inspection_hold,
                db.scalar(select(func.count()).select_from(InventoryTransaction)))


def test_split_qc_receipt_idempotency_limits_and_traceability():
    before = balance_and_txns()
    payload = dict(po_item_id="poi-001", passed_qty=50, damaged_qty=5, hold_qty=5,
                   request_key="split-qc-001", note="包装破损与待检隔离")
    result = transition("po-2026-001", "receive", payload, user="u-warehouse")
    assert result["po_status"] == "partially_received" and result["item_remaining_qty"] == 40
    assert (result["passed_qty"], result["damaged_qty"], result["hold_qty"]) == (50, 5, 5)
    assert len(result["inventory_txn_nos"]) == 3 and result["inventory_txn_no"] == result["inventory_txn_nos"][0]
    assert balance_and_txns() == (before[0] + 50, before[1] + 5, before[2] + 5, before[3] + 3)
    duplicate = transition("po-2026-001", "receive", payload)
    assert duplicate["idempotent_replay"] and duplicate["receipt_no"] == result["receipt_no"]
    assert duplicate["inventory_txn_nos"] == result["inventory_txn_nos"]
    assert balance_and_txns()[3] == before[3] + 3
    transition("po-2026-001", "receive", dict(po_item_id="poi-001", passed_qty=45, request_key="over-receipt"), expected=400)
    empty = transition("po-2026-001", "receive", dict(po_item_id="poi-001", request_key="zero-receipt"), expected=400)
    assert "收货数量合计必须大于 0" in empty["detail"]
    detail = request("GET", f"{BASE}/purchase-orders/po-2026-001")
    assert detail["receipt_count"] == 1
    ri = detail["receipts"][0]["items"][0]
    assert ri["qc_status"] == "split" and ri["received_qty"] == 60
    assert ri["inventory_txn_nos"] == result["inventory_txn_nos"]
    assert len([a for a in detail["audit_logs"] if a["action"] == "inventory.post_inbound"]) == 3
    assert any(a["action"] == "procurement.receive_po" for a in detail["audit_logs"])
    final = transition("po-2026-001", "receive", dict(po_item_id="poi-001", received_qty=40, request_key="receipt-final"))
    assert final["po_status"] == "received"
    assert transition("po-2026-001", "receive", payload)["idempotent_replay"]


def test_receipt_scope_roles_and_request_key_cannot_be_reused_for_other_po():
    po = new_po(warehouse_id="wh-fba-us", auto_submit=True)
    transition(po["id"], "approve")
    payload = dict(po_item_id=po["items"][0]["id"], passed_qty=1, request_key="scope-receipt")
    transition(po["id"], "receive", payload, user="u-warehouse", expected=403)
    transition("po-2026-001", "receive", dict(po_item_id="poi-001", passed_qty=1, request_key="operator-receipt"), user="u-us-ops", expected=403)
    transition(po["id"], "receive", payload)
    transition("po-2026-001", "receive", dict(po_item_id="poi-001", passed_qty=1, request_key="scope-receipt"), expected=409)
    request("GET", f"{BASE}/purchase-orders/{po['id']}", user="u-warehouse", expected=403)


@pytest.mark.parametrize("bucket", ["passed", "damaged", "hold"])
def test_legacy_single_qc_bucket_compatibility(bucket):
    result = transition("po-2026-001", "receive", dict(po_item_id="poi-001", received_qty=3, qc_status=bucket, request_key=f"legacy-{bucket}"))
    assert result[{"passed": "passed_qty", "damaged": "damaged_qty", "hold": "hold_qty"}[bucket]] == 3
    assert len(result["inventory_txn_nos"]) == 1
    detail = request("GET", f"{BASE}/purchase-orders/po-2026-001")
    assert detail["receipts"][0]["items"][0]["qc_status"] == bucket


def test_split_mode_takes_precedence_over_legacy_and_receipt_is_atomic(monkeypatch):
    before = balance_and_txns()
    original = service.post_inbound

    def fail_hold(db, **kwargs):
        if kwargs["qc_status"] == "hold":
            raise ValueError("模拟第二桶失败")
        return original(db, **kwargs)

    monkeypatch.setattr(service, "post_inbound", fail_hold)
    payload = dict(po_item_id="poi-001", passed_qty=5, hold_qty=2, received_qty=100,
                   request_key="atomic-receipt")
    transition("po-2026-001", "receive", payload, expected=400)
    assert balance_and_txns() == before
    with SessionLocal() as db:
        assert db.scalar(select(PurchaseReceipt).where(PurchaseReceipt.request_key == "atomic-receipt")) is None
        assert db.get(PurchaseOrder, "po-2026-001").items[0].received_qty == 0
    monkeypatch.setattr(service, "post_inbound", original)
    result = transition("po-2026-001", "receive", payload)
    assert result["item_received_qty"] == 7


@pytest.mark.parametrize("overrides", [dict(supplier_id="missing"), dict(warehouse_id="missing"),
    dict(sku_id="missing"), dict(items=[]), dict(currency="GBP")])
def test_missing_master_empty_lines_and_currency_conflicts(overrides):
    payload = dict(supplier_id="sup-sz-home", warehouse_id="wh-sz-cn", sku_id="sku-a100", ordered_qty=10, unit_cost=9.2)
    payload.update(overrides)
    request("POST", f"{BASE}/purchase-orders", payload, expected=400)


def test_missing_legacy_values_are_business_errors_and_coverage_boundaries_work():
    request("POST", f"{BASE}/purchase-orders", dict(supplier_id="sup-sz-home", sku_id="sku-a100"), expected=400)
    assert plan(query="?target_cover_days=1")["target_cover_days"] == 1
    assert plan(query="?target_cover_days=180")["target_cover_days"] == 180
    with SessionLocal() as db:
        user = get_current_user(x_demo_user="u-admin", db=db)
        with pytest.raises(ValueError, match="大于 0"):
            service.create_purchase_order(db, user=user, supplier_id="sup-sz-home", warehouse_id="wh-sz-cn",
                                          sku_id="sku-a100", ordered_qty=1, unit_cost=Decimal(0))


def test_missing_sales_supplier_and_stale_data_are_explicit(monkeypatch, fresh_demo_db):
    with SessionLocal() as db:
        for order in db.scalars(select(SalesOrder)).all():
            order.status = "cancelled"
        db.get(SKU, "sku-a100").default_supplier_id = None
        db.commit()
    p = plan()
    assert p["sales_window_qty"] == 0 and p["actual_sample_days"] == 0
    assert any("缺失销售历史" in s for s in p["data_limitations"])
    assert any("缺失默认供应商" in s for s in p["data_limitations"])
    # Reset only within this test after the missing-data assertions; no changes to seed data.
    fresh_demo_db()

    class LaterDate(date):
        @classmethod
        def today(cls):
            return date(2027, 1, 15)

    monkeypatch.setattr(service, "decision_day", LaterDate.today)
    assert any("数据已过期" in s for s in plan()["data_limitations"])
    plan("SKU-NOT-FOUND", expected=400)


def test_expired_ai_draft_is_not_executed():
    draft_id = run_draft()["draft_ref"]["draft_id"]
    with SessionLocal() as db:
        db.get(AIActionDraft, draft_id).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    request("POST", f"/api/ai/drafts/{draft_id}/approve", {"approved": True}, expected=400)
    with SessionLocal() as db:
        assert db.get(AIActionDraft, draft_id).status == "expired"
        assert db.scalar(select(func.count()).select_from(PurchaseOrder)) == 3


def test_zero_recommendation_manual_stock_requires_a_retained_reason():
    base = f"{BASE}/replenishment/recommendations"
    rows = request("POST", base + "/generate", {"only_needed": False})["items"]
    rec = next(r for r in rows if not r["recommended_qty"])
    path = f"{base}/{rec['id']}/to-po"
    request("POST", path, dict(ordered_qty=1, note="   "), expected=400)
    request("POST", BASE + "/purchase-orders", dict(supplier_id=rec["supplier_id"], sku_id=rec["sku_id"],
            currency=rec["currency"], ordered_qty=2, unit_cost=5, source_recommendation_id=rec["id"]), expected=400)
    assert get_rec(rec["id"])["status"] == "open"
    po = request("POST", path, dict(ordered_qty=2, note="促销备货"))
    assert po["status"] == "draft" and po["note"] == "促销备货"
    request("PUT", f"{BASE}/purchase-orders/{po['id']}", {"note": " "}, expected=400)


def test_receipt_replay_compares_quantities_freight_and_note():
    payload = dict(po_item_id="poi-001", passed_qty=2, freight_fee=1.23, note="首批", request_key="strict-replay")
    first = transition("po-2026-001", "receive", payload)
    before = balance_and_txns()
    for change in [dict(passed_qty=5), dict(passed_qty=1, damaged_qty=1), dict(freight_fee=0), dict(note="第二批")]:
        transition("po-2026-001", "receive", {**payload, **change}, expected=409)
    assert balance_and_txns() == before
    same = transition("po-2026-001", "receive", dict(payload, passed_qty=0, received_qty=2))
    assert same["idempotent_replay"] and same["receipt_no"] == first["receipt_no"]

def test_manual_stock_from_scan_is_marked_and_requires_reason():
    payload = dict(manual_stock=True, supplier_id="sup-sz-home", sku_id="sku-a100", ordered_qty=4, unit_cost=1)
    request("POST", BASE + "/purchase-orders", payload, expected=400)
    po = new_po(**payload, note="展会备货")
    assert po["manual_stock"] and po["note"] == "展会备货"
    request("PUT", f"{BASE}/purchase-orders/{po['id']}", {"note": ""}, expected=400)
    assert transition(po["id"], "submit")["status"] == "submitted"
