"""Stage 5. Real SQLite ORM rows, registered readers and a dependency-isolated FastAPI app."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.ai.copilot.diagnostic import BoundDiagnosticRequest, run_diagnostic
from app.ai.copilot.effect_review import collect_copilot_effect_reviews, verify_handoff_plan
from app.ai.gateway import router
from app.ai.runtime.audit import tool_tracker_scope
from app.ai.runtime.budget import ExecutionBudget
from app.ai.schemas import AIScenarioResponse
from app.core.database import get_db
from app.core.security import get_current_user, scheduled_user
from app.domains.procurement.service import decision_day
from app.models.entities import (
    AIActionDraft, AdCampaign, AdDailyFact, AuditLog, FbaShipmentPlan, FbaShipmentPlanItem, InventoryBalance,
    Listing, Platform, Product, PurchaseOrder, PurchaseOrderItem, PurchaseReceipt, PurchaseReceiptItem,
    ReturnOrder, RolePermission, SKU, SalesOrder, SalesOrderItem, Shipment, Store, Supplier, SupplierQuote,
    User, Warehouse,
)

US, UK = "store-amz-us", "store-amz-uk"
WEST, EAST = "wh-fba-us", "wh-fba-uk"
CODE = "SKU-A100"
SCOPE = dict(sku_code=CODE, store_id=US, warehouse_id=WEST)
VERIFY = "/api/ai/copilot/handoff/verify"
REVIEWS = "/api/ai/copilot/effect-reviews"


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    models = (User, RolePermission, Platform, Store, Warehouse, Product, SKU, Listing, Supplier, SupplierQuote,
              SalesOrder, SalesOrderItem, Shipment, InventoryBalance, ReturnOrder, FbaShipmentPlan, FbaShipmentPlanItem,
              PurchaseOrder, PurchaseOrderItem, PurchaseReceipt, PurchaseReceiptItem, AIActionDraft, AuditLog,
              AdCampaign, AdDailyFact)
    try:
        SKU.metadata.create_all(engine, tables=[model.__table__ for model in models])
        with Session(engine) as db:
            for role, modules in (("buyer", "procurement,inventory,ads"), ("us_ops", "ads,procurement")):
                db.add(RolePermission(role=role, title=role, allowed_modules=modules))
                db.add(User(id=role, username=role, role=role, display_name=role,
                            allowed_store_ids=US, allowed_warehouse_ids=WEST))
            db.add(Platform(id="amz", code="AMZ", name="Amazon"))
            db.add(Supplier(id="vendor", code="V", name="Vendor", lead_time_days=14))
            for sid, wid, site, code in ((US, WEST, "US", CODE), (UK, EAST, "UK", "SKU-A400")):
                db.add(Store(id=sid, platform_id="amz", store_code=site, store_name=site, marketplace=site,
                             currency="USD" if sid == US else "GBP"))
                db.add(Warehouse(id=wid, code=wid, name=site, warehouse_type="fba_" + site.lower()))
                db.add(Product(id=site, code=site, name=site, category="商品"))
                db.add(SKU(id=site, product_id=site, sku_code=code, title=site, unit_cost=2, sale_price=9,
                           default_supplier_id="vendor"))
                db.add(Listing(id=site, store_id=sid, sku_id=site, asin=code, msku=code, title=site))
            db.add(InventoryBalance(id="balance", sku_id="US", warehouse_id=WEST, on_hand=22,
                                    damaged=1, reserved=2, inspection_hold=1))
            for i, qty in enumerate((7, 5, 5, 5, 5, 5, 5)):
                key = f"order-{i}"
                db.add(SalesOrder(id=key, store_id=US, order_no=key, platform_order_no=key,
                                  order_date=decision_day() - timedelta(days=i)))
                db.add(SalesOrderItem(id=key, order_id=key, sku_id="US", ordered_qty=qty, unit_price=9))
            db.flush()
            yield db
    finally:
        engine.dispose()


@pytest.fixture
def buyer(db):
    return scheduled_user("buyer", db)


@contextmanager
def _unchanged(db):
    # total_changes also catches flushed writes which no longer appear in Session.dirty.
    connection = db.connection().connection.driver_connection
    before = connection.total_changes
    yield
    assert not (db.new or db.dirty or db.deleted)
    assert connection.total_changes == before


def test_comprehensive_projection_uses_only_existing_reads(db, buyer):
    bound = BoundDiagnosticRequest("ready", kind="comprehensive", domains=("stock", "restock"), **SCOPE)
    budget = ExecutionBudget(seconds=30)
    with _unchanged(db), tool_tracker_scope() as tracker:
        answer = run_diagnostic(db, buyer, bound, params={}, budget=budget)
    assert tracker.total_calls == budget.reads_used == 2
    assert answer.answer_status == "answered" and answer.summary.startswith("【演示数据】建议暂缓加预算")
    assert answer.findings[0].title == "P0 · 断货风险" and answer.recommendations[0].requires_approval
    view = answer.diagnostic_view
    assert view["kind"] == "comprehensive" and view["what_if"] is None
    assert view["subject"] == dict(**SCOPE, days=7, data_as_of=answer.data_as_of)
    assert view["verdict"]["priority"] == "P0" and view["verdict"]["stop_scaling"]
    assert view["verdict"]["headline"] == answer.recommendations[0].action
    handoff = view["handoff"]
    assert len(handoff["plan_hash"]) == 64 and handoff["can_verify_restock"]
    qty = next(e.value for e in answer.evidence if e.metric == "补货建议量")
    assert handoff["recommended_qty"] == qty and handoff["estimated_amount"] == qty * 2
    assert handoff["currency"] == "USD" and f"{qty:g} 件" in answer.summary
    trigger, = view["specialists_triggered"]
    assert (trigger["agent_id"], trigger["domain"], trigger["status"]) == ("Agent 07", "logistics", "skipped")
    assert answer.model_copy(update={"summary": "复核"}).diagnostic_view == view
    assert AIScenarioResponse(scenario="other", agent_id="other", owner="core", summary="", data_as_of="").diagnostic_view is None


def test_what_if_projection_retains_precision_and_formula_references(db, buyer):
    bound = BoundDiagnosticRequest("ready", kind="what_if", domains=("stock",), budget_change_pct=20,
                                   sales_uplift_pcts=(0, 10, 20), **SCOPE)
    with _unchanged(db), tool_tracker_scope() as tracker:
        answer = run_diagnostic(db, buyer, bound, params={}, budget=ExecutionBudget(seconds=30))
    assert tracker.total_calls == 1 and not answer.findings
    view = answer.diagnostic_view
    assert view["kind"] == "what_if" and view["handoff"] is None and not view["specialists_triggered"]
    simulation = view["what_if"]
    assert simulation["base_daily"] == 5.2857 and simulation["available"] == 18
    assert simulation["budget_change_pct"] == 20 and simulation["note"] in answer.summary
    assert [r["cover_days"] for r in simulation["rows"]] == [3.41, 3.10, 2.84]
    assert [r["delta_days"] for r in simulation["rows"]] == [0, -0.31, -0.57]
    assert [r["evidence_id"] for r in simulation["rows"]] == [
        e.evidence_id for e in answer.evidence if e.source_type == "formula"]
    assert all(x in answer.summary for x in ("3.41", "3.10", "2.84"))


def test_plan_handoff_detects_inventory_and_fingerprint_changes_without_writes(db, buyer):
    bound = BoundDiagnosticRequest("ready", kind="comprehensive", domains=("stock", "restock"), **SCOPE)
    with _unchanged(db):
        snapshot = run_diagnostic(db, buyer, bound, params={}, budget=ExecutionBudget(seconds=30)).diagnostic_view["handoff"]
        expected = dict(expected_plan_hash=snapshot["plan_hash"], expected_qty=int(snapshot["recommended_qty"]))
        same = verify_handoff_plan(db, buyer, **SCOPE, **expected)
        assert same["read_only"] and not same["changed"] and not same["requires_reconfirm"]
        assert same["qty_delta"] == 0 and not same["blocks"]
        changed = verify_handoff_plan(db, buyer, **SCOPE, expected_plan_hash="old")
        assert changed["hash_changed"] and changed["qty_delta"] is None and changed["requires_reconfirm"]
    db.get(InventoryBalance, "balance").on_hand += 20
    db.flush()
    with _unchanged(db):
        result = verify_handoff_plan(db, buyer, **SCOPE, **expected)
        assert result["qty_delta"] == -20 and result["hash_changed"] and result["qty_changed"]
        assert result["changed"] and result["requires_reconfirm"] and result["read_only"]
        assert any("原建议" in s and "最新" in s and "-20 件" in s for s in result["diff_notes"])
    db.get(Supplier, "vendor").status = "disabled"
    db.flush()
    with _unchanged(db):
        blocked = verify_handoff_plan(db, buyer, **SCOPE)
        assert not blocked["changed"] and blocked["blocks"] and blocked["requires_reconfirm"]


@pytest.mark.parametrize("params", [dict(sales_window_days=7.0), dict(sales_window_days=8),
                                    dict(target_cover_days=181), dict(transit_days=-1), dict(expected_qty=True)])
def test_verify_rejects_bad_parameters(db, buyer, params):
    with _unchanged(db), pytest.raises(ValueError):
        verify_handoff_plan(db, buyer, **SCOPE, **params)


def test_handoff_scope_is_enforced_even_for_valid_snapshots(db, buyer):
    with _unchanged(db):
        with pytest.raises(PermissionError):
            verify_handoff_plan(db, scheduled_user("us_ops", db), **SCOPE)
        for override in (dict(warehouse_id=EAST), dict(store_id=UK), dict(sku_code="SKU-A400")):
            with pytest.raises(PermissionError):
                verify_handoff_plan(db, buyer, **{**SCOPE, **override})


def _draft(db, key, action, payload, ref, *, age=6, status="executed"):
    effective = datetime.now(timezone.utc) - timedelta(days=age)
    db.add(AIActionDraft(id=key, action_type=action, status=status, title=key, request_key=key, created_by="buyer",
                         payload_json=json.dumps(payload), evidence_json="[]", executed_ref_id=ref,
                         created_at=effective - timedelta(days=2), expires_at=effective + timedelta(days=1)))
    # Even an unrelated or stale log must never turn a non-executed draft into an observation.
    db.add(AuditLog(id="log-" + key, user_id="approver", action="ai.draft_approve_and_execute",
                    resource_type="ai_action_draft", resource_id=key, created_at=effective, trace_id=key))
    return effective.date()


def _purchase(db, key, *, action="create_po", store=US, warehouse=WEST, status="executed", age=6,
              scope=None, receipts=False):
    oid, number, lid = "id-" + key, "PO-" + key, "line-" + key
    payload = dict(sku_id="US", sku_code=CODE, inputs=dict(store_id=store),
                   scope=scope or dict(stores=[store], warehouses=[warehouse]), warehouse_id=warehouse)
    day = _draft(db, key, action, payload, number if action == "create_purchase_order" else oid,
                 age=age, status=status)
    db.add(PurchaseOrder(id=oid, po_no=number, supplier_id="vendor", warehouse_id=warehouse,
                         order_date=day, source_draft_id=key, status="partially_received" if receipts else "approved"))
    db.add(PurchaseOrderItem(id=lid, sku_id="US", po_id=oid, ordered_qty=80, unit_cost=2,
                             received_qty=40 if receipts else 0))
    if receipts:
        for i, state in enumerate(("posted", "posted", "cancelled")):
            rid = f"receipt-{key}-{i}"
            db.add(PurchaseReceipt(id=rid, po_id=oid, warehouse_id=warehouse, receipt_no=rid,
                                   request_key=rid, received_by="receiver", status=state))
            db.add(PurchaseReceiptItem(id=rid, receipt_id=rid, sku_id="US", po_item_id=lid,
                                       received_qty=20, passed_qty=17, damaged_qty=3, qc_status="split"))
    db.flush()
    return day


def test_only_executed_authorized_pos_and_posted_receipts_are_visible(db, buyer):
    day = _purchase(db, "accepted", receipts=True)
    for state in ("pending", "pending_approval", "rejected"):
        _purchase(db, state, status=state)
    _purchase(db, "wrong-warehouse", warehouse=EAST)
    _purchase(db, "wrong-store", store=UK)
    _purchase(db, "broader-scope", scope=dict(stores=[US, UK], warehouses=[WEST]))
    _purchase(db, "hidden-warehouse", scope=dict(stores=[US], warehouses=[WEST, EAST]))
    with _unchanged(db):
        response = collect_copilot_effect_reviews(db, buyer)
        assert response["counts"] == dict(total=1, procurement=1, ads=0)
        review, = response["items"]
        assert review["domain"] == "procurement" and review["draft_id"] == "accepted"
        assert review["approved_by"] == "approver" and review["effective_date"] == day.isoformat()
        assert review["status"] == "comparable" and review["confounders"]
        metrics = review["after_metrics"]
        assert metrics["po_status"] == "partially_received" and metrics["ordered_qty"] == 80
        assert metrics["received_qty"] == 40 and metrics["passed_qty"] == 34
        assert metrics["current_available"] == 18
        no_inventory = replace(buyer, allowed_modules=("procurement",))
        restricted, = collect_copilot_effect_reviews(db, no_inventory)["items"]
        assert restricted["after_metrics"].get("current_available") is None
        assert "可用库存" not in str(restricted["delta_notes"])
        ops = scheduled_user("us_ops", db)
        assert not collect_copilot_effect_reviews(db, ops)["items"]


def test_gateway_po_number_linkage_and_observation_period(db, buyer):
    _purchase(db, "old", action="create_purchase_order", age=4)
    _purchase(db, "new", action="create_purchase_order", age=1, receipts=True)
    with _unchanged(db):
        result = collect_copilot_effect_reviews(db, buyer, sku_code=CODE, store_id=US)
        assert [(r["draft_id"], r["status"]) for r in result["items"]] == [
            ("new", "observing"), ("old", "pending_receipt")]


def test_ad_effects_and_po_share_effective_date_order_and_limit(db, buyer):
    _purchase(db, "purchase", age=8)
    db.add(AdCampaign(id="campaign", store_id=US, sku_id="US", campaign_name="Ad", daily_budget=20))
    payload = dict(store_id=US, campaign_id="campaign", currency="USD", old_budget=10, new_budget=20)
    day = _draft(db, "ad", "ad_budget_update", payload, "campaign", age=5)
    _draft(db, "ignored", "ad_budget_update", payload, "campaign", age=1, status="pending_approval")
    for n in range(-3, 3):
        db.add(AdDailyFact(id=str(n), store_id=US, sku_id="US", campaign_id="campaign",
                           fact_date=day + timedelta(days=n), spend=10 if n < 0 else 12, attributed_sales=40))
    db.flush()
    with _unchanged(db):
        result = collect_copilot_effect_reviews(db, buyer, sku_code=CODE, store_id=US)
        assert result["counts"] == dict(total=2, ads=1, procurement=1)
        assert [r["domain"] for r in result["items"]] == ["ads", "procurement"]
        ad = result["items"][0]
        assert ad["status"] == "comparable" and ad["effective_date"] == day.isoformat()
        assert ad["before_metrics"]["spend"] == 30 and ad["after_metrics"]["spend"] == 36
        assert "归因" in str(ad["confounders"]) and "促销" in str(ad["confounders"])
        limited = collect_copilot_effect_reviews(db, buyer, limit=1)
        assert limited["counts"] == dict(total=1, ads=1, procurement=0)
        assert limited["items"] == [ad]


def test_empty_reviews_scope_denials_and_limits(db, buyer):
    with _unchanged(db):
        result = collect_copilot_effect_reviews(db, buyer, sku_code=CODE)
        assert result["counts"]["total"] == 0 and result["caveats"] and not result["items"]
        for filters in (dict(store_id=UK), dict(sku_code="SKU-A400")):
            with pytest.raises(PermissionError):
                collect_copilot_effect_reviews(db, buyer, **filters)
        for limit in (True, 0, 51, 1.5):
            with pytest.raises(ValueError):
                collect_copilot_effect_reviews(db, buyer, limit=limit)


def test_http_read_only_contracts_and_validation(db, buyer):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: buyer
    _purchase(db, "accepted", receipts=True)
    with _unchanged(db), TestClient(app) as client:
        check = client.post(VERIFY, json=SCOPE)
        assert check.status_code == 200 and check.json()["read_only"]
        reviews = client.get(REVIEWS, params={"sku_code": CODE, "store_id": US})
        assert reviews.status_code == 200 and reviews.json()["counts"]["procurement"] == 1
        assert client.post(VERIFY, json=dict(SCOPE, store_id=UK)).status_code == 403
        assert client.post(VERIFY, json=dict(SCOPE, warehouse_id=EAST)).status_code == 403
        assert client.post(VERIFY, json=dict(SCOPE, sales_window_days=8)).status_code == 400
        assert client.post(VERIFY, json=dict(SCOPE, mode="create_draft")).status_code == 422
        assert client.post(VERIFY, json=dict(SCOPE, expected_qty=True)).status_code == 422
        assert client.get(REVIEWS, params={"limit": 51}).status_code == 422
        assert client.get(REVIEWS, params={"store_id": UK}).status_code == 403
        assert client.get(REVIEWS, params={"sku_code": "SKU-A400"}).status_code == 403
        ops = scheduled_user("us_ops", db)
        app.dependency_overrides[get_current_user] = lambda: ops
        assert client.post(VERIFY, json=SCOPE).status_code == 403
